"""g4: the automatic cohort (D0029) over the coordinator HTTP and the seller FL client.

Six generated-tensor stores run the client loop's tick against an in-process coordinator
with FL_AUTO_COHORT on. A closed store never polls, so the five open ones are the cohort.
A store whose connection drops after the round opened makes the round fail at its deadline;
the five that sent go again and their sum is the new base. The step is called by the test
so the order is fixed; the app's own loop is checked to start and stop with the app.

Resending (D0035): a store whose upload failed on the network sends the same masked bytes
again on its next poll, without training again, even without a state_dir; when a missing
masked vector makes the stores that sent go again with new keys, they train again with the
new round's seed and nothing of the first update is reused. The resend interval T comes
from FL_AUTO_RESEND_SECONDS.

Closing and opening (close_snapshot): a store pins its snapshot at closing and only then
asks for a round; it trains on what it pinned, drops it after a sum and keeps it after a
discarded round. A store with nothing pinned is not present.
"""
import asyncio
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from commerce.packages.contracts.errors import JobBusyError
from commerce.packages.fl_client import rounds
from commerce.packages.fl_client.attestation import load_attestation, write_attestation
from commerce.packages.fl_client.lifecycle import FLClient, FLClientConfig
from commerce.packages.fl_client.transport import CoordinatorTransport
from commerce.services.fl_coordinator import auth
from commerce.services.fl_coordinator.main import CoordinatorSettings, create_app
from commerce.services.fl_coordinator.round_core import ModelRegistry
from commerce.services.fl_coordinator.scheduler import AutoSettings
from commerce.services.fl_coordinator.service import RoundSettings
from commerce.services.merchant_api.jobs import SellerJobs
from commerce.tests.e2e import dummy_round as dummy

STORES = tuple("seller-a%d" % n for n in range(1, 7))
VARIANT = "text_only"
AUTO = AutoSettings(join_seconds=0, presence_seconds=30, gap_seconds=0)


class _AutoHttpCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = dummy.dummy_manifest()
        self.settings = CoordinatorSettings(self.root / "registry", self.root / "auth.json", self.root / "rounds",
                                            auto_cohort=True, auto_step_seconds=3600)  # the test steps itself
        ModelRegistry(self.settings.registry_dir).register("model-0", self.manifest, dummy.base_tensors(self.manifest))
        self.tokens = {store: auth.issue(self.settings.auth_file, store) for store in STORES}
        self.http = TestClient(create_app(self.settings, auto_settings=AUTO,
                                          round_settings=RoundSettings(deadline_seconds=3)))
        self.addCleanup(self.http.close)
        self.coordinator, self.auto = self.http.app.state.coordinator, self.http.app.state.auto

    def client(self, store, *, close=False):
        runtime = dummy.DummyRuntime(store, self.manifest, 0.01 * (STORES.index(store) + 1), model_variant=VARIANT)
        jobs = SellerJobs()
        self.addCleanup(jobs.close)
        path = self.root / ("%s.attest.json" % store)
        write_attestation(path, store, runtime.expected_digest(), "g4-auto-test")
        client = FLClient(runtime, jobs, FLClientConfig(
            enabled=True, mode="protected", model_variant=VARIANT, coordinator_url="http://unused",
            token=self.tokens[store], synthetic_attestation=path, poll_seconds=0.05,
            close_snapshot=close, state_dir=self.root / "state" / store if close else None))
        client._transport = CoordinatorTransport(self.http, self.tokens[store])
        client._attestation = load_attestation(path)  # skip start()'s socket
        return client

    def tick(self, clients):
        """One poll of every client at once, as separate store processes would."""
        def one(client):
            try:
                client.tick()
            except Exception as exc:  # the client loop logs and retries on the next poll
                client.last_outcome = "error:%s" % type(exc).__name__
            return client.last_outcome
        with ThreadPoolExecutor(len(clients)) as pool:
            return list(pool.map(one, clients))

    def states(self):
        return sorted(e["state"] for e in (self.coordinator.ledger.get(p.stem)
                                           for p in (self.root / "rounds").glob("*.json")))


