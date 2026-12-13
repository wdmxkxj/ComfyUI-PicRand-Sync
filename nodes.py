"""ComfyUI nodes for saving images and writing prompt descriptions directly to PicRand."""

from __future__ import annotations

import io
import json
import os
import re
from typing import Any

import folder_paths
import numpy as np
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from . import auto_sync, picrand_api, picrand_db
from .config import load_config
from .prompt_extractor import extract_positive_prompt

CURRENT_FOLDER_CHOICE = "[Current PicRand Folder / 当前打开目录]"
COMFY_OUTPUT_CHOICE = "[ComfyUI Output Subfolder / 使用下方子目录]"

SAVE_MODES = [
    "Auto (API优先，离线写库)",
    "Direct DB (本地落盘+写库)",
    "PicRand API (仅实时推送)",
]

_FOLDER_CHOICE_RE = re.compile(r"^\[(\d+)\]\s+.*?\|\s+(.+)$")


def build_folder_choices() -> list[str]:
    choices = [CURRENT_FOLDER_CHOICE, COMFY_OUTPUT_CHOICE]
    for folder in picrand_db.list_folders():
        choices.append(f"[{folder['id']}] {folder['name']} | {folder['path']}")
    return choices


def _parse_folder_choice(choice: str) -> tuple[str, int | None, str]:
    """Return (kind, folder_id, folder_path). kind in {'current', 'comfy_output', 'picrand_folder'}."""
    if choice == CURRENT_FOLDER_CHOICE:
        return "current", None, ""
    if choice == COMFY_OUTPUT_CHOICE or not choice:
        return "comfy_output", None, ""
    m = _FOLDER_CHOICE_RE.match(choice.strip())
    if m:
        fid = int(m.group(1))
        fpath = m.group(2).strip()
        return "picrand_folder", fid, fpath
    # Fallback: match by folder path directly if user typed/migrated a path
    if os.path.isabs(choice.strip()):
        return "picrand_folder", None, choice.strip()
    return "comfy_output", None, ""


def _sanitize_prefix(prefix: str) -> str:
    cleaned = re.sub(r'[<>:"|?*\x00-\x1f]', "_", (prefix or "ComfyUI").strip())
    return cleaned or "ComfyUI"


def _encode_image(
    pil_image: Image.Image,
    image_format: str,
    embed_workflow: bool,
    prompt: Any,
    extra_pnginfo: Any,
) -> tuple[bytes, str]:
    fmt = (image_format or "png").lower().strip()
    buf = io.BytesIO()
    if fmt == "jpg":
        rgb = pil_image.convert("RGB")
        rgb.save(buf, format="JPEG", quality=95)
        return buf.getvalue(), ".jpg"
    if fmt == "webp":
        pil_image.save(buf, format="WEBP", quality=95, lossless=False)
        return buf.getvalue(), ".webp"

    metadata = PngInfo()
    if embed_workflow:
        if prompt is not None:
            metadata.add_text("prompt", json.dumps(prompt))
        if isinstance(extra_pnginfo, dict):
            for key, value in extra_pnginfo.items():
                metadata.add_text(str(key), json.dumps(value))
    pil_image.save(buf, format="PNG", pnginfo=metadata, compress_level=4)
    return buf.getvalue(), ".png"


def _next_unique_path(directory: str, base_name: str, ext: str) -> str:
    os.makedirs(directory, exist_ok=True)
    # Match ComfyUI-style incrementing counter: Prefix_00001_.png
    pattern = re.compile(rf"^{re.escape(base_name)}_(\d+)_?{re.escape(ext)}$", re.IGNORECASE)
    counter = 1
    try:
        for entry in os.listdir(directory):
            m = pattern.match(entry)
            if m:
                counter = max(counter, int(m.group(1)) + 1)
    except Exception:
        pass
    while True:
        candidate = os.path.join(directory, f"{base_name}_{counter:05d}_{ext}")
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def _build_ui_preview(file_path: str) -> dict[str, str]:
    output_dir = os.path.abspath(folder_paths.get_output_directory())
    abs_file = os.path.abspath(file_path)
    directory = os.path.dirname(abs_file)
    filename = os.path.basename(abs_file)
    try:
        rel = os.path.relpath(directory, output_dir)
        if not rel.startswith(".."):
            subfolder = "" if rel == "." else rel.replace("\\", "/")
            return {"filename": filename, "subfolder": subfolder, "type": "output"}
    except ValueError:
        pass
    # Outside ComfyUI/output: save a lightweight temp preview copy so ComfyUI UI still displays it
    temp_dir = folder_paths.get_temp_directory()
    os.makedirs(temp_dir, exist_ok=True)
    preview_name = f"picrand_preview_{os.getpid()}_{filename}"
    preview_path = os.path.join(temp_dir, preview_name)
    try:
        with open(abs_file, "rb") as src, open(preview_path, "wb") as dst:
            dst.write(src.read())
        return {"filename": preview_name, "subfolder": "", "type": "temp"}
    except Exception:
        return {"filename": filename, "subfolder": directory, "type": "output"}


