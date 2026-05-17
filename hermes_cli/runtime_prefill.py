from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)
_hermes_home = get_hermes_home()
_RUNTIME_PREFILL_CACHE: dict[Tuple[str, str, str, str, str], tuple[float, List[Dict[str, Any]]]] = {}
_RUNTIME_PREFILL_LOCK = threading.RLock()


def _resolve_config_prefill_path(cfg: Dict[str, Any] | None) -> str:
    cfg = cfg or {}
    env_path = os.getenv("HERMES_PREFILL_MESSAGES_FILE", "").strip()
    if env_path:
        return env_path
    if isinstance(cfg.get("prefill_messages_file"), str) and cfg.get("prefill_messages_file", "").strip():
        return str(cfg.get("prefill_messages_file", "")).strip()
    agent_cfg = cfg.get("agent", {}) if isinstance(cfg.get("agent"), dict) else {}
    return str(agent_cfg.get("prefill_messages_file", "") or "").strip()


def _resolve_path(path_value: str) -> Path:
    path = Path(path_value).expanduser()
    if not path.is_absolute():
        path = _hermes_home / path
    return path


def _load_json_payload(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _pack_to_prefill_messages(
    payload: Dict[str, Any],
    *,
    task_text: str,
    runtime_enrichment: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    digest_raw = payload.get("generated_digest")
    digest: Dict[str, Any] = digest_raw if isinstance(digest_raw, dict) else {}
    selected_raw = payload.get("selected_operational_memory")
    selected_memory: List[Any] = selected_raw if isinstance(selected_raw, list) else []
    wiki_raw = payload.get("wiki_support")
    wiki_support: List[Any] = wiki_raw if isinstance(wiki_raw, list) else []
    questions_raw = payload.get("open_questions")
    open_questions: List[Any] = questions_raw if isinstance(questions_raw, list) else []

    lines: List[str] = [
        "Task-sensitive startup memory context for Mina.",
        f"Task text: {task_text or 'unknown'}",
        "Use this as a compact working frame, but prefer task-specific evidence when it conflicts.",
        "Read-model ordering: generated digest first, selected operational memory second, wiki support third.",
    ]

    thesis = str(digest.get("thesis") or "").strip()
    if thesis:
        lines.append("## Generated digest")
        lines.append(f"- Thesis: {thesis}")
    claims_raw = digest.get("claims")
    claims: List[Any] = claims_raw if isinstance(claims_raw, list) else []
    for claim in claims[:6]:
        text = str(claim).strip()
        if text:
            lines.append(f"- Claim: {text}")
    mode = str(digest.get("mode") or "").strip()
    if mode:
        lines.append(f"- Mode: {mode}")

    if selected_memory:
        lines.append("## Selected operational memory")
        for item in selected_memory[:8]:
            if isinstance(item, dict):
                title = str(item.get("title") or item.get("name") or item.get("id") or "untitled").strip()
                content = str(item.get("content") or item.get("snippet") or "").strip()
                project = str(item.get("project") or "").strip()
                line = f"- {title}"
                if project:
                    line += f" [{project}]"
                if content:
                    line += f": {content[:220]}"
                lines.append(line)
            else:
                text = str(item).strip()
                if text:
                    lines.append(f"- {text[:240]}")

    if wiki_support:
        lines.append("## Wiki support")
        for item in wiki_support[:5]:
            if isinstance(item, dict):
                title = str(item.get("title") or item.get("file") or "wiki").strip()
                snippet = str(item.get("snippet") or item.get("content") or "").strip()
                line = f"- {title}"
                if snippet:
                    line += f": {snippet[:220]}"
                lines.append(line)
            else:
                text = str(item).strip()
                if text:
                    lines.append(f"- {text[:240]}")

    if open_questions:
        lines.append("## Open questions")
        for item in open_questions[:5]:
            text = str(item).strip()
            if text:
                lines.append(f"- {text}")

    if isinstance(runtime_enrichment, dict) and runtime_enrichment:
        lane = str(runtime_enrichment.get("lane") or "").strip()
        active_taste_axes = runtime_enrichment.get("active_taste_axes") or []
        policy_capsules = runtime_enrichment.get("policy_capsules") or []
        option_policy = runtime_enrichment.get("option_policy") or {}

        lines.append("## Runtime enrichment")
        if lane:
            lines.append(f"- Lane: {lane}")
        if isinstance(active_taste_axes, list):
            selected_axes = [str(item).strip() for item in active_taste_axes if str(item).strip()][:5]
            if selected_axes:
                lines.append(f"- Taste axes: {', '.join(selected_axes)}")
        if isinstance(policy_capsules, list):
            selected_capsules = [str(item).strip() for item in policy_capsules if str(item).strip()][:3]
            if selected_capsules:
                lines.append(f"- Policy capsules: {', '.join(selected_capsules)}")
        if isinstance(option_policy, dict) and option_policy:
            policy_parts = []
            if "rerank_before_filter" in option_policy:
                policy_parts.append(f"rerank_before_filter={bool(option_policy.get('rerank_before_filter'))}")
            if "preserve_wildcard" in option_policy:
                policy_parts.append(f"preserve_wildcard={bool(option_policy.get('preserve_wildcard'))}")
            if policy_parts:
                lines.append(f"- Option policy: {', '.join(policy_parts)}")

    user_content = "\n".join(lines)
    mode_note = f"{mode} startup pack" if mode else "startup pack"
    assistant_content = (
        "Understood. I will use the generated digest first, then selected operational memory, "
        f"then wiki support from this {mode_note}, and I will defer to live evidence if it conflicts."
    )
    return [
        {"role": "user", "content": user_content},
        {"role": "assistant", "content": assistant_content},
    ]


def _coerce_prefill_messages(
    payload: Any,
    *,
    task_text: str,
    source_path: Path,
    runtime_enrichment: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return _pack_to_prefill_messages(payload, task_text=task_text, runtime_enrichment=runtime_enrichment)
    raise ValueError(f"Prefill payload at {source_path} must be a JSON array or object")


def load_prefill_messages_from_path(
    path_value: str,
    *,
    task_text: str = "",
    runtime_enrichment: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    if not path_value:
        return []
    path = _resolve_path(path_value)
    if not path.exists():
        logger.warning("Prefill messages file not found: %s", path)
        return []
    try:
        payload = _load_json_payload(path)
        return _coerce_prefill_messages(
            payload,
            task_text=task_text,
            source_path=path,
            runtime_enrichment=runtime_enrichment,
        )
    except Exception as exc:
        logger.warning("Failed to load prefill messages from %s: %s", path, exc)
        return []


def _build_selector_argv(selector_command: str, *, task_text: str, dynamic_output: Path) -> list[str]:
    argv = shlex.split(selector_command)
    joined = " ".join(argv)
    if any(flag in argv for flag in ("--task-text", "--task-hint")):
        return argv
    if "build-mina-dynamic-pack.py" in joined:
        return [*argv, "--task-text", task_text, "--output", str(dynamic_output)]
    if "mina_startup_pack_cli.py" in joined:
        inspection_path = dynamic_output.with_suffix(dynamic_output.suffix + ".inspection.json")
        return [
            *argv,
            "--task-hint",
            task_text,
            "--out-pack",
            str(dynamic_output),
            "--out-inspection",
            str(inspection_path),
        ]
    return argv


def _load_dynamic_prefill(
    cfg: Dict[str, Any],
    *,
    task_text: str,
    runtime_enrichment: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    runtime_cfg = cfg.get("runtime_prefill", {}) if isinstance(cfg.get("runtime_prefill"), dict) else {}
    selector_command = str(runtime_cfg.get("selector_command") or "").strip()
    dynamic_output_raw = str(runtime_cfg.get("dynamic_output") or "").strip()
    if not selector_command or not dynamic_output_raw or not str(task_text or "").strip():
        return []

    dynamic_output = _resolve_path(dynamic_output_raw)
    cache_ttl = int(runtime_cfg.get("cache_ttl_seconds") or 0)
    cache_key = (
        selector_command,
        str(dynamic_output),
        str(task_text).strip(),
        str(runtime_cfg.get("mode") or "dynamic_with_static_fallback"),
        json.dumps(runtime_enrichment or {}, ensure_ascii=False, sort_keys=True),
    )
    now_ts = time.time()
    if cache_ttl > 0:
        with _RUNTIME_PREFILL_LOCK:
            cached = _RUNTIME_PREFILL_CACHE.get(cache_key)
            if cached and (now_ts - cached[0]) < cache_ttl:
                return list(cached[1])

    argv = _build_selector_argv(selector_command, task_text=task_text, dynamic_output=dynamic_output)
    env = os.environ.copy()
    env.setdefault("HERMES_RUNTIME_PREFILL_TASK_TEXT", str(task_text))
    env.setdefault("HERMES_RUNTIME_PREFILL_OUTPUT", str(dynamic_output))
    timeout_seconds = int(runtime_cfg.get("timeout_seconds") or 8)

    try:
        dynamic_output.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
        )
        if result.returncode != 0:
            logger.warning(
                "Runtime prefill selector failed (%s): %s",
                result.returncode,
                (result.stderr or result.stdout or "").strip(),
            )
            return []
    except Exception as exc:
        logger.warning("Runtime prefill selector execution failed: %s", exc)
        return []

    if not dynamic_output.exists():
        logger.warning("Runtime prefill selector did not create output: %s", dynamic_output)
        return []

    try:
        payload = _load_json_payload(dynamic_output)
        messages = _coerce_prefill_messages(
            payload,
            task_text=task_text,
            source_path=dynamic_output,
            runtime_enrichment=runtime_enrichment,
        )
    except Exception as exc:
        logger.warning("Failed to parse runtime prefill output %s: %s", dynamic_output, exc)
        return []

    if cache_ttl > 0:
        with _RUNTIME_PREFILL_LOCK:
            _RUNTIME_PREFILL_CACHE[cache_key] = (now_ts, list(messages))
    return messages


def resolve_runtime_prefill_messages(
    cfg: Dict[str, Any] | None,
    *,
    task_text: str = "",
    runtime_enrichment: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    cfg = cfg or {}
    static_path = _resolve_config_prefill_path(cfg)
    runtime_cfg = cfg.get("runtime_prefill", {}) if isinstance(cfg.get("runtime_prefill"), dict) else {}
    if not runtime_cfg.get("enabled"):
        return load_prefill_messages_from_path(static_path, task_text=task_text, runtime_enrichment=runtime_enrichment)

    mode = str(runtime_cfg.get("mode") or "dynamic_with_static_fallback").strip().lower()
    if mode in {"static", "static_only", "disabled"}:
        return load_prefill_messages_from_path(static_path, task_text=task_text, runtime_enrichment=runtime_enrichment)

    dynamic_messages = _load_dynamic_prefill(cfg, task_text=task_text, runtime_enrichment=runtime_enrichment)
    if dynamic_messages:
        return dynamic_messages

    if mode == "dynamic_only":
        return []
    return load_prefill_messages_from_path(static_path, task_text=task_text, runtime_enrichment=runtime_enrichment)
