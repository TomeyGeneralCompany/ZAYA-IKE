"""Flask Blueprint for Personal El Grande's AFK Autonomous Book Writer."""
from __future__ import annotations

import html
import threading

from flask import Blueprint, Response, jsonify, request

from studio import books as book_engine, llm_bridge
from webui.theme import EL_GRANDE_CSS, shell_close, shell_open

bp = Blueprint("books_ui", __name__)

_BOOK_CSS = """
.bk-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}
.bk-field label{display:block;font-size:11px;font-weight:800;letter-spacing:.04em;text-transform:uppercase;margin-bottom:4px}
.bk-field input,.bk-field select,.bk-field textarea{width:100%;box-sizing:border-box}
.bk-layout{display:grid;grid-template-columns:320px minmax(0,1fr);gap:16px;align-items:start}
@media(max-width:920px){.bk-layout{grid-template-columns:1fr}}
.bk-list-item{padding:12px;border-radius:8px;background:#009e9a;border:1px solid rgba(255,255,255,.45);margin-bottom:10px;display:block;text-decoration:none;color:#fff}
.bk-list-item.active{background:#000;border:2px solid #fff}
.bk-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
.bk-pill{display:inline-block;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:800;background:#00736f;border:1px solid rgba(255,255,255,.45)}
.bk-ch{background:#009e9a;border:1px solid rgba(255,255,255,.45);border-radius:8px;padding:12px;margin-bottom:10px}
.bk-prose{white-space:pre-wrap;background:#fff;color:#111;padding:14px;border-radius:8px;max-height:360px;overflow:auto;font-family:Georgia,serif;line-height:1.65;margin-top:8px}
.bk-log{background:#00736f;border:1px solid rgba(255,255,255,.45);border-radius:8px;padding:10px;max-height:210px;overflow:auto;font:12px/1.45 ui-monospace,monospace}
"""