class AutoCohortOverHttp(_AutoHttpCase):
    def test_a_closed_store_is_left_out_and_the_open_five_give_a_sum(self):
        clients = [self.client(s) for s in STORES[:5]]  # the sixth store is closed today
        self.tick(clients)  # install the base, ask for a round: present
        self.assertEqual(self.auto.step(), "opened:5")
        self.tick(clients)
        self.assertEqual(self.states(), ["aggregated"])
        self.assertEqual({c.last_outcome for c in clients}, {"round:aggregated_on_time", "round:accepted_on_time"})

    def test_a_dropped_connection_fails_the_round_and_the_five_that_sent_go_again(self):
        clients = [self.client(s) for s in STORES]
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:6")
        self.tick(clients[:5])  # the sixth lost its connection: no key; the others wait out the deadline
        self.assertEqual(self.states(), ["discarded"])
        self.assertEqual(self.auto.step(), "retried:5")
        self.tick(clients[:5])
        self.assertEqual(self.states(), ["aggregated", "discarded"])
        new = self.coordinator.registry.latest()["model_version"]
        late = self.client(STORES[5])  # back online: installs the new base, no round for it
        self.tick([late])
        self.assertEqual(late.installed, new)
        self.assertEqual(self.states(), ["aggregated", "discarded"])

    def test_the_auto_loop_survives_any_error_and_logs_only_its_type(self):
        from commerce.services.fl_coordinator.main import _auto_loop

        class Flaky:
            calls = 0

            def step(self):
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise OSError("disk full at C:/secret/seller-990101")
                return "idle"

        async def run():
            task = asyncio.create_task(_auto_loop(Flaky(), 0.01))
            for _ in range(200):  # two seconds at most
                if Flaky.calls >= 3 or task.done():
                    break
                await asyncio.sleep(0.01)
            self.assertGreaterEqual(Flaky.calls, 3)  # it went on after the error
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with self.assertLogs("fl_coordinator.auto", "INFO") as logs:
            asyncio.run(run())
        self.assertIn("auto cohort: error:OSError", logs.output[0])
        self.assertNotIn("seller-990101", "".join(logs.output))

    def test_the_join_window_and_the_gap_come_from_the_environment(self):
        # A long daily window lets day and night stores meet in one round (B's !88 proposal).
        from unittest import mock
        from commerce.services.fl_coordinator.main import settings_from_env
        env = {"REGISTRY_DIR": str(self.root / "registry"), "AUTH_FILE": str(self.root / "auth.json"),
               "ROUND_STATE_DIR": str(self.root / "rounds"), "FL_AUTO_COHORT": "true",
               "FL_AUTO_JOIN_SECONDS": "14400", "FL_AUTO_GAP_SECONDS": "3600"}
        with mock.patch.dict("os.environ", env):
            settings = settings_from_env()
        auto = create_app(settings).state.auto
        self.assertEqual((auto.settings.join_seconds, auto.settings.gap_seconds), (14400.0, 3600.0))
        self.assertEqual(auto.round_settings.deadline_seconds, 600)  # unset: the round default stays
        for name in ("FL_AUTO_STEP_SECONDS", "FL_AUTO_JOIN_SECONDS", "FL_AUTO_GAP_SECONDS"):
            for bad in ("-1", "inf", "nan"):  # an infinite gap would never open a second round (B, !88)
                with mock.patch.dict("os.environ", dict(env, **{name: bad})), self.assertRaises(ValueError):
                    settings_from_env()

    def test_a_daily_round_deadline_comes_from_the_environment(self):
        # Business hours: gather in the morning, give up on a vanished store an hour later (OQ11).
        from unittest import mock
        from commerce.services.fl_coordinator.main import settings_from_env
        env = {"REGISTRY_DIR": str(self.root / "registry"), "AUTH_FILE": str(self.root / "auth.json"),
               "ROUND_STATE_DIR": str(self.root / "rounds"), "FL_AUTO_COHORT": "true",
               "FL_AUTO_JOIN_SECONDS": "10800", "FL_AUTO_DEADLINE_SECONDS": "3600"}
        with mock.patch.dict("os.environ", env):
            settings = settings_from_env()
        auto = create_app(settings).state.auto
        self.assertEqual(auto.round_settings.deadline_seconds, 3600)
        for bad in ("0", "-1", "inf", "nan", "1.5", "x"):  # a round must end, after a whole number of seconds
            with mock.patch.dict("os.environ", dict(env, FL_AUTO_DEADLINE_SECONDS=bad)), \
                    self.assertRaises(ValueError):
                settings_from_env()

    def test_the_app_starts_and_stops_its_auto_loop(self):
        with TestClient(create_app(self.settings, auto_settings=AUTO)) as http:
            self.assertIsNotNone(http.app.state.auto)
            self.assertEqual(http.get("/healthz").json()["ready"], True)
        off = CoordinatorSettings(self.root / "registry", self.root / "auth.json", self.root / "rounds")
        self.assertIsNone(TestClient(create_app(off)).app.state.auto)
        with self.assertRaises(ValueError):
            CoordinatorSettings(self.root / "registry", self.root / "auth.json", self.root / "rounds",
                                mode="synthetic_plaintext", auto_cohort=True)


