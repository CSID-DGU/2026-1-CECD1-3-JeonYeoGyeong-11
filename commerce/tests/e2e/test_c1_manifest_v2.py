"""D0039 (OQ25): model G's release travels as shared_model_manifest.v2 under the variant kiosk_cart.

C's consumers pick the manifest version from schema_version, and a registry accepts a release only
when both its architecture_version and its task_kind are the variant's. Generated tensors only."""
import contextlib
import io
import json
import tempfile
import typing
import unittest
from datetime import timedelta
from pathlib import Path

from commerce.packages.contracts.errors import ContractError
from commerce.packages.contracts.types import VARIANT_ARCHITECTURE, VARIANT_TASK_KIND, ModelVariant
from commerce.packages.contracts.validate import MANIFEST_CONTRACTS, manifest_contract
from commerce.packages.fl_client.lifecycle import FLClientConfig
from commerce.packages.fl_client.submission import verify_release
from commerce.services.fl_coordinator import import_release
from commerce.services.fl_coordinator.main import CoordinatorSettings
from commerce.services.fl_coordinator.npz_payload import encode_npz
from commerce.services.fl_coordinator.round_core import ModelRegistry, SyntheticRound, check_manifest, check_variant
from commerce.tests.e2e import dummy_round as dummy
from commerce.tests.e2e.test_c1_round import OFFSETS, SELLERS, _Clock