def _render_books_page(selected_id: int | None = None) -> str:
    status = llm_bridge.llm_status()
    with book_engine.connect() as conn:
        projects = book_engine.list_projects(conn)
        active = None
        if selected_id:
            active = book_engine.get_project(conn, selected_id)
        if active is None and projects:
            active = book_engine.get_project(conn, int(projects[0]["id"]))

    llm_badge = (
        f"Local AI Ready ({html.escape(status['active_backend'])} · {html.escape(status['book_model'])})"
        if status["ready"]
        else "Local AI Offline — start Ollama (127.0.0.1:11434) or El Grande Qwen Controller"
    )

    proj_list_html = []
    for p in projects:
        is_act = active and int(active["id"]) == int(p["id"])
        auto_tag = " · AFK ON" if p["autopilot_enabled"] else ""
        proj_list_html.append(
            f'<a class="bk-list-item{" active" if is_act else ""}" href="/books?id={int(p["id"])}">'
            f'<strong>{html.escape(p["title"])}</strong>'
            f'<div style="font-size:12px;opacity:.9;margin-top:3px">'
            f'{html.escape(p["genre"])} · {p["written_count"]}/{p["planned_total"] or p["target_chapters"]} ch · '
            f'{int(p["total_words"]):,} words</div>'
            f'<div style="font-size:11px;margin-top:4px"><span class="bk-pill">{html.escape(p["status"].upper())}{auto_tag}</span></div>'
            f'</a>'
        )
    sidebar_projects = "".join(proj_list_html) or '<p style="opacity:.85">No books yet. Create your first AFK book below.</p>'

    if active:
        pid = int(active["id"])
        auto_on = bool(active["autopilot_enabled"])
        chapters_html = []
        for ch in active["chapters"]:
            prose = (ch.get("content_md") or "").strip()
            prose_block = (
                f'<div class="bk-prose">{html.escape(prose)}</div>'
                if prose
                else f'<div style="font-size:12px;opacity:.9;margin-top:6px"><em>Beat sheet:</em> {html.escape(ch.get("beat_sheet") or "Awaiting draft")}</div>'
            )
            chapters_html.append(
                f'<div class="bk-ch">'
                f'<div style="display:flex;justify-content:space-between;gap:8px;align-items:center">'
                f'<strong>Chapter {int(ch["chapter_num"])}: {html.escape(ch["title"])}</strong>'
                f'<span class="bk-pill">{html.escape(ch["status"])} · {int(ch["word_count"]):,} words</span>'
                f'</div>'
                f'{prose_block}'
                f'</div>'
            )
        log_lines = "\n".join(
            f"[{a['created_at']}] {a['level'].upper()}: {a['message']}" for a in active["activity"]
        ) or "Waiting for first AFK writing step…"

        active_panel = f"""
        <section class="card">
          <h2>{html.escape(active['title'])}</h2>
          <p style="opacity:.92;margin-bottom:8px">{html.escape(active.get('subtitle') or '')} · {html.escape(active['genre'])} · <strong>{int(active['total_words']):,} words</strong> · Status: <strong>{html.escape(active['status'].upper())}</strong></p>
          {('<div class="status-bar">Last note: ' + html.escape(active['last_error']) + '</div>') if active.get('last_error') else ''}
          <div class="bk-bar">
            <button type="button" onclick="toggleBookAuto({pid}, {0 if auto_on else 1})">
              {'Pause AFK Writing (RUNNING)' if auto_on else 'Start AFK Overnight Autopilot'}
            </button>
            <button type="button" onclick="stepBookNow({pid})">Write Next Chapter Step Now</button>
            <a class="badge" href="/api/books/{pid}/export.md" style="text-decoration:none;padding:8px 12px">Download .MD</a>
            <a class="badge" href="/api/books/{pid}/export.html" style="text-decoration:none;padding:8px 12px">Download Printable .HTML</a>
            <button type="button" onclick="deleteBook({pid})">Delete</button>
          </div>
          <div id="bkStatusMsg" style="font-weight:750;margin:6px 0"></div>
          <details style="margin:10px 0">
            <summary style="cursor:pointer;font-weight:800">Running Story Bible / Continuity Memory</summary>
            <pre class="bk-log" style="margin-top:8px">{html.escape(active.get('story_bible') or '(Will be populated automatically when outlining begins)')}</pre>
          </details>
          <h3 style="margin:14px 0 8px">Chapters ({len(active['chapters'])})</h3>
          {''.join(chapters_html) or '<p>No outline generated yet. Click <strong>Start AFK Overnight Autopilot</strong> or <strong>Write Next Chapter Step Now</strong>.</p>'}
          <h3 style="margin:14px 0 8px">AFK Activity Log</h3>
          <pre class="bk-log">{html.escape(log_lines)}</pre>
        </section>
        """
    else:
        active_panel = '<section class="card"><h2>Ready to Write While You Sleep</h2><p>Fill out a book concept on the left and turn on AFK Autopilot. El Grande will outline, draft chapter-by-chapter with continuity memory, polish, and export the full manuscript locally.</p></section>'

    body = f"""
<style>{_BOOK_CSS}</style>
<div class="status-bar">{llm_badge}</div>

<div class="bk-layout">
  <div>
    <section class="card">
      <h2>Your Books</h2>
      {sidebar_projects}
    </section>

    <section class="card">
      <h2>New AFK Book Project</h2>
      <div class="bk-field"><label>Title</label><input id="bkTitle" placeholder="The Autonomous Operator"></div>
      <div class="bk-field" style="margin-top:8px"><label>Subtitle</label><input id="bkSub" placeholder="Building Local-First Systems"></div>
      <div class="bk-field" style="margin-top:8px"><label>Author</label><input id="bkAuthor" value="Isaiz Tomey"></div>
      <div class="bk-field" style="margin-top:8px">
        <label>Genre</label>
        <select id="bkGenre">
          <option>Non-Fiction</option>
          <option>Business &amp; Economics</option>
          <option>Sci-Fi</option>
          <option>Thriller</option>
          <option>Fantasy</option>
          <option>Technical Manual</option>
          <option>Philosophy</option>
          <option>Memoir</option>
        </select>
      </div>
      <div class="bk-field" style="margin-top:8px"><label>Premise / Core Thesis</label><textarea id="bkPremise" rows="4" placeholder="Describe the story, arc, or key arguments you want El Grande to write while you are away…"></textarea></div>
      <div class="bk-field" style="margin-top:8px"><label>Voice / Style Notes</label><input id="bkStyle" placeholder="Punchy, grounded, zero corporate fluff"></div>
      <div class="bk-grid" style="margin-top:8px">
        <div class="bk-field"><label>Chapters</label><input id="bkChapters" type="number" min="1" max="60" value="10"></div>
        <div class="bk-field"><label>Words / Ch</label><input id="bkWords" type="number" min="300" max="6000" value="1800"></div>
      </div>
      <div class="bk-field" style="margin-top:8px"><label>Local Model (optional override)</label><input id="bkModel" placeholder="{html.escape(status['book_model'])}"></div>
      <label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:13px;font-weight:700">
        <input type="checkbox" id="bkRevise" checked> Auto-polish revision pass after drafting
      </label>
      <label style="display:flex;gap:8px;align-items:center;margin-top:6px;font-size:13px;font-weight:700">
        <input type="checkbox" id="bkAutoStart" checked> Start AFK Autopilot immediately
      </label>
      <div class="bk-bar">
        <button type="button" onclick="createBook()">Create Book Project</button>
      </div>
      <div id="bkCreateMsg" style="font-weight:750"></div>
    </section>
  </div>

  <div>{active_panel}</div>
</div>

<script>
async function postJson(url, data) {{
  const r = await fetch(url, {{
    method: "POST",
    headers: {{"Content-Type": "application/json"}},
    body: JSON.stringify(data || {{}})
  }});
  return r.json();
}}

async function createBook() {{
  const res = await postJson("/api/books", {{
    title: document.getElementById("bkTitle").value,
    subtitle: document.getElementById("bkSub").value,
    author: document.getElementById("bkAuthor").value,
    genre: document.getElementById("bkGenre").value,
    premise: document.getElementById("bkPremise").value,
    style_notes: document.getElementById("bkStyle").value,
    target_chapters: Number(document.getElementById("bkChapters").value || 10),
    words_per_chapter: Number(document.getElementById("bkWords").value || 1800),
    model_name: document.getElementById("bkModel").value,
    auto_revise: document.getElementById("bkRevise").checked,
    autopilot_enabled: document.getElementById("bkAutoStart").checked
  }});
  if (res.ok && res.project) {{
    location.href = "/books?id=" + res.project.id;
  }} else {{
    document.getElementById("bkCreateMsg").textContent = res.error || "Failed to create project.";
  }}
}}

async function toggleBookAuto(id, on) {{
  const res = await postJson("/api/books/" + id + "/autopilot", {{ enabled: Boolean(on) }});
  if (res.ok) location.reload();
}}

async function stepBookNow(id) {{
  document.getElementById("bkStatusMsg").textContent = "Running next writing milestone with local AI…";
  const res = await postJson("/api/books/" + id + "/step", {{}});
  if (res.ok) {{
    document.getElementById("bkStatusMsg").textContent = "Step completed (" + res.action + "). Reloading…";
    setTimeout(() => location.reload(), 600);
  }} else {{
    document.getElementById("bkStatusMsg").textContent = res.error || "Step failed.";
  }}
}}

async function deleteBook(id) {{
  const r = await fetch("/api/books/" + id, {{ method: "DELETE" }});
  if (r.ok) location.href = "/books";
}}
</script>
"""
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>AFK Book Writer · El Grande</title>'
        f'<style>{EL_GRANDE_CSS}</style></head><body>'
        + shell_open(
            "books",
            "AFK Book Writer",
            "Queue a book, turn on Autopilot, and let local AI outline, write chapter-by-chapter with continuity memory, polish &amp; export while you eat or sleep.",
        )
        + body
        + shell_close()
        + "</body></html>"
    )


