import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class EntryTests(unittest.TestCase):
    def test_cli_help_works_without_site_packages(self):
        result = subprocess.run([sys.executable, "-S", str(ROOT / "run.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--mode", result.stdout)

    def test_linux_without_display_rejects_gui_before_loading_qt(self):
        spec = importlib.util.spec_from_file_location("ctp_entry_for_test", ROOT / "run.py")
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        with mock.patch.object(sys, "argv", ["run.py", "--mode", "gui"]), mock.patch.object(sys, "platform", "linux"), mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit) as error:
                entry.main()
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
