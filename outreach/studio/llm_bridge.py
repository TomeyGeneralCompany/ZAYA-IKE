"""Unified local LLM bridge for Personal El Grande's AFK Book Writer & Integrated Coder.

Priority order (100% local-first, zero external cloud dependency):
1. El Grande Qwen Controller (when EL_GRANDE_CONTROLLER_TOKEN is configured)
2. Direct local Ollama server (OLLAMA_URL, default http://127.0.0.1:11434)
3. OpenAI-compatible local inference server (LOCAL_LLM_URL, e.g. llama-server :8080)
"""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


class LocalLLMError(RuntimeError):
    """Raised when no local LLM backend can fulfill a generation request."""


def _validate_local_url(url: str) -> str:
    parsed = urllib.parse.urlsplit((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LocalLLMError(f"Invalid local LLM URL: {url!r}")
    host = parsed.hostname.lower()
    if host not in ("localhost", "127.0.0.1", "::1", "host.docker.internal"):
        try:
            addrs = [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, parsed.port or 80)]
        except OSError as exc:
            raise LocalLLMError(f"Cannot resolve local LLM host {host!r}") from exc
        if not addrs or any(not (a.is_loopback or a.is_private) for a in addrs):
            raise LocalLLMError("Studio LLM URL must point to localhost or a private LAN host.")
    return url.rstrip("/")


def _http_json(url: str, payload: dict[str, Any] | None = None, *, timeout: float = 300.0) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise LocalLLMError(f"HTTP {exc.code} from {url}: {body}") from exc
    except Exception as exc:
        raise LocalLLMError(f"Request to {url} failed: {exc}") from exc


def _ike_url() -> str:
    return _validate_local_url(os.environ.get("IKE_URL") or "http://127.0.0.1:11435")


def list_ike_models(*, timeout: float = 2.0) -> list[str]:
    try:
        data = _http_json(_ike_url() + "/api/tags", timeout=timeout)
    except LocalLLMError:
        return []
    models = data.get("models") or []
    return [str(m.get("name") or "").strip() for m in models if isinstance(m, dict) and m.get("name")]


def _ollama_url() -> str:
    return _validate_local_url(os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434")


def list_ollama_models(*, timeout: float = 3.0) -> list[str]:
    try:
        data = _http_json(_ollama_url() + "/api/tags", timeout=timeout)
    except LocalLLMError:
        return []
    models = data.get("models") or []
    return [str(m.get("name") or "").strip() for m in models if isinstance(m, dict) and m.get("name")]


def pick_ollama_model(*, task: str = "book", preferred: str = "") -> str:
    if preferred.strip():
        return preferred.strip()
    env_key = "EL_GRANDE_CODER_MODEL" if task == "code" else "EL_GRANDE_BOOK_MODEL"
    env_model = str(os.environ.get(env_key) or os.environ.get("OLLAMA_MODEL") or os.environ.get("QWEN_MODEL") or "").strip()
    if env_model:
        return env_model
    installed = list_ollama_models()
    if installed:
        if task == "code":
            for pref in ("qwen2.5-coder", "qwen3-coder", "deepseek-coder", "codellama", "qwen2.5", "qwen3"):
                for m in installed:
                    if pref in m.lower():
                        return m
        else:
            for pref in ("qwen2.5", "qwen3", "llama3", "mistral", "gemma"):
                for m in installed:
                    if pref in m.lower() and "coder" not in m.lower():
                        return m
        return installed[0]
    return "qwen2.5-coder:7b" if task == "code" else "qwen2.5:7b"


def llm_status() -> dict[str, Any]:
    """Inspect active local LLM backends for the Book Writer & Coder status banners."""
    ike_models = list_ike_models(timeout=1.5)
    controller_ready = len(str(os.environ.get("EL_GRANDE_CONTROLLER_TOKEN") or "").strip()) >= 32
    ollama_models = list_ollama_models(timeout=1.5)
    local_openai_url = str(os.environ.get("LOCAL_LLM_URL") or "").strip()
    active_backend = "none"
    if ike_models:
        active_backend = "ike"
    elif controller_ready:
        active_backend = "el_grande_controller"
    elif ollama_models:
        active_backend = "ollama"
    elif local_openai_url:
        active_backend = "local_openai"
    return {
        "ready": active_backend != "none",
        "active_backend": active_backend,
        "ike_url": os.environ.get("IKE_URL") or "http://127.0.0.1:11435",
        "ike_models": ike_models,
        "controller_configured": controller_ready,
        "ollama_url": os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434",
        "ollama_models": ollama_models,
        "book_model": ike_models[0] if ike_models else pick_ollama_model(task="book"),
        "coder_model": ike_models[0] if ike_models else pick_ollama_model(task="code"),
        "local_openai_url": local_openai_url,
    }


def extract_json_object(text: str) -> dict[str, Any]:
    """Resiliently parse a JSON object out of LLM prose / fenced markdown."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise LocalLLMError("LLM returned empty response when JSON was expected.")
    # Direct parse
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    # Fenced ```json ... ```
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL | re.IGNORECASE)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    # First outermost { ... }
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(cleaned[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    raise LocalLLMError(f"Could not parse JSON object from LLM output: {cleaned[:260]}")


def _call_controller_json(
    system: str,
    user: str,
    *,
    max_tokens: int,
    temperature: float,
    label: str,
    timeout: float,
) -> dict[str, Any] | None:
    token = str(os.environ.get("EL_GRANDE_CONTROLLER_TOKEN") or "").strip()
    if len(token) < 32:
        return None
    here = Path(__file__).resolve()
    for cand in (
        here.parents[3] / "integrations" / "all_by_devoll",
        here.parents[2] / "integrations" / "all_by_devoll",
        Path("/opt/el-grande/integrations/all_by_devoll"),
    ):
        if (cand / "controller_client.py").is_file() and str(cand) not in sys.path:
            sys.path.insert(0, str(cand))
            break
    try:
        from controller_client import run_qwen_json
        return run_qwen_json(
            service="studio",
            operation=label,
            system=system,
            user=user,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=timeout,
        )
    except Exception:
        return None


def generate_text(
    *,
    system: str,
    user: str,
    task: str = "book",
    model: str = "",
    temperature: float = 0.65,
    max_tokens: int = 3200,
    timeout: float = 600.0,
    expect_json: bool = False,
) -> str:
    """Call local Ollama (or OpenAI-compatible local server / El Grande controller) to generate text."""
    # 0. Primary ZAYA-IKE backend: local IKE sovereign bridge (127.0.0.1:11435)
    ike_models = list_ike_models(timeout=1.5)
    if ike_models:
        ike_model = model.strip() or ike_models[0]
        ike_payload: dict[str, Any] = {
            "model": ike_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {
                "temperature": float(temperature),
                "num_predict": int(min(max_tokens, 2048)),
            },
        }
        if expect_json:
            ike_payload["format"] = "json"
        try:
            data = _http_json(_ike_url() + "/api/chat", ike_payload, timeout=timeout)
            msg = data.get("message") or {}
            content = str(msg.get("content") or data.get("response") or "").strip()
            if content:
                return content
        except LocalLLMError:
            pass

    # 1. Direct local Ollama (fallback if IKE bridge is offline)
    ollama_models = list_ollama_models(timeout=2.0)
    chosen_model = pick_ollama_model(task=task, preferred=model)
    if ollama_models or str(os.environ.get("OLLAMA_URL") or "").strip():
        payload: dict[str, Any] = {
            "model": chosen_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "options": {
                "temperature": float(temperature),
                "num_predict": int(max_tokens),
            },
        }
        if expect_json:
            payload["format"] = "json"
        try:
            data = _http_json(_ollama_url() + "/api/chat", payload, timeout=timeout)
            msg = data.get("message") or {}
            content = str(msg.get("content") or data.get("response") or "").strip()
            if content:
                return content
        except LocalLLMError:
            if not str(os.environ.get("LOCAL_LLM_URL") or "").strip() and len(str(os.environ.get("EL_GRANDE_CONTROLLER_TOKEN") or "").strip()) < 32:
                raise

    # 2. Local OpenAI-compatible server (e.g. llama-server)
    openai_url = str(os.environ.get("LOCAL_LLM_URL") or "").strip()
    if openai_url:
        base = _validate_local_url(openai_url)
        endpoint = base if base.endswith("/v1/chat/completions") else base + "/v1/chat/completions"
        payload = {
            "model": chosen_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
        }
        data = _http_json(endpoint, payload, timeout=timeout)
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            content = str(((choices[0].get("message") or {}).get("content")) or "").strip()
            if content:
                return content

    # 3. Fallback to El Grande Qwen controller JSON channel
    ctrl = _call_controller_json(
        system,
        user if expect_json else (user + '\n\nReturn ONLY JSON: {"text": "..."}'),
        max_tokens=max_tokens,
        temperature=temperature,
        label=f"studio_{task}",
        timeout=timeout,
    )
    if isinstance(ctrl, dict):
        if expect_json:
            return json.dumps(ctrl, ensure_ascii=False)
        if "text" in ctrl:
            return str(ctrl["text"]).strip()
        return json.dumps(ctrl, ensure_ascii=False)

    raise LocalLLMError(
        "No local LLM responded. Start Ollama (http://127.0.0.1:11434), configure LOCAL_LLM_URL, "
        "or start the El Grande Qwen controller."
    )


def generate_json(
    *,
    system: str,
    user: str,
    task: str = "book",
    model: str = "",
    temperature: float = 0.2,
    max_tokens: int = 3200,
    timeout: float = 600.0,
) -> dict[str, Any]:
    raw = generate_text(
        system=system,
        user=user,
        task=task,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        expect_json=True,
    )
    return extract_json_object(raw)
