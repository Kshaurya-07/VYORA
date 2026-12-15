"""Chunked / resumable media upload (step 3: unlimited-length media).

Why this exists
---------------
A single request cannot carry a huge file on Vercel: the function request
body limit is ~4.5MB and the function filesystem is ephemeral (/tmp). The
old single-shot ``POST /api/upload`` therefore rejected anything over
500MB (and, in practice, anything over the platform body limit).

This module lets the frontend split a file of ANY size into <=4MiB chunks
and upload them across many small requests:

  POST /api/upload/chunked/init                 -> session + received map
  PUT  /api/upload/chunked/{id}/chunks/{index}  -> store one chunk (raw)
  GET  /api/upload/chunked/{id}                 -> resume map
  POST /api/upload/chunked/{id}/complete        -> create the project

Storage backend (chosen per session, recorded on the session row)
------------------------------------------------------------------
* ``postgres`` (default, always works): chunk bytes in ``upload_chunks``
  (BYTEA) using the existing Supabase Postgres credentials
  (``DATABASE_URL`` / ``POSTGRES_*``). No new configuration. Honest cost:
  the media bytes live in the database, so a multi-GB library bloats the
  Supabase DB (free tier is small) until the project is deleted.
* ``supabase`` (optional): chunk bytes as objects in a Supabase Storage
  bucket, used only when ``SUPABASE_SERVICE_ROLE_KEY`` is set (and
  ``SUPABASE_URL``, or it is derived from ``POSTGRES_HOST`` /
  ``SUPABASE_PROJECT_REF``; bucket name from ``SUPABASE_STORAGE_BUCKET``,
  default ``vyora-uploads``, created private if missing). If the bucket
  cannot be ensured at init time the session falls back to Postgres, so
  the upload never hard-fails on storage configuration. A session never
  switches backend mid-upload.

The chunk metadata rows in ``upload_chunks`` exist for both backends, so
the resume map / completion check are identical either way.

After completion the project row's ``file_path`` is ``chunked://<upload_id>``
and the bytes stay in chunk storage: they are streamed back with HTTP
Range support and forwarded to the Gemini Files API resumable-upload
session in bounded steps (see pipeline_service) without ever assembling
the whole file on the ephemeral function disk.
"""
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException

from app.database import get_db
from app.services.media_service import (
    SUPPORTED_MEDIA_EXTENSIONS,
    validate_media_header,
)

logger = logging.getLogger("vyora.chunked_upload")

# 4MiB raw chunk bodies stay safely under Vercel's ~4.5MB function
# request-body limit. There is NO limit on total file size / chunk count.
CHUNK_SIZE_BYTES = 4 * 1024 * 1024

CHUNKED_FILE_PATH_PREFIX = "chunked://"

# Test seam: tests may inject an httpx transport for the Supabase Storage
# backend. Production code always uses a real client.
_storage_transport: Optional[httpx.BaseTransport] = None


def is_chunked_file_path(file_path: Optional[str]) -> bool:
    return bool(file_path) and file_path.startswith(CHUNKED_FILE_PATH_PREFIX)


def upload_id_from_file_path(file_path: str) -> str:
    return file_path[len(CHUNKED_FILE_PATH_PREFIX):]


def expected_chunk_size(total_size: int, chunk_size: int, index: int) -> int:
    start = index * chunk_size
    return max(0, min(chunk_size, total_size - start))


# ---------------------------------------------------------------------------
# Supabase Storage backend configuration (optional)
# ---------------------------------------------------------------------------

def _supabase_storage_config() -> Optional[Dict[str, str]]:
    """Return {url, key, bucket} when Supabase Storage is configured.

    Only the service-role key is a genuinely new variable; the project URL
    is derived from the existing Postgres configuration when SUPABASE_URL
    is not set. Returns None (=> Postgres backend) when no key is set.
    The key value is never logged or returned.
    """
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        return None
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    if not url:
        ref = os.environ.get("SUPABASE_PROJECT_REF") or ""
        if not ref:
            host = os.environ.get("POSTGRES_HOST", "")
            parts = host.split(".")
            ref = parts[1] if len(parts) > 2 and parts[0] == "db" else ""
        if ref:
            url = f"https://{ref}.supabase.co"
    if not url:
        return None
    bucket = os.environ.get("SUPABASE_STORAGE_BUCKET") or "vyora-uploads"
    return {"url": url, "key": key, "bucket": bucket}


