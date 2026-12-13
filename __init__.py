"""ComfyUI-PicRand-Sync: Automatic prompt description sync & save nodes for PicRand."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from . import auto_sync, picrand_api, picrand_db
from .config import load_config, save_config
from .nodes import NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS, build_folder_choices

WEB_DIRECTORY = "./web"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]


def _register_routes() -> None:
    try:
        from aiohttp import web
        from server import PromptServer
    except Exception:
        return

    server = getattr(PromptServer, "instance", None)
    if server is None:
        return

    routes = server.routes

    @routes.get("/picrand_sync/config")
    async def get_config_route(request):
        cfg = dict(load_config())
        # Never expose raw bearer token to browser; expose boolean paired flag instead
        cfg["api_paired"] = bool(cfg.pop("api_token", ""))
        cfg["resolved_db_path"] = picrand_db.resolve_db_path()
        cfg["db_exists"] = os.path.isfile(cfg["resolved_db_path"])
        return web.json_response(cfg)

    @routes.post("/picrand_sync/config")
    async def update_config_route(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "Expected JSON object"}, status=400)
        # Disallow overwriting api_token directly via generic config route unless explicitly clearing
        patch: dict[str, Any] = {}
        for key in (
            "auto_sync_enabled",
            "sync_videos",
            "db_path",
            "prefer_api",
            "overwrite_existing_description",
            "strip_whitespace",
            "fallback_to_png_metadata",
        ):
            if key in body:
                patch[key] = body[key]
        if body.get("clear_api_token") is True:
            patch["api_token"] = ""
            patch["api_instance_id"] = ""
        updated = dict(save_config(patch))
        updated["api_paired"] = bool(updated.pop("api_token", ""))
        updated["resolved_db_path"] = picrand_db.resolve_db_path()
        updated["db_exists"] = os.path.isfile(updated["resolved_db_path"])
        return web.json_response(updated)

    @routes.get("/picrand_sync/folders")
    async def get_folders_route(request):
        folders = picrand_db.list_folders()
        return web.json_response(
            {
                "folders": folders,
                "choices": build_folder_choices(),
            }
        )

    @routes.get("/picrand_sync/status")
    async def get_status_route(request):
        cfg = load_config()
        db_path = picrand_db.resolve_db_path()
        folders = await asyncio.to_thread(picrand_db.list_folders, db_path)
        api_status = await asyncio.to_thread(picrand_api.check_connection)
        return web.json_response(
            {
                "auto_sync_enabled": bool(cfg.get("auto_sync_enabled", True)),
                "prefer_api": bool(cfg.get("prefer_api", True)),
                "db_path": db_path,
                "db_exists": os.path.isfile(db_path),
                "folder_count": len(folders),
                "folders": folders,
                "api": api_status,
                "history": auto_sync.get_sync_history(),
            }
        )

    @routes.post("/picrand_sync/pair")
    async def pair_route(request):
        try:
            body = await request.json()
            code = str((body or {}).get("code") or "")
            result = await asyncio.to_thread(picrand_api.pair_with_code, code)
            return web.json_response(result)
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)


# Install hooks & routes on module import
auto_sync.install_hooks()
_register_routes()
