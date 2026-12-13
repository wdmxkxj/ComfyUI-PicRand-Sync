"""Safe WAL-aware SQLite integration for PicRand's picrand.db."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import unicodedata
from typing import Any

from PIL import Image

from .config import load_config


def resolve_db_path(custom_path: str | None = None) -> str:
    path = (custom_path or "").strip()
    if not path:
        cfg = load_config()
        path = str(cfg.get("db_path") or "").strip()
    if path:
        return os.path.expandvars(os.path.expanduser(path))
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return os.path.join(appdata, "PicRand", "picrand.db")
    return os.path.expanduser(os.path.join("~", "AppData", "Roaming", "PicRand", "picrand.db"))


def _norm_key(path: str) -> str:
    """Replicate PicRand's ma() path key normalization on Windows / POSIX."""
    resolved = os.path.abspath(os.path.normpath(path))
    if os.name == "nt":
        return resolved.replace("\\", "/").lower()
    return resolved


def _prefix_key(folder_path: str) -> str:
    key = _norm_key(folder_path)
    return key if key.endswith("/") else key + "/"


def _is_direct_child(file_key: str, folder_prefix: str) -> bool:
    if not file_key.startswith(folder_prefix):
        return False
    rest = file_key[len(folder_prefix):]
    return "/" not in rest


def _is_excluded(file_key: str, excluded_keys: set[str]) -> bool:
    if not excluded_keys:
        return False
    cur = file_key
    while True:
        if cur in excluded_keys:
            return True
        idx = cur.rfind("/")
        if idx < 0:
            return False
        if idx == 0:
            parent = "/"
        elif os.name == "nt" and idx == 2 and len(cur) >= 2 and cur[1] == ":":
            parent = cur[:3]
        else:
            parent = cur[:idx]
        if parent == cur:
            return False
        cur = parent


def _parse_excluded(raw: str | None) -> set[str]:
    if not raw:
        return set()
    try:
        items = json.loads(raw)
        if isinstance(items, list):
            return {_norm_key(str(item)) for item in items if isinstance(item, str) and item.strip()}
    except Exception:
        pass
    return set()