def _storage_client(cfg: Dict[str, str]) -> httpx.Client:
    return httpx.Client(
        base_url=cfg["url"],
        headers={
            "Authorization": f"Bearer {cfg['key']}",
            "apikey": cfg["key"],
        },
        timeout=60.0,
        transport=_storage_transport,
    )


def _ensure_storage_bucket(cfg: Dict[str, str]) -> bool:
    """Create the private bucket if missing. False => caller falls back."""
    try:
        with _storage_client(cfg) as client:
            res = client.post(
                "/storage/v1/bucket",
                json={"id": cfg["bucket"], "name": cfg["bucket"], "public": False},
            )
            # 200 created; 400/409 "already exists" is also fine.
            if res.status_code in (200, 201, 400, 409):
                return True
            logger.warning(
                "Supabase Storage bucket ensure failed (HTTP %s); "
                "falling back to Postgres chunk storage.",
                res.status_code,
            )
            return False
    except Exception as exc:  # network/config problem -> Postgres fallback
        logger.warning(
            "Supabase Storage unreachable (%s); falling back to Postgres "
            "chunk storage.",
            exc.__class__.__name__,
        )
        return False


def _storage_object_path(upload_id: str, index: int) -> str:
    return f"{upload_id}/{index:08d}"


def _storage_put_chunk(cfg: Dict[str, str], upload_id: str, index: int, data: bytes) -> None:
    path = _storage_object_path(upload_id, index)
    with _storage_client(cfg) as client:
        res = client.post(
            f"/storage/v1/object/{cfg['bucket']}/{path}",
            content=data,
            headers={
                "Content-Type": "application/octet-stream",
                "x-upsert": "true",
            },
        )
    if res.status_code not in (200, 201):
        raise HTTPException(
            status_code=502,
            detail=f"Chunk storage failed (HTTP {res.status_code}). Please retry the upload.",
        )


def _storage_get_range(
    cfg: Dict[str, str], upload_id: str, index: int, start: int, length: int
) -> bytes:
    path = _storage_object_path(upload_id, index)
    with _storage_client(cfg) as client:
        res = client.get(
            f"/storage/v1/object/{cfg['bucket']}/{path}",
            headers={"Range": f"bytes={start}-{start + length - 1}"},
        )
    if res.status_code not in (200, 206):
        raise HTTPException(
            status_code=502,
            detail=f"Chunk storage read failed (HTTP {res.status_code}).",
        )
    if res.status_code == 200 and len(res.content) > length:
        # Server ignored the Range header and sent the whole object.
        return res.content[start:start + length]
    return res.content[:length]


def _storage_delete_session(cfg: Dict[str, str], upload_id: str) -> None:
    try:
        with _storage_client(cfg) as client:
            client.request(
                "DELETE",
                f"/storage/v1/object/{cfg['bucket']}",
                json={"prefixes": [f"{upload_id}/"]},
            )
    except Exception:
        logger.warning("Could not delete Supabase Storage chunks for %s", upload_id)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def _session_payload(row: Dict[str, Any], received: List[int]) -> Dict[str, Any]:
    return {
        "upload_id": row["upload_id"],
        "filename": row["filename"],
        "media_type": row["media_type"],
        "total_size": int(row["total_size"]),
        "chunk_size": int(row["chunk_size"]),
        "total_chunks": int(row["total_chunks"]),
        "storage_backend": row["storage_backend"],
        "status": row["status"],
        "project_id": row.get("project_id"),
        "received_chunks": received,
        "received_bytes": sum(
            expected_chunk_size(int(row["total_size"]), int(row["chunk_size"]), i)
            for i in received
        ),
    }


def _received_indices(cursor, upload_id: str) -> List[int]:
    cursor.execute(
        "SELECT chunk_index FROM upload_chunks WHERE upload_id = %s ORDER BY chunk_index",
        (upload_id,),
    )
    return [int(r["chunk_index"]) for r in cursor.fetchall()]


