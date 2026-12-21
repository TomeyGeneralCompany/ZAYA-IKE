"""Flask Blueprint for Personal El Grande's AFK Integrated Coder."""
from __future__ import annotations

import html
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

from studio import coder as coder_engine, llm_bridge
from webui.theme import EL_GRANDE_CSS, shell_close, shell_open

bp = Blueprint("coder_ui", __name__)

_CODER_CSS = """
.cd-layout{display:grid;grid-template-columns:320px minmax(0,1fr);gap:16px;align-items:start}
@media(max-width:920px){.cd-layout{grid-template-columns:1fr}}
.cd-field label{display:block;font-size:11px;font-weight:800;letter-spacing:.04em;text-transform:uppercase;margin-bottom:4px}
.cd-field input,.cd-field select,.cd-field textarea{width:100%;box-sizing:border-box}
.cd-item{padding:12px;border-radius:8px;background:#009e9a;border:1px solid rgba(255,255,255,.45);margin-bottom:10px;display:block;text-decoration:none;color:#fff}
.cd-item.active{background:#000;border:2px solid #fff}
.cd-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
.cd-pill{display:inline-block;padding:3px 8px;border-radius:6px;font-size:11px;font-weight:800;background:#00736f;border:1px solid rgba(255,255,255,.45)}
.cd-task{background:#009e9a;border:1px solid rgba(255,255,255,.45);border-radius:8px;padding:12px;margin-bottom:10px}
.cd-pre{background:#00736f;border:1px solid rgba(255,255,255,.45);border-radius:8px;padding:10px;max-height:260px;overflow:auto;font:12px/1.45 ui-monospace,monospace;white-space:pre-wrap;word-break:break-word}
.cd-files{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.cd-files button{padding:5px 10px;font-size:12px;background:#00736f}
"""