def _connect(db_path: str, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = f"file:{db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    else:
        conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def list_folders(db_path: str | None = None) -> list[dict[str, Any]]:
    resolved = resolve_db_path(db_path)
    if not os.path.isfile(resolved):
        return []
    try:
        conn = _connect(resolved, readonly=True)
        try:
            rows = conn.execute(
                """
                SELECT id, path, display_name, parent_id, scan_recursive,
                       user_excluded_paths, scan_excluded_paths, image_count
                FROM folders
                ORDER BY sort_order ASC, id ASC
                """
            ).fetchall()
            folders: list[dict[str, Any]] = []
            for row in rows:
                path = row["path"] or ""
                name = (row["display_name"] or "").strip() or os.path.basename(path.rstrip("\\/")) or path
                folders.append(
                    {
                        "id": int(row["id"]),
                        "name": name,
                        "path": path,
                        "parent_id": row["parent_id"],
                        "scan_recursive": bool(row["scan_recursive"]),
                        "image_count": int(row["image_count"] or 0),
                    }
                )
            return folders
        finally:
            conn.close()
    except Exception as exc:
        print(f"[ComfyUI-PicRand-Sync] list_folders error: {exc}")
        return []


def _match_folders(conn: sqlite3.Connection, file_path: str) -> list[dict[str, Any]]:
    file_key = _norm_key(file_path)
    rows = conn.execute(
        """
        SELECT id, path, display_name, scan_recursive, user_excluded_paths, scan_excluded_paths
        FROM folders
        """
    ).fetchall()
    matched: list[dict[str, Any]] = []
    for row in rows:
        folder_path = row["path"] or ""
        if not folder_path:
            continue
        prefix = _prefix_key(folder_path)
        if not file_key.startswith(prefix):
            continue
        recursive = row["scan_recursive"] != 0
        if not recursive and not _is_direct_child(file_key, prefix):
            continue
        excluded = _parse_excluded(row["user_excluded_paths"]) | _parse_excluded(row["scan_excluded_paths"])
        if _is_excluded(file_key, excluded):
            continue
        matched.append(
            {
                "id": int(row["id"]),
                "path": folder_path,
                "prefix_len": len(prefix),
            }
        )
    # Most specific (deepest) folder first as primary folder_id
    matched.sort(key=lambda item: (-item["prefix_len"], item["id"]))
    return matched


def _canonical_file_path(file_path: str, primary_folder_path: str) -> str:
    """Align file_path prefix casing with PicRand's stored folder.path."""
    abs_file = os.path.abspath(os.path.normpath(file_path))
    abs_folder = os.path.abspath(os.path.normpath(primary_folder_path))
    try:
        rel = os.path.relpath(abs_file, abs_folder)
        if not rel.startswith(".."):
            return os.path.normpath(os.path.join(primary_folder_path, rel))
    except ValueError:
        pass
    return abs_file


def _read_image_info(file_path: str) -> tuple[int, int, int, int]:
    st = os.stat(file_path)
    file_size = int(st.st_size)
    modify_time = int(st.st_mtime)
    width, height = 0, 0
    try:
        with Image.open(file_path) as im:
            width, height = im.size
    except Exception:
        pass
    return file_size, modify_time, width, height


def parse_tags(raw_tags: str | list[str] | None) -> list[str]:
    if raw_tags is None:
        return []
    if isinstance(raw_tags, str):
        # Split on comma, Chinese comma, ideographic comma, semicolon, newline
        import re
        parts = re.split(r"[,，、;；\r\n]+", raw_tags)
    else:
        parts = [str(item) for item in raw_tags]
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        cleaned = " ".join(unicodedata.normalize("NFC", part).strip().split())
        if not cleaned or len(cleaned) > 64:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _write_tags(conn: sqlite3.Connection, image_id: int, tags: list[str], replace: bool = False) -> None:
    if not tags:
        return
    existing_rows = conn.execute(
        """
        SELECT link.tag_id, COALESCE(link.label, tag.name) AS name, tag.key
        FROM image_tags link
        JOIN image_tag_definitions tag ON tag.id = link.tag_id
        WHERE link.image_id = ?
        ORDER BY link.position ASC, tag.id ASC
        """,
        (image_id,),
    ).fetchall()

    if replace:
        final_names = tags
    else:
        seen = {row["key"] for row in existing_rows}
        final_names = [row["name"] for row in existing_rows]
        for name in tags:
            key = unicodedata.normalize("NFC", name).lower()
            if key not in seen:
                seen.add(key)
                final_names.append(name)

    if [row["name"] for row in existing_rows] == final_names:
        return

    conn.execute("DELETE FROM image_tags WHERE image_id = ?", (image_id,))
    for position, name in enumerate(final_names):
        key = unicodedata.normalize("NFC", name).lower()
        conn.execute(
            "INSERT OR IGNORE INTO image_tag_definitions (name, key, parent_id) VALUES (?, ?, NULL)",
            (name, key),
        )
        tag_row = conn.execute("SELECT id FROM image_tag_definitions WHERE key = ?", (key,)).fetchone()
        if tag_row is not None:
            conn.execute(
                "INSERT OR IGNORE INTO image_tags (image_id, tag_id, position, label) VALUES (?, ?, ?, ?)",
                (image_id, int(tag_row["id"]), position, name),
            )

    conn.execute(
        """
        INSERT INTO image_tag_state (image_id, revision)
        VALUES (?, 1)
        ON CONFLICT(image_id) DO UPDATE SET revision = revision + 1
        """,
        (image_id,),
    )


def upsert_image_metadata(
    file_path: str,
    description: str | None = None,
    tags: str | list[str] | None = None,
    rating: int | None = None,
    overwrite_description: bool = True,
    replace_tags: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Insert or update an image record in PicRand's SQLite database.

    Only operates on files that belong to an existing folder in PicRand's `folders` table
    (or already exist in `images`). Never creates orphan entries outside indexed folders.
    """
    resolved_db = resolve_db_path(db_path)
    if not os.path.isfile(resolved_db):
        return {"synced": False, "reason": "db_not_found", "db_path": resolved_db}
    if not file_path or not os.path.isfile(file_path):
        return {"synced": False, "reason": "file_not_found", "file_path": file_path}

    tag_list = parse_tags(tags)
    clean_desc = description if description is not None else None
    if clean_desc is not None and load_config().get("strip_whitespace", True):
        clean_desc = clean_desc.strip()

    norm_key = _norm_key(file_path)
    last_error: Exception | None = None

    for attempt in range(5):
        conn: sqlite3.Connection | None = None
        try:
            conn = _connect(resolved_db, readonly=False)
            with conn:
                # 1. Try exact or case-insensitive lookup matching PicRand's Windows path key
                row = conn.execute(
                    "SELECT id, folder_id, file_path, description, rating FROM images WHERE file_path = ?",
                    (file_path,),
                ).fetchone()
                if row is None:
                    row = conn.execute(
                        "SELECT id, folder_id, file_path, description, rating FROM images "
                        "WHERE lower(replace(file_path, char(92), '/')) = ?",
                        (norm_key,),
                    ).fetchone()

                matched_folders = _match_folders(conn, file_path)

                if row is None:
                    if not matched_folders:
                        return {
                            "synced": False,
                            "reason": "not_in_picrand_folder",
                            "file_path": file_path,
                        }
                    primary = matched_folders[0]
                    canonical_path = _canonical_file_path(file_path, primary["path"])
                    file_size, modify_time, width, height = _read_image_info(file_path)
                    file_name = os.path.basename(canonical_path)

                    conn.execute(
                        """
                        INSERT OR IGNORE INTO images (
                            folder_id, file_path, file_name, file_size, modify_time,
                            width, height, thumbnail_path, description
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, '', ?)
                        """,
                        (
                            primary["id"],
                            canonical_path,
                            file_name,
                            file_size,
                            modify_time,
                            width,
                            height,
                            clean_desc or "",
                        ),
                    )
                    row = conn.execute(
                        "SELECT id, folder_id, file_path, description, rating FROM images WHERE file_path = ?",
                        (canonical_path,),
                    ).fetchone()
                    if row is None:
                        return {"synced": False, "reason": "insert_failed", "file_path": canonical_path}
                    image_id = int(row["id"])
                    for mf in matched_folders:
                        conn.execute(
                            "INSERT OR IGNORE INTO folder_images (folder_id, image_id) VALUES (?, ?)",
                            (mf["id"], image_id),
                        )
                    desc_written = bool(clean_desc)
                else:
                    image_id = int(row["id"])
                    canonical_path = row["file_path"]
                    for mf in matched_folders:
                        conn.execute(
                            "INSERT OR IGNORE INTO folder_images (folder_id, image_id) VALUES (?, ?)",
                            (mf["id"], image_id),
                        )
                    existing_desc = (row["description"] or "").strip()
                    desc_written = False
                    if clean_desc is not None and clean_desc != "":
                        if overwrite_description or not existing_desc:
                            if row["description"] != clean_desc:
                                conn.execute(
                                    "UPDATE images SET description = ? WHERE id = ?",
                                    (clean_desc, image_id),
                                )
                            desc_written = True

                if rating is not None and 0 <= int(rating) <= 5:
                    if int(rating) > 0:
                        conn.execute("UPDATE images SET rating = ? WHERE id = ?", (int(rating), image_id))

                if tag_list:
                    _write_tags(conn, image_id, tag_list, replace=replace_tags)

            return {
                "synced": True,
                "mode": "db",
                "image_id": image_id,
                "file_path": canonical_path,
                "folder_ids": [mf["id"] for mf in matched_folders],
                "description_written": desc_written,
                "tags_count": len(tag_list),
            }
        except sqlite3.OperationalError as exc:
            last_error = exc
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                time.sleep(0.15 * (attempt + 1))
                continue
            break
        except Exception as exc:
            last_error = exc
            break
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    return {
        "synced": False,
        "reason": f"db_error: {last_error}",
        "file_path": file_path,
    }
