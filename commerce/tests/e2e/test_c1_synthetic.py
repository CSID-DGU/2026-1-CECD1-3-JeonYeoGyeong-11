"""c1: the synthetic_plaintext client loop and its attested-input check (D0025, OQ17)."""
import asyncio
import contextlib
import dataclasses
import tempfile
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from commerce.packages.contracts import ids
from commerce.packages.contracts.errors import FeatureNotImplemented, JobBusyError
from commerce.packages.fl_client.attestation import load_attestation, write_attestation
from commerce.packages.fl_client.lifecycle import FLClient, FLClientConfig
from commerce.packages.fl_client.transport import CoordinatorTransport
from commerce.services.fl_coordinator import auth
from commerce.services.fl_coordinator.main import CoordinatorSettings, create_app
from commerce.services.fl_coordinator.round_core import ModelRegistry
from commerce.services.fl_coordinator.service import RoundSettings
from commerce.services.merchant_api.jobs import SellerJobs
from commerce.tests.e2e import dummy_round as dummy

SELLERS = ("seller-a", "seller-b", "seller-c")
OFFSETS = {"seller-a": 0.25, "seller-b": 0.5, "seller-c": 1.0}


class SnapshotDigest(unittest.TestCase):
    def test_order_free_content_hash(self):
        catalog = {"i1": {"t": 1}, "i2": {"t": 2}}
        self.assertEqual(ids.snapshot_digest(["e1", "e2"], catalog), ids.snapshot_digest(["e2", "e1"], dict(reversed(catalog.items()))))
        self.assertNotEqual(ids.snapshot_digest(["e1", "e2"], catalog), ids.snapshot_digest(["e1", "e2", "e3"], catalog))
        self.assertNotEqual(ids.snapshot_digest(["e1"], catalog), ids.snapshot_digest(["e1"], dict(catalog, i2={"t": 9})))
        with self.assertRaises(ValueError):
            ids.snapshot_digest(["e1", "e1"], catalog)


class _LoopCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = dummy.dummy_manifest()
        settings = CoordinatorSettings(self.root / "registry", self.root / "auth.json", self.root / "rounds",
                                       mode="synthetic_plaintext")
        ModelRegistry(settings.registry_dir).register("model-0", self.manifest, dummy.base_tensors(self.manifest))
        self.tokens = {s: auth.issue(settings.auth_file, s) for s in SELLERS}
        self.http = TestClient(create_app(settings))
        self.addCleanup(self.http.close)
        self.coordinator = self.http.app.state.coordinator

    def client(self, seller, *, attest_digest=None):
        runtime = dummy.DummyRuntime(seller, self.manifest, OFFSETS[seller])
        path = self.root / ("%s.attest.json" % seller)
        write_attestation(path, seller, attest_digest or runtime.expected_digest(), "test")
        jobs = SellerJobs()
        self.addCleanup(jobs.close)
        config = FLClientConfig(enabled=True, mode="synthetic_plaintext", model_variant="text_only",
                                coordinator_url="http://testserver", token=self.tokens[seller],
                                synthetic_attestation=path)
        client = FLClient(runtime, jobs, config)
        # what start() sets up, wired to the in-process coordinator
        client._transport = CoordinatorTransport(self.http, self.tokens[seller])
        client._attestation = load_attestation(path)
        return client


class InstallOnly(_LoopCase):
    """A seller outside the cohort (e.g. a new seller) receives releases and never submits."""

    def install_only_client(self, seller):
        jobs = SellerJobs()
        self.addCleanup(jobs.close)
        config = FLClientConfig(enabled=True, mode="synthetic_plaintext", model_variant="text_only",
                                coordinator_url="http://testserver", token=self.tokens[seller], install_only=True)
        client = FLClient(dummy.DummyRuntime(seller, self.manifest, OFFSETS[seller]), jobs, config)
        client._transport = CoordinatorTransport(self.http, self.tokens[seller])
        return client

    def test_installs_and_never_joins_even_when_selected(self):
        client = self.install_only_client("seller-a")
        config = self.coordinator.open_round(SELLERS, RoundSettings(local_steps=1, batch_size=8, n_neg=8))
        client.tick()
        self.assertEqual(client.installed, "model-0")
        self.assertEqual(client.runtime.serving, "model-0")
        self.assertFalse({"train_round", "snapshot_digest", "get_local_data_ref"} & set(client.runtime.calls))
        with self.assertRaises(Exception):  # nothing was submitted for this seller
            client._transport.result(config["round_id"])

    def test_starts_without_an_attestation(self):
        client = self.install_only_client("seller-b")
        asyncio.run(client.start())  # no attestation needed; the loop runs against http://testserver
        asyncio.run(client.stop())


