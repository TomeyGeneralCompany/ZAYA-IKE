"""Autonomous AFK Book Writer engine for Personal El Grande.

Configure a book (title, premise, genre, style, chapter count), toggle AFK
Autopilot ON, and let the local LLM outline, draft chapter-by-chapter with a
rolling Story Bible for continuity, optionally run a revision polish pass, and
export ready-to-read Markdown & HTML manuscripts while you eat or sleep.
"""
from __future__ import annotations

from datetime import datetime
import html
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Callable

from studio import llm_bridge


SCHEMA = """
CREATE TABLE IF NOT EXISTS book_projects (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    slug              TEXT UNIQUE NOT NULL,
    title             TEXT NOT NULL,
    subtitle          TEXT DEFAULT '',
    author            TEXT DEFAULT 'Isaiz Tomey',
    genre             TEXT DEFAULT 'Non-Fiction',
    premise           TEXT NOT NULL,
    style_notes       TEXT DEFAULT '',
    model_name        TEXT DEFAULT '',
    target_chapters   INTEGER DEFAULT 10,
    words_per_chapter INTEGER DEFAULT 1800,
    auto_revise       INTEGER DEFAULT 1,
    autopilot_enabled INTEGER DEFAULT 0,
    status            TEXT DEFAULT 'queued',
    story_bible       TEXT DEFAULT '',
    total_words       INTEGER DEFAULT 0,
    last_error        TEXT DEFAULT '',
    export_dir        TEXT DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS book_chapters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id      INTEGER NOT NULL,
    chapter_num     INTEGER NOT NULL,
    title           TEXT NOT NULL,
    beat_sheet      TEXT DEFAULT '',
    content_md      TEXT DEFAULT '',
    summary         TEXT DEFAULT '',
    word_count      INTEGER DEFAULT 0,
    revision_count  INTEGER DEFAULT 0,
    status          TEXT DEFAULT 'planned',
    updated_at      TEXT NOT NULL,
    UNIQUE(project_id, chapter_num),
    FOREIGN KEY(project_id) REFERENCES book_projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS book_activity_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL,
    level       TEXT DEFAULT 'info',
    message     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES book_projects(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_book_chapters_proj ON book_chapters(project_id, chapter_num);
"""


def _default_db_path() -> Path:
    try:
        from config import DB_PATH
        return Path(DB_PATH)
    except Exception:
        return Path.home() / ".local" / "share" / "el-grande" / "outlead" / "leads.db"


def _default_exports_root() -> Path:
    try:
        from config import EXPORTS_DIR
        return Path(EXPORTS_DIR) / "books"
    except Exception:
        return Path.home() / ".local" / "share" / "el-grande" / "outlead" / "exports" / "books"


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
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "book").lower()).strip("-")
    return slug[:48] or "book"


def _word_count(text: str) -> int:
    return len(re.findall(r"\b\w+(?:['’-]\w+)?\b", text or ""))


def _log(conn: sqlite3.Connection, project_id: int, message: str, *, level: str = "info") -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO book_activity_log (project_id, level, message, created_at) VALUES (?, ?, ?, ?)",
        (project_id, level, message[:1000], now),
    )


def create_project(
    conn: sqlite3.Connection,
    *,
    title: str,
    premise: str,
    subtitle: str = "",
    author: str = "Isaiz Tomey",
    genre: str = "Non-Fiction",
    style_notes: str = "",
    model_name: str = "",
    target_chapters: int = 10,
    words_per_chapter: int = 1800,
    auto_revise: bool = True,
    autopilot_enabled: bool = False,
) -> dict[str, Any]:
    clean_title = (title or "").strip()
    clean_premise = (premise or "").strip()
    if not clean_title:
        raise ValueError("Book title is required.")
    if not clean_premise:
        raise ValueError("Book premise / topic is required.")

    base_slug = _slugify(clean_title)
    slug = base_slug
    idx = 2
    while conn.execute("SELECT 1 FROM book_projects WHERE slug = ?", (slug,)).fetchone():
        slug = f"{base_slug}-{idx}"
        idx += 1

    ch_count = max(1, min(60, int(target_chapters or 10)))
    wpc = max(300, min(8000, int(words_per_chapter or 1800)))
    now = datetime.now().isoformat(timespec="seconds")

    cur = conn.execute(
        """
        INSERT INTO book_projects (
            slug, title, subtitle, author, genre, premise, style_notes, model_name,
            target_chapters, words_per_chapter, auto_revise, autopilot_enabled,
            status, story_bible, total_words, last_error, export_dir, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', '', 0, '', '', ?, ?)
        """,
        (
            slug, clean_title, (subtitle or "").strip(), (author or "Isaiz Tomey").strip(),
            (genre or "Non-Fiction").strip(), clean_premise, (style_notes or "").strip(),
            (model_name or "").strip(), ch_count, wpc, 1 if auto_revise else 0,
            1 if autopilot_enabled else 0, now, now,
        ),
    )
    pid = int(cur.lastrowid)
    _log(conn, pid, f"Created book project '{clean_title}' ({ch_count} chapters, ~{wpc} words/chapter).")
    conn.commit()
    return get_project(conn, pid)  # type: ignore[return-value]


