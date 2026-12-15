import asyncio
import json
import os
import uuid
import time
from pathlib import Path
from typing import Optional, Dict, Any
import httpx

from app.database import get_db
from app.config import UPLOAD_DIR, BASE_DIR, get_api_key
from app.services.gemini_extractor import (
    extract_media_knowledge,
    get_cached_result,
    sanitize_error_message,
    ExtractionStepPending,
)
from app.services.chunked_upload_service import (
    CHUNK_SIZE_BYTES,
    get_session as get_upload_session,
    read_range as read_chunk_range,
    session_for_project,
)
from app.services.model_discovery_service import (
    get_active_model_selection,
    format_model_display_name,
)
from app.services.media_service import (
    format_seconds,
    get_media_mime_type,
    SUPPORTED_MEDIA_EXTENSIONS,
)
from app.services.diagnostic_logger import log_diagnostic

# In-memory job tracker for immediate reactivity
ACTIVE_JOBS: Dict[str, Dict[str, Any]] = {}

# Stale job timeout in seconds (15 minutes for long video inference)
JOB_INACTIVITY_TIMEOUT_SECONDS = 900.0

def recover_all_stale_jobs() -> int:
    """
    On startup or health recovery, mark any in-flight jobs in the database
    that are not actively held in ACTIVE_JOBS as FAILED so they never block users.
    """
    active_ids = list(ACTIVE_JOBS.keys())
    with get_db() as conn:
        cursor = conn.cursor()
        if active_ids:
            placeholders = ",".join("%s" for _ in active_ids)
            cursor.execute(f"""
                UPDATE processing_jobs
                SET stage = 'FAILED',
                    progress_percent = 0.0,
                    message = 'Processing was interrupted by a service restart. Ready to retry.',
                    error_message = 'Service restarted while job was in-flight.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE stage NOT IN ('COMPLETED', 'FAILED')
                  AND step_state IS NULL
                  AND job_id NOT IN ({placeholders})
            """, active_ids)
        else:
            cursor.execute("""
                UPDATE processing_jobs
                SET stage = 'FAILED',
                    progress_percent = 0.0,
                    message = 'Processing was interrupted by a service restart. Ready to retry.',
                    error_message = 'Service restarted while job was in-flight.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE stage NOT IN ('COMPLETED', 'FAILED')
                  AND step_state IS NULL
            """)
        count = cursor.rowcount
        conn.commit()
        return count