def get_session(upload_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM upload_sessions WHERE upload_id = %s", (upload_id,))
        row = cursor.fetchone()
        if not row:
            return None
        return _session_payload(dict(row), _received_indices(cursor, upload_id))


def init_upload_session(
    filename: str,
    total_size: int,
    fingerprint: Optional[str] = None,
) -> Dict[str, Any]:
    """Start (or resume) a chunked upload. No total-size limit."""
    orig_name = Path(filename or "media_file.mp4").name or "media_file.mp4"
    suffix = Path(orig_name).suffix.lower()
    if suffix not in SUPPORTED_MEDIA_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_MEDIA_EXTENSIONS.keys()))
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file extension '{suffix}'. Supported formats: {supported}.",
        )
    if not isinstance(total_size, int) or total_size <= 0:
        raise HTTPException(status_code=400, detail="File is empty (0 bytes).")

    media_type = "video" if SUPPORTED_MEDIA_EXTENSIONS[suffix].startswith("video/") else "audio"
    total_chunks = (total_size + CHUNK_SIZE_BYTES - 1) // CHUNK_SIZE_BYTES

    # Opportunistic GC: incomplete sessions idle for over 7 days are
    # abandoned; removing them frees chunk storage. Completed sessions
    # (the project's media) are never touched here.
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT upload_id FROM upload_sessions WHERE status = 'uploading' "
                "AND updated_at < CURRENT_TIMESTAMP - INTERVAL '7 days'"
            )
            stale = [r["upload_id"] for r in cursor.fetchall()]
        for stale_id in stale:
            delete_upload_session(stale_id)
    except Exception:
        logger.warning("Stale upload-session cleanup skipped", exc_info=True)

    with get_db() as conn:
        cursor = conn.cursor()
        # Resume: an identical in-progress upload (same fingerprint from
        # name+size+lastModified, same filename/size) continues where it
        # stopped instead of starting over.
        if fingerprint:
            cursor.execute(
                """
                SELECT * FROM upload_sessions
                WHERE fingerprint = %s AND filename = %s AND total_size = %s
                  AND status = 'uploading'
                ORDER BY created_at DESC LIMIT 1
                """,
                (fingerprint, orig_name, total_size),
            )
            existing = cursor.fetchone()
            if existing:
                payload = _session_payload(
                    dict(existing), _received_indices(cursor, existing["upload_id"])
                )
                payload["resumed"] = True
                return payload

        # Pick the storage backend for this session (never switches later).
        backend = "postgres"
        cfg = _supabase_storage_config()
        if cfg is not None and _ensure_storage_bucket(cfg):
            backend = "supabase"

        upload_id = uuid.uuid4().hex
        cursor.execute(
            """
            INSERT INTO upload_sessions
                (upload_id, fingerprint, filename, media_type, total_size,
                 chunk_size, total_chunks, storage_backend, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'uploading')
            """,
            (
                upload_id,
                fingerprint,
                orig_name,
                media_type,
                total_size,
                CHUNK_SIZE_BYTES,
                total_chunks,
                backend,
            ),
        )
        conn.commit()
        cursor.execute("SELECT * FROM upload_sessions WHERE upload_id = %s", (upload_id,))
        row = dict(cursor.fetchone())
    payload = _session_payload(row, [])
    payload["resumed"] = False
    return payload