@bp.route("/books")
def books_page():
    raw_id = request.args.get("id", "").strip()
    sel = int(raw_id) if raw_id.isdigit() else None
    return Response(_render_books_page(sel), mimetype="text/html; charset=utf-8")


@bp.route("/api/studio/llm-status")
def studio_llm_status_api():
    return jsonify({"ok": True, **llm_bridge.llm_status()})


@bp.route("/api/books", methods=["GET", "POST"])
def books_collection_api():
    if request.method == "GET":
        with book_engine.connect() as conn:
            return jsonify({"ok": True, "projects": book_engine.list_projects(conn)})
    data = request.get_json(force=True, silent=True) or {}
    try:
        with book_engine.connect() as conn:
            proj = book_engine.create_project(
                conn,
                title=str(data.get("title") or ""),
                subtitle=str(data.get("subtitle") or ""),
                author=str(data.get("author") or "Isaiz Tomey"),
                genre=str(data.get("genre") or "Non-Fiction"),
                premise=str(data.get("premise") or ""),
                style_notes=str(data.get("style_notes") or ""),
                model_name=str(data.get("model_name") or ""),
                target_chapters=int(data.get("target_chapters") or 10),
                words_per_chapter=int(data.get("words_per_chapter") or 1800),
                auto_revise=bool(data.get("auto_revise", True)),
                autopilot_enabled=bool(data.get("autopilot_enabled", False)),
            )
        if proj.get("autopilot_enabled"):
            book_engine.start_book_autopilot_thread()
        return jsonify({"ok": True, "project": proj})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@bp.route("/api/books/<int:project_id>", methods=["GET", "DELETE"])