def get_active_job_for_project(project_id: str) -> Optional[Dict[str, Any]]:
    """
    Check in-memory and database for an actively running processing job.
    Accurately detects abandoned or stale jobs (e.g. from service restarts)
    and transitions them to FAILED so a fresh attempt is never blocked.
    """
    now = time.time()
    stale_in_memory = []

    # 1. Inspect in-memory active jobs
    for jid, job in ACTIVE_JOBS.items():
        if job.get("project_id") == project_id and job.get("stage") not in ("COMPLETED", "FAILED"):
            last_update = job.get("updated_at", 0)
            if (now - last_update) > JOB_INACTIVITY_TIMEOUT_SECONDS:
                stale_in_memory.append(jid)
            else:
                # Genuinely active job running in current process
                return job

    # Stepped (chunked-media) jobs are resumable across invocations: a
    # quiet in-memory entry is not a stall, polling advances the next step.
    for jid in list(stale_in_memory):
        if _load_step_state(jid) is not None:
            return ACTIVE_JOBS[jid]

    # Clean up any stalled in-memory jobs
    for jid in stale_in_memory:
        update_job_status(
            jid,
            "FAILED",
            0.0,
            "Processing stalled or timed out after 5 minutes of inactivity. Ready to retry.",
            error="Worker inactivity timeout",
            project_id=project_id,
        )
        if jid in ACTIVE_JOBS:
            del ACTIVE_JOBS[jid]

    # 2. Inspect database for unfinalized jobs from prior runs
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT * FROM processing_jobs 
            WHERE project_id = %s AND stage NOT IN ('COMPLETED', 'FAILED')
            ORDER BY created_at DESC LIMIT 1
            """,
            (project_id,)
        )
        row = cursor.fetchone()
        if row:
            if row.get("step_state"):
                # Stepped job from a previous invocation: resumable, not
                # abandoned. Return it so the caller polls/advances it.
                job = dict(row)
                job.pop("step_state", None)
                job.pop("step_lease_until", None)
                return job
            # Job is in DB but NOT running in current process memory: it was abandoned by a restart
            stale_id = row["job_id"]
            cursor.execute("""
                UPDATE processing_jobs
                SET stage = 'FAILED',
                    progress_percent = 0.0,
                    message = 'Previous processing attempt was interrupted (server restart). Ready to retry.',
                    error_message = 'Job was interrupted before completion. You can restart processing.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE job_id = %s
            """, (stale_id,))
            conn.commit()
            # Return None so start_processing can immediately initiate a fresh job
            return None

    return None

def update_job_status(
    job_id: str,
    stage: str,
    progress: float,
    message: str,
    error: Optional[str] = None,
    project_id: Optional[str] = None,
    selected_model: Optional[str] = None,
    model_selection_mode: Optional[str] = None,
    fallback_history: Optional[str] = None,
    correlation_id: Optional[str] = None,
    renew_lease: bool = False,
):
    current = ACTIVE_JOBS.get(job_id, {})
    model = selected_model or current.get("selected_model")
    mode = model_selection_mode or current.get("model_selection_mode", "automatic")
    fb_hist = fallback_history or current.get("fallback_history")
    corr_id = correlation_id or current.get("correlation_id", job_id[:8])

    ACTIVE_JOBS[job_id] = {
        "job_id": job_id,
        "correlation_id": corr_id,
        "project_id": project_id or current.get("project_id"),
        "stage": stage,
        "progress_percent": progress,
        "message": message,
        "error_message": error,
        "selected_model": model,
        "model_selection_mode": mode,
        "fallback_history": fb_hist,
        "updated_at": time.time(),
    }
    with get_db() as conn:
        cursor = conn.cursor()
        if renew_lease:
            # Heartbeat from a stepped job: keep other invocations from
            # claiming the step while this one is still working.
            cursor.execute("""
            UPDATE processing_jobs
            SET stage = %s, progress_percent = %s, message = %s, error_message = %s,
                selected_model = %s, model_selection_mode = %s, fallback_history = %s,
                correlation_id = %s, updated_at = CURRENT_TIMESTAMP,
                step_lease_until = CURRENT_TIMESTAMP + (%s || ' seconds')::interval
            WHERE job_id = %s
            """, (stage, progress, message, error, model, mode, fb_hist, corr_id,
                  str(STEP_LEASE_SECONDS), job_id))
        else:
            cursor.execute("""
            UPDATE processing_jobs
            SET stage = %s, progress_percent = %s, message = %s, error_message = %s,
                selected_model = %s, model_selection_mode = %s, fallback_history = %s,
                correlation_id = %s, updated_at = CURRENT_TIMESTAMP
            WHERE job_id = %s
            """, (stage, progress, message, error, model, mode, fb_hist, corr_id, job_id))
        conn.commit()

def _persist_analysis_results(project_id: str, analysis, final_model) -> None:
    """Persist a finished analysis (project, summary, chapters,
    transcript, scenes, entities). Shared by the single-invocation
    pipeline and the stepped chunked-media pipeline (step 3)."""
    with get_db() as conn:
        cursor = conn.cursor()

        # Update project info
        cursor.execute("""
        UPDATE projects
        SET title = %s, description = %s, duration_seconds = %s, duration_formatted = %s, status = 'COMPLETED', selected_model = %s
        WHERE id = %s
        """, (
            analysis.title,
            analysis.overview,
            analysis.duration_seconds,
            analysis.duration_formatted,
            final_model,
            project_id
        ))

        # Save summary
        cursor.execute("""
        INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways, action_items, sentiment_and_tone, tldr_one_line, tldr_short, simple_summary, summary_localized, key_takeaways_localized, summary_language)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (project_id) DO UPDATE SET
            overview = EXCLUDED.overview,
            executive_summary = EXCLUDED.executive_summary,
            key_takeaways = EXCLUDED.key_takeaways,
            action_items = EXCLUDED.action_items,
            sentiment_and_tone = EXCLUDED.sentiment_and_tone,
            tldr_one_line = EXCLUDED.tldr_one_line,
            tldr_short = EXCLUDED.tldr_short,
            simple_summary = EXCLUDED.simple_summary,
            summary_localized = EXCLUDED.summary_localized,
            key_takeaways_localized = EXCLUDED.key_takeaways_localized,
            summary_language = EXCLUDED.summary_language
        """, (
            project_id,
            analysis.overview,
            analysis.executive_summary,
            json.dumps([t.model_dump() for t in analysis.key_takeaways]),
            json.dumps([a.model_dump() for a in analysis.action_items]),
            json.dumps(analysis.sentiment_and_tone),
            getattr(analysis, "tldr_one_line", "") or "",
            getattr(analysis, "tldr_short", "") or "",
            getattr(analysis, "simple_summary", "") or "",
            getattr(analysis, "summary_localized", "") or "",
            json.dumps(getattr(analysis, "key_takeaways_localized", []) or []),
            getattr(analysis, "summary_language", "English") or "English",
        ))

        # Clear previous entries if re-processing
        cursor.execute("DELETE FROM chapters WHERE project_id = %s", (project_id,))
        cursor.execute("DELETE FROM transcript_segments WHERE project_id = %s", (project_id,))
        cursor.execute("DELETE FROM visual_scenes WHERE project_id = %s", (project_id,))
        cursor.execute("DELETE FROM entities WHERE project_id = %s", (project_id,))

        # Insert chapters
        for ch in analysis.chapters:
            cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                project_id,
                ch.start_time,
                ch.start_time_formatted,
                ch.end_time,
                ch.end_time_formatted,
                ch.title,
                ch.summary,
                json.dumps(ch.key_moments)
            ))

        # Insert transcript
        for tr in analysis.transcript:
            cursor.execute("""
            INSERT INTO transcript_segments (project_id, start_time, start_time_formatted, end_time, end_time_formatted, speaker, text)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (
                project_id,
                tr.start_time,
                tr.start_time_formatted,
                tr.end_time,
                tr.end_time_formatted,
                tr.speaker,
                tr.text
            ))

        # Insert visual scenes
        for vs in analysis.visual_scenes:
            cursor.execute("""
            INSERT INTO visual_scenes (project_id, start_time, start_time_formatted, end_time, end_time_formatted, description, visual_elements, detected_text)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                project_id,
                vs.start_time,
                vs.start_time_formatted,
                vs.end_time,
                vs.end_time_formatted,
                vs.description,
                json.dumps(vs.visual_elements),
                json.dumps(vs.detected_text)
            ))

        # Insert entities
        for ent in analysis.entities:
            cursor.execute("""
            INSERT INTO entities (project_id, name, category, description, mentions_count, timestamps)
            VALUES (%s, %s, %s, %s, %s, %s)
            """, (
                project_id,
                ent.name,
                ent.category,
                ent.description,
                ent.mentions_count,
                json.dumps(ent.timestamps)
            ))

        conn.commit()


async def process_media_background_job(
    job_id: str,
    project_id: str,
    file_path: Path,
    api_key: Optional[str] = None,
    correlation_id: Optional[str] = None,
    summary_language: str = "English",
):
    job_start_time = time.time()
    corr_id = correlation_id or str(uuid.uuid4())[:8]
    resolved_model = None

    try:
        # Pre-resolve model for this job to lock it in and display it in progress status
        resolved_model, selection_mode, _ = get_active_model_selection(api_key=api_key)
        disp_name = format_model_display_name(resolved_model)

        def on_stage(stage: str, progress: float, message: str):
            update_job_status(
                job_id,
                stage,
                progress,
                message,
                project_id=project_id,
                selected_model=resolved_model,
                model_selection_mode=selection_mode,
                correlation_id=corr_id,
            )

        # Initial stages
        on_stage("UPLOADING", 10.0, f"Initializing pipeline with {disp_name} ({selection_mode})...")
        on_stage("VALIDATING", 20.0, "Verifying media container integrity and decoding temporal streams...")

        # Run multimodal extraction with Gemini (or cached/demo data)
        try:
            analysis = await extract_media_knowledge(
                project_id,
                api_key=api_key,
                on_stage=on_stage,
                selected_model_override=resolved_model,
                job_id=job_id,
                correlation_id=corr_id,
                summary_language=summary_language,
            )
        except Exception as e:
            # Only allow demo cache for the pre-seeded demo presentation; real user projects fail truthfully
            if project_id == "demo_presentation":
                cached = get_cached_result(project_id)
                if cached:
                    analysis = cached
                else:
                    raise e
            else:
                raise e

        # If a fallback happened during extraction, update resolved_model to match analysis.selected_model
        final_model = getattr(analysis, "selected_model", None) or resolved_model
        final_mode = getattr(analysis, "model_selection_mode", None) or selection_mode

        # Saving structured intelligence
        on_stage("SAVING_RESULTS", 95.0, f"Persisting structured knowledge (analyzed with {format_model_display_name(final_model)})...")
        log_diagnostic(
            event="RESULTS_SAVED",
            job_id=job_id,
            correlation_id=corr_id,
            stage="SAVING_RESULTS",
            elapsed_seconds=time.time() - job_start_time,
            status="INFO",
            model_id=final_model,
            file_id=project_id,
        )
        
        _persist_analysis_results(project_id, analysis, final_model)

        update_job_status(
            job_id,
            "COMPLETED",
            100.0,
            f"Knowledge extraction complete! Analyzed with {format_model_display_name(final_model)}.",
            project_id=project_id,
            selected_model=final_model,
            model_selection_mode=final_mode,
            correlation_id=corr_id,
        )
        log_diagnostic(
            event="JOB_COMPLETED",
            job_id=job_id,
            correlation_id=corr_id,
            stage="COMPLETED",
            elapsed_seconds=time.time() - job_start_time,
            status="SUCCESS",
            model_id=final_model,
            file_id=project_id,
        )

        # Auto-preparation (step 2): the job is already COMPLETED so the
        # user can open the workspace right away; pre-generate quiz,
        # flashcards, exam note, exam questions and mind-map in the
        # background of this same invocation so every feature tab shows
        # ready content with no Generate click. Best-effort and
        # resumable — anything unfinished here is continued by the
        # prepare endpoint when the project is opened.
        try:
            from app.services.preparation_service import prepare_project_features
            await prepare_project_features(project_id, api_key=api_key)
        except Exception as prep_exc:
            log_diagnostic(
                event="PREPARATION_DEFERRED",
                job_id=job_id,
                correlation_id=corr_id,
                stage="COMPLETED",
                elapsed_seconds=time.time() - job_start_time,
                status="INFO",
                error_class=prep_exc.__class__.__name__,
                error_message=sanitize_error_message(prep_exc),
                model_id=final_model,
                file_id=project_id,
            )

    except Exception as exc:
        sanitized_err = sanitize_error_message(exc)
        update_job_status(
            job_id,
            "FAILED",
            0.0,
            f"Processing failed: {sanitized_err}",
            error=sanitized_err,
            project_id=project_id,
            correlation_id=corr_id,
        )
        log_diagnostic(
            event="JOB_FAILED",
            job_id=job_id,
            correlation_id=corr_id,
            stage="FAILED",
            elapsed_seconds=time.time() - job_start_time,
            status="ERROR",
            error_class=exc.__class__.__name__,
            error_message=sanitized_err,
            model_id=resolved_model,
            file_id=project_id,
        )
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE projects SET status = 'FAILED' WHERE id = %s", (project_id,))
            conn.commit()



# ---------------------------------------------------------------------------
# Stepped processing for chunked media (step 3: unlimited-length media)
#
# A chunked project's bytes never touch the ephemeral function disk. The
# job advances in bounded steps, each safe to run in a fresh serverless
# invocation, with all state in processing_jobs.step_state (JSON):
#
#   phase "gemini_upload": forward chunk-storage bytes to a Gemini Files
#       API resumable-upload session (the same protocol the google-genai
#       SDK uses), persisting the session URL + byte offset after every
#       4MiB slice. One step forwards at most VYORA_STEP_FORWARD_MAX_BYTES
#       (default 64MiB) and at most VYORA_STEP_TIME_BUDGET_SECONDS
#       (default 45s). On resume the server-side offset is queried first,
#       so a slice whose response was lost is never re-sent or skipped.
#   phase "gemini_wait": one Files API state check per step until ACTIVE.
#   phase "extract": one extraction stage per step (overview / chapters /
#       scenes), each checkpointed into step_state, reusing the persisted
#       Gemini file reference. No stage is ever regenerated.
#
# Exactly one invocation advances a job at a time (step_lease_until claim;
# heartbeats renew it). Drivers: the background loop started by
# POST /api/process/start, and the frontend's existing GET /api/jobs/{id}
# polling, which advances one bounded step when no lease is held. So even
# if an invocation is killed mid-job, the next poll resumes the work.
# The user's Gemini API key is never stored: it comes from the server
# environment or the per-request header on each advancing call.
#
# Honest platform limit: the Gemini Files API accepts at most ~2GB per
# file. Uploads of any size are accepted and stored, but a single file
# above that cannot be handed to Gemini as one file (splitting arbitrary
# containers would need ffmpeg, which the Vercel Python runtime does not
# provide); such a job fails with a clear message instead of a size
# rejection at upload time.
# ---------------------------------------------------------------------------

STEP_LEASE_SECONDS = 300
GEMINI_MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com"

# Test seam: tests may inject an httpx transport for the Gemini Files API.
_gemini_transport: Optional[httpx.AsyncBaseTransport] = None


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def _step_forward_max_bytes() -> int:
    return _env_int("VYORA_STEP_FORWARD_MAX_BYTES", 64 * 1024 * 1024)


def _step_time_budget_seconds() -> int:
    return _env_int("VYORA_STEP_TIME_BUDGET_SECONDS", 45)


def _step_invocation_budget_seconds() -> int:
    return _env_int("VYORA_STEP_INVOCATION_BUDGET_SECONDS", 240)


def initial_step_state(project_id: str, summary_language: str) -> Optional[Dict[str, Any]]:
    """Step state for a chunked project, else None (normal pipeline)."""
    session = session_for_project(project_id)
    if not session:
        return None
    # Re-processing a project whose media already reached Gemini skips
    # re-forwarding; if that reference has expired, the extract step
    # detects it and falls back to forwarding again.
    existing_ref = None
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT gemini_file_name FROM projects WHERE id = %s", (project_id,)
        )
        row = cursor.fetchone()
        if row:
            existing_ref = row.get("gemini_file_name")
    return {
        "version": 1,
        "phase": "extract" if existing_ref else "gemini_upload",
        "upload_id": session["upload_id"],
        "total_size": int(session["total_size"]),
        "filename": session["filename"],
        "summary_language": summary_language,
        "selected_model": None,
        "selection_mode": "automatic",
        "gemini_upload_url": None,
        "gemini_offset": 0,
        "gemini_file_name": existing_ref,
        "checkpoints": {},
        "attempts": 0,
    }


def _load_step_state(job_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT step_state FROM processing_jobs WHERE job_id = %s", (job_id,)
        )
        row = cursor.fetchone()
    if not row or not row.get("step_state"):
        return None
    try:
        return json.loads(row["step_state"])
    except (ValueError, TypeError):
        return None


def _save_step_state(job_id: str, state: Dict[str, Any]) -> None:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE processing_jobs SET step_state = %s, "
            "updated_at = CURRENT_TIMESTAMP WHERE job_id = %s",
            (json.dumps(state), job_id),
        )
        conn.commit()


def _claim_step(job_id: str) -> bool:
    """Atomically claim the right to advance this job (lease)."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE processing_jobs
            SET step_lease_until = CURRENT_TIMESTAMP + (%s || ' seconds')::interval
            WHERE job_id = %s AND step_state IS NOT NULL
              AND stage NOT IN ('COMPLETED', 'FAILED')
              AND (step_lease_until IS NULL OR step_lease_until < CURRENT_TIMESTAMP)
            """,
            (str(STEP_LEASE_SECONDS), job_id),
        )
        claimed = cursor.rowcount == 1
        conn.commit()
        return claimed


def _release_step(job_id: str) -> None:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE processing_jobs SET step_lease_until = NULL WHERE job_id = %s",
            (job_id,),
        )
        conn.commit()


def public_job_status(job_id: str) -> Optional[Dict[str, Any]]:
    """Job row safe to return from the API (internal step state stripped)."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM processing_jobs WHERE job_id = %s", (job_id,))
        row = cursor.fetchone()
    if not row:
        return None
    job = dict(row)
    job.pop("step_state", None)
    job.pop("step_lease_until", None)
    # Timestamps are not JSON-serialisable as-is for every client path.
    for key in ("created_at", "updated_at"):
        if job.get(key) is not None and not isinstance(job[key], str):
            job[key] = job[key].isoformat()
    return job


