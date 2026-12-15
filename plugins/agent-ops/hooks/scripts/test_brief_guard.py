"""Tests for brief_guard.py: allowed and denied agent spawns."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("brief_guard", HERE / "brief_guard.py")
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)

LINES = "Chạy lệnh: foreground\nQuyết định đang treo: không có\n- **Reviewer sẽ kiểm:** AC\nĐầu ra bắt buộc: commit\nĐóng việc: qa\n"


def call(role="backend-dev", model="sonnet", prompt="Làm E09-T01-S02\n" + LINES) -> dict:
    return {"subagent_type": f"agent-ops:{role}", "model": model, "prompt": prompt}


class Guard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.task = self.root / "management" / "tasks" / "E09-x" / "E09-T01-y"
        self.task.mkdir(parents=True)
        (self.root / ".agent-ops.toml").write_text("", encoding="utf-8")

    def problems(self, **kw):
        return guard.problems(call(**kw), self.root)

    def plan_file(self, body: str):
        (self.task / "E09-T01-S02-z.md").write_text(
            f"---\nplan: opus\n---\n## Kế hoạch\n{body}\n", encoding="utf-8")

    def test_complete_brief_passes(self):
        self.assertEqual(self.problems(), [])

    def test_foreground_required_for_run_roles(self):
        bare = "Làm E09-T01-S02\n" + LINES.replace("Chạy lệnh: foreground\n", "")
        for role in ("backend-dev", "qa", "code-reviewer"):
            self.assertIn("foreground", " ".join(self.problems(role=role, prompt=bare)))
        self.assertEqual(self.problems(role="architect", prompt=bare), [])
        self.assertEqual(self.problems(prompt=bare + "Lệnh không chạy nền.\n"), [])

    def test_missing_lines(self):
        found = self.problems(prompt="Làm E09-T01-S02\nĐóng việc: qa")
        self.assertIn("Reviewer sẽ kiểm", found[0])
        self.assertNotIn("`Đóng việc:`", found[0])

    def test_out_of_scope(self):
        for kw in ({"role": "pm", "prompt": "E09-T01"}, {"model": "haiku", "prompt": "E09-T01"},
                   {"prompt": "không có mã task"}):
            self.assertEqual(self.problems(**kw), [])
        self.assertEqual(guard.problems({"subagent_type": "Explore", "prompt": "E09-T01"}, self.root), [])

    def test_opus_dev_needs_reason_reviewer_does_not(self):
        self.assertIn("Lý do opus", self.problems(model="opus")[0])
        self.assertEqual(self.problems(model="opus", prompt="E09-T01\nLý do opus: bug nhiều tầng\n" + LINES), [])
        self.assertEqual(self.problems(model="opus", role="code-reviewer"), [])

    def test_plan_run(self):
        prompt = "Chế độ: lập kế hoạch\nSubtask E09-T01-S02"
        self.assertEqual(self.problems(model="opus", prompt=prompt), [])
        self.assertIn("opus", self.problems(model="sonnet", prompt=prompt)[0])

    def test_plan_required_before_code(self):
        self.plan_file("")
        self.assertIn("kế hoạch", self.problems()[0])
        self.plan_file("1. handler.py")
        self.assertEqual(self.problems(), [])

    def test_script_denies_and_survives_garbage(self):
        env = os.environ | {"CLAUDE_PROJECT_DIR": str(self.root)}
        def run(stdin):
            return subprocess.run([sys.executable, str(HERE / "brief_guard.py")], input=stdin, env=env,
                                  capture_output=True, text=True, check=True).stdout
        out = json.loads(run(json.dumps({"tool_input": call(prompt="E09-T01")})))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(run("not json"), "")


if __name__ == "__main__":
    unittest.main()


class DecisionRequestModel(unittest.TestCase):
    def check(self, prompt, role="architect", model="opus"):
        return guard.problems(call(role=role, model=model, prompt=prompt), Path("."))

    def test_opus_dr_without_rule_denied(self):
        for prompt in ("Soạn DR-081 mục 2-6", "Phản biện phiếu DR-081 vòng 1", "Viết phiếu DR-081",
                       "DR-081: soạn mục 2-6", "Soạn mục 2–6 của DR-081", "Soạn đề xuất cho phiếu DR-081",
                       "Phản biện vòng 1 phiếu DR-081", "Phản biện vòng 1 DR-081", "Soạn lại DR-081", "Soạn `DR-081`",
                       "Vòng 2 phản biện: DR-081"):
            for role in ("architect", "decision-reviewer"):
                self.assertTrue(any("quy tắc 1.x" in p for p in self.check(prompt, role)), prompt)

    def test_allowed(self):
        for kw in ({"prompt": "Soạn DR-081, quy tắc 1.5 (bảo mật)"}, {"prompt": "Soạn DR-081", "model": "sonnet"},
                   {"prompt": "Thiết kế kiến trúc theo DR-079"},
                   {"prompt": "Soạn hợp đồng API cho E09-T01 theo DR-079\n" + LINES},
                   {"prompt": "Review thiết kế lát Viết; DR-079 đã chốt"},
                   {"prompt": "Theo DR-079, review thiết kế lát Viết"},
                   {"prompt": "Thiết kế theo DR-079\nReview hợp đồng"},
                   {"prompt": "Soạn DR-081", "role": "product-analyst"}):
            self.assertEqual(self.check(**kw), [], kw)

    def test_placeholder_denied(self):
        found = self.check("Làm E09-T01-S02: <điền việc>\n" + LINES, role="qa", model="sonnet")
        self.assertIn("chưa điền", found[0])
