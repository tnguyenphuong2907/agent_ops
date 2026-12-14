"""Close a task when review is Approved and QA Passed, without a model (token optimisation).

Usage: python3 "${CLAUDE_PLUGIN_ROOT}/tools/close_task.py" [TASK-ID] [--pr] [--handoff] [--next TEXT]
  --pr: open the PR (or mark an existing draft ready) after the push.
  --handoff: rewrite <mgmt>/HANDOFF.md, keeping its open next steps; --next adds one.
  No TASK-ID: taken from the current branch name when it names exactly one task.
Shortcut in Claude Code: type `ct [TASK-ID]` (hooks/scripts/task_shortcuts.py).

Mechanical PM step (management README, task rules): checks the DoD boxes readable from files, then sets
`status: done` on task + subtask files, marks the subtask table, adds a history row to the task log and
the epic, updates the epic's task list, regenerates BOARD, runs build_inbox --check, commits and pushes.
Any failed check: nothing is changed, every failed check is reported. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import handoff  # noqa: E402
from _project import (CONFIG_NAME, ConfigError, merge_settings, mgmt_rel, parse_local_check,  # noqa: E402
                      parse_local_stamp_dir, project_root)

REPO = project_root()
os.environ.setdefault("AGENT_OPS_PROJECT_DIR", str(REPO))  # child tools find the project
MGMT = mgmt_rel(REPO)
TOOLS = Path(__file__).resolve().parent
TASKS = REPO / MGMT / "tasks"
DRS = REPO / MGMT / "decision-requests"
COMMENT = re.compile(r"<!--.*?-->", re.S)


def sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, check=False)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} -> {res.returncode}: {(res.stderr or res.stdout).strip()[:300]}")
    return res


def out(*cmd: str) -> str:
    return sh(*cmd).stdout.strip()


# ---------- pure helpers (unit tested) ----------

def frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    fm: dict[str, str] = {}
    if not lines or lines[0].strip() != "---":
        return fm
    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = re.match(r"(\w+):\s*(.*?)\s*(?:#.*)?$", line)
        if m:
            fm[m.group(1)] = m.group(2).strip("'\"")
    return fm


def set_field(text: str, key: str, value: str) -> str:
    """Replace `key:` in the frontmatter, keeping a trailing `# comment`."""
    def repl(m: re.Match) -> str:
        return f"{m.group(1)}{value}{m.group(3) or ''}"
    head, sep, rest = text.partition("\n---")
    head = re.sub(rf"(?m)^({key}:\s*)([^#\n]*?)(\s+#.*)?$", repl, head, count=1)
    return head + sep + rest


def section(text: str, num: int) -> str:
    """Body of `## <num>. ...` up to the next `## ` heading."""
    m = re.search(rf"(?ms)^## {num}\.[^\n]*\n(.*?)(?=^## |\Z)", text)
    return m.group(1) if m else ""


def result_ok(body: str, word: str) -> bool:
    return any(line.strip().startswith(f"**Kết quả:** ✅ {word}") for line in COMMENT.sub("", body).splitlines())


def cells_of(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def status_col(text: str) -> int | None:
    """Index of the `Trạng thái` column in the header row of the Subtasks table, if the header names it."""
    for line in text.splitlines():
        if line.startswith("|") and "ID" in line and "Trạng thái" in line:
            names = cells_of(line)
            if "Trạng thái" in names:
                return names.index("Trạng thái")
    return None


def subtask_rows(text: str, tid: str) -> list[tuple[str, str]]:
    """(subtask id, status) from the Subtasks table; status column found by header name, else the last cell."""
    col = status_col(text)
    rows = []
    for line in text.splitlines():
        if line.startswith(f"| {tid}-S"):
            cells = cells_of(line)
            rows.append((cells[0], cells[col] if col is not None and col < len(cells) else cells[-1]))
    return rows


def add_history_row(text: str, row: str) -> str:
    """Insert `row` after the last table row of the `## ... Lịch sử` section (the last such heading)."""
    lines = text.splitlines()
    heads = [i for i, l in enumerate(lines) if l.startswith("## ") and "Lịch sử" in l]
    if not heads:
        raise ValueError("không thấy mục Lịch sử")
    i = heads[-1] + 1
    last = None
    while i < len(lines) and not lines[i].startswith("## "):
        if lines[i].startswith("|"):
            last = i
        i += 1
    if last is None:
        raise ValueError("mục Lịch sử không có bảng")
    lines.insert(last + 1, row)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def mark_epic_row(text: str, tid: str, cell: str) -> tuple[str, list[str]]:
    """Set the status cell (3rd) of the task's row in `## Danh sách task`; return the new text and all statuses."""
    lines = text.splitlines()
    statuses, found = [], False
    in_list = False
    for i, line in enumerate(lines):
        if line.startswith("## "):
            in_list = line.startswith("## Danh sách task")
            continue
        if in_list and re.match(r"\| E\d\d-T\d\d ", line):
            cells = line.split("|")
            if cells[1].strip() == tid:
                cells[3] = f" {cell} "
                lines[i] = "|".join(cells)
                found = True
            statuses.append(cells[3].strip())
    if not found:
        raise ValueError(f"epic.md không có dòng {tid} trong Danh sách task")
    return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), statuses


