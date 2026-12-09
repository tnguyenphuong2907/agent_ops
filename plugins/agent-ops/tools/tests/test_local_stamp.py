import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import merge_pr  # noqa: E402
from _project import ConfigError, parse_local_check, parse_local_stamp_dir, parse_merge_settings  # noqa: E402

import importlib.util  # noqa: E402

_SPEC = importlib.util.spec_from_file_location("close_task", Path(__file__).resolve().parents[1] / "close_task.py")
close_task = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(close_task)


class LocalStamp(unittest.TestCase):
    def test_config_key(self):
        text = '[merge]\nrequired_checks = []\nlocal_stamp_dir = "local-check"\n'
        self.assertEqual(parse_merge_settings(text), ("main", []))
        self.assertEqual(parse_local_stamp_dir(text), "local-check")
        self.assertIsNone(parse_local_stamp_dir("[merge]\n"))
        with self.assertRaises(ConfigError):
            parse_merge_settings('[merge]\nlocal_stamp_dir = ""\n')

    def test_gate(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            stamps = Path(tmp, ".git", "local-check")
            stamps.mkdir(parents=True)
            (stamps / "abc").write_text("scan\n")
            with mock.patch.object(merge_pr, "REPO", Path(tmp)), mock.patch.object(merge_pr, "out", return_value=".git"):
                merge_pr.check_stamp("local-check", "abc")
                with self.assertRaises(merge_pr.Skip):
                    merge_pr.check_stamp("local-check", "def")


class CloseTaskStamp(unittest.TestCase):
    """close_task commits after the last local check: it must refresh the stamp before saying `mp`."""

    def test_local_check_key(self):
        text = '[merge]\nrequired_checks = []\nlocal_stamp_dir = "s"\nlocal_check = "sh check.sh"\n'
        self.assertEqual(parse_merge_settings(text), ("main", []))
        self.assertEqual(parse_local_check(text), "sh check.sh")
        self.assertIsNone(parse_local_check("[merge]\n"))
        with self.assertRaises(ConfigError):
            parse_merge_settings('[merge]\nlocal_check = ""\n')

    def _run(self, tmp, cmd):
        with mock.patch.object(close_task, "out", return_value=".git"):
            return close_task.ensure_stamp(Path(tmp), "s", cmd, "abc123")

    def test_ensure_stamp(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            stamps = Path(tmp, ".git", "s")
            stamps.mkdir(parents=True)
            self.assertIn("merge.local_check", self._run(tmp, None))
            self.assertIn("exit 3", self._run(tmp, "exit 3"))
            self.assertEqual(self._run(tmp, "echo scan > .git/s/abc123"), "")
            self.assertTrue((stamps / "abc123").is_file())
            self.assertEqual(self._run(tmp, "exit 1"), "")  # stamp already there: command not needed