def _render_coder_page(selected_id: int | None = None) -> str:
    status = llm_bridge.llm_status()
    with coder_engine.connect() as conn:
        projects = coder_engine.list_projects(conn)
        active = None
        if selected_id:
            active = coder_engine.get_project(conn, selected_id)
        if active is None and projects:
            active = coder_engine.get_project(conn, int(projects[0]["id"]))

    llm_badge = (
        f"Local Coder AI Ready ({html.escape(status['active_backend'])} · {html.escape(status['coder_model'])})"
        if status["ready"]
        else "Local AI Offline — start Ollama (qwen2.5-coder) or El Grande Qwen Controller"
    )

    proj_items = []
    for p in projects:
        is_act = active and int(active["id"]) == int(p["id"])
        auto_tag = " · AFK ON" if p["autopilot_enabled"] else ""
        proj_items.append(
            f'<a class="cd-item{" active" if is_act else ""}" href="/coder?id={int(p["id"])}">'
            f'<strong>{html.escape(p["name"])}</strong>'
            f'<div style="font-size:12px;opacity:.9;margin-top:3px">'
            f'{html.escape(p["project_type"])} · {p["done_tasks"]}/{p["total_tasks"]} done · {p["queued_tasks"]} queued</div>'
            f'<div style="font-size:11px;margin-top:4px"><span class="cd-pill">{html.escape(p["status"].upper())}{auto_tag}</span></div>'
            f'</a>'
        )
    sidebar_projects = "".join(proj_items) or '<p style="opacity:.85">No workspaces yet. Create a website or app project below.</p>'

    if active:
        pid = int(active["id"])
        auto_on = bool(active["autopilot_enabled"])
        tasks_html = []
        for t in active["tasks"]:
            files_changed = ", ".join(t.get("files_changed") or [])
            details_parts = []
            if t.get("plan_text"):
                details_parts.append(f'<div><strong>Plan:</strong> {html.escape(t["plan_text"])}</div>')
            if files_changed:
                details_parts.append(f'<div><strong>Files:</strong> {html.escape(files_changed)}</div>')
            if t.get("verify_output"):
                details_parts.append(f'<details style="margin-top:6px"><summary style="cursor:pointer">Verification Output</summary><pre class="cd-pre">{html.escape(t["verify_output"])}</pre></details>')
            if t.get("diff_summary"):
                details_parts.append(f'<details style="margin-top:6px"><summary style="cursor:pointer">Unified Diff</summary><pre class="cd-pre">{html.escape(t["diff_summary"])}</pre></details>')
            if t.get("last_error"):
                details_parts.append(f'<div style="margin-top:6px;font-weight:750">Error: {html.escape(t["last_error"])}</div>')
            tasks_html.append(
                f'<div class="cd-task">'
                f'<div style="display:flex;justify-content:space-between;gap:8px;align-items:center">'
                f'<strong>#{int(t["id"])} {html.escape(t["title"])}</strong>'
                f'<span class="cd-pill">{html.escape(t["status"].upper())} · att {int(t["attempts"])}/{int(t["max_attempts"])}</span>'
                f'</div>'
                f'<div style="font-size:13px;opacity:.92;margin:6px 0">{html.escape(t["spec"])}</div>'
                f'{"".join(details_parts)}'
                f'</div>'
            )

        file_buttons = "".join(
            f'<button type="button" onclick="viewFile({pid}, {repr(f)})">{html.escape(f)}</button>'
            for f in (active.get("files") or [])[:40]
        ) or '<span style="opacity:.8">Workspace is empty.</span>'

        log_lines = "\n".join(
            f"[{a['created_at']}] {a['level'].upper()}: {a['message']}" for a in active["activity"]
        ) or "Queue a task and flip AFK Autopilot ON."

        active_panel = f"""
        <section class="card">
          <h2>{html.escape(active['name'])}</h2>
          <p style="font-size:13px;opacity:.92">
            Workspace: <code>{html.escape(active['workspace_path'])}</code> ·
            Type: <strong>{html.escape(active['project_type'])}</strong>
            {(' · Verify: <code>' + html.escape(active['verify_cmd']) + '</code>') if active.get('verify_cmd') else ''}
          </p>
          <div class="cd-bar">
            <button type="button" onclick="toggleCoderAuto({pid}, {0 if auto_on else 1})">
              {'Pause AFK Coder (RUNNING)' if auto_on else 'Start AFK Overnight Coder'}
            </button>
            <button type="button" onclick="runNextTask({pid})">Execute Next Queued Task Now</button>
            <button type="button" onclick="deleteCoderProject({pid})">Remove Project</button>
          </div>
          <div id="cdRunMsg" style="font-weight:750;margin:6px 0"></div>

          <div style="margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,.35)">
            <h3>Queue a New Coding Task</h3>
            <div class="cd-field" style="margin-top:8px"><label>Task Title</label><input id="tTitle" placeholder="Build responsive landing page with pricing section"></div>
            <div class="cd-field" style="margin-top:8px"><label>Detailed Spec / Instructions</label><textarea id="tSpec" rows="3" placeholder="Describe exact pages, components, endpoints, behavior, or bug fixes to build while you eat or sleep…"></textarea></div>
            <div class="cd-bar">
              <button type="button" onclick="queueTask({pid})">Add Task to Queue</button>
            </div>
          </div>

          <h3 style="margin:14px 0 8px">Task Queue &amp; Completed Work ({len(active['tasks'])})</h3>
          {''.join(tasks_html) or '<p>No tasks queued yet. Add a feature or website build task above.</p>'}

          <h3 style="margin:14px 0 6px">Workspace Files ({len(active.get('files') or [])})</h3>
          <div class="cd-files">{file_buttons}</div>
          <pre id="fileViewer" class="cd-pre" style="display:none;margin-top:10px"></pre>

          <h3 style="margin:14px 0 6px">Coder Activity Log</h3>
          <pre class="cd-pre">{html.escape(log_lines)}</pre>
        </section>
        """
    else:
        active_panel = '<section class="card"><h2>Autonomous AFK Coder</h2><p>Create a website, web app, Python tool, or point El Grande at an existing local project directory. Queue your specs, turn on AFK Autopilot, and wake up to committed, verified code.</p></section>'

    body = f"""
<style>{_CODER_CSS}</style>
<div class="status-bar">{llm_badge}</div>

<div class="cd-layout">
  <div>
    <section class="card">
      <h2>Coder Workspaces</h2>
      {sidebar_projects}
    </section>

    <section class="card">
      <h2>New Website / App Workspace</h2>
      <div class="cd-field"><label>Project Name</label><input id="cpName" placeholder="Manistee Rentals Site"></div>
      <div class="cd-field" style="margin-top:8px">
        <label>Project Type</label>
        <select id="cpType">
          <option value="website">Website (HTML/CSS/JS)</option>
          <option value="webapp">Web App</option>
          <option value="python_app">Python App</option>
          <option value="api">Backend API</option>
          <option value="cli">CLI Tool</option>
          <option value="general">Existing Repo / General</option>
        </select>
      </div>
      <div class="cd-field" style="margin-top:8px"><label>Local Path (blank = managed workspace)</label><input id="cpPath" placeholder="Leave blank to auto-create"></div>
      <div class="cd-field" style="margin-top:8px"><label>Stack / Design Notes</label><textarea id="cpStack" rows="2" placeholder="Clean responsive design, zero frameworks, mobile-friendly…"></textarea></div>
      <div class="cd-field" style="margin-top:8px"><label>Verify / Test Command (optional)</label><input id="cpVerify" placeholder="python3 -m unittest"></div>
      <div class="cd-field" style="margin-top:8px"><label>Local Model (optional override)</label><input id="cpModel" placeholder="{html.escape(status['coder_model'])}"></div>
      <label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:13px;font-weight:700">
        <input type="checkbox" id="cpGit" checked> Auto git checkpoint commit after each task
      </label>
      <label style="display:flex;gap:8px;align-items:center;margin-top:6px;font-size:13px;font-weight:700">
        <input type="checkbox" id="cpAuto" checked> Enable AFK Autopilot immediately
      </label>
      <div class="cd-bar">
        <button type="button" onclick="createCoderProject()">Create Workspace</button>
      </div>
      <div id="cpMsg" style="font-weight:750"></div>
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

async function createCoderProject() {{
  const res = await postJson("/api/coder/projects", {{
    name: document.getElementById("cpName").value,
    project_type: document.getElementById("cpType").value,
    workspace_path: document.getElementById("cpPath").value,
    stack_notes: document.getElementById("cpStack").value,
    verify_cmd: document.getElementById("cpVerify").value,
    model_name: document.getElementById("cpModel").value,
    auto_git_commit: document.getElementById("cpGit").checked,
    autopilot_enabled: document.getElementById("cpAuto").checked
  }});
  if (res.ok && res.project) {{
    location.href = "/coder?id=" + res.project.id;
  }} else {{
    document.getElementById("cpMsg").textContent = res.error || "Could not create workspace.";
  }}
}}

async function queueTask(pid) {{
  const res = await postJson("/api/coder/projects/" + pid + "/tasks", {{
    title: document.getElementById("tTitle").value,
    spec: document.getElementById("tSpec").value
  }});
  if (res.ok) location.reload();
  else document.getElementById("cdRunMsg").textContent = res.error || "Could not queue task.";
}}

async function toggleCoderAuto(pid, on) {{
  const res = await postJson("/api/coder/projects/" + pid + "/autopilot", {{ enabled: Boolean(on) }});
  if (res.ok) location.reload();
}}

async function runNextTask(pid) {{
  document.getElementById("cdRunMsg").textContent = "Running next queued task with local AI…";
  const res = await postJson("/api/coder/projects/" + pid + "/step", {{}});
  if (res.ok) {{
    document.getElementById("cdRunMsg").textContent = "Task result: " + res.action + ". Reloading…";
    setTimeout(() => location.reload(), 600);
  }} else {{
    document.getElementById("cdRunMsg").textContent = res.error || "Task failed.";
  }}
}}

async function viewFile(pid, relPath) {{
  const r = await fetch("/api/coder/projects/" + pid + "/file?path=" + encodeURIComponent(relPath));
  const data = await r.json();
  const viewer = document.getElementById("fileViewer");
  viewer.style.display = "block";
  viewer.textContent = data.ok ? ("// " + relPath + "\\n" + data.content) : (data.error || "Could not read file");
}}

async function deleteCoderProject(pid) {{
  const r = await fetch("/api/coder/projects/" + pid, {{ method: "DELETE" }});
  if (r.ok) location.href = "/coder";
}}
</script>
"""
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>AFK Integrated Coder · El Grande</title>'
        f'<style>{EL_GRANDE_CSS}</style></head><body>'
        + shell_open(
            "coder",
            "AFK Integrated Coder",
            "Queue websites, apps, or fixes — local AI plans, edits files safely inside the workspace, runs verification &amp; commits git checkpoints while you eat or sleep.",
        )
        + body
        + shell_close()
        + "</body></html>"
    )