def _get_current_prompt_id() -> str | None:
    try:
        from comfy_execution.utils import current_prompt_id
        return current_prompt_id.get()
    except Exception:
        return None


class PicRandSaveImage:
    """Save generated images and write prompt description (+ optional tags/rating) to PicRand."""

    CATEGORY = "PicRand"
    FUNCTION = "save_to_picrand"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("saved_paths", "description")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "images": ("IMAGE",),
                "description": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": True,
                        "tooltip": "写入 PicRand「描述」的内容；留空时自动从当前工作流抓取正向提示词",
                    },
                ),
                "save_mode": (
                    SAVE_MODES,
                    {
                        "default": SAVE_MODES[0],
                        "tooltip": "Auto: PicRand 运行且已配对时走本地 API 实时刷新，否则离线落盘并直写 picrand.db",
                    },
                ),
                "picrand_folder": (
                    build_folder_choices(),
                    {
                        "default": COMFY_OUTPUT_CHOICE,
                        "tooltip": "目标 PicRand 图库目录，或保存到 ComfyUI/output 子目录",
                    },
                ),
                "filename_prefix": ("STRING", {"default": "ComfyUI"}),
            },
            "optional": {
                "subfolder": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "子文件夹名（例如 moss）；选择 ComfyUI Output 时保存到 output/<subfolder>",
                    },
                ),
                "tags": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "可选 PicRand 自定义标签，多个标签用逗号分隔",
                    },
                ),
                "rating": (
                    "INT",
                    {
                        "default": 0,
                        "min": 0,
                        "max": 5,
                        "step": 1,
                        "tooltip": "可选星级评分（0 表示不设置，1-5 写入 PicRand 评分）",
                    },
                ),
                "image_format": (["png", "webp", "jpg"], {"default": "png"}),
                "embed_workflow": ("BOOLEAN", {"default": True}),
                "description_prefix": (
                    "STRING",
                    {
                        "default": "",
                        "tooltip": "可选前缀，会拼接在最终描述最前面",
                    },
                ),
            },
            "hidden": {
                "prompt": "PROMPT",
                "extra_pnginfo": "EXTRA_PNGINFO",
                "unique_id": "UNIQUE_ID",
            },
        }

    @classmethod
    def VALIDATE_INPUTS(cls, picrand_folder: str = "", **kwargs: Any) -> bool:
        # Allow dynamically refreshed PicRand folders without failing ComfyUI's static combo validation
        return True

    def save_to_picrand(
        self,
        images,
        description: str = "",
        save_mode: str = SAVE_MODES[0],
        picrand_folder: str = COMFY_OUTPUT_CHOICE,
        filename_prefix: str = "ComfyUI",
        subfolder: str = "",
        tags: str = "",
        rating: int = 0,
        image_format: str = "png",
        embed_workflow: bool = True,
        description_prefix: str = "",
        prompt: Any = None,
        extra_pnginfo: Any = None,
        unique_id: Any = None,
    ) -> dict[str, Any]:
        cfg = load_config()
        prompt_id = _get_current_prompt_id()
        rt_inputs, last_inputs = auto_sync.get_captured_inputs(prompt_id)

        final_desc = (description or "").strip()
        if not final_desc:
            final_desc = extract_positive_prompt(
                prompt_graph=prompt if isinstance(prompt, dict) else None,
                saver_node_id=str(unique_id) if unique_id is not None else None,
                runtime_inputs=rt_inputs,
                last_inputs=last_inputs,
                fallback_to_png=False,
            )
        if description_prefix and description_prefix.strip():
            prefix_text = description_prefix.strip()
            final_desc = f"{prefix_text}\n{final_desc}" if final_desc else prefix_text

        tag_list = picrand_db.parse_tags(tags)
        kind, folder_id, folder_path = _parse_folder_choice(picrand_folder)
        clean_prefix = _sanitize_prefix(filename_prefix)
        clean_sub = (subfolder or "").strip().strip("\\/")

        want_api = (
            save_mode == SAVE_MODES[2]
            or (save_mode == SAVE_MODES[0] and bool(cfg.get("prefer_api", True)))
        )
        # PicRand API uploads directly into a folder root (cannot specify nested subfolder)
        can_use_api = want_api and (kind in ("current", "picrand_folder")) and not clean_sub

        # Resolve target local directory for DB / fallback mode
        if kind == "picrand_folder" and folder_path:
            target_dir = os.path.join(folder_path, clean_sub) if clean_sub else folder_path
        else:
            out_dir = folder_paths.get_output_directory()
            target_dir = os.path.join(out_dir, clean_sub) if clean_sub else out_dir

        saved_paths: list[str] = []
        ui_images: list[dict[str, str]] = []

        for idx, image_tensor in enumerate(images):
            arr = 255.0 * image_tensor.cpu().numpy()
            pil_img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
            img_bytes, ext = _encode_image(pil_img, image_format, embed_workflow, prompt, extra_pnginfo)

            uploaded_via_api = False
            saved_file = ""

            if can_use_api:
                try:
                    api_filename = f"{clean_prefix}_{idx + 1:02d}{ext}" if len(images) > 1 else f"{clean_prefix}{ext}"
                    api_res = picrand_api.upload_image(
                        image_bytes=img_bytes,
                        filename=api_filename,
                        folder_id=folder_id,
                        destination="current" if kind == "current" else "folder",
                        note=final_desc,
                        tags=tag_list,
                        duplicate_action="copy",
                    )
                    saved_file = api_res.get("file_path") or ""
                    uploaded_via_api = bool(saved_file)
                    if uploaded_via_api:
                        # Patch full description (>8000 chars) or rating if needed
                        if api_res.get("note_truncated") or int(rating) > 0:
                            picrand_db.upsert_image_metadata(
                                file_path=saved_file,
                                description=final_desc if api_res.get("note_truncated") else None,
                                rating=int(rating) if int(rating) > 0 else None,
                                overwrite_description=True,
                            )
                        auto_sync.mark_file_handled(prompt_id, saved_file)
                        auto_sync.record_sync_event(
                            {
                                "source": "node",
                                "status": "ok",
                                "mode": "api",
                                "file": os.path.basename(saved_file),
                                "file_path": saved_file,
                                "description_preview": final_desc[:80] + ("..." if len(final_desc) > 80 else ""),
                            }
                        )
                        print(f"[ComfyUI-PicRand-Sync] Uploaded via PicRand API -> {saved_file}")
                except Exception as exc:
                    if save_mode == SAVE_MODES[2]:
                        raise RuntimeError(f"PicRand API 推送失败: {exc}") from exc
                    print(f"[ComfyUI-PicRand-Sync] API unavailable ({exc}), falling back to local disk + DB.")

            if not uploaded_via_api:
                if kind == "current" and not folder_path:
                    # Fallback when PicRand is closed and user chose [Current Folder]: save to ComfyUI output
                    out_dir = folder_paths.get_output_directory()
                    target_dir = os.path.join(out_dir, clean_sub) if clean_sub else out_dir
                saved_file = _next_unique_path(target_dir, clean_prefix, ext)
                with open(saved_file, "wb") as f:
                    f.write(img_bytes)

                auto_sync.mark_file_handled(prompt_id, saved_file)
                db_res = picrand_db.upsert_image_metadata(
                    file_path=saved_file,
                    description=final_desc,
                    tags=tag_list,
                    rating=int(rating) if int(rating) > 0 else None,
                    overwrite_description=True,
                )
                if db_res.get("synced"):
                    print(f"[ComfyUI-PicRand-Sync] Saved + wrote picrand.db -> {saved_file}")
                    auto_sync.record_sync_event(
                        {
                            "source": "node",
                            "status": "ok",
                            "mode": "db",
                            "file": os.path.basename(saved_file),
                            "file_path": saved_file,
                            "description_preview": final_desc[:80] + ("..." if len(final_desc) > 80 else ""),
                        }
                    )
                else:
                    reason = db_res.get("reason", "unknown")
                    print(f"[ComfyUI-PicRand-Sync] Saved image (DB note: {reason}) -> {saved_file}")
                    auto_sync.record_sync_event(
                        {
                            "source": "node",
                            "status": "warn",
                            "mode": "disk_only",
                            "file": os.path.basename(saved_file),
                            "file_path": saved_file,
                            "error": str(reason),
                        }
                    )

            saved_paths.append(saved_file)
            ui_images.append(_build_ui_preview(saved_file))

        return {
            "ui": {"images": ui_images},
            "result": ("\n".join(saved_paths), final_desc),
        }


class PicRandPromptMarker:
    """Marker node: explicitly designates which prompt string auto-sync writes to PicRand.

    Supports both side-tap usage (leave output unconnected) and pass-through usage.
    """

    CATEGORY = "PicRand"
    FUNCTION = "mark_prompt"
    OUTPUT_NODE = True
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {},
            "optional": {
                "text": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": True,
                        "forceInput": True,
                        "tooltip": "把你想写入 PicRand 描述的提示词连到这里，后台自动同步会优先使用它（未连线时自动忽略，不会阻塞跑图）",
                    },
                ),
            },
        }

    def mark_prompt(self, text: str = "") -> tuple[str]:
        return (text or "",)


NODE_CLASS_MAPPINGS = {
    "PicRandSaveImage": PicRandSaveImage,
    "PicRandPromptMarker": PicRandPromptMarker,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "PicRandSaveImage": "Save Image to PicRand (保存到 PicRand)",
    "PicRandPromptMarker": "PicRand Prompt Source (指定 PicRand 描述来源)",
}
