# -*- coding: utf-8 -*-
"""gate 러너가 콘솔 인코딩 때문에 깨지지 않는지 확인한다."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# a gate that prints like merchant_api/selfcheck.py does: Korean plus '—', which has no cp949 code
PRINTS_A_DASH = """
import sys
from commerce.tools import gate
gate.GATES["dash"] = ("", lambda verbose: print("a1 남은 항목: x \\u2014 y") or 0)
sys.exit(gate.main(["dash"]))
"""


class ConsoleEncoding(unittest.TestCase):
    def test_a_cp949_console_gets_the_line_instead_of_a_unicode_error(self):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
        env["PYTHONIOENCODING"] = "cp949"
        done = subprocess.run([sys.executable, "-X", "utf8=0", "-c", PRINTS_A_DASH],
                              cwd=REPO_ROOT, env=env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode("cp949", "replace"))
        self.assertEqual(done.stdout.decode("cp949").strip(), "a1 남은 항목: x \\u2014 y")  # Korean stays readable


if __name__ == "__main__":
    unittest.main()
