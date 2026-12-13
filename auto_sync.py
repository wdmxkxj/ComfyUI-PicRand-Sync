"""Non-invasive ComfyUI execution hooks for automatic PicRand prompt synchronization."""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict, deque
from typing import Any

import folder_paths

from .config import load_config
from .picrand_db import upsert_image_metadata
from .prompt_extractor import extract_positive_prompt

_MAX_PROMPT_CACHE = 64
_MAX_HISTORY_LOG = 50

_state_lock = threading.RLock()
_prompt_inputs: OrderedDict[str, dict[str, dict[str, str]]] = OrderedDict()
_prompt_start_times: OrderedDict[str, float] = OrderedDict()
_last_node_inputs: dict[str, dict[str, str]] = {}
_handled_files: OrderedDict[str, set[str]] = OrderedDict()
_sync_history: deque[dict[str, Any]] = deque(maxlen=_MAX_HISTORY_LOG)
_hooks_installed = False

_PATH_INPUT_KEYS = ("path", "output_path", "save_path", "directory", "output_dir", "folder")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".avif"}
_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".gif"}


def _norm_path(path: str) -> str:
    return os.path.abspath(os.path.normpath(path)).lower()


def mark_file_handled(prompt_id: str | None, file_path: str) -> None:
    """Record a file already synced by PicRandSaveImage so auto_sync does not duplicate it."""
    if not file_path:
        return
    key = str(prompt_id or "__latest__")
    with _state_lock:
        bucket = _handled_files.get(key)
        if bucket is None:
            bucket = set()
            _handled_files[key] = bucket
            while len(_handled_files) > _MAX_PROMPT_CACHE:
                _handled_files.popitem(last=False)
        bucket.add(_norm_path(file_path))


def _is_file_handled(prompt_id: str | None, file_path: str) -> bool:
    norm = _norm_path(file_path)
    with _state_lock:
        if prompt_id and prompt_id in _handled_files and norm in _handled_files[prompt_id]:
            return True
        if "__latest__" in _handled_files and norm in _handled_files["__latest__"]:
            return True
    return False


def record_sync_event(event: dict[str, Any]) -> None:
    entry = {"timestamp": time.strftime("%H:%M:%S"), **event}
    with _state_lock:
        _sync_history.appendleft(entry)


def get_sync_history() -> list[dict[str, Any]]:
    with _state_lock:
        return list(_sync_history)


def get_captured_inputs(prompt_id: str | None) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    with _state_lock:
        rt = {k: dict(v) for k, v in _prompt_inputs.get(str(prompt_id or ""), {}).items()}
        last = {k: dict(v) for k, v in _last_node_inputs.items()}
    return rt, last


def _capture_string_inputs(prompt_id: str | None, unique_id: str, input_data_all: dict[str, Any]) -> None:
    if not isinstance(input_data_all, dict):
        return
    captured: dict[str, str] = {}
    for key, values in input_data_all.items():
        if isinstance(values, (list, tuple)) and values:
            first = values[0]
            if isinstance(first, str) and first.strip():
                # Avoid storing huge base64 blobs
                if len(first) <= 100_000:
                    captured[key] = first
        elif isinstance(values, str) and values.strip() and len(values) <= 100_000:
            captured[key] = values
    if not captured:
        return
    uid = str(unique_id)
    with _state_lock:
        _last_node_inputs[uid] = dict(captured)
        if prompt_id:
            pid = str(prompt_id)
            if pid not in _prompt_start_times:
                _prompt_start_times[pid] = time.time()
                while len(_prompt_start_times) > _MAX_PROMPT_CACHE:
                    _prompt_start_times.popitem(last=False)
            bucket = _prompt_inputs.get(pid)
            if bucket is None:
                bucket = {}
                _prompt_inputs[pid] = bucket
                while len(_prompt_inputs) > _MAX_PROMPT_CACHE:
                    _prompt_inputs.popitem(last=False)
            bucket[uid] = dict(captured)


def _get_prompt_start_time(prompt_id: str | None) -> float:
    with _state_lock:
        if prompt_id and str(prompt_id) in _prompt_start_times:
            return _prompt_start_times[str(prompt_id)]
    return time.time() - 30.0


