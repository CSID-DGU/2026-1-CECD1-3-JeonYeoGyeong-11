"""g4 selfcheck: synthetic protected aggregation (D0026), as a protocol core and over HTTP with the client.

Exit codes follow commerce/tools/gate.py: 0 all items, 3 implemented items pass but
some remain, 1 a check failed. The remaining items are printed so that a passing
protocol core is never read as protected FL being done.
"""
import os
import unittest

REMAINING = (
    "A and B confirm nothing of a transaction stays central once central_api stores data (CENTRAL_DB_PATH);"
    " fl_demo --rehearse R9 already reads the coordinator's files, A's central log and both temp folders",
    "the three people's agreement on D0029 (automatic cohort, no five-seller floor: a one- or two-seller round"
    " exposes that seller's update; five only for the retry after a failed send), and A turning on close_snapshot",
    "real-data protected rounds enabled only after the items above",
)


def run(verbose: bool = False) -> int:
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    suite = unittest.defaultTestLoader.discover(
        os.path.join(repo_root, "commerce", "tests", "e2e"), pattern="test_g4_*.py", top_level_dir=repo_root)
    result = unittest.TextTestRunner(verbosity=2 if verbose else 1).run(suite)
    if not result.wasSuccessful() or result.testsRun == 0:
        return 1
    print("g4: synthetic protected rounds passed (tests=%d); remaining items:" % result.testsRun)
    for item in REMAINING:
        print("  - " + item)
    return 3