def is_stepped_job(job_id: str) -> bool:
    return _load_step_state(job_id) is not None


def _fail_stepped_job(job_id: str, project_id: str, state: Dict[str, Any], message: str) -> None:
    state["phase"] = "done"
    _save_step_state(job_id, state)
    update_job_status(
        job_id,
        "FAILED",
        0.0,
        f"Processing failed: {message}",
        error=message,
        project_id=project_id,
        selected_model=state.get("selected_model"),
        model_selection_mode=state.get("selection_mode", "automatic"),
    )
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE projects SET status = 'FAILED' WHERE id = %s", (project_id,))
        conn.commit()


# --- Gemini Files API resumable upload (same protocol as google-genai) ---

def _gemini_http_client(api_key: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"x-goog-api-key": api_key},
        timeout=120.0,
        transport=_gemini_transport,
    )


async def _gemini_start_upload(
    api_key: str, display_name: str, mime_type: str, total_size: int
) -> str:
    async with _gemini_http_client(api_key) as client:
        res = await client.post(
            f"{GEMINI_API_BASE_URL}/upload/v1beta/files",
            headers={
                "Content-Type": "application/json",
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(total_size),
                "X-Goog-Upload-Header-Content-Type": mime_type,
            },
            json={"file": {"display_name": display_name[:100]}},
        )
    if res.status_code not in (200, 201):
        raise httpx.HTTPStatusError(
            f"Gemini upload session start failed (HTTP {res.status_code})",
            request=res.request,
            response=res,
        )
    upload_url = res.headers.get("x-goog-upload-url") or res.headers.get("X-Goog-Upload-URL")
    if not upload_url:
        raise RuntimeError("Gemini did not return an upload URL.")
    return upload_url


