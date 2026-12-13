"""Workflow-aware positive prompt extractor for ComfyUI graphs (MOSS, Anima, Qwen, Flux, SDXL, etc.)."""

from __future__ import annotations

import re
from collections import deque
from typing import Any

from PIL import Image

POSITIVE_TEXT_KEYS = (
    "positive",
    "positive_prompt",
    "text_positive",
    "prompt",
    "text",
    "text_g",
    "text_l",
    "clip_l",
    "t5xxl",
    "string",
    "value",
)

NEGATIVE_HINTS = (
    "negative",
    "neg_prompt",
    "neg",
    "反向",
    "负面",
)

ENCODER_CLASS_HINTS = (
    "cliptextencode",
    "textencode",
    "promptencode",
    "pclazytextencode",
    "conditioning",
)

STRING_BUILDER_HINTS = (
    "concat",
    "string",
    "text",
    "prompt",
    "clean",
    "weilin",
    "danbooru",
    "wildcard",
    "replace",
    "join",
    "format",
    "multiline",
    "primitive",
)

SAMPLER_INPUT_KEYS = (
    "positive",
    "conditioning",
    "guider",
)


def _is_link(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[0], (str, int)) and isinstance(value[1], int)


def _node_title(node: dict[str, Any]) -> str:
    meta = node.get("_meta")
    if isinstance(meta, dict):
        return str(meta.get("title") or "")
    return ""


def _looks_negative(text: str) -> bool:
    low = text.lower()
    return any(hint in low for hint in NEGATIVE_HINTS)