@bp.route("/coder")
def coder_page():
    raw_id = request.args.get("id", "").strip()
    sel = int(raw_id) if raw_id.isdigit() else None
    return Response(_render_coder_page(sel), mimetype="text/html; charset=utf-8")


@bp.route("/api/coder/projects", methods=["GET", "POST"])
def coder_projects_api():
    if request.method == "GET":
        with coder_engine.connect() as conn:
            return jsonify({"ok": True, "projects": coder_engine.list_projects(conn)})
    data = request.get_json(force=True, silent=True) or {}
    try:
        with coder_engine.connect() as conn:
            proj = coder_engine.create_project(
                conn,
                name=str(data.get("name") or ""),
                project_type=str(data.get("project_type") or "website"),
                workspace_path=str(data.get("workspace_path") or ""),
                stack_notes=str(data.get("stack_notes") or ""),
                verify_cmd=str(data.get("verify_cmd") or ""),
                model_name=str(data.get("model_name") or ""),
                auto_git_commit=bool(data.get("auto_git_commit", True)),
                autopilot_enabled=bool(data.get("autopilot_enabled", False)),
            )
        if proj.get("autopilot_enabled"):
            coder_engine.start_coder_autopilot_thread()
        return jsonify({"ok": True, "project": proj})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@bp.route("/api/coder/projects/<int:project_id>", methods=["GET", "DELETE"])
