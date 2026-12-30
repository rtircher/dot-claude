import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from tests import run

CASE = "import os, unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        {}\n"
PASS = CASE.format("pass")


class RunTest(unittest.TestCase):
    def run_modules(self, **modules):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "tests"
            tests.mkdir()
            (tests / "__init__.py").touch()
            for name, text in modules.items():
                (tests / f"test_{name}.py").write_text(text, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run.main(["-j", "2"], Path(tmp))
        return code, out.getvalue()

    def test_passes_when_every_module_passes_and_hides_their_output(self):
        code, out = self.run_modules(one=PASS, two=CASE.format("print('noise')"))
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 2 tests", out)
        self.assertNotIn("noise", out)

    def test_fails_when_one_module_fails_crashes_or_runs_nothing(self):
        for why, text in (("fails", CASE.format("self.fail('boom')")),
                          ("crashes with exit code 0", CASE.format("os._exit(0)")),
                          ("does not import", "import no_such_module\n"),
                          ("runs zero tests", "")):
            with self.subTest(why):
                code, out = self.run_modules(good=PASS, bad=text)
                self.assertEqual(code, 1, out)
                self.assertIn("FAILED: test_bad\n", out)

    def test_fails_when_there_are_no_modules(self):
        self.assertEqual(self.run_modules()[0], 1)

    def test_a_split_module_runs_each_of_its_tests_once(self):
        found = [args for label, args in run.units(run.ROOT) if label.startswith("test_cli ")]
        self.assertEqual(len(found), run.SLOWEST["test_cli"])
        ids = [i for args in found for i in args]
        whole = run.test_ids(unittest.defaultTestLoader.loadTestsFromName("tests.test_cli"))
        self.assertEqual(sorted(ids), sorted(whole))


if __name__ == "__main__":
    unittest.main()
