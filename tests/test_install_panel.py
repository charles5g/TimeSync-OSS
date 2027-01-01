from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
from install_panel import install


class InstallPanelTests(unittest.TestCase):
    def test_replaces_the_old_panel_and_pins_this_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            extensions = Path(tmp) / "extensions"
            (extensions / "TimeSync").mkdir(parents=True)
            (extensions / "TimeSync/stale.js").write_text("old")
            target = install(extensions, "/usr/bin/python3")
            self.assertEqual([p.name for p in extensions.iterdir()], ["TimeSync"])
            self.assertFalse((target / "stale.js").exists())
            for source in (REPO / "plugin").rglob("*"):
                if source.is_file() and source.name != "simple-preview-config.js":
                    self.assertEqual(source.read_bytes(), (target / source.relative_to(REPO / "plugin")).read_bytes())
            self.assertIn(str(REPO), (target / "simple-preview-config.js").read_text())


if __name__ == "__main__":
    unittest.main()
