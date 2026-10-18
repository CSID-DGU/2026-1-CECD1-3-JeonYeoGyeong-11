"""policy gate, tracked-file and history checks (docs/design/data.md §6).

Each test builds a throwaway git repository, adds files to its index (or commits
them) and runs the same check the gate runs on the real repository.

    python -m unittest discover -s commerce/tools/tests -t .
"""
from __future__ import annotations

import contextlib
import io
import pathlib
import subprocess
import tempfile
import unittest

from commerce.tools import policycheck

# Identity for commits in the throwaway repositories only.
GIT_IDENTITY = ("-c", "user.name=policy-test", "-c", "user.email=policy-test@example.invalid")


class _Repo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self._git("init", "-q")

    def _git(self, *args):
        out = subprocess.run(["git", *GIT_IDENTITY, *args], cwd=str(self.root), check=True, capture_output=True)
        return out.stdout.decode("utf-8").strip()

    def _add(self, path, data=b"synthetic\n"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self._git("add", "-f", "--", path)  # -f: as if someone forced past .gitignore

    def _check_tracked(self):
        failures = []
        checked = policycheck._check_tracked_files(lambda where, detail: failures.append(where), root=self.root)
        return checked, failures


class TrackedFiles(_Repo):
    def _check(self):
        return self._check_tracked()

    def test_allowed_places_pass(self):
        allowed = [
            "commerce/models/releases/ic-test-r1/weights.npz",
            "commerce/models/releases/ic-test-r1/provenance.json",
            "commerce/models/releases/ic-test-r1/release.json",
            "commerce/models/releases/ic-test-r1/manifest.json",
            "commerce/models/releases/README.md",
            "commerce/models/releases/SHA256SUMS.txt",
            "commerce/packages/contracts/schemas/x.v1.schema.json",
            "commerce/packages/contracts/fixtures/x.v1/valid/a.json",
            "commerce/packages/recommender/tests/fixtures/small.csv",
            "commerce/packages/data_adapters/rosters/stores.csv",
            "fedcommerce/data/synthetic/product.csv",
            "commerce/tools/gate.py",
            "README.md",
            ".env.example",
            "commerce/deploy/.ENV.Example",  # the exception ignores case like the rule
            "docs/keys/id_rsa.pub",  # a public key is not a secret
        ]
        for path in allowed:
            self._add(path)
        checked, failures = self._check()
        self.assertEqual(failures, [])
        self.assertEqual(checked, len(allowed))

    def test_stray_data_file_fails(self):
        self._add("commerce/evaluation/reports/rows.csv")
        self._add("docs/result.json")
        self._add("commerce/evaluation/ckpt.PT")  # suffix check ignores case
        self.assertEqual(sorted(self._check()[1]),
                         ["commerce/evaluation/ckpt.PT", "commerce/evaluation/reports/rows.csv", "docs/result.json"])

    def test_file_over_5_mb_fails_even_in_allowed_place(self):
        self._add("commerce/models/releases/ic-test-r1/weights.npz", b"\0" * (6 * 1024 * 1024))
        self._add("commerce/models/releases/ic-test-r1/release.json", b"{}" * 1024)
        self.assertEqual(self._check()[1], ["commerce/models/releases/ic-test-r1/weights.npz"])

    def test_releases_allow_only_the_four_bundle_files(self):
        stray = [
            "commerce/models/releases/ic-test-r1/ckpt.pt",
            "commerce/models/releases/ic-test-r1/eval.csv",
            "commerce/models/releases/ic-test-r1/sub/weights.npz",
            "commerce/models/releases/ic-test-r1/weights.npz.zip",
            "commerce/models/releases/weights.npz",
            "commerce/models/releases/index.json",
            "commerce/models/releases/ic-test-r1/tests/fixtures/ckpt.pt",  # no fixtures exception there
            "commerce/models/releases/tests/fixtures/eval.csv",
        ]
        for path in stray:
            self._add(path)
        self._add("commerce/models/releases/ic-test-r1/weights.npz")
        self.assertEqual(sorted(self._check()[1]), sorted(stray))

    def test_new_suffixes_fail_outside_allowed_places(self):
        suffixes = [".gz", ".bz2", ".xz", ".7z", ".tar", ".tgz", ".xlsx", ".xls", ".h5", ".hdf5",
                    ".arrow", ".ckpt", ".bin", ".onnx", ".joblib", ".RData", ".p12", ".pfx"]
        stray = ["commerce/evaluation/out%d%s" % (i, s) for i, s in enumerate(suffixes)]
        stray.append("commerce/evaluation/rows.csv.tar.gz")
        for path in stray:
            self._add(path)
        self.assertEqual(sorted(self._check()[1]), sorted(stray))

    def test_env_file_fails_anywhere(self):
        self._add(".env", b"TOKEN=synthetic\n")
        self._add("commerce/models/releases/ic-test-r1/.env.local", b"TOKEN=synthetic\n")
        self._add("commerce/deploy/.env.example.local", b"TOKEN=synthetic\n")
        self.assertEqual(sorted(self._check()[1]),
                         [".env", "commerce/deploy/.env.example.local",
                          "commerce/models/releases/ic-test-r1/.env.local"])

    def test_secret_file_names_fail_anywhere(self):
        secrets = [
            "id_rsa",
            "commerce/packages/recommender/tests/fixtures/id_ed25519",  # even in an allowed place
            "home/.netrc",
            "home/.pypirc",
            "web/.npmrc",
            ".aws/credentials",
            "docs/CREDENTIALS",
        ]
        for path in secrets:
            self._add(path, b"synthetic-not-a-secret\n")
        self.assertEqual(sorted(self._check()[1]), sorted(secrets))

    def test_staged_file_missing_from_work_tree_is_still_checked(self):
        self._add("stray.zip", b"PK")
        (self.root / "stray.zip").unlink()
        self.assertEqual(self._check()[1], ["stray.zip"])

    def test_outside_a_git_repository_fails_instead_of_passing(self):
        failures = []
        with tempfile.TemporaryDirectory() as plain:
            inside = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=plain, capture_output=True)
            if inside.returncode == 0:
                self.skipTest("the temp directory is inside a git repository")
            checked = policycheck._check_tracked_files(lambda where, detail: failures.append(where),
                                                       root=pathlib.Path(plain))
        self.assertEqual((checked, failures), (0, ["git ls-files"]))