class NothingToTrainOn(_AutoHttpCase):
    """OQ20, decided (A): a store with no training example does not ask for a round, so it is
    left out like a closed store; presence cannot tell the two apart."""

    def test_a_store_with_no_training_example_is_not_present(self):
        clients = [self.client(s) for s in STORES[:4]]
        asked = []

        def ready(local_data_ref, model_variant):
            asked.append(local_data_ref)
            return False

        clients[3].runtime.has_training_examples = ready
        for _ in range(3):
            self.tick(clients)
        self.assertEqual(self.coordinator.present(60), tuple(sorted(STORES[:3])))
        self.assertEqual(len(asked), 1)  # asked once per snapshot, not on every poll

    def test_a_busy_store_takes_part_instead_of_failing_the_poll(self):
        # B's training or personalization holds the job slot: no warning on every poll, just take part
        clients = [self.client(s) for s in STORES[:3]]

        def busy():
            raise JobBusyError("a training or personalization job is already running for this seller")

        clients[2].runtime.has_training_examples = lambda local_data_ref, model_variant: False
        clients[2].runtime.get_local_data_ref = busy
        self.tick(clients)
        self.assertFalse(clients[2].last_outcome.startswith("error"), clients[2].last_outcome)
        self.assertEqual(self.coordinator.present(60), tuple(sorted(STORES[:3])))

    def test_a_runtime_without_the_check_takes_part_as_before(self):
        clients = [self.client(s) for s in STORES[:3]]
        self.tick(clients)
        self.assertEqual(self.coordinator.present(60), tuple(sorted(STORES[:3])))


class Resending(_AutoHttpCase):
    """D0035 on the seller side: resend the stored bytes; a reopened round trains again."""

    def test_a_failed_upload_is_sent_again_with_the_same_bytes_and_no_second_training(self):
        import httpx
        clients = [self.client(s) for s in STORES[:3]]  # no state_dir: the key stays in memory
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:3")
        transport = clients[0]._transport
        real, sent = transport.submit, []

        def flaky(round_id, submission, payload):
            sent.append(payload)
            if len(sent) == 1:
                raise httpx.ConnectError("connection reset")  # the network, before the coordinator saw it
            return real(round_id, submission, payload)

        transport.submit = flaky
        self.tick(clients)
        self.assertEqual(clients[0].last_outcome, "error:ConnectError")
        self.assertEqual(self.states(), ["open"])  # nothing summed while one is missing
        self.tick(clients[:1])  # its next poll
        self.assertEqual(self.states(), ["aggregated"])
        self.assertEqual(sent[0], sent[1])  # the same key, the same update: the same masked bytes
        self.assertEqual(clients[0].runtime.calls.count("train_round"), 1)

    def test_a_reopened_round_trains_again_with_its_own_round(self):
        # !96 review: masking the first update again in the reopened round would let a late or
        # "missing" vector give one store's update exactly, so each store trains again.
        import time
        clients = [self.client(s) for s in STORES[:4]]
        trained = {client.runtime.seller_id: [] for client in clients}
        for client in clients:
            real = client.runtime.train_round

            def recording(local_data_ref, round_config, *, model_variant, _real=real, _seen=trained[client.runtime.seller_id]):
                _seen.append(round_config["round_id"])
                return _real(local_data_ref, round_config, model_variant=model_variant)

            client.runtime.train_round = recording
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:4")

        def gone(*args, **kwargs):
            raise RuntimeError("store app stopped")  # its key went out, its masked vector never does

        clients[3]._transport.submit = gone
        self.tick(clients)
        time.sleep(3.2)  # the round deadline (3 s here) discards it
        self.assertEqual(self.auto.step(), "retried:3")
        self.tick(clients[:3])
        self.assertEqual(self.states(), ["aggregated", "discarded"])
        for store in STORES[:3]:
            self.assertEqual(len(trained[store]), 2)
            self.assertNotEqual(trained[store][0], trained[store][1])  # the second round's own seed

    def test_the_resend_interval_comes_from_the_environment(self):
        from unittest import mock
        from commerce.services.fl_coordinator.main import settings_from_env
        env = {"REGISTRY_DIR": str(self.root / "registry"), "AUTH_FILE": str(self.root / "auth.json"),
               "ROUND_STATE_DIR": str(self.root / "rounds"), "FL_AUTO_COHORT": "true",
               "FL_AUTO_RESEND_SECONDS": "3600"}
        with mock.patch.dict("os.environ", env):
            auto = create_app(settings_from_env()).state.auto
        self.assertEqual(auto.round_settings.resend_seconds, 3600)
        self.assertEqual(auto.round_settings.deadline_seconds, 8 * 3600)  # unset: two stages of 4T
        with mock.patch.dict("os.environ", dict(env, FL_AUTO_DEADLINE_SECONDS="172800")):
            auto = create_app(settings_from_env()).state.auto
        self.assertEqual(auto.round_settings.deadline_seconds, 172800)  # given: it stays the outer bound
        with mock.patch.dict("os.environ", {k: v for k, v in env.items() if k != "FL_AUTO_RESEND_SECONDS"}):
            auto = create_app(settings_from_env()).state.auto
        self.assertIsNone(auto.round_settings.resend_seconds)  # unset: the deadline alone, as before
        for bad in ("0", "-1", "inf", "nan", "1.5", "x"):
            with mock.patch.dict("os.environ", dict(env, FL_AUTO_RESEND_SECONDS=bad)), \
                    self.assertRaises(ValueError):
                settings_from_env()


