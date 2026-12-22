"""Local IKE sovereign runtime discovery, health checks, and bridge launcher for ZAYA-IKE.

Starts and monitors IKE's Ollama/OpenAI-compatible bridge (`ancestor.zaya_bridge`)
on loopback `127.0.0.1:11435` so ZAYA-IKE's stage-gated controller and Studio tools
run directly on a local `.ike` binary with zero external cloud or Ollama dependency.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import urllib.request


DEFAULT_IKE_HOST = "127.0.0.1"
DEFAULT_IKE_PORT = 11435
DEFAULT_IKE_MODEL_TAG = "ike-sovereign:latest"


def ike_base_url() -> str:
    raw = str(os.getenv("IKE_URL") or "").strip()
    if raw:
        return raw.rstrip("/")
    host = os.getenv("IKE_BRIDGE_HOST", DEFAULT_IKE_HOST).strip() or DEFAULT_IKE_HOST
    port = os.getenv("IKE_BRIDGE_PORT", str(DEFAULT_IKE_PORT)).strip() or str(DEFAULT_IKE_PORT)
    return f"http://{host}:{port}"


def discover_ike_repo() -> Path | None:
    """Find a local checkout of TomeyGeneralCompany/IKE if `ancestor` is not pip-installed."""
    env_repo = str(os.getenv("IKE_REPO_PATH") or "").strip()
    here = Path(__file__).resolve()
    candidates = [
        Path(env_repo).expanduser() if env_repo else None,
        here.parents[3] / "IKE",
        Path.home() / "IKE",
        Path.home() / "Applications" / "IKE",
        Path("/opt/ike"),
    ]
    for cand in candidates:
        if cand is not None and (cand / "ancestor" / "zaya_bridge.py").is_file():
            return cand.resolve()
    return None


def discover_ike_model() -> Path | None:
    """Locate a local 4-bit `.gguf` (preferred for CPU speed) or `.ike` sovereign binary."""
    env_gguf = str(os.getenv("IKE_GGUF_PATH") or "").strip()
    env_model = str(os.getenv("IKE_MODEL_PATH") or "").strip()
    here = Path(__file__).resolve()
    candidates = [
        Path(env_gguf).expanduser() if env_gguf else None,
        Path(env_model).expanduser() if env_model else None,
        Path.home() / ".ike" / "ike-sovereign-q4_k_m.gguf",
        Path.home() / ".ike" / "ike-sovereign-q4_0.gguf",
        Path.home() / ".ike" / "ike-sovereign.gguf",
        Path.home() / ".ike" / "ike-sovereign.ike",
        Path.home() / ".local" / "share" / "el-grande" / "models" / "ike-sovereign-q4_k_m.gguf",
        Path.home() / ".local" / "share" / "el-grande" / "models" / "ike-sovereign.ike",
        Path.home() / "IKE" / "ike-sovereign-q4_k_m.gguf",
        Path.home() / "IKE" / "ike-sovereign.ike",
        here.parents[3] / "IKE" / "ike-sovereign.ike",
    ]
    for cand in candidates:
        if cand is not None and cand.is_file():
            return cand.resolve()
    return None


def _http_get_json(url: str, *, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read(65536).decode("utf-8", "replace"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def ike_status(*, timeout: float = 2.0) -> dict[str, Any]:
    """Return live status of the local IKE ZAYA bridge."""
    base = ike_base_url()
    ver = _http_get_json(base + "/api/version", timeout=timeout)
    tags = _http_get_json(base + "/api/tags", timeout=timeout) if ver else None
    models = [
        str(m.get("name") or "")
        for m in (tags.get("models") or [])
        if isinstance(m, dict) and m.get("name")
    ] if isinstance(tags, dict) else []
    model_path = discover_ike_model()
    repo_path = discover_ike_repo()
    return {
        "running": bool(ver is not None and models),
        "engine": (ver or {}).get("engine", "ike-sovereign"),
        "version": (ver or {}).get("version", ""),
        "url": base,
        "chat_endpoint": base + "/api/chat",
        "models": models,
        "model_path": str(model_path) if model_path else "",
        "repo_path": str(repo_path) if repo_path else "",
    }


def build_bridge_command(
    *,
    model_path: str | Path | None = None,
    host: str = DEFAULT_IKE_HOST,
    port: int = DEFAULT_IKE_PORT,
    int8: bool = True,
    max_seq_len: int = 4096,
    threads: int | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build the subprocess command and environment to launch `ancestor.zaya_bridge`."""
    resolved_model = Path(model_path).expanduser().resolve() if model_path else discover_ike_model()
    if resolved_model is None or not resolved_model.is_file():
        raise FileNotFoundError(
            "No .ike model binary found. Set IKE_MODEL_PATH=/path/to/ike-sovereign.ike "
            "or place it at ~/.ike/ike-sovereign.ike."
        )
    env = dict(os.environ)
    repo = discover_ike_repo()
    if repo is not None:
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{repo}{os.pathsep}{existing_pp}" if existing_pp else str(repo)
    resolved_threads = int(os.getenv("IKE_CPU_THREADS", "0")) if threads is None else int(threads)
    if resolved_threads > 0:
        env["OMP_NUM_THREADS"] = str(resolved_threads)
        env["MKL_NUM_THREADS"] = str(resolved_threads)
    cmd = [
        sys.executable,
        "-m",
        "ancestor.zaya_bridge",
        "--model",
        str(resolved_model),
        "--host",
        host,
        "--port",
        str(int(port)),
        "--max-seq-len",
        str(int(max_seq_len)),
        "--threads",
        str(resolved_threads),
    ]
    is_gguf = resolved_model.suffix.lower() == ".gguf"
    if int8 and not is_gguf:
        cmd.append("--int8")
    control_vec = str(os.getenv("IKE_CONTROL_VECTOR") or "").strip()
    if is_gguf and control_vec:
        cmd.extend(["--control-vector", str(Path(control_vec).expanduser().resolve())])
    knn_store = str(os.getenv("IKE_KNN_STORE") or "").strip()
    if (not is_gguf) and knn_store:
        cmd.extend(["--knn-store", str(Path(knn_store).expanduser().resolve())])
    kb_db = str(os.getenv("IKE_KNOWLEDGE_DB") or "").strip()
    if kb_db:
        cmd.extend(["--knowledge-db", str(Path(kb_db).expanduser().resolve())])
    return cmd, env