def porcelain_paths(status: str) -> list[str]:
    """Paths of `git status --porcelain` output. Pass it unstripped: a line may start with a space."""
    return [line[3:] for line in status.splitlines() if line]


# ---------- main ----------

def find_task(tid: str) -> Path:
    hits = sorted(TASKS.glob(f"*/{tid}-*/task.md"))
    if len(hits) != 1:
        raise SystemExit(f"Dừng: tìm thấy {len(hits)} task.md cho {tid}.")
    return hits[0]


def infer_id(branch: str) -> str:
    ids = sorted(set(re.findall(r"E\d\d-T\d\d", branch)))
    if len(ids) != 1:
        raise SystemExit(f"Dừng: nhánh `{branch}` không nêu đúng một task, gõ rõ mã: ct E0x-Tyy.")
    return ids[0]


def open_drs(sec6: str) -> list[str]:
    bad = []
    for dr in sorted(set(re.findall(r"DR-\d{3}", COMMENT.sub("", sec6)))):
        files = list(DRS.glob(f"{dr}-*.md"))
        if files and frontmatter(files[0].read_text(encoding="utf-8")).get("status") == "open":
            bad.append(dr)
    return bad


def pr_body(tid: str, text: str, verdict: str, claude: bool) -> str:
    """PR description built from the task file."""
    subtasks = [f"- {c[0]}: {c[1]}" for c in (
        [x.strip() for x in l.strip().strip("|").split("|")] for l in text.splitlines()
        if l.startswith(f"| {tid}-S")) if len(c) > 1]
    parts = [f"Task {tid}: {frontmatter(text).get('title', '')}", f"Kết quả: {verdict}."]
    if subtasks:
        parts.append("Subtask:\n" + "\n".join(subtasks))
    if claude:
        parts.append("🤖 Generated with [Claude Code](https://claude.com/claude-code)")
    return "\n\n".join(parts) + "\n"


def tagged_commits(base: str, tid: str) -> bool:
    """Whether a commit on this branch (vs origin/<base>, else <base>) carries `[<tid>` in its message."""
    for ref in (f"origin/{base}", base):
        res = sh("git", "log", f"{ref}..HEAD", "--format=%B", check=False)
        if res.returncode == 0:
            return f"[{tid}" in res.stdout
    return False


def failed_stamp(repo: Path, stamp_dir: str, sha: str, mgmt: str = MGMT) -> Path | None:
    """`<stamp_dir>/<sha>.failed` of `sha` or of the nearest ancestor with only `mgmt/` changes since (D-236)."""
    base = repo / out("git", "rev-parse", "--git-common-dir") / stamp_dir
    for cand in out("git", "rev-list", "--max-count=50", sha).split():
        if cand != sha:
            changed = out("git", "diff", "--name-only", cand, sha).splitlines()
            if any(not f.startswith(mgmt.rstrip("/") + "/") for f in changed):
                return None  # code changed since: an older failure no longer applies
        if (base / cand).is_file():
            return None  # this commit already passed: older failures were superseded
        if (base / f"{cand}.failed").is_file():
            return base / f"{cand}.failed"
    return None