class AttestedLoop(_LoopCase):
    def test_attested_sellers_install_then_join_and_the_round_aggregates(self):
        clients = [self.client(s) for s in SELLERS]
        self.coordinator.open_round(SELLERS, RoundSettings(local_steps=1, batch_size=8, n_neg=8))
        for client in clients:
            client.tick()
        self.assertEqual([c.last_outcome for c in clients],
                         ["round:accepted_on_time", "round:accepted_on_time", "round:aggregated_on_time"])
        latest = self.coordinator.registry.latest()["model_version"]
        for client in clients:
            client.tick()  # next poll installs the new base; the closed round is not joined again
            self.assertEqual((client.installed, client.runtime.serving), (latest, latest))
            self.assertEqual(client.runtime.calls.count("train_round"), 1)

    def test_one_live_event_after_attestation_stops_that_seller(self):
        clients = [self.client(s) for s in SELLERS]
        clients[1].runtime.event_ids.append("live-order-1")  # e.g. an order from the seller screen
        config = self.coordinator.open_round(SELLERS, RoundSettings(local_steps=1, batch_size=8, n_neg=8,
                                                                    deadline_seconds=60))
        with self.assertLogs("commerce.packages.fl_client.lifecycle", "WARNING") as logged:
            for client in clients:
                client.tick()
        # the seller's own log says why it sat out, so a demo can tell a refusal from a timeout
        self.assertEqual(logged.output, ["WARNING:commerce.packages.fl_client.lifecycle:"
                                         "FL client declined round: input differs from its attestation"])
        self.assertEqual(clients[1].last_outcome, "refused:not_attested_synthetic_input")
        self.assertNotIn("train_round", clients[1].runtime.calls)  # nothing trained, nothing sent
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "open")  # waits, then discards
        self.assertEqual(self.coordinator.registry.latest()["model_version"], "model-0")

    def test_an_attestation_of_other_content_or_a_runtime_without_digest_is_refused(self):
        forged = self.client("seller-a", attest_digest="0" * 64)
        self.coordinator.open_round(SELLERS, RoundSettings(local_steps=1, batch_size=8, n_neg=8))
        forged.tick()
        self.assertEqual(forged.last_outcome, "refused:not_attested_synthetic_input")
        plain = self.client("seller-b")
        plain.runtime.snapshot_digest = None  # a runtime that cannot report its snapshot
        plain.tick()
        self.assertEqual(plain.last_outcome, "refused:not_attested_synthetic_input")


class LoopFailures(_LoopCase):
    """A failure before the upload retries the round on the next poll; one after it never sends twice."""

    def open(self):
        return self.coordinator.open_round(SELLERS, RoundSettings(local_steps=1, batch_size=8, n_neg=8))

    def test_a_failure_before_the_upload_joins_the_same_round_on_the_next_poll(self):
        clients = [self.client(s) for s in SELLERS]
        busy = clients[0]
        train = busy.runtime.train_round
        failures = [JobBusyError("busy")]

        def train_once_busy(*args, **kwargs):
            if failures:
                raise failures.pop()
            return train(*args, **kwargs)
        busy.runtime.train_round = train_once_busy
        config = self.open()
        with self.assertRaises(JobBusyError):
            busy.tick()
        self.assertNotIn(config["round_id"], busy.joined)
        for client in clients:
            client.tick()
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "aggregated")

    def test_a_failure_that_would_repeat_is_not_retried(self):
        client = self.client("seller-a")

        def train_fails(*args, **kwargs):
            client.runtime.calls.append("train_round")
            raise ValueError("from B")
        client.runtime.train_round = train_fails
        config = self.open()
        with self.assertRaises(ValueError):
            client.tick()
        self.assertIn(config["round_id"], client.joined)
        client.tick()
        self.assertEqual(client.runtime.calls.count("train_round"), 1)

    def test_a_failure_after_the_upload_started_is_not_sent_again(self):
        client = self.client("seller-a")
        submit = client._transport.submit

        def submit_then_lose_the_reply(*args, **kwargs):
            submit(*args, **kwargs)
            raise httpx.ReadTimeout("reply lost")
        client._transport.submit = submit_then_lose_the_reply
        config = self.open()
        with self.assertRaises(httpx.ReadTimeout):
            client.tick()
        self.assertIn(config["round_id"], client.joined)
        client.tick()
        self.assertEqual(client.runtime.calls.count("train_round"), 1)

    def test_the_loop_keeps_polling_after_an_unexpected_error(self):
        client = self.client("seller-a")
        client.config = dataclasses.replace(client.config, poll_seconds=0.01)
        calls = []

        def broken_tick():
            calls.append(1)
            raise ValueError("from B")
        client.tick = broken_tick

        async def run():
            task = asyncio.create_task(client._loop())
            while len(calls) < 3:
                await asyncio.sleep(0.01)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        with self.assertLogs("commerce.packages.fl_client.lifecycle", "WARNING") as logs:
            asyncio.run(asyncio.wait_for(run(), 10))
        self.assertEqual(client.last_outcome, "error:ValueError")
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("from B", "".join(logs.output))  # the type only, never the message

    def test_stop_closes_the_http_client_even_if_the_task_fails(self):
        client = self.client("seller-a")
        closed = []
        client._http = type("Http", (), {"close": lambda self: closed.append(1)})()

        async def run():
            async def fails_on_cancel():
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    raise RuntimeError("cleanup failed")
            client._task = asyncio.create_task(fails_on_cancel())
            await asyncio.sleep(0)
            await client.stop()
        with self.assertRaises(RuntimeError):
            asyncio.run(run())
        self.assertEqual((closed, client._http, client._task), ([1], None, None))