class KeyAcrossRestart(_AutoHttpCase):
    """D0034: with a state_dir the round key outlives an app restart, so a store that went off
    mid-round sends the same key again and the round still sums. Once masked, the bytes are
    written before they go out and only they are sent again: a second masking with the same
    key would give the centre the difference of two updates (!97 review)."""

    def capture(self, client, *, fail):
        """Wrap the client's upload: `fail` is "before" (the network) or "after" (a power cut once
        the coordinator has the bytes). Returns the list of payloads that went out."""
        import httpx
        real, sent = client._transport.submit, []

        def wrapped(round_id, envelope, payload):
            if fail == "before" and not sent:
                sent.append(payload)  # what the client tried to send; the coordinator never saw it
                raise httpx.ConnectError("connection reset")
            sent.append(payload)
            ack = real(round_id, envelope, payload)
            if fail == "after" and len(sent) == 1:
                raise RuntimeError("power cut")
            return ack

        client._transport.submit = wrapped
        return sent

    def test_a_power_cut_after_the_upload_sends_the_stored_bytes_again_without_training(self):
        clients = [self.client(s, close=True) for s in STORES[:3]]
        for client in clients:
            client.close_day()
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:3")
        sent = self.capture(clients[0], fail="after")
        self.capture(clients[2], fail="before")  # keeps the round open until it sends again
        self.tick(clients)
        key_file = self.root / "state" / STORES[0] / "protected_key.json"
        stored = json.loads(key_file.read_text(encoding="utf-8"))
        self.assertNotIn("private_key", stored)  # gone in the same write that kept the masked bytes
        restarted = self.client(STORES[0], close=True)  # a new process
        restarted.close_day()  # closing again pinned a newer snapshot: it must not be trained on

        def no_training(*args, **kwargs):
            raise AssertionError("a masked round is never trained again")

        restarted.runtime.train_round = no_training
        again = self.capture(restarted, fail=None)
        self.tick([restarted])
        self.assertEqual(again, [sent[0]])  # the very bytes the coordinator already had
        self.tick(clients[2:])
        self.assertEqual(self.states(), ["aggregated"])
        self.tick([restarted])  # it learns of the sum: nothing of the round is kept
        self.assertFalse(key_file.exists())

    def test_an_upload_lost_on_the_network_goes_again_from_the_file(self):
        clients = [self.client(s, close=True) for s in STORES[:3]]
        for client in clients:
            client.close_day()
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:3")
        sent = self.capture(clients[0], fail="before")
        self.tick(clients)
        self.assertEqual(clients[0].last_outcome, "error:ConnectError")
        self.tick(clients[:1])
        self.assertEqual(self.states(), ["aggregated"])
        self.assertEqual(clients[0].runtime.calls.count("train_round"), 1)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], sent[1])  # the stored bytes, not a second masking (!97 B review)

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX; Windows follows the folder's ACL")
    def test_the_key_file_is_created_owner_only(self):
        from commerce.packages.fl_client import rounds as rounds_module
        key_file = rounds_module.RoundKeyFile(self.root / "state" / "k.json")
        key_file.save("round-x", b"\x01" * 32)
        self.assertEqual(os.stat(key_file.path).st_mode & 0o777, 0o600)

    def test_a_store_restarted_mid_round_finishes_the_round(self):
        clients = [self.client(s, close=True) for s in STORES[:3]]
        for client in clients:
            client.close_day()
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:3")

        def power_cut(*args, **kwargs):
            raise RuntimeError("power cut")  # after its key went out, before it masked

        clients[0].runtime.train_round = power_cut
        self.tick(clients)
        key_file = self.root / "state" / STORES[0] / "protected_key.json"
        self.assertIn("private_key", json.loads(key_file.read_text(encoding="utf-8")))
        restarted = self.client(STORES[0], close=True)  # a new process: nothing in memory
        restarted.pending = restarted._load_closing()  # what start() does
        self.tick([restarted])
        self.assertEqual(self.states(), ["aggregated"])
        self.assertFalse(key_file.exists())  # the round summed: nothing of its key is kept

    def test_without_a_state_dir_the_key_stays_in_memory(self):
        clients = [self.client(s) for s in STORES[:3]]
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:3")
        self.tick(clients)
        self.assertEqual(self.states(), ["aggregated"])
        self.assertEqual(list(self.root.rglob("protected_key.json")), [])