def _is_meaningful_prompt(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    s = value.strip()
    if not s:
        return False
    if s.lower() in ("unknown", "none", "null", "n/a"):
        return False
    return True


def _get_captured(
    node_id: str,
    runtime_inputs: dict[str, dict[str, str]],
    last_inputs: dict[str, dict[str, str]],
) -> dict[str, str]:
    merged: dict[str, str] = {}
    if node_id in last_inputs:
        merged.update(last_inputs[node_id])
    if node_id in runtime_inputs:
        merged.update(runtime_inputs[node_id])
    return merged


def _extract_from_encoder_node(
    node_id: str,
    prompt_graph: dict[str, Any],
    runtime_inputs: dict[str, dict[str, str]],
    last_inputs: dict[str, dict[str, str]],
) -> list[str]:
    node = prompt_graph.get(node_id)
    if not isinstance(node, dict):
        return []
    inputs = node.get("inputs") or {}
    captured = _get_captured(node_id, runtime_inputs, last_inputs)

    texts: list[str] = []
    # 1. Check runtime-evaluated inputs first (handles DanbooruTextConcat, PromptCleaningMaid, etc.)
    for key in POSITIVE_TEXT_KEYS:
        if key in ("negative", "negative_prompt"):
            continue
        val = captured.get(key)
        if _is_meaningful_prompt(val):
            texts.append(val.strip())
    if texts:
        return _dedupe_texts(texts)

    # 2. Check static string literals on the encoder node
    for key in POSITIVE_TEXT_KEYS:
        val = inputs.get(key)
        if _is_meaningful_prompt(val):
            texts.append(val.strip())
    if texts:
        return _dedupe_texts(texts)

    # 3. Follow linked string inputs recursively (static fallback if node was cached before hook ran)
    visited: set[str] = {node_id}
    queue: deque[str] = deque()
    for key, val in inputs.items():
        if _looks_negative(key):
            continue
        if _is_link(val):
            src_id = str(val[0])
            if src_id not in visited:
                visited.add(src_id)
                queue.append(src_id)

    while queue:
        cur_id = queue.popleft()
        cur_node = prompt_graph.get(cur_id)
        if not isinstance(cur_node, dict):
            continue
        cur_class = str(cur_node.get("class_type") or "").lower()
        cur_title = _node_title(cur_node)
        if _looks_negative(cur_title) or _looks_negative(cur_class):
            continue
        cur_captured = _get_captured(cur_id, runtime_inputs, last_inputs)
        cur_inputs = cur_node.get("inputs") or {}

        # Prefer captured string outputs/inputs of upstream string nodes
        for key in POSITIVE_TEXT_KEYS:
            val = cur_captured.get(key)
            if _is_meaningful_prompt(val):
                texts.append(val.strip())
        if not texts and any(h in cur_class for h in STRING_BUILDER_HINTS):
            for key, val in cur_inputs.items():
                if _looks_negative(key):
                    continue
                if _is_meaningful_prompt(val) and key in POSITIVE_TEXT_KEYS:
                    texts.append(val.strip())
                elif _is_link(val):
                    nxt = str(val[0])
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append(nxt)

    return _dedupe_texts(texts)


def _dedupe_texts(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = item.strip()
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _trace_positive_encoders_from_node(
    start_node_id: str,
    prompt_graph: dict[str, Any],
) -> list[str]:
    """Trace upstream from a saver node -> sampler/guider -> positive conditioning -> text encoders."""
    # Phase 1: BFS upstream from saver to find sampler/guider nodes that carry a `positive` input
    positive_roots: list[str] = []
    visited: set[str] = {start_node_id}
    queue: deque[tuple[str, int]] = deque([(start_node_id, 0)])

    while queue:
        cur_id, depth = queue.popleft()
        if depth > 24:
            continue
        node = prompt_graph.get(cur_id)
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}

        # Does this node directly accept a `positive` link?
        if "positive" in inputs and _is_link(inputs["positive"]):
            positive_roots.append(str(inputs["positive"][0]))
            # Don't traverse into `negative` from this sampler
            for k, v in inputs.items():
                if k in ("negative", "negative_prompt") or _looks_negative(k):
                    continue
                if k == "positive":
                    continue
                if _is_link(v) and k in ("latent_image", "samples", "guider", "model", "image", "images"):
                    nxt = str(v[0])
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append((nxt, depth + 1))
            continue

        # Follow conditioning / guider / image / latent links upstream
        for k, v in inputs.items():
            if _looks_negative(k):
                continue
            if _is_link(v):
                nxt = str(v[0])
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, depth + 1))

    if not positive_roots:
        return []

    # Phase 2: BFS upstream from positive conditioning roots to find text encoder nodes
    encoders: list[str] = []
    seen_pos: set[str] = set()
    pos_queue: deque[tuple[str, int]] = deque((rid, 0) for rid in positive_roots)

    while pos_queue:
        cur_id, depth = pos_queue.popleft()
        if cur_id in seen_pos or depth > 16:
            continue
        seen_pos.add(cur_id)
        node = prompt_graph.get(cur_id)
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "").lower()
        inputs = node.get("inputs") or {}

        # Is this a text encoder node?
        has_text_input = any(k in inputs for k in ("text", "prompt", "positive", "text_g", "text_l", "clip_l", "t5xxl"))
        is_encoder_class = any(h in class_type for h in ("textencode", "promptencode", "cliptextencode", "lazytextencode"))
        if is_encoder_class or (has_text_input and "clip" in inputs):
            encoders.append(cur_id)
            continue

        # Otherwise walk through conditioning combiners/modifiers (FluxGuidance, ControlNetApply, ConditioningCombine, etc.)
        for k, v in inputs.items():
            if _looks_negative(k) or k in ("clip", "vae", "model", "control_net", "image", "mask"):
                continue
            if _is_link(v):
                nxt = str(v[0])
                if nxt not in seen_pos:
                    pos_queue.append((nxt, depth + 1))

    return encoders


def _find_marker_prompts(
    prompt_graph: dict[str, Any],
    runtime_inputs: dict[str, dict[str, str]],
    last_inputs: dict[str, dict[str, str]],
) -> list[str]:
    """Check if the workflow contains explicit PicRandPromptMarker nodes."""
    texts: list[str] = []
    for nid, node in prompt_graph.items():
        if not isinstance(node, dict):
            continue
        if node.get("class_type") == "PicRandPromptMarker":
            captured = _get_captured(nid, runtime_inputs, last_inputs)
            val = captured.get("text")
            if not _is_meaningful_prompt(val):
                val = (node.get("inputs") or {}).get("text")
            if _is_meaningful_prompt(val):
                texts.append(str(val).strip())
    return _dedupe_texts(texts)