class StartRules(_LoopCase):
    def run_start(self, config, runtime=None):
        client = FLClient(runtime or dummy.DummyRuntime("seller-a", self.manifest, 0.0), SellerJobs(), config)
        self.addCleanup(client.jobs.close)
        asyncio.run(client.start())
        asyncio.run(client.stop())

    def test_both_modes_need_coordinator_token_and_attestation(self):
        # protected too: real-data protected rounds are the last G4 step (D0025 attestation until then)
        for config in (FLClientConfig(enabled=True, mode="synthetic_plaintext"),
                       FLClientConfig(enabled=True, mode="synthetic_plaintext", coordinator_url="http://x", token="t"),
                       FLClientConfig(enabled=True, mode="protected"),
                       FLClientConfig(enabled=True, mode="protected", coordinator_url="http://x", token="t")):
            with self.assertRaises(FeatureNotImplemented):
                self.run_start(config)

    def test_real_data_is_protected_only_explicit_and_never_with_an_attestation(self):
        # D0030: real data needs real_data=True, and only in protected mode.
        with self.assertRaises(ValueError):
            FLClientConfig(enabled=True, mode="synthetic_plaintext", real_data=True)
        path = self.root / "a.json"
        write_attestation(path, "seller-a", "1" * 64, "test")
        with self.assertRaises(ValueError):
            FLClientConfig(enabled=True, mode="protected", real_data=True, synthetic_attestation=path)
        self.run_start(FLClientConfig(enabled=True, mode="protected", real_data=True,
                                      coordinator_url="http://127.0.0.1:9", token="t"))
        self.assertIn("real_data=True", repr(FLClientConfig(enabled=True, real_data=True)))

    def test_real_data_forced_into_plaintext_is_refused_before_training(self):
        # frozen and __post_init__ can be bypassed (object.__setattr__); the input check still refuses
        config = FLClientConfig(enabled=True, mode="protected", real_data=True)
        object.__setattr__(config, "mode", "synthetic_plaintext")
        client = FLClient(dummy.DummyRuntime("seller-a", self.manifest, 0.0), SellerJobs(), config)
        self.addCleanup(client.jobs.close)
        with self.assertRaises(ValueError):
            client._check_input("synthetic:seller-a")

    def test_attestation_for_another_seller_is_refused_at_start(self):
        path = self.root / "other.json"
        write_attestation(path, "seller-b", "1" * 64, "test")
        with self.assertRaises(ValueError):
            self.run_start(FLClientConfig(enabled=True, mode="synthetic_plaintext", coordinator_url="http://x",
                                          token="t", synthetic_attestation=path))

    def test_token_is_not_in_the_config_repr(self):
        config = FLClientConfig(enabled=True, mode="synthetic_plaintext", token="seller-a.secret")
        self.assertNotIn("secret", repr(config))


if __name__ == "__main__":
    unittest.main()