def list_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM book_projects ORDER BY updated_at DESC, id DESC").fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        counts = conn.execute(
            """
            SELECT
                COUNT(*) AS planned_total,
                SUM(CASE WHEN status IN ('drafted', 'revised') THEN 1 ELSE 0 END) AS written_count,
                SUM(CASE WHEN status = 'revised' THEN 1 ELSE 0 END) AS revised_count
            FROM book_chapters WHERE project_id = ?
            """,
            (item["id"],),
        ).fetchone()
        item["planned_total"] = int(counts["planned_total"] or 0)
        item["written_count"] = int(counts["written_count"] or 0)
        item["revised_count"] = int(counts["revised_count"] or 0)
        out.append(item)
    return out


def get_project(conn: sqlite3.Connection, project_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM book_projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        return None
    proj = dict(row)
    proj["chapters"] = [
        dict(c)
        for c in conn.execute(
            "SELECT * FROM book_chapters WHERE project_id = ? ORDER BY chapter_num ASC",
            (project_id,),
        ).fetchall()
    ]
    proj["activity"] = [
        dict(a)
        for a in conn.execute(
            "SELECT * FROM book_activity_log WHERE project_id = ? ORDER BY id DESC LIMIT 40",
            (project_id,),
        ).fetchall()
    ]
    return proj


def set_autopilot(conn: sqlite3.Connection, project_id: int, enabled: bool) -> dict[str, Any] | None:
    proj = get_project(conn, project_id)
    if not proj:
        return None
    now = datetime.now().isoformat(timespec="seconds")
    next_status = proj["status"]
    if enabled and next_status in ("paused", "error"):
        next_status = "drafting" if proj["chapters"] else "queued"
    elif not enabled and next_status not in ("completed",):
        next_status = "paused"
    conn.execute(
        "UPDATE book_projects SET autopilot_enabled = ?, status = ?, last_error = '', updated_at = ? WHERE id = ?",
        (1 if enabled else 0, next_status, now, project_id),
    )
    _log(conn, project_id, "AFK Book Autopilot ENABLED." if enabled else "AFK Book Autopilot PAUSED.")
    conn.commit()
    return get_project(conn, project_id)


def update_chapter_content(
    conn: sqlite3.Connection,
    project_id: int,
    chapter_num: int,
    *,
    title: str | None = None,
    beat_sheet: str | None = None,
    content_md: str | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM book_chapters WHERE project_id = ? AND chapter_num = ?",
        (project_id, chapter_num),
    ).fetchone()
    if not row:
        return None
    new_title = row["title"] if title is None else title.strip()
    new_beat = row["beat_sheet"] if beat_sheet is None else beat_sheet.strip()
    new_content = row["content_md"] if content_md is None else content_md
    wc = _word_count(new_content)
    status = row["status"]
    if content_md is not None and wc > 0 and status == "planned":
        status = "drafted"
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        UPDATE book_chapters
        SET title = ?, beat_sheet = ?, content_md = ?, word_count = ?, status = ?, updated_at = ?
        WHERE project_id = ? AND chapter_num = ?
        """,
        (new_title, new_beat, new_content, wc, status, now, project_id, chapter_num),
    )
    _recompute_project_words(conn, project_id)
    conn.commit()
    return dict(
        conn.execute(
            "SELECT * FROM book_chapters WHERE project_id = ? AND chapter_num = ?",
            (project_id, chapter_num),
        ).fetchone()
    )


def delete_project(conn: sqlite3.Connection, project_id: int) -> bool:
    cur = conn.execute("DELETE FROM book_projects WHERE id = ?", (project_id,))
    conn.commit()
    return cur.rowcount > 0


def _recompute_project_words(conn: sqlite3.Connection, project_id: int) -> int:
    total = int(
        conn.execute(
            "SELECT COALESCE(SUM(word_count), 0) FROM book_chapters WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]
    )
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute("UPDATE book_projects SET total_words = ?, updated_at = ? WHERE id = ?", (total, now, project_id))
    return total


def compile_manuscript_markdown(proj: dict[str, Any]) -> str:
    """Compile all drafted/revised chapters into a clean Markdown manuscript."""
    lines = [f"# {proj['title']}"]
    if proj.get("subtitle"):
        lines.append(f"## {proj['subtitle']}")
    lines.append(f"\n*By {proj.get('author') or 'Author'} · {proj.get('genre') or 'Book'}*\n")
    lines.append("---\n")
    for ch in proj.get("chapters") or []:
        lines.append(f"## Chapter {ch['chapter_num']}: {ch['title']}\n")
        body = (ch.get("content_md") or "").strip()
        if body:
            lines.append(body + "\n")
        else:
            lines.append(f"*(Planned — {ch.get('beat_sheet') or 'Awaiting AFK draft'})*\n")
    return "\n".join(lines).strip() + "\n"


def compile_manuscript_html(proj: dict[str, Any]) -> str:
    """Compile the book into a clean printable/readable standalone HTML manuscript."""
    chapters_html: list[str] = []
    for ch in proj.get("chapters") or []:
        body = (ch.get("content_md") or "").strip()
        paras = [
            f"<p>{html.escape(p.strip())}</p>"
            for p in re.split(r"\n\s*\n", body)
            if p.strip()
        ] or [f"<p><em>Planned: {html.escape(ch.get('beat_sheet') or '')}</em></p>"]
        chapters_html.append(
            f'<section class="chapter"><h2>Chapter {int(ch["chapter_num"])}: {html.escape(ch["title"])}</h2>'
            + "".join(paras)
            + "</section>"
        )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(proj['title'])}</title>
<style>
  body {{ max-width: 740px; margin: 48px auto; padding: 0 24px; font-family: Georgia, "Times New Roman", serif; line-height: 1.72; color: #1a1a1a; background: #faf9f6; }}
  h1 {{ font-size: 38px; margin-bottom: 6px; }}
  .sub {{ font-size: 20px; color: #444; margin-bottom: 8px; }}
  .meta {{ color: #666; font-style: italic; margin-bottom: 40px; }}
  .chapter {{ page-break-before: always; margin-top: 48px; }}
  .chapter h2 {{ font-size: 24px; border-bottom: 1px solid #d4d0c8; padding-bottom: 8px; margin-bottom: 20px; }}
  p {{ margin: 0 0 16px; text-indent: 1.4em; }}
  .chapter h2 + p {{ text-indent: 0; }}
</style></head><body>
  <h1>{html.escape(proj['title'])}</h1>
  {('<div class="sub">' + html.escape(proj['subtitle']) + '</div>') if proj.get('subtitle') else ''}
  <div class="meta">By {html.escape(proj.get('author') or 'Author')} · {int(proj.get('total_words') or 0):,} words</div>
  {''.join(chapters_html)}
</body></html>"""


def export_book_files(conn: sqlite3.Connection, project_id: int, *, exports_root: Path | None = None) -> dict[str, str]:
    proj = get_project(conn, project_id)
    if not proj:
        raise ValueError("Book project not found.")
    root = (exports_root or _default_exports_root()) / proj["slug"]
    root.mkdir(parents=True, exist_ok=True)
    md_path = root / f"{proj['slug']}.md"
    html_path = root / f"{proj['slug']}.html"
    md_path.write_text(compile_manuscript_markdown(proj), encoding="utf-8")
    html_path.write_text(compile_manuscript_html(proj), encoding="utf-8")
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute("UPDATE book_projects SET export_dir = ?, updated_at = ? WHERE id = ?", (str(root), now, project_id))
    _log(conn, project_id, f"Exported manuscript (.md & .html) to {root}")
    conn.commit()
    return {"export_dir": str(root), "markdown": str(md_path), "html": str(html_path)}


def advance_book_step(
    conn: sqlite3.Connection,
    project_id: int,
    *,
    llm_json_fn: Callable[..., dict[str, Any]] | None = None,
    llm_text_fn: Callable[..., str] | None = None,
    exports_root: Path | None = None,
) -> dict[str, Any]:
    """Advance a book project by ONE atomic, crash-safe AFK milestone:
    1. Outline if no chapters exist yet.
    2. Draft next planned chapter + update Story Bible.
    3. Revise next drafted chapter if auto_revise is ON.
    4. Export & mark completed when all chapters are finished.
    """
    proj = get_project(conn, project_id)
    if not proj:
        return {"ok": False, "action": "missing", "error": "Book project not found."}

    ask_json = llm_json_fn or llm_bridge.generate_json
    ask_text = llm_text_fn or llm_bridge.generate_text
    model = str(proj.get("model_name") or "").strip()
    now = datetime.now().isoformat(timespec="seconds")

    try:
        chapters = proj["chapters"]

        # STAGE 1: Generate full structured outline & initial Story Bible
        if not chapters:
            conn.execute("UPDATE book_projects SET status = 'outlining', last_error = '', updated_at = ? WHERE id = ?", (now, project_id))
            _log(conn, project_id, f"Outlining {proj['target_chapters']} chapters…")
            conn.commit()

            sys_prompt = (
                "You are a master book architect. Return ONLY valid JSON with keys: "
                '"story_bible" (concise reference of key themes, characters/concepts, tone, rules) and '
                '"chapters" (array of objects with "chapter_num" integer, "title" string, "beat_sheet" string).'
            )
            usr_prompt = (
                f"Book Title: {proj['title']}\n"
                f"Subtitle: {proj['subtitle']}\n"
                f"Genre: {proj['genre']}\n"
                f"Premise / Vision:\n{proj['premise']}\n\n"
                f"Style Notes: {proj['style_notes'] or 'Clear, engaging, vivid, non-generic.'}\n"
                f"Target Chapters: {proj['target_chapters']} (~{proj['words_per_chapter']} words each).\n"
                "Create a tight, compelling chapter-by-chapter outline."
            )
            data = ask_json(system=sys_prompt, user=usr_prompt, task="book", model=model, temperature=0.45, max_tokens=2800)
            bible = str(data.get("story_bible") or "").strip()
            raw_chapters = data.get("chapters") or []
            if not isinstance(raw_chapters, list) or not raw_chapters:
                raise llm_bridge.LocalLLMError("Outline response contained no chapters.")

            now2 = datetime.now().isoformat(timespec="seconds")
            for idx, ch in enumerate(raw_chapters[: int(proj["target_chapters"])], start=1):
                cnum = int(ch.get("chapter_num") or idx) if isinstance(ch, dict) else idx
                ctitle = str(ch.get("title") or f"Chapter {cnum}").strip() if isinstance(ch, dict) else f"Chapter {cnum}"
                cbeat = str(ch.get("beat_sheet") or "").strip() if isinstance(ch, dict) else ""
                conn.execute(
                    """
                    INSERT OR REPLACE INTO book_chapters
                    (project_id, chapter_num, title, beat_sheet, content_md, summary, word_count, revision_count, status, updated_at)
                    VALUES (?, ?, ?, ?, '', '', 0, 0, 'planned', ?)
                    """,
                    (project_id, cnum, ctitle, cbeat, now2),
                )
            conn.execute(
                "UPDATE book_projects SET story_bible = ?, status = 'drafting', last_error = '', updated_at = ? WHERE id = ?",
                (bible, now2, project_id),
            )
            _log(conn, project_id, f"Outlined {min(len(raw_chapters), int(proj['target_chapters']))} chapters and initialized Story Bible.")
            conn.commit()
            return {"ok": True, "action": "outlined", "chapters_planned": min(len(raw_chapters), int(proj["target_chapters"]))}

        # STAGE 2: Draft next planned chapter
        next_planned = next((c for c in chapters if c["status"] == "planned"), None)
        if next_planned is not None:
            cnum = int(next_planned["chapter_num"])
            conn.execute("UPDATE book_projects SET status = 'drafting', last_error = '', updated_at = ? WHERE id = ?", (now, project_id))
            conn.execute("UPDATE book_chapters SET status = 'drafting', updated_at = ? WHERE id = ?", (now, next_planned["id"]))
            _log(conn, project_id, f"Drafting Chapter {cnum}: {next_planned['title']}…")
            conn.commit()

            prev_summaries = [
                f"- Ch {c['chapter_num']} ({c['title']}): {c['summary']}"
                for c in chapters
                if c["chapter_num"] < cnum and c.get("summary")
            ][-4:]
            prev_block = "\n".join(prev_summaries) if prev_summaries else "(Opening chapter)"

            draft_sys = (
                f"You are writing a {proj['genre']} book titled '{proj['title']}'. "
                "Write rich, clean, publication-grade prose directly in Markdown paragraphs (no meta commentary, no 'Here is Chapter X' preamble). "
                "Maintain strict continuity with the Story Bible and prior chapter summaries."
            )
            draft_usr = (
                f"Premise: {proj['premise']}\n"
                f"Style Notes: {proj['style_notes'] or 'Engaging, grounded, vivid.'}\n\n"
                f"STORY BIBLE:\n{proj['story_bible'] or '(none yet)'}\n\n"
                f"RECENT CHAPTER SUMMARIES:\n{prev_block}\n\n"
                f"NOW WRITE CHAPTER {cnum}: {next_planned['title']}\n"
                f"Beat Sheet / Goals:\n{next_planned['beat_sheet']}\n"
                f"Target Length: approximately {proj['words_per_chapter']} words."
            )
            prose = ask_text(
                system=draft_sys,
                user=draft_usr,
                task="book",
                model=model,
                temperature=0.72,
                max_tokens=max(1600, int(int(proj["words_per_chapter"]) * 1.8)),
            ).strip()
            if not prose:
                raise llm_bridge.LocalLLMError(f"LLM returned empty draft for Chapter {cnum}.")

            # Compact continuity digest + Story Bible update
            summary_text = ""
            bible_append = ""
            try:
                digest = ask_json(
                    system='Return ONLY JSON: {"summary": "2-3 sentence chapter summary", "bible_additions": "any new key facts, characters, or terms introduced (or empty string)"}',
                    user=f"Chapter {cnum}: {next_planned['title']}\n\n{prose[:6000]}",
                    task="book",
                    model=model,
                    temperature=0.1,
                    max_tokens=450,
                )
                summary_text = str(digest.get("summary") or "").strip()
                bible_append = str(digest.get("bible_additions") or "").strip()
            except Exception:
                summary_text = prose[:280].replace("\n", " ").strip()

            wc = _word_count(prose)
            now2 = datetime.now().isoformat(timespec="seconds")
            conn.execute(
                """
                UPDATE book_chapters
                SET content_md = ?, summary = ?, word_count = ?, status = 'drafted', updated_at = ?
                WHERE id = ?
                """,
                (prose, summary_text, wc, now2, next_planned["id"]),
            )
            if bible_append:
                merged_bible = ((proj["story_bible"] or "").strip() + f"\n- Ch {cnum}: {bible_append}").strip()
                conn.execute("UPDATE book_projects SET story_bible = ?, updated_at = ? WHERE id = ?", (merged_bible, now2, project_id))
            total_words = _recompute_project_words(conn, project_id)
            _log(conn, project_id, f"Drafted Chapter {cnum} ({wc:,} words; book total {total_words:,} words).")
            conn.commit()
            return {"ok": True, "action": "drafted", "chapter_num": cnum, "word_count": wc, "total_words": total_words}

        # STAGE 3: Optional Revision / Polish Pass
        if int(proj.get("auto_revise") or 0) == 1:
            next_drafted = next((c for c in chapters if c["status"] == "drafted"), None)
            if next_drafted is not None:
                cnum = int(next_drafted["chapter_num"])
                conn.execute("UPDATE book_projects SET status = 'revising', last_error = '', updated_at = ? WHERE id = ?", (now, project_id))
                _log(conn, project_id, f"Polishing Chapter {cnum}: {next_drafted['title']}…")
                conn.commit()

                rev_sys = (
                    "You are a senior developmental & line editor. Tighten pacing, eliminate repetitive phrasing, "
                    "sharpen voice, and preserve all plot/factual continuity. Return ONLY the revised chapter text."
                )
                rev_usr = (
                    f"Book: {proj['title']} ({proj['genre']})\n"
                    f"Style Notes: {proj['style_notes'] or 'Crisp, vivid, engaging.'}\n"
                    f"Chapter {cnum}: {next_drafted['title']}\n\n"
                    f"{next_drafted['content_md']}"
                )
                revised = ask_text(
                    system=rev_sys,
                    user=rev_usr,
                    task="book",
                    model=model,
                    temperature=0.45,
                    max_tokens=max(1600, int(max(next_drafted["word_count"], int(proj["words_per_chapter"])) * 1.8)),
                ).strip()
                final_text = revised if _word_count(revised) >= max(80, int(next_drafted["word_count"] * 0.5)) else next_drafted["content_md"]
                wc = _word_count(final_text)
                now2 = datetime.now().isoformat(timespec="seconds")
                conn.execute(
                    """
                    UPDATE book_chapters
                    SET content_md = ?, word_count = ?, revision_count = revision_count + 1, status = 'revised', updated_at = ?
                    WHERE id = ?
                    """,
                    (final_text, wc, now2, next_drafted["id"]),
                )
                total_words = _recompute_project_words(conn, project_id)
                _log(conn, project_id, f"Revised Chapter {cnum} ({wc:,} words).")
                conn.commit()
                return {"ok": True, "action": "revised", "chapter_num": cnum, "word_count": wc, "total_words": total_words}

        # STAGE 4: Complete & Auto-Export Manuscript
        exp = export_book_files(conn, project_id, exports_root=exports_root)
        now2 = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            "UPDATE book_projects SET status = 'completed', autopilot_enabled = 0, last_error = '', updated_at = ? WHERE id = ?",
            (now2, project_id),
        )
        _log(conn, project_id, f"Book COMPLETED! Full manuscript exported to {exp['export_dir']}.")
        conn.commit()
        return {"ok": True, "action": "completed", **exp}

    except Exception as exc:
        err = str(exc)[:400]
        now_err = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            "UPDATE book_projects SET status = 'error', last_error = ?, updated_at = ? WHERE id = ?",
            (err, now_err, project_id),
        )
        # Revert any stuck 'drafting' chapter back to 'planned' so next retry picks it cleanly
        conn.execute(
            "UPDATE book_chapters SET status = 'planned', updated_at = ? WHERE project_id = ? AND status = 'drafting'",
            (now_err, project_id),
        )
        _log(conn, project_id, f"Step error: {err}", level="error")
        conn.commit()
        return {"ok": False, "action": "error", "error": err}


_worker_started = False
_worker_lock = threading.Lock()
_step_lock = threading.Lock()
_stop_event = threading.Event()


def start_book_autopilot_thread(*, poll_s: float = 12.0) -> None:
    """Start quiet background daemon that writes enabled books while you eat or sleep."""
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
                        SELECT id FROM book_projects
                        WHERE autopilot_enabled = 1 AND status NOT IN ('completed', 'paused')
                        ORDER BY updated_at ASC LIMIT 1
                        """
                    ).fetchone()
                    if row is not None and _step_lock.acquire(blocking=False):
                        try:
                            res = advance_book_step(conn, int(row["id"]))
                            did_work = bool(res.get("ok"))
                            if not res.get("ok"):
                                _stop_event.wait(30.0)
                        finally:
                            _step_lock.release()
            except Exception:
                _stop_event.wait(20.0)
            _stop_event.wait(2.0 if did_work else max(5.0, float(poll_s)))

    threading.Thread(target=_loop, name="el-grande-book-autopilot", daemon=True).start()
