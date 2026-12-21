"""Regression fixtures for the CI entry point, including the formerly silent suites."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class RunnerTest(unittest.TestCase):
    def check_file(self, source, expected):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp)/"test_probe.py"
            file.write_text(source, encoding="utf8")
            result = subprocess.run([sys.executable, str(ROOT/"ci_backend.py"), str(file)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
            self.assertIn("TEST_MANIFEST", result.stdout)

    def test_script_and_suite(self):
        self.check_file("assert True", 0)
        self.check_file("assert False", 1)
        header = "from unittest import TestCase as Case\nclass Probe(Case):\n"
        self.check_file(header+"    pass", 1)
        self.check_file(header+"    def test_ok(self): pass", 0)
        self.check_file(header+"    def test_skip(self): self.skipTest('unexpected')", 1)
        self.check_file("import module_that_does_not_exist\n"+header+"    pass", 1)

    def test_silent_suites_propagate_failure(self):
        for name in ("test_validate_prices.py","test_validate_factors.py","test_portfolio_study.py"):
            with self.subTest(file=name):
                source = (ROOT/name).read_text(encoding="utf8")
                self.check_file(source+"\n    def test_injected(self): self.fail('probe')\n", 1)