def _resolve_output_files(
    outputs: dict[str, Any],
    prompt_graph: dict[str, Any] | None = None,
    runtime_inputs: dict[str, dict[str, str]] | None = None,
    prompt_start_time: float | None = None,
    sync_videos: bool = False,
) -> list[tuple[str, str]]:
    """Return list of (node_id, absolute_file_path) for saved output media."""
    output_dir = folder_paths.get_output_directory()
    found: list[tuple[str, str]] = []
    seen_paths: set[str] = set()
    covered_nodes: set[str] = set()
    media_keys = ("images", "gifs", "videos") if sync_videos else ("images",)
    allowed_exts = (_IMAGE_EXTS | _VIDEO_EXTS) if sync_videos else _IMAGE_EXTS

    for node_id, node_out in (outputs or {}).items():
        if not isinstance(node_out, dict):
            continue
        for media_key in media_keys:
            items = node_out.get(media_key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("type", "output") != "output":
                    continue
                filename = str(item.get("filename") or "").strip()
                if not filename:
                    continue
                ext = os.path.splitext(filename)[1].lower()
                if ext and ext not in allowed_exts:
                    continue
                subfolder = str(item.get("subfolder") or "").strip()
                if subfolder and os.path.isabs(subfolder):
                    full_path = os.path.normpath(os.path.join(subfolder, filename))
                elif subfolder:
                    full_path = os.path.normpath(os.path.join(output_dir, subfolder, filename))
                else:
                    full_path = os.path.normpath(os.path.join(output_dir, filename))
                norm = _norm_path(full_path)
                if norm not in seen_paths and os.path.isfile(full_path):
                    seen_paths.add(norm)
                    found.append((str(node_id), full_path))
                    covered_nodes.add(str(node_id))

    # Fallback for custom saver nodes saving to arbitrary absolute directories
    # (e.g. show_preview=False or nodes that emit type="temp" preview copies)
    if isinstance(prompt_graph, dict) and prompt_start_time is not None:
        cutoff = prompt_start_time - 1.5
        rt = runtime_inputs or {}
        for nid, node in prompt_graph.items():
            if str(nid) in covered_nodes or not isinstance(node, dict):
                continue
            class_type = str(node.get("class_type") or "").lower()
            if "save" not in class_type or class_type == "picrandsaveimage":
                continue
            inputs = node.get("inputs") or {}
            captured = rt.get(str(nid)) or {}
            candidate_dirs: list[str] = []
            for key in _PATH_INPUT_KEYS:
                val = captured.get(key) or inputs.get(key)
                if isinstance(val, str) and val.strip():
                    raw_dir = val.strip()
                    abs_dir = os.path.normpath(raw_dir) if os.path.isabs(raw_dir) else os.path.normpath(os.path.join(output_dir, raw_dir))
                    if os.path.isdir(abs_dir) and abs_dir not in candidate_dirs:
                        candidate_dirs.append(abs_dir)
            for abs_dir in candidate_dirs:
                try:
                    with os.scandir(abs_dir) as it:
                        for entry in it:
                            if not entry.is_file():
                                continue
                            ext = os.path.splitext(entry.name)[1].lower()
                            if ext not in _IMAGE_EXTS:
                                continue
                            try:
                                if entry.stat().st_mtime < cutoff:
                                    continue
                            except OSError:
                                continue
                            full_path = os.path.normpath(entry.path)
                            norm = _norm_path(full_path)
                            if norm not in seen_paths:
                                seen_paths.add(norm)
                                found.append((str(nid), full_path))
                except OSError:
                    continue

    return found


def _process_completed_prompt(
    prompt_id: str,
    prompt_graph: dict[str, Any],
    outputs: dict[str, Any],
    runtime_inputs: dict[str, dict[str, str]],
    last_inputs: dict[str, dict[str, str]],
    prompt_start_time: float | None = None,
) -> None:
    try:
        cfg = load_config()
        if not cfg.get("auto_sync_enabled", True):
            return

        saved_files = _resolve_output_files(
            outputs,
            prompt_graph=prompt_graph,
            runtime_inputs=runtime_inputs,
            prompt_start_time=prompt_start_time,
            sync_videos=bool(cfg.get("sync_videos", False)),
        )
        if not saved_files:
            return

        overwrite = bool(cfg.get("overwrite_existing_description", False))
        fallback_png = bool(cfg.get("fallback_to_png_metadata", True))

        for node_id, file_path in saved_files:
            if _is_file_handled(prompt_id, file_path):
                continue

            positive_prompt = extract_positive_prompt(
                prompt_graph=prompt_graph,
                saver_node_id=node_id,
                runtime_inputs=runtime_inputs,
                last_inputs=last_inputs,
                file_path=file_path,
                fallback_to_png=fallback_png,
            )
            if not positive_prompt:
                continue

            res = upsert_image_metadata(
                file_path=file_path,
                description=positive_prompt,
                overwrite_description=overwrite,
            )
            if res.get("synced"):
                preview = positive_prompt[:80] + ("..." if len(positive_prompt) > 80 else "")
                print(f"[ComfyUI-PicRand-Sync] Auto-synced description -> {os.path.basename(file_path)}")
                record_sync_event(
                    {
                        "source": "auto_sync",
                        "status": "ok",
                        "mode": res.get("mode", "db"),
                        "file": os.path.basename(file_path),
                        "file_path": res.get("file_path", file_path),
                        "description_preview": preview,
                    }
                )
            elif res.get("reason") not in ("not_in_picrand_folder",):
                print(f"[ComfyUI-PicRand-Sync] Auto-sync skipped ({res.get('reason')}): {file_path}")
                record_sync_event(
                    {
                        "source": "auto_sync",
                        "status": "error",
                        "file": os.path.basename(file_path),
                        "file_path": file_path,
                        "error": str(res.get("reason") or "unknown"),
                    }
                )
    except Exception as exc:
        print(f"[ComfyUI-PicRand-Sync] Auto-sync background error: {exc}")


def install_hooks() -> None:
    """Install idempotent read-only hooks on execution.get_input_data and PromptQueue.task_done."""
    global _hooks_installed
    if _hooks_installed:
        return

    try:
        import execution
    except Exception as exc:
        print(f"[ComfyUI-PicRand-Sync] Could not import ComfyUI execution module: {exc}")
        return

    try:
        from comfy_execution.utils import current_prompt_id as _current_prompt_id_var
    except Exception:
        _current_prompt_id_var = getattr(execution, "current_prompt_id", None)

    # 1. Hook execution.get_input_data to capture dynamically evaluated prompt strings
    orig_get_input_data = getattr(execution, "get_input_data", None)
    if callable(orig_get_input_data) and not getattr(orig_get_input_data, "_picrand_hooked", False):
        def _wrapped_get_input_data(inputs, class_def, unique_id, *args, **kwargs):
            result = orig_get_input_data(inputs, class_def, unique_id, *args, **kwargs)
            try:
                if isinstance(result, tuple) and len(result) >= 1 and isinstance(result[0], dict):
                    pid = _current_prompt_id_var.get() if _current_prompt_id_var is not None else None
                    _capture_string_inputs(pid, str(unique_id), result[0])
            except Exception:
                pass
            return result

        _wrapped_get_input_data._picrand_hooked = True  # type: ignore[attr-defined]
        execution.get_input_data = _wrapped_get_input_data

    # 2. Hook PromptQueue.task_done to auto-sync saved outputs in PicRand-indexed folders
    pq_cls = getattr(execution, "PromptQueue", None)
    orig_task_done = getattr(pq_cls, "task_done", None) if pq_cls is not None else None
    if callable(orig_task_done) and not getattr(orig_task_done, "_picrand_hooked", False):
        def _wrapped_task_done(self, item_id, history_result, status, process_item=None):
            prompt_tuple = None
            try:
                with self.mutex:
                    prompt_tuple = self.currently_running.get(item_id)
            except Exception:
                pass

            res = orig_task_done(self, item_id, history_result, status, process_item=process_item)

            try:
                if prompt_tuple is not None and isinstance(history_result, dict):
                    prompt_id = str(prompt_tuple[1]) if len(prompt_tuple) > 1 else ""
                    prompt_graph = prompt_tuple[2] if len(prompt_tuple) > 2 and isinstance(prompt_tuple[2], dict) else {}
                    outputs = history_result.get("outputs") or {}
                    rt, last = get_captured_inputs(prompt_id)
                    start_ts = _get_prompt_start_time(prompt_id)
                    if outputs or prompt_graph:
                        worker = threading.Thread(
                            target=_process_completed_prompt,
                            args=(prompt_id, prompt_graph, outputs, rt, last, start_ts),
                            name="PicRandAutoSync",
                            daemon=True,
                        )
                        worker.start()
            except Exception as exc:
                print(f"[ComfyUI-PicRand-Sync] task_done hook error: {exc}")
            return res

        _wrapped_task_done._picrand_hooked = True  # type: ignore[attr-defined]
        pq_cls.task_done = _wrapped_task_done

    _hooks_installed = True
    print("[ComfyUI-PicRand-Sync] Execution hooks installed (auto-sync ready).")