class ClosingAndOpening(_AutoHttpCase):
    def closing(self, store):
        return self.root / "state" / store / "closing.json"

    def test_closing_writes_only_the_snapshot_reference(self):
        client = self.client(STORES[0], close=True)
        self.assertEqual(client.close_day(), "synthetic:" + STORES[0])
        self.assertEqual(set(json.loads(self.closing(STORES[0]).read_text(encoding="utf-8"))),
                         {"local_data_ref", "saved_at"})

    def test_a_store_with_nothing_pinned_is_not_present(self):
        clients = [self.client(s, close=True) for s in STORES[:3]]
        self.tick(clients)
        self.assertEqual(self.auto.step(), "idle")

    def test_the_pinned_snapshot_is_sent_at_opening_and_dropped_after_the_sum(self):
        clients = [self.client(s, close=True) for s in STORES[:5]]
        for client in clients:
            client.close_day()
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:5")
        self.tick(clients)
        self.assertEqual(self.states(), ["aggregated"])
        self.tick(clients)  # the last ack said accepted; the result says the sum is out
        for store, client in zip(STORES, clients):
            self.assertIsNone(client.pending)
            self.assertFalse(self.closing(store).exists())
            self.assertEqual(client.runtime.calls.count("get_local_data_ref"), 1)  # pinned at closing only
        self.coordinator._seen.clear()  # forget earlier polls; the clients have nothing left to send
        self.tick(clients)
        self.assertEqual(self.coordinator.present(60), ())

    def test_a_discarded_round_keeps_the_snapshot_for_the_retry(self):
        clients = [self.client(s, close=True) for s in STORES]
        for client in clients:
            client.close_day()
        self.tick(clients)
        self.assertEqual(self.auto.step(), "opened:6")
        self.tick(clients[:5])  # the sixth dropped
        self.assertTrue(all(self.closing(s).exists() for s in STORES))
        self.assertEqual(self.auto.step(), "retried:5")
        self.tick(clients[:5])
        self.tick(clients[:5])
        self.assertEqual(self.states(), ["aggregated", "discarded"])
        self.assertEqual([self.closing(s).exists() for s in STORES], [False] * 5 + [True])

    def test_opening_reads_what_closing_pinned(self):
        client = self.client(STORES[0], close=True)
        client.close_day()
        reopened = self.client(STORES[0], close=True)

        async def open_and_close():
            await reopened.start()
            pending = reopened.pending
            await reopened.stop()
            return pending
        self.assertEqual(asyncio.run(open_and_close()), "synthetic:" + STORES[0])
        self.assertTrue(self.closing(STORES[0]).exists())  # closing again pins again


if __name__ == "__main__":
    unittest.main()
