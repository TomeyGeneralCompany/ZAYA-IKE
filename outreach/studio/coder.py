"""Autonomous AFK Integrated Coder engine for Personal El Grande.

Point it at an existing website/app folder or spin up a fresh local workspace,
queue coding tasks, toggle AFK Autopilot ON, and let local AI (preferring
qwen2.5-coder) plan, write/edit files inside strict workspace boundaries, run
verification checks with automatic self-heal retries, and commit git checkpoints
while you eat or sleep.
"""
from __future__ import annotations

from datetime import datetime
import difflib
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import threading
from typing import Any, Callable

from studio import llm_bridge


SCHEMA = """
CREATE TABLE IF NOT EXISTS coder_projects (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    slug              TEXT UNIQUE NOT NULL,
    name              TEXT NOT NULL,
    project_type      TEXT DEFAULT 'website',
    workspace_path    TEXT NOT NULL,
    stack_notes       TEXT DEFAULT '',
    verify_cmd        TEXT DEFAULT '',
    model_name        TEXT DEFAULT '',
    auto_git_commit   INTEGER DEFAULT 1,
    autopilot_enabled INTEGER DEFAULT 0,
    status            TEXT DEFAULT 'idle',
    last_error        TEXT DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coder_tasks (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id         INTEGER NOT NULL,
    title              TEXT NOT NULL,
    spec               TEXT NOT NULL,
    priority           INTEGER DEFAULT 50,
    status             TEXT DEFAULT 'queued',
    plan_text          TEXT DEFAULT '',
    files_changed_json TEXT DEFAULT '[]',
    diff_summary       TEXT DEFAULT '',
    verify_output      TEXT DEFAULT '',
    attempts           INTEGER DEFAULT 0,
    max_attempts       INTEGER DEFAULT 3,
    last_error         TEXT DEFAULT '',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES coder_projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS coder_activity_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL,
    task_id     INTEGER DEFAULT NULL,
    level       TEXT DEFAULT 'info',
    message     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES coder_projects(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_coder_tasks_proj ON coder_tasks(project_id, status, priority DESC);
"""

_SKIP_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
    ".next", ".cache", ".pytest_cache", "target", ".mypy_cache",
})
_TEXT_EXTS = frozenset({
    ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".htm", ".css", ".scss",
    ".json", ".md", ".txt", ".yml", ".yaml", ".toml", ".sh", ".sql", ".svg",
    ".env.example", ".xml", ".rs", ".go", ".c", ".h", ".cpp", ".java", ".kt",
})
_ALLOWED_VERIFY_BINS = frozenset({
    "python", "python3", "pytest", "node", "npm", "npx", "pnpm", "yarn",
    "tsc", "eslint", "ruff", "flake8", "go", "cargo", "make", "sh", "bash",
})
_DANGEROUS_CMD_PATTERNS = (
    r"\brm\s+-rf\s+/",
    r"\bsudo\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bshutdown\b",
    r"\breboot\b",
    r":\(\)\s*\{",
    r"\bcurl\b.*\|\s*(?:sh|bash)",
    r"\bwget\b.*\|\s*(?:sh|bash)",
)


def _default_db_path() -> Path:
    try:
        from config import DB_PATH
        return Path(DB_PATH)
    except Exception:
        return Path.home() / ".local" / "share" / "el-grande" / "outlead" / "leads.db"


def _default_workspaces_root() -> Path:
    try:
        from config import OUTLEAD_HOME
        return Path(OUTLEAD_HOME) / "workspaces"
    except Exception:
        return Path.home() / ".local" / "share" / "el-grande" / "outlead" / "workspaces"


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else _default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(SCHEMA)
    return conn


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "project").lower()).strip("-")
    return slug[:48] or "project"


def _log(
    conn: sqlite3.Connection,
    project_id: int,
    message: str,
    *,
    task_id: int | None = None,
    level: str = "info",
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO coder_activity_log (project_id, task_id, level, message, created_at) VALUES (?, ?, ?, ?, ?)",
        (project_id, task_id, level, message[:1000], now),
    )


