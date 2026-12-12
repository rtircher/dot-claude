import tempfile
import unittest
from pathlib import Path

from quests import locate, settings

from tests import gitfixture as gf


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        ctx = gf.isolated(Path(self._tmp.name))
        self.state = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def write(self, text):
        self.state.mkdir(parents=True, exist_ok=True)
        (locate.state_dir() / "settings.json").write_text(text, encoding="utf-8")

    def test_missing_file_loads_empty(self):
        self.assertEqual(settings.load(), {})

    def test_corrupt_json_loads_empty(self):
        self.write("{not json")
        self.assertEqual(settings.load(), {})

    def test_non_dict_json_loads_empty(self):
        self.write("[1, 2]")
        self.assertEqual(settings.load(), {})


if __name__ == "__main__":
    unittest.main()