def _find_negative_linked_nodes(prompt_graph: dict[str, Any]) -> set[str]:
    neg_ids: set[str] = set()
    queue: deque[str] = deque()
    for node in prompt_graph.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs") or {}
        for k, v in inputs.items():
            if _looks_negative(k) and _is_link(v):
                src = str(v[0])
                if src not in neg_ids:
                    neg_ids.add(src)
                    queue.append(src)
    # Also mark upstream conditioning nodes exclusively feeding negative
    while queue:
        cur_id = queue.popleft()
        node = prompt_graph.get(cur_id)
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "").lower()
        if any(h in class_type for h in ("textencode", "promptencode", "cliptextencode", "lazytextencode")):
            continue
        for k, v in (node.get("inputs") or {}).items():
            if k in ("conditioning", "conditioning_1", "conditioning_2") and _is_link(v):
                src = str(v[0])
                if src not in neg_ids:
                    neg_ids.add(src)
                    queue.append(src)
    return neg_ids


def extract_prompt_from_png(file_path: str) -> str:
    """Fallback: read A1111 `parameters` chunk from PNG if present and valid."""
    try:
        with Image.open(file_path) as im:
            params = im.info.get("parameters")
            if not isinstance(params, str) or not params.strip():
                return ""
            # Positive prompt is everything before "Negative prompt:" or "\nSteps:"
            head = re.split(r"\r?\nNegative prompt:|\r?\nSteps:", params, maxsplit=1)[0].strip()
            if _is_meaningful_prompt(head):
                return head
    except Exception:
        pass
    return ""


def extract_positive_prompt(
    prompt_graph: dict[str, Any] | None,
    saver_node_id: str | None = None,
    runtime_inputs: dict[str, dict[str, str]] | None = None,
    last_inputs: dict[str, dict[str, str]] | None = None,
    file_path: str | None = None,
    fallback_to_png: bool = True,
) -> str:
    """Extract the positive prompt text for a completed ComfyUI generation."""
    runtime_inputs = runtime_inputs or {}
    last_inputs = last_inputs or {}

    if isinstance(prompt_graph, dict) and prompt_graph:
        # 0. Explicit PicRandPromptMarker always wins
        marked = _find_marker_prompts(prompt_graph, runtime_inputs, last_inputs)
        if marked:
            return "\n".join(marked)

        # 1. Exact upstream positive branch trace from the specific saver node
        if saver_node_id and saver_node_id in prompt_graph:
            encoders = _trace_positive_encoders_from_node(saver_node_id, prompt_graph)
            collected: list[str] = []
            for enc_id in encoders:
                collected.extend(_extract_from_encoder_node(enc_id, prompt_graph, runtime_inputs, last_inputs))
            collected = _dedupe_texts(collected)
            if collected:
                return "\n".join(collected)

        # 2. Fallback: scan all positive-looking text encoder nodes in the graph
        neg_ids = _find_negative_linked_nodes(prompt_graph)
        fallback_texts: list[str] = []
        for nid, node in prompt_graph.items():
            if nid in neg_ids or not isinstance(node, dict):
                continue
            class_type = str(node.get("class_type") or "").lower()
            title = _node_title(node)
            if _looks_negative(title) or _looks_negative(class_type):
                continue
            if any(h in class_type for h in ("textencode", "promptencode", "cliptextencode", "lazytextencode")):
                fallback_texts.extend(_extract_from_encoder_node(nid, prompt_graph, runtime_inputs, last_inputs))
        fallback_texts = _dedupe_texts(fallback_texts)
        if fallback_texts:
            return "\n".join(fallback_texts)

    # 3. Last resort: PNG A1111 `parameters` metadata
    if fallback_to_png and file_path:
        return extract_prompt_from_png(file_path)

    return ""
