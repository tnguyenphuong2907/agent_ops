"""UserPromptSubmit hook: zero-token shortcuts for mechanical PM chores.

  mp [PR ...]    -> tools/merge_pr.py   (merge + clean up; typing it is the PO's OK to merge)
  ct [TASK-ID] -> tools/close_task.py --pr --handoff (close a task after review Approved + QA Passed; --pr and --handoff are on by default)

The script runs inside the hook; its report (with a status line) goes to the model as context and is relayed
verbatim in one short turn, so it shows on mobile / remote control too (a block reason does not). Any other prompt
passes through untouched. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SHORTCUTS = {
    "mp": (re.compile(r"^\s*mp((?:\s+#?\d+)*)\s*$"), "merge_pr.py"),
    "ct": (re.compile(r"^\s*ct((?:\s+E\d\d-T\d\d)?(?:\s+--(?:pr|handoff))*)\s*$", re.I), "close_task.py"),
}


def match(prompt: str) -> tuple[str, list[str]] | None:
    for pattern, script in SHORTCUTS.values():
        m = pattern.match(prompt)
        if m:
            if "close_task" in script:
                args = [a.lower() if a.startswith("--") else a.upper() for a in m.group(1).split()]
                # ct opens the PR and writes HANDOFF by default
                return script, args + [f for f in ("--pr", "--handoff") if f not in args]
            return script, m.group(1).split()
    return None


def main() -> int:
    try:
        hit = match(json.load(sys.stdin).get("prompt", ""))
    except Exception:  # noqa: BLE001 - a broken payload must not block the prompt
        return 0
    if not hit:
        return 0
    script, args = hit
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    plugin = Path(os.environ.get("CLAUDE_PLUGIN_ROOT") or Path(__file__).resolve().parents[2])
    env = {**os.environ, "AGENT_OPS_PROJECT_DIR": str(root)}
    res = subprocess.run([sys.executable, str(plugin / "tools" / script), *args],
                         cwd=root, capture_output=True, text=True, check=False, env=env)
    text = res.stdout.strip() or res.stderr.strip()[-600:] or f"({Path(script).name} không in gì)"
    if res.returncode not in (0, 1):
        text += f"\n[{Path(script).name} thoát mã {res.returncode}] {res.stderr.strip()[-600:]}"
    name = Path(script).name
    state = {0: "ĐÃ CHẠY XONG", 1: "ĐÃ CHẠY, CHƯA ĐẠT (xem lý do bên dưới)"}.get(res.returncode, f"LỖI (mã {res.returncode})")
    report = f"[{name}] {state}\n{text}"
    # Block + reason is invisible on some clients (mobile / remote control), so let the prompt through with the report as
    # context and ask the model to relay it verbatim: one short turn, no tool calls, the PO always sees the outcome.
    context = (
        f"Lệnh tắt PO vừa gõ đã được hook chạy xong ({name}); KHÔNG chạy lại, KHÔNG gọi tool nào. "
        "Trả lời đúng một lượt: chép nguyên văn báo cáo dưới đây (giữ trạng thái ở dòng đầu), "
        "thêm tối đa một dòng 'Bước tiếp:' nếu báo cáo nêu việc còn lại.\n\n" + report
    )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
