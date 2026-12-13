"""Configuration persistence for ComfyUI-PicRand-Sync."""

from __future__ import annotations

import json
import os
import threading
from typing import Any

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(PLUGIN_DIR, "config.json")

DEFAULT_CONFIG: dict[str, Any] = {
    "auto_sync_enabled": True,
    "sync_videos": False,
    "db_path": "",
    "prefer_api": True,
    "api_token": "",
    "api_port": 45831,
    "api_instance_id": "",
    "overwrite_existing_description": False,
    "strip_whitespace": True,
    "fallback_to_png_metadata": True,
}

_lock = threading.RLock()


def load_config() -> dict[str, Any]:
    with _lock:
        cfg = dict(DEFAULT_CONFIG)
        if os.path.isfile(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    for key in DEFAULT_CONFIG:
                        if key in data:
                            cfg[key] = data[key]
            except Exception as exc:
                print(f"[ComfyUI-PicRand-Sync] Failed to read config.json: {exc}")
        return cfg


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        cfg = load_config()
        for key, value in patch.items():
            if key in DEFAULT_CONFIG:
                cfg[key] = value
        tmp_path = CONFIG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, CONFIG_PATH)
        return cfg
