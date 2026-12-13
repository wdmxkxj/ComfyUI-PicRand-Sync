"""Client for PicRand's official local Web Collector HTTP API (127.0.0.1:45831-45835)."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from .config import load_config, save_config

PICRAND_PORTS = [45831, 45832, 45833, 45834, 45835]
API_NOTE_MAX_LEN = 8000

# Always bypass system HTTP/SOCKS proxies (e.g. Clash/Mihomo) for localhost PicRand API
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class PicRandAPIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    req_headers = dict(headers or {})
    data: bytes | None = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
            req_headers.setdefault("Content-Type", "application/octet-stream")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw else {}
            return resp.status, payload if isinstance(payload, dict) else {}
    except urllib.error.HTTPError as err:
        raw = ""
        try:
            raw = err.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw else {}
        except Exception:
            payload = {"error": raw or str(err)}
        return err.code, payload if isinstance(payload, dict) else {"error": str(err)}
    except Exception as exc:
        raise PicRandAPIError(str(exc)) from exc


def _ordered_ports(preferred_port: int | None = None) -> list[int]:
    ports: list[int] = []
    if preferred_port in PICRAND_PORTS:
        ports.append(int(preferred_port))
    for p in PICRAND_PORTS:
        if p not in ports:
            ports.append(p)
    return ports


def discover_ping(preferred_port: int | None = None, instance_id: str = "") -> dict[str, Any] | None:
    """Find a running local PicRand instance via /v1/ping."""
    for port in _ordered_ports(preferred_port):
        try:
            status, data = _http_json(f"http://127.0.0.1:{port}/v1/ping", timeout=0.5)
            if status == 200 and data.get("app") == "PicRand" and data.get("protocol") == 1:
                found_id = str(data.get("instanceId") or "")
                if instance_id and found_id and found_id != instance_id:
                    continue
                return {
                    "port": port,
                    "version": data.get("version", ""),
                    "instance_id": found_id,
                }
        except PicRandAPIError:
            continue
    return None


def pair_with_code(code: str) -> dict[str, Any]:
    """Pair with PicRand using its 8-digit Web Collector connection code."""
    clean = re.sub(r"\s+", "", str(code or ""))
    if not re.fullmatch(r"\d{8}", clean):
        raise PicRandAPIError("请输入 PicRand 中的 8 位数字连接码")

    cfg = load_config()
    preferred = cfg.get("api_port")
    last_error = "未检测到运行中的 PicRand，请先打开 PicRand 并开启网页采集连接"
    for port in _ordered_ports(preferred):
        ping = discover_ping(port)
        if not ping or ping["port"] != port:
            continue
        status, data = _http_json(
            f"http://127.0.0.1:{port}/v1/pair",
            method="POST",
            body={"code": clean},
            timeout=5.0,
        )
        if status == 200:
            token = str(data.get("token") or "")
            if not re.fullmatch(r"[a-f0-9]{64}", token):
                raise PicRandAPIError("PicRand 返回了无效的 token")
            save_config(
                {
                    "api_token": token,
                    "api_port": port,
                    "api_instance_id": ping.get("instance_id", ""),
                }
            )
            return {
                "ok": True,
                "port": port,
                "version": ping.get("version", ""),
                "instance_id": ping.get("instance_id", ""),
            }
        last_error = str(data.get("error") or f"配对失败 (HTTP {status})")
    raise PicRandAPIError(last_error)


def _active_endpoint(cfg: dict[str, Any] | None = None) -> tuple[int, str]:
    cfg = cfg or load_config()
    token = str(cfg.get("api_token") or "").strip()
    if not token:
        raise PicRandAPIError("尚未配置 PicRand 连接码", status=401)
    preferred = cfg.get("api_port")
    instance_id = str(cfg.get("api_instance_id") or "")
    ping = discover_ping(preferred, instance_id) or discover_ping(preferred, "")
    if not ping:
        raise PicRandAPIError("PicRand 未运行或未开启本地采集服务")
    port = int(ping["port"])
    if port != preferred or (ping.get("instance_id") and ping.get("instance_id") != instance_id):
        save_config({"api_port": port, "api_instance_id": ping.get("instance_id", "")})
    return port, token


def check_connection() -> dict[str, Any]:
    cfg = load_config()
    ping = discover_ping(cfg.get("api_port"), cfg.get("api_instance_id", "")) or discover_ping(cfg.get("api_port"))
    if not ping:
        return {"running": False, "paired": bool(cfg.get("api_token")), "authorized": False}
    token = str(cfg.get("api_token") or "").strip()
    if not token:
        return {
            "running": True,
            "paired": False,
            "authorized": False,
            "port": ping["port"],
            "version": ping.get("version", ""),
        }
    try:
        status, _ = _http_json(
            f"http://127.0.0.1:{ping['port']}/v1/client",
            headers={"Authorization": f"Bearer {token}"},
            timeout=2.0,
        )
        authorized = status == 200
    except PicRandAPIError:
        authorized = False
    return {
        "running": True,
        "paired": True,
        "authorized": authorized,
        "port": ping["port"],
        "version": ping.get("version", ""),
    }


def get_current_folder() -> dict[str, Any]:
    port, token = _active_endpoint()
    status, data = _http_json(
        f"http://127.0.0.1:{port}/v1/current-folder",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5.0,
    )
    if status != 200 or not isinstance(data.get("folder"), dict):
        raise PicRandAPIError(str(data.get("error") or f"获取当前文件夹失败 ({status})"), status=status)
    return data["folder"]


def get_folders() -> list[dict[str, Any]]:
    port, token = _active_endpoint()
    status, data = _http_json(
        f"http://127.0.0.1:{port}/v1/folders",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5.0,
    )
    if status != 200:
        raise PicRandAPIError(str(data.get("error") or f"获取文件夹列表失败 ({status})"), status=status)
    return list(data.get("folders") or [])


def upload_image(
    image_bytes: bytes,
    filename: str,
    folder_id: int | None = None,
    destination: str = "folder",
    note: str = "",
    tags: list[str] | None = None,
    duplicate_action: str = "copy",
) -> dict[str, Any]:
    """Upload image bytes + note (description) + tags via PicRand's official /v1/uploads API."""
    port, token = _active_endpoint()
    auth_headers = {"Authorization": f"Bearer {token}"}

    if destination == "current":
        current = get_current_folder()
        folder_id = int(current["id"])

    if not isinstance(folder_id, int) or folder_id <= 0:
        raise PicRandAPIError("无效的 PicRand 目标文件夹 ID")

    api_note = (note or "")[:API_NOTE_MAX_LEN]
    init_body: dict[str, Any] = {
        "folderId": folder_id,
        "destination": destination if destination in ("current", "folder") else "folder",
        "filename": filename,
        "tags": list(tags or []),
        "note": api_note,
        "skipDuplicates": duplicate_action != "copy",
        "duplicateAction": duplicate_action if duplicate_action in ("skip", "copy") else "copy",
        "kind": "image",
        "title": "ComfyUI",
    }

    status, created = _http_json(
        f"http://127.0.0.1:{port}/v1/uploads",
        method="POST",
        headers=auth_headers,
        body=init_body,
        timeout=15.0,
    )
    if status != 200 or not created.get("id"):
        raise PicRandAPIError(str(created.get("error") or f"初始化上传失败 ({status})"), status=status)

    upload_id = str(created["id"])
    chunk_bytes = int(created.get("chunkBytes") or 512 * 1024)
    chunk_bytes = max(64 * 1024, min(chunk_bytes, 1024 * 1024))

    offset = 0
    total = len(image_bytes)
    try:
        while offset < total:
            chunk = image_bytes[offset : offset + chunk_bytes]
            c_status, c_data = _http_json(
                f"http://127.0.0.1:{port}/v1/uploads/{upload_id}/chunk?offset={offset}",
                method="POST",
                headers=auth_headers,
                body=chunk,
                timeout=30.0,
            )
            if c_status != 200:
                raise PicRandAPIError(str(c_data.get("error") or f"分块上传失败 ({c_status})"), status=c_status)
            offset = int(c_data.get("offset", offset + len(chunk)))

        f_status, finished = _http_json(
            f"http://127.0.0.1:{port}/v1/uploads/{upload_id}/finish",
            method="POST",
            headers=auth_headers,
            body={"duplicateAction": init_body["duplicateAction"]},
            timeout=30.0,
        )
        if f_status != 200:
            raise PicRandAPIError(str(finished.get("error") or f"完成上传失败 ({f_status})"), status=f_status)
        return {
            "synced": True,
            "mode": "api",
            "file_path": str(finished.get("file") or ""),
            "receipt_id": str(finished.get("receiptId") or ""),
            "duplicate": bool(finished.get("duplicate", False)),
            "note_truncated": len(note or "") > API_NOTE_MAX_LEN,
        }
    except Exception:
        # Best-effort cleanup of abandoned upload session
        try:
            _http_json(
                f"http://127.0.0.1:{port}/v1/uploads/{upload_id}",
                method="DELETE",
                headers=auth_headers,
                timeout=2.0,
            )
        except Exception:
            pass
        raise