def coder_project_detail_api(project_id: int):
    with coder_engine.connect() as conn:
        if request.method == "DELETE":
            ok = coder_engine.delete_project(conn, project_id)
            return jsonify({"ok": ok}), (200 if ok else 404)
        proj = coder_engine.get_project(conn, project_id)
        if not proj:
            return jsonify({"ok": False, "error": "Workspace not found."}), 404
        return jsonify({"ok": True, "project": proj})


@bp.route("/api/coder/projects/<int:project_id>/tasks", methods=["POST"])
def coder_add_task_api(project_id: int):
    data = request.get_json(force=True, silent=True) or {}
    try:
        with coder_engine.connect() as conn:
            task = coder_engine.add_task(
                conn,
                project_id,
                title=str(data.get("title") or ""),
                spec=str(data.get("spec") or ""),
                priority=int(data.get("priority") or 50),
                max_attempts=int(data.get("max_attempts") or 3),
            )
        return jsonify({"ok": True, "task": task})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@bp.route("/api/coder/projects/<int:project_id>/autopilot", methods=["POST"])
def coder_autopilot_api(project_id: int):
    data = request.get_json(force=True, silent=True) or {}
    enabled = bool(data.get("enabled", True))
    with coder_engine.connect() as conn:
        proj = coder_engine.set_autopilot(conn, project_id, enabled)
    if not proj:
        return jsonify({"ok": False, "error": "Workspace not found."}), 404
    if enabled:
        coder_engine.start_coder_autopilot_thread()
    return jsonify({"ok": True, "project": proj})


@bp.route("/api/coder/projects/<int:project_id>/step", methods=["POST"])
def coder_step_api(project_id: int):
    with coder_engine.connect() as conn:
        res = coder_engine.execute_next_task(conn, project_id)
    return jsonify(res), (200 if res.get("ok") else 400)


@bp.route("/api/coder/projects/<int:project_id>/file")
def coder_file_api(project_id: int):
    rel_path = request.args.get("path", "").strip()
    with coder_engine.connect() as conn:
        proj = coder_engine.get_project(conn, project_id)
    if not proj:
        return jsonify({"ok": False, "error": "Workspace not found."}), 404
    try:
        content = coder_engine.read_workspace_file(Path(proj["workspace_path"]), rel_path)
        return jsonify({"ok": True, "path": rel_path, "content": content})
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