def _code(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except ContractError as exc:
        return exc.code
    return None


class VariantTable(unittest.TestCase):
    def test_every_variant_has_one_architecture_and_task_kind(self):
        variants = set(typing.get_args(ModelVariant))
        self.assertEqual(variants, set(VARIANT_ARCHITECTURE), "ModelVariant and the table must list the same names")
        self.assertEqual(variants, set(VARIANT_TASK_KIND))
        self.assertEqual(len(set(VARIANT_ARCHITECTURE.values())), len(variants), "one architecture per variant")
        self.assertEqual((VARIANT_ARCHITECTURE["kiosk_cart"], VARIANT_TASK_KIND["kiosk_cart"]), (3, "add_to_cart"))

    def test_the_manifest_version_comes_from_schema_version(self):
        self.assertEqual(manifest_contract(dummy.dummy_manifest()), "shared_model_manifest.v1")
        self.assertEqual(manifest_contract(dummy.kiosk_manifest()), "shared_model_manifest.v2")
        # an unknown or missing version is checked against the newest, which then names the fault
        self.assertEqual(manifest_contract({"schema_version": "shared_model_manifest.v9"}), MANIFEST_CONTRACTS[-1])
        self.assertEqual(manifest_contract([]), MANIFEST_CONTRACTS[-1])


class VariantPairs(unittest.TestCase):
    def test_a_variant_takes_only_its_architecture_and_task_kind(self):
        kiosk, nine = dummy.kiosk_manifest(), dummy.dummy_manifest()
        check_variant(kiosk, "kiosk_cart")
        check_variant(nine, "text_only")
        # v2 is kiosk_cart only (D0039): a next-visit model keeps v1, as B builds and installs it (!113)
        self.assertEqual(_code(check_manifest, dummy.rehash(nine, schema_version="shared_model_manifest.v2")),
                         "INVALID_ENUM_VALUE")
        wrong = {
            "G under a next-visit variant": (kiosk, "text_relation"),
            "architecture 3 calling itself next_purchase": (dummy.rehash(kiosk, task_kind="next_purchase"), "kiosk_cart"),
            "architecture 1 calling itself add_to_cart": (
                dummy.rehash(nine, schema_version="shared_model_manifest.v2", task_kind="add_to_cart"), "text_only"),
            "a next-visit model under kiosk_cart": (nine, "kiosk_cart"),
        }
        for label, (manifest, variant) in wrong.items():
            with self.subTest(label):
                self.assertEqual(_code(check_variant, manifest, variant), "MANIFEST_MISMATCH")
        with self.assertRaises(ValueError):
            check_variant(kiosk, "cart_g")

    def test_every_manifest_carries_a_pair_of_the_table_without_a_variant(self):
        """D0039: check_manifest (registry, restart, import without --variant) refuses an
        architecture_version and task_kind that are not one variant's pair, whatever the schema allows."""
        kiosk, nine = dummy.kiosk_manifest(), dummy.dummy_manifest()
        check_manifest(kiosk)
        check_manifest(nine)
        wrong = {
            "v2, architecture 1, add_to_cart": dummy.rehash(nine, schema_version="shared_model_manifest.v2",
                                                            task_kind="add_to_cart"),
            "v1, architecture 3, next_purchase": dummy.rehash(kiosk, schema_version="shared_model_manifest.v1",
                                                              task_kind="next_purchase"),
            "an architecture no variant has": dummy.rehash(nine, architecture_version=9),
        }
        for label, manifest in wrong.items():
            with self.subTest(label):
                self.assertEqual(_code(check_manifest, manifest), "MANIFEST_MISMATCH")


class RegistryAndImport(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.registry = self.dir / "kiosk_cart" / "registry"
        self.manifest = dummy.kiosk_manifest()

    def run_import(self, manifest, *extra, version="model-g-1"):
        (self.dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        (self.dir / "weights.npz").write_bytes(encode_npz(dummy.base_tensors(manifest)))
        argv = ["--registry", str(self.registry), "--manifest", str(self.dir / "manifest.json"),
                "--weights", str(self.dir / "weights.npz"), "--model-version", version, "--kind", "random_init", *extra]
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            return import_release.main(argv), err.getvalue()

    def test_a_kiosk_cart_release_imports_and_survives_a_restart(self):
        code, err = self.run_import(self.manifest, "--variant", "kiosk_cart")
        self.assertEqual(code, 0, err)
        reloaded = ModelRegistry(self.registry)  # re-verifies every release on disk
        self.assertEqual(reloaded.manifest("model-g-1"), self.manifest)
        settings = CoordinatorSettings(registry_dir=self.registry, auth_file=self.dir / "auth.json",
                                       round_state_dir=self.dir / "rounds", model_variant="kiosk_cart")
        self.assertEqual(settings.model_variant, "kiosk_cart")

    def test_a_release_whose_pair_or_version_is_wrong_is_refused(self):
        cases = {
            "G as a next-visit variant": ((self.manifest, "--variant", "text_relation"), "MANIFEST_MISMATCH"),
            "architecture 3 with next_purchase": (  # v2 has no next_purchase
                (dummy.rehash(self.manifest, task_kind="next_purchase"), "--variant", "kiosk_cart"), "INVALID_ENUM_VALUE"),
            "add_to_cart under the v1 version string": (  # checked as v1, which has no add_to_cart
                (dummy.rehash(self.manifest, schema_version="shared_model_manifest.v1"),), "INVALID_ENUM_VALUE"),
            "an unknown manifest version": (
                (dummy.rehash(self.manifest, schema_version="shared_model_manifest.v9"),), "VERSION_MISMATCH"),
            "architecture 1 with add_to_cart, no --variant": (  # the schema allows it; the pair check does not
                (dummy.rehash(self.manifest, architecture_version=1),), "MANIFEST_MISMATCH"),
            "architecture 3 with next_purchase in v1, no --variant": (
                (dummy.rehash(self.manifest, schema_version="shared_model_manifest.v1", task_kind="next_purchase"),),
                "MANIFEST_MISMATCH"),
        }
        for label, (args, expected) in cases.items():
            with self.subTest(label):
                code, err = self.run_import(*args)
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertIsNone(ModelRegistry(self.registry).latest())

    def test_the_unknown_variant_name_is_refused_everywhere(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_import(self.manifest, "--variant", "cart_g")
        with self.assertRaises(ValueError):
            CoordinatorSettings(registry_dir=self.registry, auth_file=self.dir / "auth.json",
                                round_state_dir=self.dir / "rounds", model_variant="cart_g")
        with self.assertRaises(ValueError):
            FLClientConfig(model_variant="cart_g")
        self.assertEqual(FLClientConfig(model_variant="kiosk_cart").model_variant, "kiosk_cart")


class SyntheticRoundOnG(unittest.TestCase):
    """One synthetic plaintext round on G's v2 manifest: the release it publishes is v2 again."""

    def test_a_round_on_the_v2_manifest_publishes_a_v2_release_the_client_installs(self):
        manifest = dummy.kiosk_manifest()
        registry = ModelRegistry()
        registry.register("model-g-0", manifest, dummy.base_tensors(manifest))
        clock = _Clock()
        config = dummy.round_config(manifest, "model-g-0", deadline=clock.now + timedelta(minutes=5))
        rnd = SyntheticRound(registry, config, SELLERS, now=clock)
        for seller in SELLERS:
            result = dummy.DummyTrainer(seller, OFFSETS[seller]).train_round(dummy.base_tensors(manifest), config)
            ack = rnd.submit(seller, *dummy.build_submission(seller, manifest, config, result))
        self.assertEqual(ack["disposition"], "aggregated_on_time")
        latest = registry.latest()
        published = registry.manifest(latest["model_version"])
        self.assertEqual((published["schema_version"], published["task_kind"]), ("shared_model_manifest.v2", "add_to_cart"))
        tensors = verify_release(latest, published, registry.weights(latest["model_version"]))
        self.assertEqual(set(tensors), {spec["name"] for spec in manifest["tensors"]})
        self.assertEqual(len(tensors), 21)


if __name__ == "__main__":
    unittest.main()
