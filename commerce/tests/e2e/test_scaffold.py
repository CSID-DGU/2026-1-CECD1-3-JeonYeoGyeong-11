"""Scaffold boundary checks; none of these proves a1/b1/b2/c1/g2/g3/g4.

Two kinds of assertion live here and are kept apart on purpose.

ScaffoldInvariants must hold whatever any role has implemented. They inject the
reference stub (UnimplementedRuntime) explicitly, so B's real runtime and A's
real apps cannot change their outcome.

NotYetImplemented records C-owned behaviour that is missing today. The C PR that
implements it replaces the assertion with a check of the real behaviour in the
same PR instead of loosening it. Nothing another role owns is pinned there.
"""
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from commerce.packages.contracts.errors import ContractError, FeatureNotImplemented, JobBusyError
from commerce.packages.contracts.ports import RecommenderRuntime
from commerce.packages.fl_client.lifecycle import FLClientConfig
from commerce.packages.recommender.runtime import UnimplementedRuntime
from commerce.services.central_api.main import app as central_app
from commerce.services.fl_coordinator.main import CoordinatorSettings, app as coordinator_app
from commerce.services.fl_coordinator.main import create_app as create_coordinator_app
from commerce.services.merchant_api.context import MerchantSettings, build_context
from commerce.services.merchant_api.main import create_app
from commerce.services.fl_coordinator.round_core import ModelRegistry
from commerce.tests.e2e import dummy_round as dummy


def stub_context(settings):
    return build_context(settings, runtime_factory=UnimplementedRuntime)


class _TempSeller(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.settings = MerchantSettings(seller_id="synthetic-seller-1", feature_db_path=self.root / "features.sqlite",
                                         model_dir=self.root / "models")


class ScaffoldInvariants(_TempSeller):
    def test_context_shares_runtime_and_jobs_with_client_and_isolates_sellers(self):
        opened = []
        def recording_factory(seller_id, feature_db_path, model_dir):
            opened.append((seller_id, feature_db_path, model_dir))
            return UnimplementedRuntime(seller_id, feature_db_path, model_dir)
        other = MerchantSettings(seller_id="synthetic-seller-2", feature_db_path=self.root / "other.sqlite",
                                 model_dir=self.root / "other-models")
        first = build_context(self.settings, runtime_factory=recording_factory)
        second = build_context(other, runtime_factory=recording_factory)
        self.addCleanup(first.jobs.close)
        self.addCleanup(second.jobs.close)
        self.assertIsInstance(first.runtime, RecommenderRuntime)
        self.assertIs(first.runtime, first.fl_client.runtime)
        self.assertIs(first.jobs, first.fl_client.jobs)
        self.assertIsNot(first.runtime, second.runtime)
        self.assertIsNot(first.jobs, second.jobs)
        self.assertEqual(opened, [(s.seller_id, s.feature_db_path, s.model_dir) for s in (self.settings, other)])

    def test_reference_stub_never_acknowledges_persistence_or_fabricates_model_results(self):
        runtime = UnimplementedRuntime(self.settings.seller_id, self.settings.feature_db_path, self.settings.model_dir)
        self.assertIsInstance(runtime, RecommenderRuntime)
        calls = [
            lambda: runtime.ingest_purchase_event({}), lambda: runtime.upsert_catalog_item({}, 1),
            lambda: runtime.predict_local({}), lambda: runtime.get_local_data_ref(),
            lambda: runtime.get_shared_manifest(), lambda: runtime.export_shared_state(),
            lambda: runtime.train_round("synthetic-ref", {}), lambda: runtime.install_release({}, {}, {}),
            lambda: runtime.personalize_local("synthetic-ref", {}), lambda: runtime.compare_local({}),
        ]
        for call in calls:
            with self.assertRaises(FeatureNotImplemented):
                call()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_health_is_responsive_during_local_job_and_second_job_is_rejected(self):
        started, release = Event(), Event()
        app = create_app(self.settings, context_factory=stub_context)
        def operation():
            started.set()
            if not release.wait(5):
                raise TimeoutError("test release missing")
            return "finished"
        with TestClient(app) as client:
            jobs = app.state.merchant.jobs
            future = jobs.submit(operation)
            try:
                self.assertTrue(started.wait(2))
                health = client.get("/healthz")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["service"], "merchant")
                with self.assertRaises(JobBusyError):
                    jobs.submit(lambda: "must not run")
            finally:
                release.set()
            self.assertEqual(future.result(timeout=2), "finished")
        self.assertFalse(hasattr(app.state, "merchant"))
        with self.assertRaises(RuntimeError):
            jobs.submit(lambda: "closed executor")

    def test_failed_job_releases_slot(self):
        context = stub_context(self.settings)
        self.addCleanup(context.jobs.close)
        def operation():
            raise ValueError("synthetic failure")
        with self.assertRaises(ValueError):
            context.jobs.submit(operation).result(timeout=2)
        self.assertEqual(context.jobs.submit(lambda: 7).result(timeout=2), 7)

    def test_central_and_coordinator_hold_no_merchant_state_or_orders(self):
        for app, service in [(central_app, "central"), (coordinator_app, "coordinator")]:
            with TestClient(app) as client:
                health = client.get("/healthz")
                self.assertEqual(health.status_code, 200)
                self.assertEqual(health.json()["service"], service)
                self.assertIsInstance(health.json()["ready"], bool)
                self.assertFalse(hasattr(app.state, "merchant"))
                self.assertEqual(client.post("/orders", json={"synthetic": True}).status_code, 404)
        with TestClient(central_app) as client:
            self.assertEqual(client.post("/rounds/synthetic/submissions", json={}).status_code, 404)

    def test_error_response_matches_schema_without_echoing_private_fields(self):
        error = ContractError("NOT_FOUND", "/synthetic-customer")
        schema_path = Path(__file__).resolve().parents[2] / "packages/contracts/schemas/contract_error.v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(error.to_payload())
        self.assertNotIn("synthetic-customer", json.dumps(error.to_payload()))
        self.assertEqual(error.field_path, "/synthetic-customer")
        with self.assertRaises(ValueError):
            ContractError("NOT_IMPLEMENTED")


