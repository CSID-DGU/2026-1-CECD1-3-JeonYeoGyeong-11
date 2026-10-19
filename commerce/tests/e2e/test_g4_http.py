"""g4: protected rounds (D0026) over the coordinator HTTP and the seller FL client.

Five generated-tensor sellers (dummy_round) run the client's protected path against an
in-process coordinator with FL_MODE=protected: key, training, peers, masked submission.
The new base is the plain mean within the quantization bound and a seller outside the
cohort installs it. Failure cases: a member that never sends a key, a member that does
not complete, plaintext on a protected coordinator, keys on a plaintext one, a key
from outside the cohort, and a second protected sum on a base that already gave one. Nothing per seller is left in the round ledger. Generated
values only; real-data protected rounds stay off (the client needs a synthetic attestation).
"""
import json
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from commerce.packages.contracts.errors import ContractError
from commerce.packages.fl_client import rounds
from commerce.packages.fl_client.attestation import load_attestation, write_attestation
from commerce.packages.fl_client.lifecycle import FLClient, FLClientConfig
from commerce.packages.fl_client.secure_mask import FRAC_BITS, MaskingSession
from commerce.packages.fl_client.transport import CoordinatorRefused, CoordinatorTransport
from commerce.services.fl_coordinator import auth
from commerce.services.fl_coordinator.main import CoordinatorSettings, create_app
from commerce.services.fl_coordinator.round_core import ModelRegistry
from commerce.services.fl_coordinator.service import RoundSettings
from commerce.services.merchant_api.jobs import SellerJobs
from commerce.tests.e2e import dummy_round as dummy

COHORT = tuple("seller-p%d" % n for n in range(1, 6))
OFFSETS = {seller: 0.01 * n for n, seller in enumerate(COHORT, start=1)}  # inside clip_for(40, 0.001) = 0.08
VARIANT = "text_only"  # the dummy manifest is architecture 1


class _ProtectedCase(unittest.TestCase):
    mode = "protected"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = dummy.dummy_manifest()
        self.settings = CoordinatorSettings(self.root / "registry", self.root / "auth.json", self.root / "rounds",
                                            mode=self.mode)
        ModelRegistry(self.settings.registry_dir).register("model-0", self.manifest, dummy.base_tensors(self.manifest))
        self.tokens = {seller: auth.issue(self.settings.auth_file, seller) for seller in (*COHORT, "seller-new")}
        self.http = TestClient(create_app(self.settings))
        self.addCleanup(self.http.close)
        self.coordinator = self.http.app.state.coordinator

    def seller(self, seller_id, *, completed=True):
        runtime = dummy.DummyRuntime(seller_id, self.manifest, OFFSETS.get(seller_id, 0.0), completed=completed,
                                     model_variant=VARIANT)
        jobs = SellerJobs()
        self.addCleanup(jobs.close)
        transport = CoordinatorTransport(self.http, self.tokens[seller_id])
        rounds.install_latest(runtime, jobs, transport, VARIANT)
        return runtime, jobs, transport

    def open(self, deadline_seconds=60):
        return self.coordinator.open_round(COHORT, RoundSettings(deadline_seconds=deadline_seconds))

    def client(self, seller_id):
        """The seller's FL client loop on attested input, wired to the in-process coordinator."""
        runtime, jobs, transport = self.seller(seller_id)
        path = self.root / ("%s.attest.json" % seller_id)
        write_attestation(path, seller_id, runtime.expected_digest(), "g4-test")
        client = FLClient(runtime, jobs, FLClientConfig(
            enabled=True, mode="protected", model_variant=VARIANT, coordinator_url="http://unused",
            token=self.tokens[seller_id], synthetic_attestation=path, poll_seconds=0.05))
        client._transport, client._attestation = transport, load_attestation(path)  # skip start()'s socket
        return client

    def run_cohort(self, config, sellers):
        """Every member's protected path at once, as five seller processes would run it."""
        def one(entry):
            runtime, jobs, transport = entry
            try:
                return rounds.participate_protected(runtime, jobs, transport, VARIANT, config=config,
                                                    poll_seconds=0.05)
            except ContractError as exc:  # noticed by the client's own deadline check
                return exc.code
            except CoordinatorRefused as exc:  # or by the coordinator first
                return exc.code
        with ThreadPoolExecutor(len(sellers)) as pool:
            return list(pool.map(one, sellers))