def book_detail_api(project_id: int):
    with book_engine.connect() as conn:
        if request.method == "DELETE":
            ok = book_engine.delete_project(conn, project_id)
            return jsonify({"ok": ok}), (200 if ok else 404)
        proj = book_engine.get_project(conn, project_id)
        if not proj:
            return jsonify({"ok": False, "error": "Book not found."}), 404
        return jsonify({"ok": True, "project": proj})


@bp.route("/api/books/<int:project_id>/autopilot", methods=["POST"])
def book_autopilot_api(project_id: int):
    data = request.get_json(force=True, silent=True) or {}
    enabled = bool(data.get("enabled", True))
    with book_engine.connect() as conn:
        proj = book_engine.set_autopilot(conn, project_id, enabled)
    if not proj:
        return jsonify({"ok": False, "error": "Book not found."}), 404
    if enabled:
        book_engine.start_book_autopilot_thread()
    return jsonify({"ok": True, "project": proj})


@bp.route("/api/books/<int:project_id>/step", methods=["POST"])
def book_step_api(project_id: int):
    with book_engine.connect() as conn:
        res = book_engine.advance_book_step(conn, project_id)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.route("/api/books/<int:project_id>/export.md")
def book_export_md(project_id: int):
    with book_engine.connect() as conn:
        proj = book_engine.get_project(conn, project_id)
    if not proj:
        return jsonify({"ok": False, "error": "Book not found."}), 404
    md = book_engine.compile_manuscript_markdown(proj)
    return Response(
        md,
        mimetype="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{proj["slug"]}.md"'},
    )


@bp.route("/api/books/<int:project_id>/export.html")
def book_export_html(project_id: int):
    with book_engine.connect() as conn:
        proj = book_engine.get_project(conn, project_id)
    if not proj:
        return jsonify({"ok": False, "error": "Book not found."}), 404
    doc = book_engine.compile_manuscript_html(proj)
    return Response(
        doc,
        mimetype="text/html; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{proj["slug"]}.html"'},
    )