def ensure_stamp(repo: Path, stamp_dir: str, check_cmd: str | None, sha: str) -> str:
    """Make sure merge_pr's local stamp exists for `sha` (this script's own commit); "" when it does.

    The close commit only touches management files, so a project check script that reuses the
    previous commit's result (rescanning secrets only) writes the stamp in seconds. When that result
    was a failure (`.failed` file), stop at once instead of rerunning the whole check.
    """
    stamp = repo / out("git", "rev-parse", "--git-common-dir") / stamp_dir / sha
    if stamp.is_file():
        return ""
    failed = failed_stamp(repo, stamp_dir, sha)
    if failed:
        detail = failed.read_text(encoding="utf-8", errors="replace").strip().splitlines()[1:]
        shown = "\n".join(f"  {l}" for l in detail[:20]) or "  (file không ghi chi tiết)"
        return (f"kiểm local đã trượt ở {failed.name[:-7][:8]} (từ đó chỉ đổi {MGMT}/), không chạy lại. "
                f"Sửa lỗi rồi chạy lại check; hoặc `--no-check` nếu PO duyệt ngoại lệ.\n{shown}")
    if not check_cmd:
        return f"chưa có dấu kiểm local cho {sha[:8]}: chạy script kiểm local ở commit này (khai `merge.local_check` để tự chạy)"
    print(f"Chạy kiểm local cho commit đóng task: {check_cmd}", flush=True)
    run = subprocess.run(["sh", "-c", check_cmd], cwd=repo, stdout=sys.stderr, check=False)
    if stamp.is_file():
        return ""
    return f"`{check_cmd}` không ghi dấu kiểm cho {sha[:8]} (exit {run.returncode}): sửa lỗi, chạy lại lệnh đó"


def plan_close(writes: dict[Path, str], task_md: Path, text: str, tdir: Path, tid: str, today: str, old: str,
               verdict: str, epic_md: Path, no_check: bool = False) -> bool:
    """Fill `writes` with every file's closed content, touching no file; return whether the epic is all done."""
    text = set_field(text, "status", "done")
    log_md = tdir / "log.md"
    row = f"| {today} | close-task | {old} → done: {verdict} |"
    if no_check:
        row += f"\n| {today} | close-task | bỏ kiểm local (--no-check) khi đóng {tid} |"
    if log_md.exists():
        writes[log_md] = add_history_row(log_md.read_text(encoding="utf-8"), row)
    else:
        text = add_history_row(text, row)
    writes[task_md] = text

    for sub in sorted(tdir.glob(f"{tid}-S*.md")):
        st = sub.read_text(encoding="utf-8")
        if frontmatter(st).get("status") not in (None, "done"):
            writes[sub] = set_field(st, "status", "done")

    etext, statuses = mark_epic_row(epic_md.read_text(encoding="utf-8"), tid, f"**done** {today} ({verdict})")
    epic_all_done = all(re.sub(r"[*`]", "", s).split()[0] == "done" for s in statuses if s)
    writes[epic_md] = add_history_row(etext, f"| {today} | close-task | {tid} `done` ({verdict}). Epic không đổi trạng thái |")

    return epic_all_done