def safe_workspace_file(workspace_root: Path, rel_path: str) -> Path:
    """Resolve a relative file path strictly inside workspace_root (never escaping or touching .git)."""
    clean = (rel_path or "").strip().replace("\\", "/")
    if not clean or clean.startswith("/") or clean.startswith("~") or ":" in clean.split("/")[0]:
        raise ValueError(f"Unsafe relative path: {rel_path!r}")
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in (".", "..", ".git") for p in parts):
        raise ValueError(f"Path traversal or .git write blocked: {rel_path!r}")
    root = workspace_root.resolve()
    target = (root / Path(*parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Path escapes workspace root: {rel_path!r}") from exc
    return target


def validate_verify_command(cmd: str) -> list[str]:
    """Validate and split a local verification command safely (no shell=True)."""
    raw = (cmd or "").strip()
    if not raw:
        return []
    for pat in _DANGEROUS_CMD_PATTERNS:
        if re.search(pat, raw, re.IGNORECASE):
            raise ValueError(f"Blocked unsafe verify command: {raw!r}")
    if any(tok in raw for tok in ("&&", "||", ";", "|", "`", "$(", ">", "<")):
        raise ValueError("Verify command must be a single direct test/build command without shell operators.")
    args = shlex.split(raw)
    if not args:
        return []
    exe = Path(args[0]).name.lower()
    if exe not in _ALLOWED_VERIFY_BINS:
        raise ValueError(f"Verify command executable {exe!r} is not in the safe dev allowlist.")
    return args


def _git_run(workspace: Path, args: list[str]) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=20,
        )
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode == 0, out
    except Exception as exc:
        return False, str(exc)


def _ensure_git_repo(workspace: Path) -> None:
    if (workspace / ".git").exists():
        return
    ok, _ = _git_run(workspace, ["init"])
    if ok:
        _git_run(workspace, ["config", "user.name", "El Grande Coder"])
        _git_run(workspace, ["config", "user.email", "coder@el-grande.local"])


def _git_checkpoint(workspace: Path, message: str) -> str:
    if not (workspace / ".git").exists():
        return ""
    _git_run(workspace, ["add", "-A"])
    ok, status = _git_run(workspace, ["status", "--porcelain"])
    if not ok or not status.strip():
        return ""
    ok_c, out = _git_run(workspace, ["commit", "-m", message[:120]])
    return out if ok_c else ""


def _scaffold_workspace(workspace: Path, *, name: str, project_type: str, stack_notes: str) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    if any(p.name != ".git" for p in workspace.iterdir()):
        return
    (workspace / "README.md").write_text(
        f"# {name}\n\nType: `{project_type}`\n\n{stack_notes or 'Autonomous El Grande Coder workspace.'}\n",
        encoding="utf-8",
    )
    if project_type in ("website", "webapp"):
        (workspace / "index.html").write_text(
            f'<!DOCTYPE html>\n<html lang="en">\n<head>\n  <meta charset="utf-8">\n'
            f'  <meta name="viewport" content="width=device-width,initial-scale=1">\n'
            f'  <title>{name}</title>\n  <link rel="stylesheet" href="styles.css">\n</head>\n<body>\n'
            f'  <main id="app"><h1>{name}</h1><p>Initialized by El Grande Integrated Coder.</p></main>\n'
            f'  <script src="app.js"></script>\n</body>\n</html>\n',
            encoding="utf-8",
        )
        (workspace / "styles.css").write_text(
            "body { font-family: system-ui, sans-serif; margin: 0; padding: 32px; background: #00a9a2; color: #fff; }\n",
            encoding="utf-8",
        )
        (workspace / "app.js").write_text(
            'console.log("Workspace ready");\n',
            encoding="utf-8",
        )
    elif project_type in ("python_app", "api", "cli"):
        (workspace / "main.py").write_text(
            f'"""Starter module for {name}."""\n\n\ndef main() -> None:\n    print("{name} ready")\n\n\nif __name__ == "__main__":\n    main()\n',
            encoding="utf-8",
        )


def create_project(
    conn: sqlite3.Connection,
    *,
    name: str,
    project_type: str = "website",
    workspace_path: str = "",
    stack_notes: str = "",
    verify_cmd: str = "",
    model_name: str = "",
    auto_git_commit: bool = True,
    autopilot_enabled: bool = False,
    workspaces_root: Path | None = None,
) -> dict[str, Any]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Project name is required.")
    if verify_cmd.strip():
        validate_verify_command(verify_cmd.strip())

    base_slug = _slugify(clean_name)
    slug = base_slug
    idx = 2
    while conn.execute("SELECT 1 FROM coder_projects WHERE slug = ?", (slug,)).fetchone():
        slug = f"{base_slug}-{idx}"
        idx += 1

    if workspace_path.strip():
        ws = Path(workspace_path.strip()).expanduser().resolve()
    else:
        ws = ((workspaces_root or _default_workspaces_root()) / slug).resolve()

    _scaffold_workspace(ws, name=clean_name, project_type=project_type, stack_notes=stack_notes)
    if auto_git_commit:
        _ensure_git_repo(ws)
        _git_checkpoint(ws, f"Initial workspace scaffold for {clean_name}")

    now = datetime.now().isoformat(timespec="seconds")
    cur = conn.execute(
        """
        INSERT INTO coder_projects (
            slug, name, project_type, workspace_path, stack_notes, verify_cmd,
            model_name, auto_git_commit, autopilot_enabled, status, last_error,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'idle', '', ?, ?)
        """,
        (
            slug, clean_name, (project_type or "website").strip(), str(ws),
            (stack_notes or "").strip(), (verify_cmd or "").strip(),
            (model_name or "").strip(), 1 if auto_git_commit else 0,
            1 if autopilot_enabled else 0, now, now,
        ),
    )
    pid = int(cur.lastrowid)
    _log(conn, pid, f"Created coder project '{clean_name}' at {ws}.")
    conn.commit()
    return get_project(conn, pid)  # type: ignore[return-value]


def list_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM coder_projects ORDER BY updated_at DESC, id DESC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        counts = conn.execute(
            """
            SELECT
                COUNT(*) AS total_tasks,
                SUM(CASE WHEN status = 'queued' THEN 1 ELSE 0 END) AS queued_tasks,
                SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done_tasks,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_tasks
            FROM coder_tasks WHERE project_id = ?
            """,
            (item["id"],),
        ).fetchone()
        item["total_tasks"] = int(counts["total_tasks"] or 0)
        item["queued_tasks"] = int(counts["queued_tasks"] or 0)
        item["done_tasks"] = int(counts["done_tasks"] or 0)
        item["failed_tasks"] = int(counts["failed_tasks"] or 0)
        out.append(item)
    return out


def get_project(conn: sqlite3.Connection, project_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM coder_projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        return None
    proj = dict(row)
    tasks: list[dict[str, Any]] = []
    for t in conn.execute(
        "SELECT * FROM coder_tasks WHERE project_id = ? ORDER BY CASE status WHEN 'coding' THEN 0 WHEN 'queued' THEN 1 WHEN 'failed' THEN 2 ELSE 3 END, priority DESC, id ASC",
        (project_id,),
    ).fetchall():
        td = dict(t)
        try:
            td["files_changed"] = json.loads(td.get("files_changed_json") or "[]")
        except ValueError:
            td["files_changed"] = []
        tasks.append(td)
    proj["tasks"] = tasks
    proj["activity"] = [
        dict(a)
        for a in conn.execute(
            "SELECT * FROM coder_activity_log WHERE project_id = ? ORDER BY id DESC LIMIT 40",
            (project_id,),
        ).fetchall()
    ]
    proj["files"] = list_workspace_files(Path(proj["workspace_path"]))
    return proj


def add_task(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    title: str,
    spec: str,
    priority: int = 50,
    max_attempts: int = 3,
) -> dict[str, Any]:
    if not conn.execute("SELECT 1 FROM coder_projects WHERE id = ?", (project_id,)).fetchone():
        raise ValueError("Coder project not found.")
    clean_title = (title or "").strip()
    clean_spec = (spec or "").strip()
    if not clean_title:
        raise ValueError("Task title is required.")
    if not clean_spec:
        raise ValueError("Task instructions/spec are required.")
    now = datetime.now().isoformat(timespec="seconds")
    cur = conn.execute(
        """
        INSERT INTO coder_tasks (
            project_id, title, spec, priority, status, max_attempts, created_at, updated_at
        ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)
        """,
        (project_id, clean_title, clean_spec, max(1, min(100, int(priority or 50))), max(1, min(5, int(max_attempts or 3))), now, now),
    )
    tid = int(cur.lastrowid)
    _log(conn, project_id, f"Queued task: {clean_title}", task_id=tid)
    conn.execute("UPDATE coder_projects SET updated_at = ? WHERE id = ?", (now, project_id))
    conn.commit()
    return dict(conn.execute("SELECT * FROM coder_tasks WHERE id = ?", (tid,)).fetchone())


def set_autopilot(conn: sqlite3.Connection, project_id: int, enabled: bool) -> dict[str, Any] | None:
    proj = get_project(conn, project_id)
    if not proj:
        return None
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE coder_projects SET autopilot_enabled = ?, status = ?, last_error = '', updated_at = ? WHERE id = ?",
        (1 if enabled else 0, "running" if enabled else "paused", now, project_id),
    )
    _log(conn, project_id, "AFK Coder Autopilot ENABLED." if enabled else "AFK Coder Autopilot PAUSED.")
    conn.commit()
    return get_project(conn, project_id)


def delete_project(conn: sqlite3.Connection, project_id: int) -> bool:
    cur = conn.execute("DELETE FROM coder_projects WHERE id = ?", (project_id,))
    conn.commit()
    return cur.rowcount > 0


def list_workspace_files(workspace: Path, *, limit: int = 120) -> list[str]:
    if not workspace.is_dir():
        return []
    found: list[str] = []
    root = workspace.resolve()
    for p in sorted(root.rglob("*")):
        if len(found) >= limit:
            break
        if any(part in _SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        if p.is_file():
            found.append(p.relative_to(root).as_posix())
    return found


def read_workspace_file(workspace: Path, rel_path: str, *, max_bytes: int = 64_000) -> str:
    target = safe_workspace_file(workspace, rel_path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {rel_path}")
    return target.read_bytes()[:max_bytes].decode("utf-8", errors="replace")


def _snapshot_context(workspace: Path, *, max_total_chars: int = 24000) -> str:
    files = list_workspace_files(workspace, limit=80)
    lines = ["WORKSPACE FILES:", *(f"- {f}" for f in files), "", "KEY FILE CONTENTS:"]
    used = 0
    for rel in files:
        p = workspace / rel
        if p.suffix.lower() not in _TEXT_EXTS and p.name.lower() not in ("readme", "makefile", "dockerfile"):
            continue
        try:
            text = p.read_bytes()[:6000].decode("utf-8", errors="replace")
        except OSError:
            continue
        if used + len(text) > max_total_chars:
            break
        lines.append(f"\n--- FILE: {rel} ---\n{text}")
        used += len(text)
    return "\n".join(lines)


def _verify_workspace(workspace: Path, changed_files: list[str], verify_cmd: str) -> tuple[bool, str]:
    logs: list[str] = []

    # Always run fast built-in syntax checks on modified Python & JSON files
    for rel in changed_files:
        target = workspace / rel
        if not target.is_file():
            continue
        if target.suffix.lower() == ".py":
            proc = subprocess.run(
                [sys.executable, "-m", "py_compile", str(target)],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=20,
            )
            if proc.returncode != 0:
                return False, f"Python syntax error in {rel}:\n{(proc.stderr or proc.stdout).strip()}"
            logs.append(f"py_compile OK: {rel}")
        elif target.suffix.lower() == ".json":
            try:
                json.loads(target.read_text(encoding="utf-8"))
                logs.append(f"JSON valid: {rel}")
            except Exception as exc:
                return False, f"Invalid JSON in {rel}: {exc}"

    if verify_cmd.strip():
        args = validate_verify_command(verify_cmd.strip())
        try:
            proc = subprocess.run(
                args,
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=120,
            )
            combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:4000]
            if proc.returncode != 0:
                return False, f"Verify command `{verify_cmd}` exited {proc.returncode}:\n{combined}"
            logs.append(f"Verify command `{verify_cmd}` PASSED:\n{combined}")
        except subprocess.TimeoutExpired:
            return False, f"Verify command `{verify_cmd}` timed out after 120s."
        except Exception as exc:
            return False, f"Verify command failed to launch: {exc}"

    return True, "\n".join(logs) or "Syntax & structure checks passed."


def execute_next_task(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    llm_json_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute the next queued coding task for a project with verify & auto-heal retry loop."""
    proj = get_project(conn, project_id)
    if not proj:
        return {"ok": False, "action": "missing", "error": "Coder project not found."}

    next_task = conn.execute(
        """
        SELECT * FROM coder_tasks
        WHERE project_id = ? AND status = 'queued'
        ORDER BY priority DESC, id ASC LIMIT 1
        """,
        (project_id,),
    ).fetchone()
    if not next_task:
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute("UPDATE coder_projects SET status = 'idle', updated_at = ? WHERE id = ?", (now, project_id))
        conn.commit()
        return {"ok": True, "action": "idle", "message": "No queued tasks remaining."}

    tid = int(next_task["id"])
    workspace = Path(proj["workspace_path"]).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    if int(proj.get("auto_git_commit") or 0) == 1:
        _ensure_git_repo(workspace)
        _git_checkpoint(workspace, f"Pre-task checkpoint before #{tid}: {next_task['title']}")

    ask_json = llm_json_fn or llm_bridge.generate_json
    model = str(proj.get("model_name") or "").strip()
    max_attempts = max(1, int(next_task["max_attempts"] or 3))
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute("UPDATE coder_projects SET status = 'coding', last_error = '', updated_at = ? WHERE id = ?", (now, project_id))
    conn.execute("UPDATE coder_tasks SET status = 'coding', last_error = '', updated_at = ? WHERE id = ?", (now, tid))
    _log(conn, project_id, f"Starting task #{tid}: {next_task['title']}", task_id=tid)
    conn.commit()

    feedback = ""
    last_changed: list[str] = []
    last_diff = ""
    last_plan = ""
    last_verify = ""

    for attempt in range(1, max_attempts + 1):
        try:
            ctx_blob = _snapshot_context(workspace)
            sys_prompt = (
                "You are an autonomous senior software engineer working inside a local project workspace. "
                "Return ONLY valid JSON with keys:\n"
                '  "plan": short string explaining the implementation approach,\n'
                '  "files": array of {"path": "relative/path.ext", "action": "write"|"delete", "content": "complete file contents"},\n'
                '  "summary": short string describing what was built.\n'
                "Rules: write complete working files (never placeholders or ellipsis), keep all paths relative to the workspace root."
            )
            usr_prompt = (
                f"PROJECT: {proj['name']} ({proj['project_type']})\n"
                f"STACK / GUIDELINES: {proj['stack_notes'] or 'Clean, modular, zero unnecessary dependencies.'}\n\n"
                f"TASK TITLE: {next_task['title']}\n"
                f"SPECIFICATION:\n{next_task['spec']}\n\n"
                f"{ctx_blob}\n"
            )
            if feedback:
                usr_prompt += f"\nPREVIOUS ATTEMPT FAILED VERIFICATION — FIX THESE ERRORS:\n{feedback}\n"

            data = ask_json(
                system=sys_prompt,
                user=usr_prompt,
                task="code",
                model=model,
                temperature=0.15,
                max_tokens=4096,
            )
            last_plan = str(data.get("plan") or "").strip()
            file_ops = data.get("files") or []
            if not isinstance(file_ops, list) or not file_ops:
                raise llm_bridge.LocalLLMError("Coder LLM returned no file edits.")

            changed_paths: list[str] = []
            diff_chunks: list[str] = []
            for op in file_ops:
                if not isinstance(op, dict):
                    continue
                rel = str(op.get("path") or "").strip()
                action = str(op.get("action") or "write").strip().lower()
                target = safe_workspace_file(workspace, rel)
                old_text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
                if action == "delete":
                    if target.is_file():
                        target.unlink()
                        changed_paths.append(rel)
                        diff_chunks.append(f"--- deleted {rel}")
                else:
                    new_text = str(op.get("content") if op.get("content") is not None else "")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(new_text, encoding="utf-8")
                    changed_paths.append(rel)
                    udiff = "".join(
                        difflib.unified_diff(
                            old_text.splitlines(keepends=True),
                            new_text.splitlines(keepends=True),
                            fromfile=f"a/{rel}",
                            tofile=f"b/{rel}",
                            n=2,
                        )
                    )
                    if udiff:
                        diff_chunks.append(udiff[:2200])

            last_changed = sorted(set(changed_paths))
            last_diff = "\n".join(diff_chunks)[:12000]
            ok_v, verify_out = _verify_workspace(workspace, last_changed, str(proj.get("verify_cmd") or ""))
            last_verify = verify_out

            now_a = datetime.now().isoformat(timespec="seconds")
            conn.execute(
                """
                UPDATE coder_tasks
                SET attempts = ?, plan_text = ?, files_changed_json = ?, diff_summary = ?, verify_output = ?, updated_at = ?
                WHERE id = ?
                """,
                (attempt, last_plan, json.dumps(last_changed), last_diff, last_verify, now_a, tid),
            )
            conn.commit()

            if ok_v:
                commit_msg = ""
                if int(proj.get("auto_git_commit") or 0) == 1:
                    commit_msg = _git_checkpoint(workspace, f"el-grande-coder: {next_task['title']}")
                conn.execute(
                    "UPDATE coder_tasks SET status = 'done', last_error = '', updated_at = ? WHERE id = ?",
                    (now_a, tid),
                )
                conn.execute(
                    "UPDATE coder_projects SET status = 'idle', last_error = '', updated_at = ? WHERE id = ?",
                    (now_a, project_id),
                )
                _log(
                    conn,
                    project_id,
                    f"Completed task #{tid} on attempt {attempt} ({len(last_changed)} files changed)."
                    + (" Git checkpoint committed." if commit_msg else ""),
                    task_id=tid,
                )
                conn.commit()
                return {
                    "ok": True,
                    "action": "done",
                    "task_id": tid,
                    "attempts": attempt,
                    "files_changed": last_changed,
                    "verify_output": last_verify,
                }

            feedback = verify_out
            _log(conn, project_id, f"Task #{tid} attempt {attempt} failed verification; retrying…", task_id=tid, level="warn")
            conn.commit()

        except Exception as exc:
            feedback = str(exc)
            _log(conn, project_id, f"Task #{tid} attempt {attempt} error: {feedback[:300]}", task_id=tid, level="error")
            conn.commit()

    now_fail = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE coder_tasks SET status = 'failed', last_error = ?, updated_at = ? WHERE id = ?",
        (feedback[:500], now_fail, tid),
    )
    conn.execute(
        "UPDATE coder_projects SET status = 'error', last_error = ?, updated_at = ? WHERE id = ?",
        (feedback[:500], now_fail, project_id),
    )
    conn.commit()
    return {"ok": False, "action": "failed", "task_id": tid, "error": feedback[:500]}


_worker_started = False
_worker_lock = threading.Lock()
_step_lock = threading.Lock()
_stop_event = threading.Event()


def start_coder_autopilot_thread(*, poll_s: float = 12.0) -> None:
    """Start quiet background daemon that executes queued coding tasks while you eat or sleep."""
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _loop() -> None:
        while not _stop_event.is_set():
            did_work = False
            try:
                with connect() as conn:
                    row = conn.execute(
                        """
                        SELECT p.id FROM coder_projects p
                        JOIN coder_tasks t ON t.project_id = p.id
                        WHERE p.autopilot_enabled = 1 AND t.status = 'queued'
                        ORDER BY t.priority DESC, t.id ASC LIMIT 1
                        """
                    ).fetchone()
                    if row is not None and _step_lock.acquire(blocking=False):
                        try:
                            res = execute_next_task(conn, int(row["id"]))
                            did_work = bool(res.get("ok"))
                            if not res.get("ok"):
                                _stop_event.wait(30.0)
                        finally:
                            _step_lock.release()
            except Exception:
                _stop_event.wait(20.0)
            _stop_event.wait(2.0 if did_work else max(5.0, float(poll_s)))

    threading.Thread(target=_loop, name="el-grande-coder-autopilot", daemon=True).start()
