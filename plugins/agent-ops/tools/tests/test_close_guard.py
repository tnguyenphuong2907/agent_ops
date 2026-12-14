import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("close_task", TOOLS / "close_task.py")
close_task = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(close_task)
MG = close_task.MGMT


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                               "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}).stdout.strip()


class FailedGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q")
        (self.repo / "code.py").write_text("1")
        self.c1 = self.commit("code", "code.py")
        (self.repo / ".git" / "local-check").mkdir()
        self.patch = mock.patch.object(close_task, "out", side_effect=lambda *c: git(self.repo, *c[1:]))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def commit(self, msg, rel):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(msg + str(len(list(self.repo.rglob("*")))))
        git(self.repo, "add", "--", rel)
        git(self.repo, "commit", "-q", "-m", msg)
        return git(self.repo, "rev-parse", "HEAD")

    def failed(self, sha):
        (self.repo / ".git" / "local-check" / f"{sha}.failed").write_text(f"{sha}\nsection: tests\ntest_x FAILED\n")

    def run_stamp(self, cmd="echo RAN > ran.txt"):
        with mock.patch.object(close_task, "subprocess") as sp:
            run = sp.run
            note = close_task.ensure_stamp(self.repo, "local-check", cmd, git(self.repo, "rev-parse", "HEAD"))
        return note, run

    def test_failed_of_head_stops_without_check(self):
        self.failed(self.c1)
        note, run = self.run_stamp()
        run.assert_not_called()
        self.assertIn("test_x FAILED", note)
        self.assertIn("--no-check", note)

    def test_failed_of_ancestor_management_only(self):
        self.failed(self.c1)
        self.commit("m1", f"{MG}/a.md")
        self.commit("m2", f"{MG}/b.md")
        note, run = self.run_stamp()
        run.assert_not_called()
        self.assertIn("section: tests", note)

    def test_failed_of_ancestor_with_code_change_not_used(self):
        self.failed(self.c1)
        self.commit("code2", "code2.py")
        self.commit("m1", f"{MG}/a.md")
        note, run = self.run_stamp()
        run.assert_called_once()  # falls through to the normal check

    def test_no_failed_runs_check(self):
        _, run = self.run_stamp()
        run.assert_called_once()

    def test_passed_intermediate_stamp_stops_walk(self):
        self.failed(self.c1)
        m1 = self.commit("m1", f"{MG}/a.md")
        (self.repo / ".git" / "local-check" / m1).write_text("ok")
        self.commit("m2", f"{MG}/b.md")
        note, run = self.run_stamp()
        run.assert_called_once()  # not blocked by c1.failed: m1 passed

    def test_stamp_wins(self):
        self.failed(self.c1)
        (self.repo / ".git" / "local-check" / self.c1).write_text("ok")
        note, run = self.run_stamp()
        self.assertEqual(note, "")
        run.assert_not_called()


class NoCheckAndBranch(unittest.TestCase):
    def test_plan_close_no_check_logs_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            task = tdir / "task.md"
            text = "---\nid: E01-T01\nstatus: in_review\n---\n## 8. Lịch sử\n| t | a | b |\n|---|---|---|\n| 1 | x | y |\n"
            epic = tdir / "epic.md"
            epic.write_text("## Danh sách task\n| ID | t | Trạng thái |\n|---|---|---|\n| E01-T01 | t | x |\n## Lịch sử\n| a | b | c |\n|---|---|---|\n")
            w = {}
            close_task.plan_close(w, task, text, tdir, "E01-T01", "2026-01-01", "in_review", "v", epic, True)
            self.assertIn("--no-check", w[task])
            w2 = {}
            close_task.plan_close(w2, task, text, tdir, "E01-T01", "2026-01-01", "in_review", "v", epic)
            self.assertNotIn("--no-check", w2[task])

    def test_tagged_commits(self):
        def fake(*cmd, check=True):
            ref = cmd[2]
            if ref == "origin/main..HEAD":
                return subprocess.CompletedProcess(cmd, 0, stdout="feat: x [E01-T01-S02]\n", stderr="")
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="bad")
        with mock.patch.object(close_task, "sh", side_effect=fake):
            self.assertTrue(close_task.tagged_commits("main", "E01-T01"))
            self.assertFalse(close_task.tagged_commits("main", "E01-T02"))

    def test_status_col_header_order(self):
        t = ("| ID | Tiêu đề | Trạng thái | Phụ thuộc |\n|---|---|---|---|\n| E01-T01-S01 | a | done | - |\n"
             "| E01-T01-S02 | b | ready | S01 |\n")
        self.assertEqual(close_task.subtask_rows(t, "E01-T01"), [("E01-T01-S01", "done"), ("E01-T01-S02", "ready")])
        t2 = ("| ID | Trạng thái | Tiêu đề |\n|---|---|---|\n| E01-T01-S01 | done | a |\n")
        self.assertEqual(close_task.subtask_rows(t2, "E01-T01"), [("E01-T01-S01", "done")])


class TaskStepColumns(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("task_step", TOOLS / "task_step.py")
        self.ts = importlib.util.module_from_spec(spec)
        import sys
        sys.path.insert(0, str(TOOLS))
        spec.loader.exec_module(self.ts)

    def test_status_before_dependency(self):
        t = ("| ID | Tiêu đề | Người làm | Ước lượng (h) | Trạng thái | Phụ thuộc |\n|---|---|---|---|---|---|\n"
             "| E01-T01-S01 | a | be | 1 | ready | - |\n| E01-T01-S02 | b | be | 1 | ready | S01 |\n")
        out = self.ts.set_row_status(t, "E01-T01-S02", "in_progress")
        self.assertIn("| E01-T01-S02 | b | be | 1 | in_progress | S01 |", out)
        self.assertIn("| E01-T01-S01 | a | be | 1 | ready | - |", out)

    def test_reordered_columns(self):
        t = "| ID | Phụ thuộc | Trạng thái | Tiêu đề |\n|---|---|---|---|\n| E01-T01-S01 | - | ready | a |\n"
        self.assertIn("| E01-T01-S01 | - | in_review | a |", self.ts.set_row_status(t, "E01-T01-S01", "in_review"))

    def test_escaped_pipe_and_last_column(self):
        t = "| ID | Tiêu đề | Trạng thái |\n|---|---|---|\n| E01-T01-S02 | a \\| b | ready |\n"
        self.assertIn("| a \\| b | done |", self.ts.set_row_status(t, "E01-T01-S02", "done"))


if __name__ == "__main__":
    unittest.main()