async def _gemini_query_offset(api_key: str, upload_url: str) -> Optional[int]:
    """Server-side received offset, or None if the session is gone."""
    async with _gemini_http_client(api_key) as client:
        res = await client.post(
            upload_url,
            headers={"X-Goog-Upload-Command": "query", "Content-Length": "0"},
            content=b"",
        )
    if res.status_code in (404, 410):
        return None
    if res.status_code not in (200, 201):
        raise httpx.HTTPStatusError(
            f"Gemini upload query failed (HTTP {res.status_code})",
            request=res.request,
            response=res,
        )
    received = res.headers.get("x-goog-upload-size-received")
    return int(received) if received is not None else None


async def _gemini_send_slice(
    api_key: str, upload_url: str, offset: int, data: bytes, finalize: bool
) -> httpx.Response:
    command = "upload, finalize" if finalize else "upload"
    async with _gemini_http_client(api_key) as client:
        return await client.post(
            upload_url,
            headers={
                "X-Goog-Upload-Command": command,
                "X-Goog-Upload-Offset": str(offset),
                "Content-Length": str(len(data)),
            },
            content=data,
        )


async def _step_gemini_upload(
    job_id: str, project_id: str, state: Dict[str, Any], api_key: str
) -> None:
    total_size = int(state["total_size"])
    if total_size > GEMINI_MAX_FILE_BYTES:
        _fail_stepped_job(
            job_id,
            project_id,
            state,
            "This file is larger than the Gemini Files API limit of 2GB per "
            "file, so it cannot be analyzed as a single file. The upload "
            "itself was accepted and stored; please split the recording "
            "into parts under 2GB and upload each part.",
        )
        return

    suffix = Path(state["filename"]).suffix.lower()
    mime_type = SUPPORTED_MEDIA_EXTENSIONS.get(suffix, "application/octet-stream")
    deadline = time.time() + _step_time_budget_seconds()
    max_bytes = _step_forward_max_bytes()

    try:
        if state.get("gemini_upload_url"):
            # Resume: trust the server-side offset, not our last write.
            server_offset = await _gemini_query_offset(api_key, state["gemini_upload_url"])
            if server_offset is None:
                state["gemini_upload_url"] = None
                state["gemini_offset"] = 0
            else:
                state["gemini_offset"] = server_offset
        if not state.get("gemini_upload_url"):
            state["gemini_upload_url"] = await _gemini_start_upload(
                api_key, state["filename"], mime_type, total_size
            )
            state["gemini_offset"] = 0
            _save_step_state(job_id, state)

        sent_this_step = 0
        while int(state["gemini_offset"]) < total_size:
            offset = int(state["gemini_offset"])
            # Gemini resumable upload granularity is 8MiB (the google-genai
            # SDK's CHUNK_SIZE); a smaller non-final slice is rejected with
            # HTTP 400 (verified live 2026-12-15). read_chunk_range spans
            # stored 4MiB chunks, so forward 8MiB slices.
            want = min(8 * 1024 * 1024, total_size - offset)
            if sent_this_step > 0 and (
                sent_this_step + want > max_bytes or time.time() >= deadline
            ):
                break  # bounded step: continue in the next invocation
            data = await asyncio.to_thread(
                read_chunk_range, state["upload_id"], offset, want
            )
            if len(data) != want:
                raise RuntimeError("Stored chunk data is incomplete.")
            finalize = offset + want >= total_size
            res = await _gemini_send_slice(
                api_key, state["gemini_upload_url"], offset, data, finalize
            )
            if res.status_code in (404, 410):
                # Session expired: restart forwarding next step.
                state["gemini_upload_url"] = None
                state["gemini_offset"] = 0
                _save_step_state(job_id, state)
                update_job_status(
                    job_id, "SENDING_TO_AI", 10.0,
                    "Upload session expired; restarting transfer to AI engine...",
                    project_id=project_id,
                    selected_model=state.get("selected_model"),
                    renew_lease=True,
                )
                return
            if res.status_code not in (200, 201):
                raise httpx.HTTPStatusError(
                    f"Gemini upload slice failed (HTTP {res.status_code}): "
                    f"{res.text[:300]}",
                    request=res.request,
                    response=res,
                )
            state["gemini_offset"] = offset + want
            state["attempts"] = 0
            sent_this_step += want
            _save_step_state(job_id, state)
            pct = 10.0 + 40.0 * (state["gemini_offset"] / total_size)
            update_job_status(
                job_id, "SENDING_TO_AI", round(pct, 1),
                f"Sending media to AI engine ({int(state['gemini_offset'] * 100 / total_size)}%)...",
                project_id=project_id,
                selected_model=state.get("selected_model"),
                renew_lease=True,
            )
            if finalize:
                file_name = None
                try:
                    file_name = (res.json().get("file") or {}).get("name")
                except Exception:
                    file_name = None
                if not file_name:
                    raise RuntimeError("Gemini upload finalized without a file reference.")
                state["gemini_file_name"] = file_name
                state["phase"] = "gemini_wait"
                _save_step_state(job_id, state)
                with get_db() as conn:
                    cursor = conn.cursor()
                    cursor.execute(
                        "UPDATE projects SET gemini_file_name = %s WHERE id = %s",
                        (file_name, project_id),
                    )
                    conn.commit()
                update_job_status(
                    job_id, "SENDING_TO_AI", 50.0,
                    "Gemini processing video frames & audio tracks...",
                    project_id=project_id,
                    selected_model=state.get("selected_model"),
                    renew_lease=True,
                )
                return
    except (httpx.HTTPError, RuntimeError) as exc:
        # Transient transfer problem: keep the state, retry next step.
        # Only give up after many consecutive failures with no progress.
        state["attempts"] = int(state.get("attempts", 0)) + 1
        _save_step_state(job_id, state)
        message = sanitize_error_message(exc)
        if state["attempts"] >= 12:
            _fail_stepped_job(
                job_id, project_id, state,
                f"Transfer to the AI engine kept failing: {message}",
            )
        else:
            update_job_status(
                job_id, "SENDING_TO_AI",
                10.0 + 40.0 * (int(state.get("gemini_offset", 0)) / max(total_size, 1)),
                "Transfer to AI engine interrupted; resuming automatically...",
                project_id=project_id,
                selected_model=state.get("selected_model"),
                renew_lease=True,
            )