class ProtectedRoundOverHttp(_ProtectedCase):
    def test_five_sellers_mask_and_the_new_base_is_the_mean(self):
        sellers = [self.seller(s) for s in COHORT]
        config = self.open()
        acks = self.run_cohort(config, sellers)
        self.assertTrue(all(isinstance(ack, dict) for ack in acks), acks)
        result = self.coordinator.ledger.get(config["round_id"])
        self.assertEqual(result["state"], "aggregated")
        dispositions = {CoordinatorTransport(self.http, self.tokens[s]).result(config["round_id"])["disposition"]
                        for s in COHORT}
        self.assertEqual(dispositions, {"aggregated_on_time"})

        new = self.coordinator.registry.latest()["model_version"]
        self.assertEqual(new, result["result_model_version"])
        expected = np.mean(list(OFFSETS.values()))
        bound = 0.5 / 2 ** FRAC_BITS + 1e-7  # rounding per seller, averaged, plus float32
        for name, array in self.coordinator.registry.tensors(new).items():
            self.assertLessEqual(float(np.max(np.abs(array - expected))), bound, name)

        runtime, _jobs, _transport = self.seller("seller-new")  # outside the cohort: installs only
        self.assertEqual(runtime.serving, new)
        self.assertNotIn("train_round", runtime.calls)

    def test_the_ledger_and_registry_keep_nothing_per_seller(self):
        sellers = [self.seller(s) for s in COHORT]
        config = self.open()
        self.run_cohort(config, sellers)
        entry = self.coordinator.ledger.get(config["round_id"])
        self.assertLessEqual(set(entry), {"round_id", "state", "model_version", "deadline", "cohort_size", "seed",
                                          "result_model_version", "reason", "base_tensors_sha256"})
        stored = b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file()
                          and path.suffix == ".json" and "auth" not in path.name)
        for seller in COHORT:
            self.assertNotIn(seller.encode(), stored)  # no seller ID in the ledger or registry metadata

    def test_the_client_loop_runs_a_protected_round_on_real_data_without_an_attestation(self):
        # D0030: protected rounds may train on the seller's real ledger; no attestation is read.
        clients = []
        for seller_id in COHORT:
            runtime, jobs, transport = self.seller(seller_id)
            runtime.snapshot_digest = None  # a real-data round never asks for the digest
            client = FLClient(runtime, jobs, FLClientConfig(
                enabled=True, mode="protected", model_variant=VARIANT, coordinator_url="http://unused",
                token=self.tokens[seller_id], real_data=True, poll_seconds=0.05))
            client._transport = transport  # skip start()'s socket
            clients.append(client)
        config = self.open()
        with ThreadPoolExecutor(len(clients)) as pool:
            list(pool.map(lambda c: c.tick(), clients))
        self.assertEqual({c.last_outcome for c in clients}, {"round:aggregated_on_time", "round:accepted_on_time"})
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "aggregated")

    def test_the_client_loop_runs_a_protected_round_on_attested_input(self):
        clients = [self.client(seller_id) for seller_id in COHORT]
        config = self.open()
        with ThreadPoolExecutor(len(clients)) as pool:
            list(pool.map(lambda c: c.tick(), clients))
        self.assertEqual({c.last_outcome for c in clients}, {"round:aggregated_on_time", "round:accepted_on_time"})
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "aggregated")

    def test_a_failure_before_the_key_is_sent_tries_the_same_round_again(self):
        clients = [self.client(seller_id) for seller_id in COHORT]
        flaky = clients[0].runtime
        original = flaky.get_local_data_ref
        def fails_once():
            flaky.get_local_data_ref = original
            raise OSError("disk busy")
        flaky.get_local_data_ref = fails_once
        config = self.open()
        with self.assertRaises(OSError):
            clients[0].tick()
        self.assertNotIn(config["round_id"], clients[0].joined)  # no key went out: the round is still open to it
        with ThreadPoolExecutor(len(clients)) as pool:
            list(pool.map(lambda c: c.tick(), clients))
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "aggregated")

    def test_a_failure_after_the_key_is_sent_joins_again_with_the_same_key(self):
        # D0035: the key is kept until the masked vector is sent, so the next poll sends the same
        # key again (the coordinator takes a repeated key) instead of leaving the round.
        from commerce.packages.fl_client.secure_mask import MaskingSession
        client = self.client(COHORT[0])
        original, sent = client._transport.send_key, []
        def sent_then_lost(round_id, message):
            sent.append(message["public_key"])
            original(round_id, message)
            raise OSError("connection reset")  # the key arrived, the answer did not
        client._transport.send_key = sent_then_lost
        config = self.open()
        with self.assertRaises(OSError):
            client.tick()
        self.assertNotIn(config["round_id"], client.joined)  # the next poll joins again
        kept = client._keys.load(config["round_id"])
        self.assertEqual(MaskingSession(COHORT[0], config["round_id"], kept).public_key, sent[0])


