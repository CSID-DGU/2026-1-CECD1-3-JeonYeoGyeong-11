"""policy gate, tracked-file check (docs/design/data.md §6).

Each test builds a throwaway git repository, adds files to its index and runs the
same check the gate runs on the real repository.

    python -m unittest discover -s commerce/tools/tests -t .
"""
from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

from commerce.tools import policycheck


class TrackedFiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self._git("init", "-q")

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=str(self.root), check=True, capture_output=True)

    def _add(self, path, data=b"synthetic\n"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self._git("add", "-f", "--", path)  # -f: as if someone forced past .gitignore

    def _check(self):
        failures = []
        checked = policycheck._check_tracked_files(lambda where, detail: failures.append(where), root=self.root)
        return checked, failures

    def test_allowed_places_pass(self):
        allowed = [
            "commerce/models/releases/ic-test-r1/weights.npz",
            "commerce/models/releases/ic-test-r1/provenance.json",
            "commerce/packages/contracts/schemas/x.v1.schema.json",
            "commerce/packages/contracts/fixtures/x.v1/valid/a.json",
            "commerce/packages/recommender/tests/fixtures/small.csv",
            "commerce/packages/data_adapters/rosters/stores.csv",
            "fedcommerce/data/synthetic/product.csv",
            "commerce/tools/gate.py",
            "README.md",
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

    def test_env_file_fails_anywhere(self):
        self._add(".env", b"TOKEN=synthetic\n")
        self._add("commerce/models/releases/ic-test-r1/.env.local", b"TOKEN=synthetic\n")
        self.assertEqual(sorted(self._check()[1]), [".env", "commerce/models/releases/ic-test-r1/.env.local"])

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


if __name__ == "__main__":
    unittest.main()