class LauncherHosts(unittest.TestCase):
    """run_local --check-hosts judges resolution only; it never assumes the OS resolves *.localhost."""

    def test_only_names_resolving_to_loopback_alone_pass(self):
        from commerce.deploy.run_local import check_hosts, host_names

        answers = {
            "central.localhost": ["127.0.0.1"], "coordinator.localhost": ["::1", "127.0.0.1"],
            "merchant-1.localhost": ["127.0.0.1", "192.0.2.10"], "merchant-2.localhost": [],
        }

        def resolve(name, _port):
            if name not in answers:
                raise OSError("unresolved")
            return [(None, None, None, None, (address, 0)) for address in answers[name]]

        self.assertEqual(host_names(3)[2:], ["merchant-1.localhost", "merchant-2.localhost", "merchant-3.localhost"])
        self.assertEqual(dict(check_hosts(host_names(3), resolve)), {
            "central.localhost": True, "coordinator.localhost": True,
            "merchant-1.localhost": False, "merchant-2.localhost": False, "merchant-3.localhost": False,
        })


class LauncherPlan(unittest.TestCase):
    def test_room_for_a_protected_cohort_and_a_held_out_seller(self):
        from commerce.deploy.run_local import MAX_MERCHANTS, service_plan

        self.assertGreaterEqual(MAX_MERCHANTS, 6)  # 5 in a protected cohort (D0021) + 1 held out
        plan = service_plan(MAX_MERCHANTS)
        ports = [port for _, _, port, _ in plan]
        self.assertEqual(len(ports), len(set(ports)))
        merchants = [env for role, _, _, env in plan if role == "merchant"]
        self.assertEqual(len(merchants), MAX_MERCHANTS)
        self.assertEqual(len({env["MERCHANT_ID"] for env in merchants}), MAX_MERCHANTS)
        self.assertTrue(all(env["FL_ENABLED"] == "false" for env in merchants))


class NotYetImplemented(_TempSeller):
    def test_enabled_fl_fails_closed_in_both_modes(self):
        # Without an attestation (the env path never has one) neither mode starts (D0025). Protected
        # rounds on real data are the last G4 step, so the env path stays refused for both.
        for mode in ("protected", "synthetic_plaintext"):
            settings = MerchantSettings(seller_id=self.settings.seller_id, feature_db_path=self.settings.feature_db_path,
                                        model_dir=self.settings.model_dir, fl=FLClientConfig(enabled=True, mode=mode))
            with self.assertRaises(FeatureNotImplemented):
                with TestClient(create_app(settings, context_factory=stub_context)):
                    self.fail("Enabled FL should not start before its implementation")

    def test_protected_coordinator_takes_no_plaintext(self):
        # D0026 routes are checked by gate g4 (test_g4_http.py); here only: no npz path in protected mode.
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            settings = CoordinatorSettings(root / "registry", root / "auth.json", root / "rounds", mode="protected")
            manifest = dummy.dummy_manifest()
            ModelRegistry(settings.registry_dir).register("model-0", manifest, dummy.base_tensors(manifest))
            coordinator = create_coordinator_app(settings).state.coordinator
            cohort = ["seller-%d" % n for n in range(5)]
            config = coordinator.open_round(cohort)
            with self.assertRaises(ContractError) as caught:
                coordinator.declare("seller-0", config["round_id"], {"transport_mode": "synthetic_plaintext"})
            self.assertEqual(caught.exception.code, "FORBIDDEN")

    def test_unconfigured_coordinator_accepts_no_submissions(self):
        # The launcher starts the coordinator without REGISTRY_DIR/AUTH_FILE/ROUND_STATE_DIR.
        with TestClient(coordinator_app) as client:
            self.assertEqual(client.post("/rounds/synthetic/submissions", json={}).status_code, 404)
            self.assertFalse(client.get("/healthz").json()["ready"])


if __name__ == "__main__":
    unittest.main()