async def _step_gemini_wait(
    job_id: str, project_id: str, state: Dict[str, Any], api_key: str
) -> None:
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=api_key.strip(),
        http_options=types.HttpOptions(timeout=60000),
    )
    try:
        candidate = await asyncio.to_thread(
            client.files.get, name=state["gemini_file_name"]
        )
    except Exception:
        # Reference expired/unreachable: forward the bytes again.
        state["phase"] = "gemini_upload"
        state["gemini_upload_url"] = None
        state["gemini_offset"] = 0
        state["gemini_file_name"] = None
        _save_step_state(job_id, state)
        return
    state_str = str(getattr(candidate, "state", "") or "")
    if state_str.endswith("FAILED"):
        _fail_stepped_job(
            job_id, project_id, state,
            "Gemini failed to process this media file.",
        )
    elif state_str.endswith("PROCESSING"):
        update_job_status(
            job_id, "SENDING_TO_AI", 55.0,
            "Gemini processing video frames & audio tracks...",
            project_id=project_id,
            selected_model=state.get("selected_model"),
            renew_lease=True,
        )
    else:
        state["phase"] = "extract"
        _save_step_state(job_id, state)
        update_job_status(
            job_id, "ANALYZING_VIDEO", 68.0,
            "Analyzing media with AI engine...",
            project_id=project_id,
            selected_model=state.get("selected_model"),
            renew_lease=True,
        )