def ensure_ike_bridge_running(
    *,
    model_path: str | Path | None = None,
    wait_seconds: float = 15.0,
) -> dict[str, Any]:
    """Start the local IKE bridge in the background if it is not already healthy."""
    st = ike_status(timeout=1.5)
    if st["running"]:
        return st
    port = int(os.getenv("IKE_BRIDGE_PORT", str(DEFAULT_IKE_PORT)))
    host = os.getenv("IKE_BRIDGE_HOST", DEFAULT_IKE_HOST).strip() or DEFAULT_IKE_HOST
    int8 = str(os.getenv("IKE_INT8", "1")).strip().lower() not in ("0", "false", "no")
    cmd, env = build_bridge_command(model_path=model_path, host=host, port=port, int8=int8)
    subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + max(1.0, float(wait_seconds))
    while time.monotonic() < deadline:
        st = ike_status(timeout=1.0)
        if st["running"]:
            return st
        time.sleep(0.5)
    return ike_status(timeout=1.0)


def main() -> int:
    port = int(os.getenv("IKE_BRIDGE_PORT", str(DEFAULT_IKE_PORT)))
    host = os.getenv("IKE_BRIDGE_HOST", DEFAULT_IKE_HOST).strip() or DEFAULT_IKE_HOST
    int8 = str(os.getenv("IKE_INT8", "1")).strip().lower() not in ("0", "false", "no")
    max_seq = int(os.getenv("EL_GRANDE_QWEN_NUM_CTX", "4096"))
    cmd, env = build_bridge_command(host=host, port=port, int8=int8, max_seq_len=max_seq)
    os.execvpe(cmd[0], cmd, env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