def store_chunk(upload_id: str, index: int, data: bytes) -> Dict[str, Any]:
    """Store one chunk. Idempotent: re-sending an index overwrites it."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM upload_sessions WHERE upload_id = %s", (upload_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Upload session not found.")
        row = dict(row)
        if row["status"] != "uploading":
            raise HTTPException(
                status_code=409,
                detail=f"Upload session is {row['status']}; chunks are no longer accepted.",
            )
        total_chunks = int(row["total_chunks"])
        if index < 0 or index >= total_chunks:
            raise HTTPException(
                status_code=400,
                detail=f"Chunk index {index} out of range (0..{total_chunks - 1}).",
            )
        expected = expected_chunk_size(int(row["total_size"]), int(row["chunk_size"]), index)
        if len(data) > CHUNK_SIZE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Chunk exceeds the {CHUNK_SIZE_BYTES // (1024 * 1024)}MB per-chunk limit.",
            )
        if len(data) != expected:
            raise HTTPException(
                status_code=400,
                detail=f"Chunk {index} must be exactly {expected} bytes (got {len(data)}).",
            )

        if row["storage_backend"] == "supabase":
            cfg = _supabase_storage_config()
            if cfg is None:
                raise HTTPException(
                    status_code=502,
                    detail="Chunk storage is not configured on the server. Please retry later.",
                )
            _storage_put_chunk(cfg, upload_id, index, data)
            stored_data = None
        else:
            stored_data = data

        cursor.execute(
            """
            INSERT INTO upload_chunks (upload_id, chunk_index, size, data)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (upload_id, chunk_index)
            DO UPDATE SET size = EXCLUDED.size, data = EXCLUDED.data
            """,
            (upload_id, index, len(data), stored_data),
        )
        cursor.execute(
            "UPDATE upload_sessions SET updated_at = CURRENT_TIMESTAMP WHERE upload_id = %s",
            (upload_id,),
        )
        conn.commit()
        received = _received_indices(cursor, upload_id)
    return _session_payload(row, received)


def read_range(upload_id: str, start: int, length: int) -> bytes:
    """Read an arbitrary byte range of the assembled media from chunks.

    Used to forward bytes to Gemini and to stream playback; only the
    requested slice (<= a few MiB in practice) is held in memory.
    """
    if length <= 0:
        return b""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM upload_sessions WHERE upload_id = %s", (upload_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Upload session not found.")
        row = dict(row)
        chunk_size = int(row["chunk_size"])
        total_size = int(row["total_size"])
        start = max(0, start)
        end = min(total_size, start + length)  # exclusive
        if start >= end:
            return b""
        first = start // chunk_size
        last = (end - 1) // chunk_size

        cfg = None
        if row["storage_backend"] == "supabase":
            cfg = _supabase_storage_config()
            if cfg is None:
                raise HTTPException(
                    status_code=502,
                    detail="Chunk storage is not configured on the server.",
                )

        parts: List[bytes] = []
        for index in range(first, last + 1):
            chunk_start = index * chunk_size
            slice_start = max(start, chunk_start) - chunk_start
            slice_end = min(end, chunk_start + chunk_size) - chunk_start
            want = slice_end - slice_start
            if cfg is not None:
                parts.append(_storage_get_range(cfg, upload_id, index, slice_start, want))
            else:
                # substring() is 1-indexed for bytea.
                cursor.execute(
                    "SELECT substring(data FROM %s FOR %s) AS slice "
                    "FROM upload_chunks WHERE upload_id = %s AND chunk_index = %s",
                    (slice_start + 1, want, upload_id, index),
                )
                got = cursor.fetchone()
                if not got or got["slice"] is None:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Chunk {index} is missing; the upload is incomplete.",
                    )
                parts.append(bytes(got["slice"]))
        return b"".join(parts)


def complete_upload_session(upload_id: str) -> Dict[str, Any]:
    """Verify all chunks, validate the container header, create project.

    Returns the same MediaMetadata shape as POST /api/upload. Duration is
    0 until processing finishes (the whole file is never assembled just to
    probe it; Gemini's analysis sets the real duration on the project).
    Completing twice returns the same project (idempotent).
    """
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM upload_sessions WHERE upload_id = %s", (upload_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Upload session not found.")
        row = dict(row)
        if row["status"] == "complete" and row.get("project_id"):
            return {
                "file_id": row["project_id"],
                "filename": row["filename"],
                "media_type": row["media_type"],
                "duration_seconds": 0.0,
                "duration_formatted": "00:00",
                "file_size_bytes": int(row["total_size"]),
            }
        received = _received_indices(cursor, upload_id)
        total_chunks = int(row["total_chunks"])
        if len(received) != total_chunks:
            missing = sorted(set(range(total_chunks)) - set(received))
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Upload incomplete: {len(received)}/{total_chunks} chunks "
                    f"received; missing {missing[:10]}"
                    + ("..." if len(missing) > 10 else "")
                    + "."
                ),
            )

    # Magic-byte validation from the first chunk only — no size cap.
    header = read_range(upload_id, 0, min(65536, int(row["total_size"])))
    suffix = Path(row["filename"]).suffix.lower()
    is_valid, validation_msg = validate_media_header(suffix, header)
    if not is_valid:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE upload_sessions SET status = 'failed', "
                "updated_at = CURRENT_TIMESTAMP WHERE upload_id = %s",
                (upload_id,),
            )
            conn.commit()
        raise HTTPException(status_code=400, detail=validation_msg)

    project_id = str(uuid.uuid4())[:12]
    with get_db() as conn:
        cursor = conn.cursor()
        # Re-check under the write transaction so a double-complete race
        # creates exactly one project.
        cursor.execute(
            "SELECT status, project_id FROM upload_sessions WHERE upload_id = %s FOR UPDATE",
            (upload_id,),
        )
        current = cursor.fetchone()
        if current["status"] == "complete" and current["project_id"]:
            project_id = current["project_id"]
        else:
            cursor.execute(
                """
                INSERT INTO projects (id, user_id, title, description, media_type,
                                      filename, file_path, duration_seconds,
                                      duration_formatted, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    project_id,
                    "default_user",
                    row["filename"],
                    "Uploaded media awaiting AI knowledge extraction",
                    row["media_type"],
                    row["filename"],
                    f"{CHUNKED_FILE_PATH_PREFIX}{upload_id}",
                    0.0,
                    "00:00",
                    "QUEUED",
                ),
            )
            cursor.execute(
                "UPDATE upload_sessions SET status = 'complete', project_id = %s, "
                "updated_at = CURRENT_TIMESTAMP WHERE upload_id = %s",
                (project_id, upload_id),
            )
            conn.commit()

    return {
        "file_id": project_id,
        "filename": row["filename"],
        "media_type": row["media_type"],
        "duration_seconds": 0.0,
        "duration_formatted": "00:00",
        "file_size_bytes": int(row["total_size"]),
    }