def open_pr(base: str, branch: str, title: str, body: str) -> tuple[str, str]:
    """(PR number, note). Creates the PR when the branch has none; marks a draft ready."""
    view = sh("gh", "pr", "view", branch, "--json", "number,isDraft,state", check=False)
    if view.returncode == 0:
        pr = json.loads(view.stdout)
        if pr["state"] == "OPEN":
            if pr["isDraft"]:
                ready = sh("gh", "pr", "ready", str(pr["number"]), check=False)
                if ready.returncode != 0:
                    return str(pr["number"]), "KHÔNG bỏ được nháp: " + ready.stderr.strip()[-200:]
                return str(pr["number"]), "đã bỏ nháp"
            return str(pr["number"]), "PR đã có"
    res = sh("gh", "pr", "create", "--base", base, "--head", branch, "--title", title, "--body", body, check=False)
    m = re.search(r"/pull/(\d+)", res.stdout)
    if res.returncode != 0 or not m:
        return "", "KHÔNG mở được PR: " + (res.stderr or res.stdout).strip()[-200:]
    return m.group(1), "đã mở PR"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="close_task.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task_id", nargs="?")
    parser.add_argument("--pr", action="store_true")
    parser.add_argument("--handoff", action="store_true")
    parser.add_argument("--next", dest="next_step")
    parser.add_argument("--no-check", action="store_true",
                        help="skip the local check stamp (PO-approved exception; logged in the task history)")
    args = parser.parse_args(argv)
    branch = out("git", "branch", "--show-current")
    tid = args.task_id or infer_id(branch)
    task_md = find_task(tid)
    tdir = task_md.parent
    rel = lambda p: str(p.relative_to(REPO))  # noqa: E731
    text = task_md.read_text(encoding="utf-8")
    fm = frontmatter(text)

    fails: list[str] = []
    try:
        base = merge_settings(REPO)[0]
    except ConfigError as e:
        print(f"Dừng: {e}")
        return 2
    if branch == base or (tid not in branch and not tagged_commits(base, tid)):
        fails.append(f"nhánh hiện tại `{branch}` phải khác {base} và chứa {tid} (trong tên nhánh hoặc `[{tid}` ở commit so với {base})")
    dirty = porcelain_paths(sh("git", "status", "--porcelain", "--untracked-files=no").stdout)
    dirty = [p for p in dirty if not p.startswith(rel(tdir) + "/")]
    if dirty:
        fails.append("có thay đổi chưa commit ngoài thư mục task: " + ", ".join(dirty[:5]))
    if fm.get("status") == "done":
        fails.append("task đã `done`")
    if not result_ok(section(text, 4), "Approved"):
        fails.append("mục 4 chưa có `**Kết quả:** ✅ Approved`")
    has_qa = bool(fm.get("qa"))
    if has_qa:
        if not result_ok(section(text, 5), "Passed"):
            fails.append("mục 5 chưa có `**Kết quả:** ✅ Passed`")
        ev = tdir / "evidence"
        if not ev.is_dir() or not any(p.is_file() for p in ev.rglob("*")):
            fails.append("không có bằng chứng QA trong evidence/")
    rows = subtask_rows(text, tid)
    not_done = [s for s, st in rows if st.strip("*` ") != "done"]
    if not_done:
        fails.append("subtask chưa done: " + ", ".join(not_done))
    drs = open_drs(section(text, 6))
    if drs:
        fails.append("mục 6 còn phiếu open: " + ", ".join(drs))
    import check_task  # late import: check_task builds on the helpers of this module
    fails += check_task.gate_errors(tdir, tid, "close")
    epic_md = tdir.parent / "epic.md"
    try:
        mark_epic_row(epic_md.read_text(encoding="utf-8"), tid, "")
    except (OSError, ValueError) as e:
        fails.append(f"epic.md: {e}" if isinstance(e, ValueError) else f"không đọc được {rel(epic_md)}: {e}")
    if fails:
        print(f"Không đóng {tid} (chưa sửa gì):")
        print("\n".join(f"- {f}" for f in fails))
        return 1

    today = date.today().isoformat()
    old = fm.get("status", "?")
    verdict = "review Approved, QA Passed" if has_qa else "review Approved, không có QA"
    changed: list[Path] = []

    # Compute every edit in memory first; write only once all of them succeeded (no half-closed task).
    writes: dict[Path, str] = {}
    try:
        epic_all_done = plan_close(writes, task_md, text, tdir, tid, today, old, verdict, epic_md, args.no_check)
    except ValueError as e:
        print(f"Không đóng {tid} (chưa sửa gì): {e}")
        return 1
    log_md = tdir / "log.md"

    for path, content in writes.items():
        path.write_text(content, encoding="utf-8")
        changed.append(path)

    sh("python3", str(TOOLS / "build_board.py"))
    chk = sh("python3", str(TOOLS / "build_inbox.py"), "--check", check=False)
    chk_line = (chk.stdout.strip().splitlines() or ["(không có output)"])[-1]
    if chk.returncode != 0:
        print(f"Đã sửa file nhưng KHÔNG commit: build_inbox --check báo vấn đề:\n{chk.stdout.strip()[-800:]}")
        return 1

    co = [l for l in out("git", "log", "-1", "--format=%B").splitlines() if l.startswith("Co-Authored-By:")]
    msg = f"chore(tasks): QA passed, close {tid} [{tid}]" + ("\n\n" + "\n".join(co) if co else "")
    # Subtask files may already be `done` but uncommitted (prepare_close.py); other files stay untouched.
    docs = {*changed, *tdir.glob(f"{tid}-S*.md"), *([log_md] if log_md.exists() else [])}
    sh("git", "add", "--", *sorted(rel(p) for p in docs), f"{MGMT}/BOARD.md")
    sh("git", "commit", "-m", msg)
    sha = out("git", "rev-parse", "--short", "HEAD")
    # merge_pr gates on a local stamp for the PR head: this commit has none yet (D-235).
    cfg_path = REPO / CONFIG_NAME
    cfg = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    stamp_dir = parse_local_stamp_dir(cfg)
    stamp_note = ensure_stamp(REPO, stamp_dir, parse_local_check(cfg), out("git", "rev-parse", "HEAD")) if stamp_dir and not args.no_check else ""
    push = sh("git", "push", "origin", "HEAD", check=False)
    note = ""
    if args.pr and push.returncode == 0:
        title = f"{tid}: {fm.get('title') or branch}"
        pr, note = open_pr(base, branch, title, pr_body(tid, text, verdict, any("Claude" in l for l in co)))
    else:
        pr = sh("gh", "pr", "view", "--json", "number", "-q", ".number", check=False).stdout.strip()

    print(f"Đã đóng {tid} ({old} → done): commit {sha}" + ("" if push.returncode == 0 else " — PUSH LỖI: "
                                                       + push.stderr.strip()[-200:]))
    print(f"build_inbox --check: {chk_line}")
    if note:
        print(f"PR {pr}: {note}" if pr else note)
    if epic_all_done:
        print(f"Mọi task của epic {tid[:3]} đã done: cân nhắc đóng epic (không tự đổi).")
    if stamp_note:
        print(f"Kiểm local: {stamp_note}")
    failed = push.returncode != 0 or note.startswith("KHÔNG") or bool(stamp_note)
    if push.returncode != 0:
        nxt = f"push lại (`git push origin HEAD`, đang thiếu commit {sha}) rồi mới merge"
    elif note.startswith("KHÔNG bỏ được nháp"):
        nxt = f"bỏ nháp PR #{pr} rồi gõ `mp {pr}`"
    elif stamp_note:
        nxt = f"{stamp_note}, rồi mới " + (f"`mp {pr}`" if pr else "mở PR và `mp`")
    else:
        nxt = f"mp {pr}" if pr else "mở PR rồi gõ `mp <số PR>`"
    if args.handoff or args.next_step:
        fresh = [f"- Đã đóng {tid} (commit {sha}{', PR #' + pr if pr else ''}); " 
                 + (f"CÒN LỖI: {nxt}." if failed else f"chờ PO: {nxt}.")]
        if args.next_step:
            fresh.append(f"- Bước tiếp: {args.next_step}")
        handoff.write(REPO / MGMT / "HANDOFF.md", "close_task.py", fresh)
        print(f"Đã ghi {MGMT}/HANDOFF.md.")
    print(f"Bước tiếp: {nxt}")
    print("Task xong: nên chạy `/clear` trước khi sang việc mới.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