async def _step_extract(
    job_id: str, project_id: str, state: Dict[str, Any], api_key: str,
    correlation_id: Optional[str],
) -> None:
    checkpoints: Dict[str, Any] = state.setdefault("checkpoints", {})

    def on_stage(stage: str, progress: float, message: str):
        update_job_status(
            job_id, stage, progress, message,
            project_id=project_id,
            selected_model=state.get("selected_model"),
            model_selection_mode=state.get("selection_mode", "automatic"),
            correlation_id=correlation_id,
            renew_lease=True,
        )

    def on_checkpoint(key: str, payload: Dict[str, Any]):
        checkpoints[key] = payload
        _save_step_state(job_id, state)

    try:
        analysis = await extract_media_knowledge(
            project_id,
            api_key=api_key,
            on_stage=on_stage,
            selected_model_override=state.get("selected_model"),
            job_id=job_id,
            correlation_id=correlation_id,
            summary_language=state.get("summary_language", "English"),
            checkpoints=checkpoints,
            on_checkpoint=on_checkpoint,
            stage_budget=1,
            wait_for_active=False,
        )
    except ExtractionStepPending as pending:
        if pending.reason == "processing":
            state["phase"] = "gemini_wait"
        elif pending.reason == "missing_file":
            state["phase"] = "gemini_upload"
            state["gemini_upload_url"] = None
            state["gemini_offset"] = 0
            state["gemini_file_name"] = None
        # "stage_budget": stay in extract; checkpoints already persisted.
        _save_step_state(job_id, state)
        return
    except Exception as exc:
        _fail_stepped_job(job_id, project_id, state, sanitize_error_message(exc))
        return

    final_model = getattr(analysis, "selected_model", None) or state.get("selected_model")
    final_mode = getattr(analysis, "model_selection_mode", None) or state.get(
        "selection_mode", "automatic"
    )
    on_stage("SAVING_RESULTS", 95.0, "Persisting structured knowledge...")
    _persist_analysis_results(project_id, analysis, final_model)
    state["phase"] = "done"
    _save_step_state(job_id, state)
    update_job_status(
        job_id, "COMPLETED", 100.0,
        f"Knowledge extraction complete! Analyzed with {format_model_display_name(final_model)}.",
        project_id=project_id,
        selected_model=final_model,
        model_selection_mode=final_mode,
        correlation_id=correlation_id,
    )
    # Auto-preparation (step 2), best-effort like the normal pipeline; it
    # is resumable and also backfilled when the project is opened, so it
    # does not hold this bounded step open.
    try:
        from app.services.preparation_service import prepare_project_features

        asyncio.get_running_loop().create_task(
            prepare_project_features(project_id, api_key=api_key)
        )
    except Exception:
        pass