def session_for_project(project_id: str) -> Optional[Dict[str, Any]]:
    """Session payload for a chunked project, else None."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT file_path FROM projects WHERE id = %s", (project_id,))
        row = cursor.fetchone()
        if not row or not is_chunked_file_path(row["file_path"]):
            return None
        upload_id = upload_id_from_file_path(row["file_path"])
    return get_session(upload_id)


def delete_upload_session(upload_id: str) -> None:
    """Remove a session and its chunk bytes (project deletion cleanup)."""
    backend = None
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT storage_backend FROM upload_sessions WHERE upload_id = %s",
            (upload_id,),
        )
        row = cursor.fetchone()
        if row:
            backend = row["storage_backend"]
        cursor.execute("DELETE FROM upload_sessions WHERE upload_id = %s", (upload_id,))
        conn.commit()
    if backend == "supabase":
        cfg = _supabase_storage_config()
        if cfg is not None:
            _storage_delete_session(cfg, upload_id)


def chunked_range_stream(
    upload_id: str, range_header: Optional[str]
) -> Tuple[Any, int, int, int, str]:
    """HTTP Range streaming over chunk storage (mirrors media_service.range_stream)."""
    session = get_session(upload_id)
    if not session:
        raise HTTPException(status_code=404, detail="Media file not found")
    file_size = int(session["total_size"])
    suffix = Path(session["filename"]).suffix.lower()
    content_type = SUPPORTED_MEDIA_EXTENSIONS.get(suffix, "application/octet-stream")

    start, end = 0, file_size - 1
    if range_header:
        try:
            parts = range_header.replace("bytes=", "").strip().split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
        except ValueError:
            start, end = 0, file_size - 1
    start = max(0, min(start, file_size - 1))
    end = max(start, min(end, file_size - 1))

    def generator():
        offset = start
        slice_size = 1024 * 1024
        while offset <= end:
            want = min(slice_size, end - offset + 1)
            data = read_range(upload_id, offset, want)
            if not data:
                break
            yield data
            offset += len(data)

    return generator(), start, end, file_size, content_type
