"""测试完整备份→恢复→再次备份；仅使用临时假资料和独立测试口令。"""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HAS_7Z = importlib.util.find_spec("py7zr") is not None


@unittest.skipUnless(HAS_7Z, "Optional archive dependency is not installed")
class ArchiveCycleTests(unittest.TestCase):
    def test_restore_then_create_remains_recoverable(self):
        spec = importlib.util.spec_from_file_location("archive_cycle_target", ROOT / "tools/archive_project.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scratch = ROOT / "build/backup-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temp:
            temp = Path(temp).resolve()
            self.assertTrue(temp.is_relative_to(scratch.resolve()))
            source = temp / "source"
            source.mkdir()
            payload = b"fixture\x00payload\xff"
            (source / "data.bin").write_bytes(payload)
            password_file = temp / "fixture-password.txt"
            password_file.write_text("non-account-test-fixture-password\n", encoding="utf-8")
            password = module.password_from(password_file)

            def create(base, name):
                target = base / "backups" / name
                with mock.patch.object(module, "ROOT", base), mock.patch.object(sys, "argv", [
                    "archive_project.py", "create", "--password-file", str(password_file), "--archive", str(target)
                ]), contextlib.redirect_stdout(io.StringIO()):
                    module.main()
                return target

            first = create(source, "first.7z")
            recovered = temp / "recovered"
            self.assertEqual(module.restore(first, recovered, password), 1)
            self.assertEqual((recovered / "data.bin").read_bytes(), payload)
            self.assertTrue((recovered / "_backup_manifest.json").is_file())
            second = create(recovered, "second.7z")
            recovered_again = temp / "recovered_again"
            self.assertEqual(module.restore(second, recovered_again, password), 1)
            self.assertEqual((recovered_again / "data.bin").read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