class SellerAppWithoutCryptography(unittest.TestCase):
    def test_the_seller_app_and_the_policy_check_import_without_it(self):
        """Only a protected round needs cryptography; a seller with FL off must start without it."""
        code = ("import sys; sys.modules['cryptography'] = None; "
                "import commerce.services.merchant_api.main, commerce.tools.policycheck")
        run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])


class ProtectedFailures(_ProtectedCase):
    def test_a_member_without_a_key_discards_the_round_and_no_mask_is_sent(self):
        sellers = [self.seller(s) for s in COHORT[:4]]  # the fifth never shows up
        config = self.open(deadline_seconds=2)
        outcomes = self.run_cohort(config, sellers)
        self.assertEqual(outcomes, ["ROUND_DISCARDED"] * 4)
        time.sleep(0.1)
        self.coordinator.current_config(COHORT[0])  # lets the coordinator notice the deadline
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "discarded")
        self.assertEqual(self.coordinator.registry.latest()["model_version"], "model-0")

    def test_a_base_gives_one_protected_sum_and_a_discarded_round_leaves_it_open(self):
        sellers = [self.seller(s) for s in COHORT]
        config = self.open(deadline_seconds=1)
        self.run_cohort(config, sellers[:4])  # the fifth never comes: discarded, nothing published
        deadline = time.monotonic() + 10
        while self.coordinator.ledger.get(config["round_id"])["state"] == "open" and time.monotonic() < deadline:
            time.sleep(0.2)
            self.coordinator.current_config(COHORT[0])
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "discarded")
        sellers = [self.seller(s) for s in COHORT]
        config = self.open()  # same base again: allowed, the first round published no sum
        self.run_cohort(config, sellers)
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "aggregated")
        # The base that gave a sum, imported again under another name, gets no second protected round.
        registry = self.coordinator.registry
        registry.register("model-0-again", self.manifest, registry.tensors("model-0"))
        self.assertEqual(registry.latest()["model_version"], "model-0-again")
        with self.assertRaises(ContractError) as caught:
            self.open()
        self.assertEqual((caught.exception.code, caught.exception.field_path),
                         ("ILLEGAL_STATE_TRANSITION", "/model_version"))

    def assert_no_second_sum_on_model_0(self, coordinator, tensors):
        """model-0's weights registered again (as `tensors`) and made latest cannot open a protected round."""
        coordinator.registry.register("model-0-again", self.manifest, tensors)
        with self.assertRaises(ContractError) as caught:
            coordinator.open_round(COHORT, RoundSettings(deadline_seconds=60))
        self.assertEqual((caught.exception.code, caught.exception.field_path),
                         ("ILLEGAL_STATE_TRANSITION", "/model_version"))

    def test_the_same_weights_in_another_tensor_order_count_as_the_same_base(self):
        sellers = [self.seller(s) for s in COHORT]
        self.run_cohort(self.open(), sellers)
        tensors = self.coordinator.registry.tensors("model-0")
        reordered = dict(reversed(list(tensors.items())))  # other npz bytes, the same weights
        self.assert_no_second_sum_on_model_0(self.coordinator, reordered)

    def test_a_sum_published_just_before_a_restart_still_counts(self):
        sellers = [self.seller(s) for s in COHORT]
        config = self.open()
        self.run_cohort(config, sellers)
        # The coordinator stopped after the release went out but before the ledger said so.
        path = self.settings.round_state_dir / (config["round_id"] + ".json")
        entry = json.loads(path.read_bytes())
        path.write_bytes(json.dumps(dict(entry, state="open", result_model_version=None)).encode())
        restarted = TestClient(create_app(self.settings))
        self.addCleanup(restarted.close)
        coordinator = restarted.app.state.coordinator
        self.assertEqual(coordinator.ledger.get(config["round_id"])["state"], "aggregated")
        self.assert_no_second_sum_on_model_0(coordinator, coordinator.registry.tensors("model-0"))

    def test_a_member_that_did_not_complete_submits_nothing_and_the_round_is_discarded(self):
        sellers = [self.seller(s, completed=(s != COHORT[2])) for s in COHORT]
        config = self.open(deadline_seconds=3)
        outcomes = self.run_cohort(config, sellers)
        self.assertIsNone(outcomes[2])  # nothing sent
        deadline = time.monotonic() + 10
        while self.coordinator.ledger.get(config["round_id"])["state"] == "open" and time.monotonic() < deadline:
            time.sleep(0.2)
            self.coordinator.current_config(COHORT[0])
        self.assertEqual(self.coordinator.ledger.get(config["round_id"])["state"], "discarded")
        self.assertEqual(self.coordinator.registry.latest()["model_version"], "model-0")  # no partial sum

    def test_routes_refuse_the_wrong_caller_message_or_mode(self):
        config = self.open()
        rid = config["round_id"]
        h = lambda s: {"Authorization": "Bearer " + self.tokens[s]}  # noqa: E731
        outsider = MaskingSession("seller-new", rid).key_message()
        self.assertEqual(self.http.post("/rounds/%s/keys" % rid, json=outsider, headers=h("seller-new")).status_code, 403)
        first = MaskingSession(COHORT[0], rid).key_message()
        self.assertEqual(self.http.post("/rounds/%s/keys" % rid, json=first, headers=h(COHORT[0])).status_code, 202)
        self.assertEqual(self.http.post("/rounds/%s/keys" % rid, json=first, headers=h(COHORT[0])).status_code, 202)
        changed = MaskingSession(COHORT[0], rid).key_message()
        response = self.http.post("/rounds/%s/keys" % rid, json=changed, headers=h(COHORT[0]))
        self.assertEqual((response.status_code, response.json()["code"]), (409, "DUPLICATE_ROUND_SUBMIT"))
        self.assertEqual(self.http.get("/rounds/%s/peers" % rid, headers=h(COHORT[0])).status_code, 204)
        self.assertEqual(self.http.get("/rounds/%s/peers" % rid, headers=h("seller-new")).status_code, 403)

        runtime, _jobs, _transport = self.seller(COHORT[1])
        result = runtime.trainer.train_round(dummy.base_tensors(self.manifest), config)
        plaintext, _payload = dummy.build_submission(COHORT[1], self.manifest, config, result)
        response = self.http.post("/rounds/%s/submissions" % rid, content=json.dumps(plaintext),
                                  headers=dict(h(COHORT[1]), **{"Content-Type": "application/json"}))
        self.assertEqual((response.status_code, response.json()["code"]), (403, "FORBIDDEN"))
        with self.assertRaises(CoordinatorRefused):
            CoordinatorTransport(self.http, self.tokens[COHORT[1]]).submit(rid, plaintext, _payload)


class PlaintextCoordinatorHasNoKeys(_ProtectedCase):
    mode = "synthetic_plaintext"

    def test_keys_and_peers_are_refused(self):
        cohort = COHORT[:3]
        config = self.coordinator.open_round(cohort)
        h = {"Authorization": "Bearer " + self.tokens[cohort[0]]}
        message = MaskingSession(cohort[0], config["round_id"]).key_message()
        self.assertEqual(self.http.post("/rounds/%s/keys" % config["round_id"], json=message, headers=h).status_code,
                         403)
        self.assertEqual(self.http.get("/rounds/%s/peers" % config["round_id"], headers=h).status_code, 403)


if __name__ == "__main__":
    unittest.main()