class History(_Repo):
    """Files added inside the pipeline's range fail even after a later commit deletes them."""

    def setUp(self):
        super().setUp()
        self._add("README.md", b"base\n")
        self.base = self._commit("base")

    def _commit(self, message):
        self._git("commit", "-q", "-m", message)
        return self._git("rev-parse", "HEAD")

    def _remove(self, path):
        self._git("rm", "-q", "--", path)

    def _check(self, env, already=()):
        failures = []
        with contextlib.redirect_stdout(io.StringIO()):
            checked = policycheck._check_history(lambda where, detail: failures.append(where),
                                                 root=self.root, env=env, already=already)
        return checked, failures

    def test_csv_added_then_deleted_in_the_mr_range_fails(self):
        self._add("commerce/evaluation/rows.csv", b"order_id,product_id\n")
        self._commit("add rows")
        self._remove("commerce/evaluation/rows.csv")
        self._commit("delete rows")
        # The tracked-file check no longer sees it ...
        self.assertEqual(self._check_tracked()[1], [])
        # ... but the history check does.
        self.assertEqual(self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": self.base}),
                         (1, ["commerce/evaluation/rows.csv"]))

    def test_main_push_uses_commit_before_sha(self):
        self._add(".env", b"TOKEN=synthetic\n")
        self._commit("add env")
        self._remove(".env")
        self._commit("delete env")
        self.assertEqual(self._check({"CI_COMMIT_BEFORE_SHA": self.base})[1], [".env"])

    def test_merge_request_base_wins_over_commit_before_sha(self):
        self._add("commerce/evaluation/rows.csv")
        self._commit("add rows")
        head = self._git("rev-parse", "HEAD")
        env = {"CI_MERGE_REQUEST_DIFF_BASE_SHA": head, "CI_COMMIT_BEFORE_SHA": self.base}
        self.assertEqual(self._check(env), (0, []))

    def test_rename_to_a_restricted_name_counts_as_added(self):
        self._add("notes.txt", b"order_id,product_id\n")
        self._commit("add notes")
        self._git("mv", "notes.txt", "rows.csv")
        self._commit("rename")
        self._remove("rows.csv")
        self._commit("delete")
        self.assertEqual(self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": self.base})[1], ["rows.csv"])

    def test_large_content_replaced_later_still_fails(self):
        path = "commerce/models/releases/ic-test-r1/weights.npz"
        self._add(path, b"\0" * (6 * 1024 * 1024))
        self._commit("big")
        self._add(path, b"\0" * 1024)
        self._commit("small")
        self.assertEqual(self._check_tracked()[1], [])
        self.assertEqual(self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": self.base})[1], [path])

    def test_allowed_files_and_commits_before_the_range_pass(self):
        self._add("old/rows.csv")
        self._commit("before the range")
        self._remove("old/rows.csv")
        base = self._commit("cleanup before the range")
        self._add("commerce/models/releases/ic-test-r1/weights.npz")
        self._add("commerce/packages/recommender/tests/fixtures/small.csv")
        self._commit("allowed")
        self.assertEqual(self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": base}), (2, []))

    def test_a_file_added_inside_a_merge_commit_fails(self):
        self._git("checkout", "-q", "-b", "side")
        self._add("side.txt", b"side\n")
        self._commit("side")
        self._git("checkout", "-q", "-")
        self._git("merge", "-q", "--no-ff", "--no-commit", "side")
        self._add("commerce/evaluation/rows.csv", b"order_id,product_id\n")
        self._commit("merge side, with a hand-added file")
        self._remove("commerce/evaluation/rows.csv")
        self._commit("delete rows")
        self.assertEqual(self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": self.base})[1], ["commerce/evaluation/rows.csv"])

    def test_paths_the_tracked_check_already_failed_are_not_repeated(self):
        self._add("commerce/evaluation/rows.csv")
        self._commit("add rows")
        self.assertEqual(self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": self.base},
                                     already={"commerce/evaluation/rows.csv"})[1], [])

    def test_skipped_without_a_range(self):
        self._add("commerce/evaluation/rows.csv")
        self._commit("add rows")
        for env in ({}, {"CI_COMMIT_BEFORE_SHA": "0" * 40}):
            self.assertEqual(self._check(env), (None, []))

    def test_unknown_base_fails_instead_of_passing(self):
        checked, failures = self._check({"CI_MERGE_REQUEST_DIFF_BASE_SHA": "f" * 40})
        self.assertEqual(checked, 0)
        self.assertEqual(len(failures), 1)
        self.assertTrue(failures[0].startswith("git log"))



class FlEnablers(unittest.TestCase):
    """D0025: only commerce/deploy/fl_demo.py may turn FL on, wherever the repository sits."""

    ON = 'FLClientConfig(enabled=True, mode="synthetic_plaintext", synthetic_attestation=path)\n'

    def _check(self, parent, files):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = pathlib.Path(directory.name) / parent / "repo"
        for path, text in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        failures = []
        checked = policycheck._check_fl_enablers(lambda where, detail: failures.append(where), root=root)
        return checked, failures

    def test_outside_fl_demo_fails_even_under_a_folder_named_tests(self):
        for parent in ("work", "tests"):
            with self.subTest(parent=parent):
                checked, failures = self._check(parent, {"commerce/services/x/app.py": self.ON})
                self.assertEqual((checked, failures), (1, ["commerce/services/x/app.py:1"]))

    def test_fl_demo_passes_and_tests_inside_the_repository_are_skipped(self):
        checked, failures = self._check("tests", {"commerce/deploy/fl_demo.py": self.ON,
                                                  "commerce/tests/e2e/helper.py": self.ON,
                                                  "commerce/services/x/test_app.py": self.ON})
        self.assertEqual((checked, failures), (1, []))

    def test_fl_demo_takes_either_constant_mode_and_always_the_attestation(self):
        # D0025 as amended for D0026: protected too, still with the attestation; nothing else.
        cases = {
            'FLClientConfig(enabled=True, mode="protected", synthetic_attestation=path)\n': [],
            'FLClientConfig(enabled=True, mode="protected", install_only=True)\n': [],
            'FLClientConfig(enabled=True, mode="protected")\n': ["commerce/deploy/fl_demo.py:1"],
            'FLClientConfig(enabled=True, mode=name, synthetic_attestation=path)\n': ["commerce/deploy/fl_demo.py:1"],
            'FLClientConfig(enabled=True, mode="plaintext", synthetic_attestation=path)\n':
                ["commerce/deploy/fl_demo.py:1"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self._check("work", {"commerce/deploy/fl_demo.py": text}), (1, expected))

    def test_real_data_is_turned_on_outside_fl_demo_only_in_constant_protected_mode(self):
        # D0030: the seller app may run protected rounds on real data; plaintext never does.
        app = "commerce/services/x/app.py"
        cases = {
            'FLClientConfig(enabled=on, mode="protected", real_data=True)\n': [],
            'FLClientConfig(enabled=True, mode="protected", real_data=flag)\n': [],
            'FLClientConfig(enabled=on, mode=name, real_data=True)\n': [app + ":1"],
            'FLClientConfig(enabled=on, mode="synthetic_plaintext", real_data=True)\n': [app + ":1"],
            'FLClientConfig(enabled=on, mode="protected", real_data=True, synthetic_attestation=p)\n': [app + ":1"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self._check("work", {app: text}), (1, expected))
        demo = 'FLClientConfig(enabled=True, mode="protected", real_data=True)\n'
        self.assertEqual(self._check("work", {"commerce/deploy/fl_demo.py": demo}),
                         (1, ["commerce/deploy/fl_demo.py:1"]))  # the demo runs generated input only

    def test_double_star_arguments_fail_because_the_gate_cannot_see_them(self):
        # **kw could carry enabled, mode, real_data or an attestation; the gate reads keywords only
        for path in ("commerce/services/x/app.py", "commerce/deploy/fl_demo.py"):
            for text in ("FLClientConfig(**kw)\n", 'FLClientConfig(mode="protected", **kw)\n'):
                with self.subTest(path=path, text=text):
                    self.assertEqual(self._check("work", {path: text}), (1, [path + ":1"]))


if __name__ == "__main__":
    unittest.main()