async def advance_stepped_job(
    job_id: str, api_key: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Advance a stepped job by ONE bounded step (lease-guarded).

    Returns the public job status plus internal ``_advanced``/``_phase``
    markers for the driving loop (stripped before any API response), or
    None when the job does not exist. Non-stepped/terminal jobs and jobs
    leased by another invocation are returned unchanged.
    """
    status = public_job_status(job_id)
    if status is None:
        return None
    state = _load_step_state(job_id)
    if state is None or status.get("stage") in ("COMPLETED", "FAILED"):
        status["_advanced"] = False
        status["_phase"] = (state or {}).get("phase")
        return status
    if not _claim_step(job_id):
        status["_advanced"] = False
        status["_phase"] = state.get("phase")
        return status

    project_id = status["project_id"]
    try:
        key = get_api_key(api_key)
        if not key:
            update_job_status(
                job_id, status.get("stage") or "QUEUED",
                float(status.get("progress_percent") or 5.0),
                "Google Gemini API Key is required. Please set GEMINI_API_KEY "
                "in environment or configure it in Settings.",
                project_id=project_id,
                renew_lease=True,
            )
            result = public_job_status(job_id) or status
            result["_advanced"] = False
            result["_phase"] = state.get("phase")
            return result

        if not state.get("selected_model"):
            model, mode, _ = get_active_model_selection(api_key=key)
            state["selected_model"] = model
            state["selection_mode"] = mode
            _save_step_state(job_id, state)

        phase = state.get("phase")
        if phase == "gemini_upload":
            await _step_gemini_upload(job_id, project_id, state, key)
        elif phase == "gemini_wait":
            await _step_gemini_wait(job_id, project_id, state, key)
        elif phase == "extract":
            await _step_extract(
                job_id, project_id, state, key, status.get("correlation_id")
            )
        else:  # unknown/done: nothing to do
            pass
    except Exception as exc:
        # Unexpected step error: never surface a 500 to polling (the
        # frontend would give up); record it and let the next poll retry,
        # failing the job only after repeated failures with no progress.
        state["attempts"] = int(state.get("attempts", 0)) + 1
        _save_step_state(job_id, state)
        message = sanitize_error_message(exc)
        if state["attempts"] >= 12:
            _fail_stepped_job(job_id, project_id, state, message)
        else:
            update_job_status(
                job_id, status.get("stage") or "QUEUED",
                float(status.get("progress_percent") or 5.0),
                "Processing step interrupted; resuming automatically...",
                project_id=project_id,
                selected_model=state.get("selected_model"),
                renew_lease=True,
            )
    finally:
        _release_step(job_id)

    result = public_job_status(job_id) or status
    result["_advanced"] = True
    result["_phase"] = (_load_step_state(job_id) or {}).get("phase")
    return result


async def run_stepped_job_loop(job_id: str, api_key: Optional[str] = None) -> None:
    """Background driver: keep advancing steps within this invocation's
    budget. Whatever remains is resumed by job-status polling."""
    deadline = time.time() + _step_invocation_budget_seconds()
    while time.time() < deadline:
        result = await advance_stepped_job(job_id, api_key=api_key)
        if result is None or result.get("stage") in ("COMPLETED", "FAILED"):
            return
        if not result.get("_advanced"):
            return  # another invocation holds the lease / no key yet
        if result.get("_phase") == "gemini_wait":
            await asyncio.sleep(3)
