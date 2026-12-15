import os
import uuid
import json
import time
import shutil
import asyncio
from pathlib import Path
from typing import Optional, List, Dict, Any
from contextlib import asynccontextmanager

from fastapi import (
    FastAPI,
    UploadFile,
    File,
    Form,
    Header,
    Request,
    Response,
    HTTPException,
    status,
    BackgroundTasks,
    Query,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from pydantic import BaseModel, Field
from google import genai

from app.config import BASE_DIR, UPLOAD_DIR, SAMPLES_DIR, DATA_CACHE_DIR, get_api_key, DEFAULT_MODEL
from app.database import init_db, seed_demo_project_if_needed, get_db
from app.models.schemas import (
    MediaMetadata,
    MediaAnalysisResult,
    Chapter,
    TranscriptSegment,
    VisualScene,
    EntityItem,
    ActionItem,
    ChatRequest,
    ChatResponse,
    VerifyKeyRequest,
    VerifyKeyResponse,
    Quiz,
    QuizGenerateRequest,
    ExamQuestion,
    ConceptGraph,
    Flashcard,
    DEFAULT_SUMMARY_LANGUAGE,
    normalize_summary_language,
)
from app.services.media_service import (
    get_media_path,
    get_media_mime_type,
    range_stream,
    format_seconds,
    validate_media_file_content,
    inspect_media_file,
    cleanup_old_uploads,
    MAX_MEDIA_FILE_SIZE_BYTES,
)
from app.services.diagnostic_logger import log_diagnostic
from app.services.gemini_extractor import (
    extract_media_knowledge,
    get_cached_result,
    save_cache_result,
    sanitize_error_message,
    localize_analysis_text,
    generate_exam_note,
    generate_exam_questions,
    generate_mindmap,
    generate_concept_graph,
    explain_doubt,
)
from app.services.qa_service import answer_media_question
from app.services.quiz_service import generate_quiz, get_saved_quiz
from app.services.flashcard_service import (
    build_flashcard,
    delete_flashcard,
    get_flashcards,
    save_flashcard,
)
from app.services.model_discovery_service import (
    get_model_status_payload,
    get_active_model_selection,
    invalidate_model_cache,
    format_model_display_name,
    verify_gemini_key_lightweight,
)
from app.services.pipeline_service import (
    process_media_background_job,
    get_active_job_for_project,
    recover_all_stale_jobs,
    update_job_status,
    ACTIVE_JOBS,
    initial_step_state,
    advance_stepped_job,
    run_stepped_job_loop,
    is_stepped_job,
    public_job_status,
)
from app.services.chunked_upload_service import (
    init_upload_session,
    store_chunk,
    get_session as get_upload_session,
    complete_upload_session,
    delete_upload_session,
    chunked_range_stream,
    is_chunked_file_path,
    upload_id_from_file_path,
    CHUNK_SIZE_BYTES,
)
from app.services.url_ingestion_service import (
    ingest_remote_media_url,
    validate_url_security,
)
from app.services.preparation_service import (
    get_preparation_status,
    prepare_project_features,
    mark_feature_ready,
)

import logging
logger = logging.getLogger("vyora.api")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: initialize database and seed demo
    init_db()
    seed_demo_project_if_needed()
    recovered = recover_all_stale_jobs()
    cleaned = cleanup_old_uploads(max_age_hours=2.0, max_dir_size_mb=200)
    if recovered > 0:
        logger.info(f"[VYORA AI] Cleaned up {recovered} orphaned processing jobs from prior runs.")
    if cleaned > 0:
        logger.info(f"[VYORA AI] Cleaned up {cleaned} expired uploaded files.")
    logger.info(f"[VYORA AI] Initialized engine. Configured Gemini model: {DEFAULT_MODEL}")
    yield

app = FastAPI(
    title="VYORA AI — Video & Media Knowledge Extractor API",
    description="Multimodal knowledge extraction, chapter segmentation, OCR, 3D spatial mapping, and Q&A powered by Google Gemini",
    version="2.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ----------------- Models for New Endpoints -----------------
class NoteCreateRequest(BaseModel):
    title: str
    content: str
    timestamp_seconds: Optional[float] = None
    timestamp_formatted: Optional[str] = None

class BookmarkCreateRequest(BaseModel):
    label: str
    timestamp_seconds: float
    timestamp_formatted: str

class StartProcessingRequest(BaseModel):
    file_id: Optional[str] = None
    url: Optional[str] = None
    title: Optional[str] = None
    api_key: Optional[str] = None
    # Global user setting (frontend localStorage `vyora-summary-language`):
    # language for summary_localized / key_takeaways_localized. Default English.
    summary_language: Optional[str] = None

class LocalizeRequest(BaseModel):
    # Same global summary-language setting; same accepted values as
    # StartProcessingRequest.summary_language. Unknown values -> 400.
    language: str

class ExamNoteRequest(BaseModel):
    # Optional language override. If omitted, falls back to the project's
    # stored summary_language (or "English"). Same accepted values as the
    # global summary-language setting; unknown values -> 400.
    language: Optional[str] = None

class FlashcardCreateRequest(BaseModel):
    # The key takeaway this card is made from (required, non-empty).
    takeaway_text: str
    # Timestamp in the media the takeaway came from, if known.
    timestamp_seconds: Optional[float] = None
    # Language for the card text. Same accepted values as the global
    # summary-language setting; unknown values -> 400. ``summary_language``
    # is accepted as an alias. If both are omitted, the project's stored
    # summary_language (or "English") is used.
    language: Optional[str] = None
    summary_language: Optional[str] = None

class ExamQuestionsRequest(BaseModel):
    # Optional language override. If omitted, falls back to the project's
    # stored summary_language (or "English"). Same accepted values as the
    # global summary-language setting; unknown values -> 400.
    summary_language: Optional[str] = None

class MindMapRequest(BaseModel):
    # Optional language override. If omitted, falls back to the project's
    # stored summary_language (or "English"). Same accepted values as the
    # global summary-language setting; unknown values -> 400.
    summary_language: Optional[str] = None

class ConceptGraphRequest(BaseModel):
    # Optional language override. If omitted, falls back to the project's
    # stored summary_language (or "English"). Same accepted values as the
    # global summary-language setting; unknown values -> 400.
    summary_language: Optional[str] = None
    # Regenerate button: force a fresh graph even when a stored one exists
    # for the same language (normal calls return the stored graph).
    force: bool = False

class DoubtRequest(BaseModel):
    # The text the user did not understand: a chapter title/summary, a
    # key takeaway, or a transcript line.
    text: str
    timestamp_seconds: Optional[float] = None
    # Language for the explanation. Follows the global summary-language
    # convention: ``summary_language`` is the canonical parameter name
    # (same accepted values as StartProcessingRequest.summary_language,
    # unknown values -> 400); ``language`` is accepted as an alias.
    # If neither is given, falls back to the project's stored
    # summary_language (or "English").
    summary_language: Optional[str] = None
    language: Optional[str] = None

class IngestUrlRequest(BaseModel):
    url: str
    title: Optional[str] = None

class PrepareRequest(BaseModel):
    # Manual retry after a feature exhausted its automatic attempts.
    retry_failed: bool = False

class ChunkedUploadInitRequest(BaseModel):
    filename: str
    total_size: int
    # name+size+lastModified fingerprint from the browser, so an
    # interrupted upload of the same file resumes instead of restarting.
    fingerprint: Optional[str] = None

# ----------------- Health & Configuration -----------------
@app.get("/api/system/model-status")
async def get_system_model_status(x_gemini_api_key: Optional[str] = Header(None)):
    return get_model_status_payload(api_key=x_gemini_api_key, allow_network=True)

@app.get("/api/system/gemini-live-check")
async def gemini_live_health_check(x_gemini_api_key: Optional[str] = Header(None)):
    """
    Performs a real, minimal Gemini text-generation health check separately from video processing.
    Directly distinguishes API key and model connectivity issues from media ingestion problems.
    """
    import time
    from google.genai import types
    key = x_gemini_api_key or get_api_key()
    if not key or not key.strip():
        return {
            "status": "error",
            "valid": False,
            "error_type": "MISSING_KEY",
            "message": "No Gemini API key is configured. Please provide an API key.",
        }

    start_time = time.time()
    try:
        active_model, selection_mode, _ = get_active_model_selection(api_key=key)
        client = genai.Client(
            api_key=key.strip(),
            http_options=types.HttpOptions(timeout=15000)
        )
        response = await asyncio.to_thread(
            client.models.generate_content,
            model=active_model,
            contents="Respond with only the single word 'HEALTHY'.",
        )
        resp_text = (getattr(response, "text", "") or "").strip()
        elapsed = time.time() - start_time
        return {
            "status": "ok",
            "valid": True,
            "model": active_model,
            "selection_mode": selection_mode,
            "response": resp_text,
            "latency_seconds": round(elapsed, 2),
            "message": f"Successfully performed live text inference with {active_model} in {elapsed:.2f}s."
        }
    except Exception as e:
        sanitized = sanitize_error_message(e)
        elapsed = time.time() - start_time
        err_lower = sanitized.lower()
        err_type = "API_KEY_INVALID" if ("401" in sanitized or "unauthenticated" in err_lower or "api_key_invalid" in err_lower) else "INFERENCE_ERROR"
        return {
            "status": "error",
            "valid": False,
            "error_type": err_type,
            "latency_seconds": round(elapsed, 2),
            "message": sanitized,
        }

@app.post("/api/system/model-cache/refresh")
async def refresh_model_cache(x_gemini_api_key: Optional[str] = Header(None)):
    invalidate_model_cache(api_key=x_gemini_api_key)
    return get_model_status_payload(api_key=x_gemini_api_key, allow_network=True)

@app.get("/api/config")
async def get_system_config(x_gemini_api_key: Optional[str] = Header(None)):
    payload = get_model_status_payload(api_key=x_gemini_api_key)
    server_key = get_api_key()
    has_server_key = bool(server_key and server_key.strip())
    has_user_key = bool(x_gemini_api_key and x_gemini_api_key.strip())
    return {
        "provider": "Google Gemini",
        "selection_mode": payload["selection_mode"],
        "configured_model": payload["selected_model"],
        "selected_model": payload["selected_model"],
        "display_model": payload["display_model"],
        "status": payload["status"],
        "has_api_key_configured": payload["has_api_key"],
        "server_api_key_configured": has_server_key,
        "user_api_key_provided": has_user_key,
        "compatible_models_count": payload["compatible_models_count"],
    }

@app.get("/health", tags=["Health"])
@app.get("/api/health", tags=["Health"])
async def health_check():
    has_env_key = bool(get_api_key())
    selected_model, selection_mode, _ = get_active_model_selection(allow_network=False)
    return {
        "status": "healthy",
        "service": "VYORA AI Media Knowledge Extractor",
        "provider": "Google Gemini",
        "selection_mode": selection_mode,
        "configured_model": selected_model,
        "selected_model": selected_model,
        "display_model": format_model_display_name(selected_model),
        "model": selected_model,
        "has_api_key_configured": has_env_key,
        "active_jobs_count": len(ACTIVE_JOBS),
    }

@app.get("/ready", tags=["Health"])
@app.get("/api/ready", tags=["Health"])
async def readiness_check():
    try:
        with get_db() as db:
            cursor = db.cursor()
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return {"status": "ready", "database": "connected"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Database not ready: {str(e)}")

@app.post("/api/verify-key", response_model=VerifyKeyResponse)
async def verify_api_key(req: VerifyKeyRequest):
    if not req.api_key or not req.api_key.strip():
        return VerifyKeyResponse(valid=False, message="API key is empty. Please enter a valid Gemini API key.")
    clean_key = req.api_key.strip()
    try:
        is_valid, msg, model_name = verify_gemini_key_lightweight(clean_key)
        return VerifyKeyResponse(valid=is_valid, message=msg)
    except Exception as e:
        sanitized = sanitize_error_message(e)
        return VerifyKeyResponse(valid=False, message=f"Verification failed: {sanitized}")

# ----------------- Projects API -----------------
@app.get("/api/projects")
async def list_projects(user_id: str = "default_user"):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT p.*, 
               (SELECT COUNT(*) FROM chapters WHERE project_id = p.id) as chapter_count,
               (SELECT COUNT(*) FROM transcript_segments WHERE project_id = p.id) as transcript_count
        FROM projects p
        ORDER BY p.created_at DESC
        """)
        rows = cursor.fetchall()
        projects = []
        for r in rows:
            projects.append({
                "id": r["id"],
                "title": r["title"],
                "description": r["description"],
                "media_type": r["media_type"],
                "filename": r["filename"],
                "source_url": r["source_url"] if "source_url" in r.keys() else None,
                "selected_model": r["selected_model"] if "selected_model" in r.keys() else None,
                "duration_seconds": r["duration_seconds"],
                "duration_formatted": r["duration_formatted"],
                "status": r["status"],
                "chapter_count": r["chapter_count"],
                "transcript_count": r["transcript_count"],
                "created_at": r["created_at"],
            })
        return projects

# ----------------- Cross-Video Search (Batch 3 feature 2) -----------------
def _escape_like_pattern(value: str) -> str:
    """Escape LIKE wildcards so a user query matches literally."""
    return (
        value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )


def _make_snippet(text: str, query: str, radius: int = 60) -> str:
    """Verbatim ~120-char window around the first match, match roughly centred."""
    idx = text.lower().find(query.lower())
    if idx < 0:
        snippet = text[:120]
        return snippet + ("…" if len(text) > 120 else "")
    start = max(0, idx - radius)
    end = min(len(text), idx + len(query) + radius)
    if start == 0:
        end = min(len(text), 120)
    if end == len(text):
        start = max(0, len(text) - 120)
    snippet = text[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    return snippet


def _parse_takeaway_texts(raw: Any) -> List[tuple]:
    """Stored key_takeaways JSON (strings or {text, timestamp_seconds} dicts)
    -> list of (text, timestamp_seconds-or-None)."""
    if not raw:
        return []
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if isinstance(items, (str, dict)):
        items = [items]
    parsed: List[tuple] = []
    for item in items or []:
        if isinstance(item, str):
            parsed.append((item, None))
        elif isinstance(item, dict):
            text = item.get("text") or ""
            ts = item.get("timestamp_seconds")
            parsed.append((text, float(ts) if ts is not None else None))
    return parsed


def _chapter_title_for_time(chapters: List[Dict[str, Any]], seconds: float) -> Optional[str]:
    """Title of the chapter a timestamp falls in (nearest preceding one
    when it falls between chapters, else None)."""
    best: Optional[str] = None
    for ch in chapters:
        if ch["start_time"] <= seconds < ch["end_time"]:
            return ch["title"]
        if ch["start_time"] <= seconds:
            best = ch["title"]
    return best


@app.get("/api/projects/search")
async def search_all_projects(
    q: Optional[str] = Query(None),
    language: Optional[str] = Query(None),
):
    """Cross-video search (Batch 3 feature 2): search ALL projects at once.

    Searches title, executive summary, key takeaways, chapter titles /
    summaries and transcript text with SQL ILIKE (no embeddings). Snippets
    are verbatim stored text (~120 chars around the match) — no
    translation, so ``language`` is accepted for API consistency (validated
    with the global summary-language convention, 400 on unknown values)
    but does not change the snippets. Returns a list grouped by project,
    most matches first, at most 3 matches per project, at most 20 projects.
    """
    query = (q or "").strip()
    if len(query) < 2 or len(query) > 200:
        raise HTTPException(
            status_code=400,
            detail="Search query must be between 2 and 200 characters.",
        )
    try:
        normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    pattern = f"%{_escape_like_pattern(query)}%"
    grouped: Dict[str, Dict[str, Any]] = {}

    def ensure(project_id: str, title: str) -> Dict[str, Any]:
        if project_id not in grouped:
            grouped[project_id] = {
                "project_id": project_id,
                "title": title,
                "matches": [],
                "match_count": 0,
            }
        return grouped[project_id]

    def add_match(
        project_id: str,
        title: str,
        source: str,
        text: str,
        chapter_title: Optional[str],
        timestamp_seconds: Optional[float],
    ) -> None:
        entry = ensure(project_id, title)
        entry["match_count"] += 1
        if len(entry["matches"]) >= 3:
            return
        entry["matches"].append({
            "snippet": _make_snippet(text, query),
            "source": source,
            "chapter_title": chapter_title,
            "timestamp_seconds": timestamp_seconds,
        })

    with get_db() as conn:
        cursor = conn.cursor()

        # 1. Project titles.
        cursor.execute(
            "SELECT id, title FROM projects WHERE title ILIKE %s",
            (pattern,),
        )
        titles = {r["id"]: r["title"] for r in cursor.fetchall()}
        for pid, title in titles.items():
            add_match(pid, title, "title", title, None, None)

        # 2. Executive summaries + key takeaways (stored as JSON text).
        cursor.execute(
            "SELECT project_id, executive_summary, key_takeaways "
            "FROM summaries "
            "WHERE executive_summary ILIKE %s OR key_takeaways::text ILIKE %s",
            (pattern, pattern),
        )
        summary_rows = cursor.fetchall()
        for row in summary_rows:
            pid = row["project_id"]
            title = titles.get(pid)
            if title is None:
                cursor.execute("SELECT title FROM projects WHERE id = %s", (pid,))
                prow = cursor.fetchone()
                if not prow:
                    continue
                title = prow["title"]
                titles[pid] = title
            if row["executive_summary"] and query.lower() in row["executive_summary"].lower():
                add_match(pid, title, "summary", row["executive_summary"], None, None)
            takeaways = _parse_takeaway_texts(row["key_takeaways"])
            for text, ts in takeaways:
                if query.lower() in text.lower():
                    add_match(pid, title, "takeaway", text, None, ts)

        # 3. Chapters (title or summary matches).
        cursor.execute(
            "SELECT project_id, title, summary, start_time FROM chapters "
            "WHERE title ILIKE %s OR summary ILIKE %s LIMIT 100",
            (pattern, pattern),
        )
        for row in cursor.fetchall():
            pid = row["project_id"]
            title = titles.get(pid)
            if title is None:
                cursor.execute("SELECT title FROM projects WHERE id = %s", (pid,))
                prow = cursor.fetchone()
                if not prow:
                    continue
                title = prow["title"]
                titles[pid] = title
            source_text = row["title"] if query.lower() in (row["title"] or "").lower() else (row["summary"] or "")
            if source_text:
                add_match(pid, title, "chapter", source_text, row["title"], float(row["start_time"]))

        # 4. Transcript segments (timestamped; chapter resolved below).
        cursor.execute(
            "SELECT project_id, text, start_time FROM transcript_segments "
            "WHERE text ILIKE %s ORDER BY project_id, start_time ASC LIMIT 200",
            (pattern,),
        )
        transcript_rows = cursor.fetchall()
        for row in transcript_rows:
            pid = row["project_id"]
            title = titles.get(pid)
            if title is None:
                cursor.execute("SELECT title FROM projects WHERE id = %s", (pid,))
                prow = cursor.fetchone()
                if not prow:
                    continue
                title = prow["title"]
                titles[pid] = title
            # Count the match even if the 3-match cap hides it; the
            # chapter name is resolved below.
            entry = ensure(pid, title)
            entry["match_count"] += 1
            if len(entry["matches"]) < 3:
                entry["matches"].append({
                    "snippet": _make_snippet(row["text"], query),
                    "source": "transcript",
                    "chapter_title": None,  # resolved below
                    "timestamp_seconds": float(row["start_time"]),
                })

        # Resolve chapter titles for takeaway (timestamped) and transcript
        # matches, from the chapter each timestamp falls in.
        if grouped:
            cursor.execute(
                "SELECT project_id, title, start_time, end_time FROM chapters "
                "WHERE project_id = ANY(%s) ORDER BY project_id, start_time ASC",
                (list(grouped.keys()),),
            )
            chapters_by_project: Dict[str, List[Dict[str, Any]]] = {}
            for row in cursor.fetchall():
                chapters_by_project.setdefault(row["project_id"], []).append(row)
            for pid, entry in grouped.items():
                chapters = chapters_by_project.get(pid, [])
                for match in entry["matches"]:
                    ts = match.get("timestamp_seconds")
                    if ts is not None and match.get("chapter_title") is None:
                        match["chapter_title"] = _chapter_title_for_time(chapters, ts)

    results = sorted(grouped.values(), key=lambda e: (-e["match_count"], e["title"]))
    return results[:20]


@app.get("/api/projects/{project_id}")
async def get_project_details(project_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            # Fallback to cached JSON if present
            cached = get_cached_result(project_id)
            if cached:
                return cached.model_dump()
            raise HTTPException(status_code=404, detail="Project not found")

        # Summary
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        overview = summary_row["overview"] if summary_row else proj["description"] or ""
        executive_summary = summary_row["executive_summary"] if summary_row else ""
        key_takeaways = json.loads(summary_row["key_takeaways"]) if summary_row and summary_row["key_takeaways"] else []
        action_items = json.loads(summary_row["action_items"]) if summary_row and summary_row["action_items"] else []
        sentiment_and_tone = json.loads(summary_row["sentiment_and_tone"]) if summary_row and summary_row["sentiment_and_tone"] else {}
        tldr_one_line = summary_row["tldr_one_line"] if summary_row and "tldr_one_line" in summary_row.keys() and summary_row["tldr_one_line"] else ""
        tldr_short = summary_row["tldr_short"] if summary_row and "tldr_short" in summary_row.keys() and summary_row["tldr_short"] else ""
        simple_summary = summary_row["simple_summary"] if summary_row and "simple_summary" in summary_row.keys() and summary_row["simple_summary"] else ""
        summary_localized = summary_row["summary_localized"] if summary_row and "summary_localized" in summary_row.keys() and summary_row["summary_localized"] else ""
        key_takeaways_localized = json.loads(summary_row["key_takeaways_localized"]) if summary_row and "key_takeaways_localized" in summary_row.keys() and summary_row["key_takeaways_localized"] else []
        summary_language = summary_row["summary_language"] if summary_row and "summary_language" in summary_row.keys() and summary_row["summary_language"] else DEFAULT_SUMMARY_LANGUAGE
        exam_note = None
        if summary_row and "exam_note" in summary_row.keys() and summary_row["exam_note"]:
            try:
                exam_note = json.loads(summary_row["exam_note"])
            except Exception:
                exam_note = None
        exam_note_language = summary_row["exam_note_language"] if summary_row and "exam_note_language" in summary_row.keys() and summary_row["exam_note_language"] else None
        exam_questions = None
        if summary_row and "exam_questions" in summary_row.keys() and summary_row["exam_questions"]:
            try:
                exam_questions = json.loads(summary_row["exam_questions"])
            except Exception:
                exam_questions = None
        exam_questions_language = summary_row["exam_questions_language"] if summary_row and "exam_questions_language" in summary_row.keys() and summary_row["exam_questions_language"] else None
        mindmap = None
        if summary_row and "mindmap" in summary_row.keys() and summary_row["mindmap"]:
            try:
                mindmap = json.loads(summary_row["mindmap"])
            except Exception:
                mindmap = None
        mindmap_language = summary_row["mindmap_language"] if summary_row and "mindmap_language" in summary_row.keys() and summary_row["mindmap_language"] else None
        concept_graph = None
        if summary_row and "concept_graph" in summary_row.keys() and summary_row["concept_graph"]:
            try:
                concept_graph = json.loads(summary_row["concept_graph"])
            except Exception:
                concept_graph = None
        concept_graph_language = summary_row["concept_graph_language"] if summary_row and "concept_graph_language" in summary_row.keys() and summary_row["concept_graph_language"] else None

        # Chapters
        cursor.execute("SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        chapters = []
        for c in cursor.fetchall():
            chapters.append({
                "start_time": c["start_time"],
                "start_time_formatted": c["start_time_formatted"],
                "end_time": c["end_time"],
                "end_time_formatted": c["end_time_formatted"],
                "title": c["title"],
                "summary": c["summary"] or "",
                "key_moments": json.loads(c["key_moments"]) if c["key_moments"] else [],
            })

        # Transcript
        cursor.execute("SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        transcript = []
        for t in cursor.fetchall():
            transcript.append({
                "start_time": t["start_time"],
                "start_time_formatted": t["start_time_formatted"],
                "end_time": t["end_time"],
                "end_time_formatted": t["end_time_formatted"],
                "speaker": t["speaker"] or "Speaker",
                "text": t["text"],
            })

        # Visual Scenes
        cursor.execute("SELECT * FROM visual_scenes WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        visual_scenes = []
        for v in cursor.fetchall():
            visual_scenes.append({
                "start_time": v["start_time"],
                "start_time_formatted": v["start_time_formatted"],
                "end_time": v["end_time"],
                "end_time_formatted": v["end_time_formatted"],
                "description": v["description"],
                "visual_elements": json.loads(v["visual_elements"]) if v["visual_elements"] else [],
                "detected_text": json.loads(v["detected_text"]) if v["detected_text"] else [],
            })

        # Entities
        cursor.execute("SELECT * FROM entities WHERE project_id = %s", (project_id,))
        entities = []
        for e in cursor.fetchall():
            entities.append({
                "name": e["name"],
                "category": e["category"],
                "description": e["description"] or "",
                "mentions_count": e["mentions_count"] or 1,
                "timestamps": json.loads(e["timestamps"]) if e["timestamps"] else [],
            })

        return {
            "file_id": proj["id"],
            "filename": proj["filename"],
            "media_type": proj["media_type"],
            "source_url": proj["source_url"] if "source_url" in proj.keys() else None,
            "selected_model": proj["selected_model"] if "selected_model" in proj.keys() else None,
            "duration_seconds": proj["duration_seconds"],
            "duration_formatted": proj["duration_formatted"],
            "title": proj["title"],
            "overview": overview,
            "executive_summary": executive_summary,
            "key_takeaways": key_takeaways,
            "tldr_one_line": tldr_one_line,
            "tldr_short": tldr_short,
            "simple_summary": simple_summary,
            "summary_localized": summary_localized,
            "key_takeaways_localized": key_takeaways_localized,
            "summary_language": summary_language,
            "exam_note": exam_note,
            "exam_note_language": exam_note_language,
            "exam_questions": exam_questions,
            "exam_questions_language": exam_questions_language,
            "mindmap": mindmap,
            "mindmap_language": mindmap_language,
            "concept_graph": concept_graph,
            "concept_graph_language": concept_graph_language,
            "chapters": chapters,
            "transcript": transcript,
            "visual_scenes": visual_scenes,
            "entities": entities,
            "action_items": action_items,
            "sentiment_and_tone": sentiment_and_tone,
            "created_at": proj["created_at"],
            # Auto-preparation state (quiz/flashcards/exam note/exam
            # questions/mind-map/concept graph): ready content is already
            # in the fields above / their endpoints; this only says what
            # is still
            # being prepared in the background.
            "preparation": get_preparation_status(project_id),
        }

# ----------------- Auto-preparation (no Generate click) -----------------
@app.get("/api/projects/{project_id}/preparation")
async def get_project_preparation(project_id: str):
    """Readiness of the auto-prepared features for a project."""
    status_payload = get_preparation_status(project_id)
    if status_payload is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return status_payload

@app.post("/api/projects/{project_id}/prepare")
async def prepare_project(
    project_id: str,
    req: PrepareRequest = PrepareRequest(),
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Pre-generate every still-missing feature and store the results.

    Called automatically when a completed project is opened (backfills
    older projects too) and polled while anything is still preparing.
    Each call claims and generates the missing features concurrently;
    work is resumable across invocations via feature_preparations, so a
    later call continues whatever an earlier one could not finish.
    Returns the per-feature preparation status.
    """
    status_payload = await prepare_project_features(
        project_id,
        api_key=x_gemini_api_key,
        retry_failed=req.retry_failed,
    )
    if status_payload is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return status_payload

@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    file_path = None
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT file_path FROM projects WHERE id = %s", (project_id,))
        row = cursor.fetchone()
        if row:
            file_path = row["file_path"]
        cursor.execute("DELETE FROM projects WHERE id = %s", (project_id,))
        conn.commit()
    # With PRAGMA foreign_keys=ON (see database.get_db), deleting the project
    # now cascades to its chapters, transcripts, notes, bookmarks, etc.
    # Also remove the uploaded file from disk. Only delete files inside the
    # uploads directory: YouTube projects store a URL as file_path, and the
    # seeded demo project points at backend/samples/, neither of which may
    # be deleted here.
    if file_path and is_chunked_file_path(file_path):
        # Chunked media: remove the stored chunks with the project.
        try:
            delete_upload_session(upload_id_from_file_path(file_path))
        except Exception:
            logger.warning(f"[VYORA AI] Could not delete chunks for project {project_id}")
    elif file_path:
        try:
            path = Path(file_path)
            upload_root = UPLOAD_DIR.resolve()
            if path.exists() and path.is_file() and upload_root in path.resolve().parents:
                path.unlink()
        except Exception:
            logger.warning(f"[VYORA AI] Could not delete uploaded file for project {project_id}: {file_path}")
    return {"success": True, "message": "Project deleted successfully"}

# ----------------- Transcript Search -----------------
@app.get("/api/projects/{project_id}/search")
async def search_transcript(project_id: str, q: str = Query(..., min_length=1)):
    with get_db() as conn:
        cursor = conn.cursor()
        search_pattern = f"%{q}%"
        cursor.execute("""
        SELECT * FROM transcript_segments
        WHERE project_id = %s AND text LIKE %s
        ORDER BY start_time ASC
        LIMIT 50
        """, (project_id, search_pattern))
        results = []
        for r in cursor.fetchall():
            results.append({
                "start_time": r["start_time"],
                "start_time_formatted": r["start_time_formatted"],
                "end_time": r["end_time"],
                "end_time_formatted": r["end_time_formatted"],
                "speaker": r["speaker"],
                "text": r["text"],
            })
        return {"query": q, "count": len(results), "matches": results}

# ----------------- User Notes -----------------
@app.get("/api/projects/{project_id}/notes")
async def get_notes(project_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM notes WHERE project_id = %s ORDER BY created_at DESC", (project_id,))
        return [dict(r) for r in cursor.fetchall()]

@app.post("/api/projects/{project_id}/notes")
async def create_note(project_id: str, req: NoteCreateRequest, user_id: str = "default_user"):
    note_id = str(uuid.uuid4())[:8]
    ts_sec = req.timestamp_seconds or 0.0
    ts_fmt = req.timestamp_formatted or format_seconds(ts_sec)
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO notes (id, project_id, user_id, timestamp_seconds, timestamp_formatted, title, content)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (note_id, project_id, user_id, ts_sec, ts_fmt, req.title, req.content))
        conn.commit()
    return {"id": note_id, "project_id": project_id, "title": req.title, "content": req.content, "timestamp_formatted": ts_fmt}

@app.delete("/api/notes/{note_id}")
async def delete_note(note_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM notes WHERE id = %s", (note_id,))
        conn.commit()
    return {"success": True}

# ----------------- Bookmarks -----------------
@app.get("/api/projects/{project_id}/bookmarks")
async def get_bookmarks(project_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM bookmarks WHERE project_id = %s ORDER BY timestamp_seconds ASC", (project_id,))
        return [dict(r) for r in cursor.fetchall()]

@app.post("/api/projects/{project_id}/bookmarks")
async def create_bookmark(project_id: str, req: BookmarkCreateRequest, user_id: str = "default_user"):
    bm_id = str(uuid.uuid4())[:8]
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO bookmarks (id, project_id, user_id, timestamp_seconds, timestamp_formatted, label)
        VALUES (%s, %s, %s, %s, %s, %s)
        """, (bm_id, project_id, user_id, req.timestamp_seconds, req.timestamp_formatted, req.label))
        conn.commit()
    return {"id": bm_id, "project_id": project_id, "timestamp_seconds": req.timestamp_seconds, "timestamp_formatted": req.timestamp_formatted, "label": req.label}

@app.delete("/api/bookmarks/{bookmark_id}")
async def delete_bookmark(bookmark_id: str):
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM bookmarks WHERE id = %s", (bookmark_id,))
        conn.commit()
    return {"success": True}

# ----------------- 3D Knowledge Map Graph Endpoint -----------------
@app.get("/api/knowledge-graph")
async def get_knowledge_graph(project_id: Optional[str] = None):
    """
    Constructs a connected 3D graph connecting video projects, chapters, and concepts.
    """
    nodes = []
    links = []

    with get_db() as conn:
        cursor = conn.cursor()
        query = "SELECT id, title, media_type FROM projects WHERE status = 'COMPLETED'"
        params = ()
        if project_id:
            query += " AND id = %s"
            params = (project_id,)
        cursor.execute(query, params)
        projs = cursor.fetchall()

        for p in projs:
            pid = p["id"]
            nodes.append({
                "id": pid,
                "label": p["title"],
                "type": "video",
                "projectId": pid,
            })

            # Fetch chapters
            cursor.execute("SELECT id, title, start_time_formatted FROM chapters WHERE project_id = %s", (pid,))
            for ch in cursor.fetchall():
                chid = f"ch_{ch['id']}"
                nodes.append({
                    "id": chid,
                    "label": ch["title"],
                    "type": "chapter",
                    "timestamp": ch["start_time_formatted"],
                    "projectId": pid,
                })
                links.append({"source": pid, "target": chid})

            # Fetch entities
            cursor.execute("SELECT id, name, category, timestamps FROM entities WHERE project_id = %s LIMIT 8", (pid,))
            for ent in cursor.fetchall():
                entid = f"ent_{ent['id']}"
                ts = json.loads(ent["timestamps"])[0] if ent["timestamps"] and json.loads(ent["timestamps"]) else None
                nodes.append({
                    "id": entid,
                    "label": ent["name"],
                    "type": "concept",
                    "category": ent["category"],
                    "timestamp": ts,
                    "projectId": pid,
                })
                links.append({"source": pid, "target": entid})

    return {"nodes": nodes, "links": links}

# ----------------- Upload & Background Processing -----------------
@app.post("/api/upload", response_model=MediaMetadata)
async def upload_media(file: UploadFile = File(...)):
    upload_start_time = time.time()
    file_id = str(uuid.uuid4())[:12]
    orig_name = file.filename or "media_file.mp4"
    suffix = Path(orig_name).suffix.lower()
    if not suffix:
        suffix = ".mp4"

    save_path = UPLOAD_DIR / f"{file_id}{suffix}"

    log_diagnostic(
        event="UPLOAD_STARTED",
        job_id=f"upl_{file_id}",
        correlation_id=f"corr_{file_id[:8]}",
        stage="UPLOADING",
        elapsed_seconds=0.0,
        status="INFO",
        file_id=file_id,
        details={"filename": orig_name}
    )

    # Ephemeral disk guard: clean old files before receiving new upload
    cleanup_old_uploads(max_age_hours=2.0, max_dir_size_mb=200)

    file_size = 0
    try:
        with open(save_path, "wb") as buffer:
            # 64KB chunks to keep memory footprint minimal on low-memory hosts
            while chunk := await file.read(64 * 1024):
                file_size += len(chunk)
                if file_size > MAX_MEDIA_FILE_SIZE_BYTES:
                    buffer.close()
                    if save_path.exists():
                        save_path.unlink()
                    raise HTTPException(
                        status_code=413,
                        detail="File exceeds the maximum allowed size limit of 500MB."
                    )
                buffer.write(chunk)
    except HTTPException:
        raise
    except Exception as e:
        if save_path.exists():
            save_path.unlink()
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded file: {str(e)}")

    # Validate file integrity and container format signatures
    is_valid, validation_msg = validate_media_file_content(save_path)
    if not is_valid:
        if save_path.exists():
            save_path.unlink()
        raise HTTPException(status_code=400, detail=validation_msg)

    # Inspect media properties (duration, resolution, audio streams)
    info = inspect_media_file(save_path)
    duration_secs = info.get("duration_seconds", 120.0)
    duration_fmt = info.get("duration_formatted", format_seconds(duration_secs))
    media_type = info.get("media_type", "video")

    # Create unanalyzed project record
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO projects (id, user_id, title, description, media_type, filename, file_path, duration_seconds, duration_formatted, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            file_id,
            "default_user",
            orig_name,
            "Uploaded media awaiting AI knowledge extraction",
            media_type,
            orig_name,
            str(save_path),
            duration_secs,
            duration_fmt,
            "QUEUED"
        ))
        conn.commit()

    upload_elapsed = time.time() - upload_start_time
    log_diagnostic(
        event="UPLOAD_COMPLETED",
        job_id=f"upl_{file_id}",
        correlation_id=f"corr_{file_id[:8]}",
        stage="VALIDATING",
        elapsed_seconds=upload_elapsed,
        status="SUCCESS",
        file_id=file_id,
        file_size_bytes=file_size,
        details={"duration_formatted": duration_fmt}
    )

    return MediaMetadata(
        file_id=file_id,
        filename=orig_name,
        media_type=media_type,
        duration_seconds=duration_secs,
        duration_formatted=duration_fmt,
        file_size_bytes=file_size,
    )

# ----------------- Chunked Upload (unlimited-length media, step 3) -----------------
# Large files arrive as <=4MiB raw chunks across many requests (Vercel's
# ~4.5MB function body limit), so there is no total-size rejection. The
# single-shot /api/upload above stays for small files; the frontend picks
# this path above one chunk. See chunked_upload_service for storage.
@app.post("/api/upload/chunked/init")
async def chunked_upload_init(req: ChunkedUploadInitRequest):
    return init_upload_session(
        filename=req.filename,
        total_size=req.total_size,
        fingerprint=req.fingerprint,
    )

@app.get("/api/upload/chunked/{upload_id}")
async def chunked_upload_status(upload_id: str):
    session = get_upload_session(upload_id)
    if not session:
        raise HTTPException(status_code=404, detail="Upload session not found.")
    return session

@app.api_route(
    "/api/upload/chunked/{upload_id}/chunks/{chunk_index}",
    methods=["PUT", "POST"],
)
async def chunked_upload_chunk(upload_id: str, chunk_index: int, request: Request):
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > CHUNK_SIZE_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"Chunk exceeds the {CHUNK_SIZE_BYTES // (1024 * 1024)}MB per-chunk limit.",
                )
        except ValueError:
            pass
    data = await request.body()
    return store_chunk(upload_id, chunk_index, data)

@app.post("/api/upload/chunked/{upload_id}/complete", response_model=MediaMetadata)
async def chunked_upload_complete(upload_id: str):
    return complete_upload_session(upload_id)

@app.post("/api/ingest/url")
async def ingest_media_url_endpoint(req: IngestUrlRequest):
    """Securely validate and ingest remote video links (YouTube or direct streams) with SSRF defense."""
    return await ingest_remote_media_url(raw_url=req.url, title_hint=req.title)

@app.post("/api/process/start")
async def start_processing(
    req: StartProcessingRequest,
    background_tasks: BackgroundTasks,
    x_gemini_api_key: Optional[str] = Header(None)
):
    key = req.api_key or x_gemini_api_key or get_api_key()

    # Validate the global summary-language setting (400 on unknown values).
    try:
        summary_language = normalize_summary_language(req.summary_language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    file_id = req.file_id
    if not file_id:
        if req.url:
            ingest_result = await ingest_remote_media_url(raw_url=req.url, title_hint=req.title)
            file_id = ingest_result["file_id"]
        else:
            raise HTTPException(status_code=400, detail="file_id or url is required")

    # Verify that media project exists in database
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (file_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Media project '{file_id}' not found.")

    # Prevent duplicate active jobs for the same media file (recovers any stale/abandoned job)
    existing_job = get_active_job_for_project(file_id)
    if existing_job:
        return {
            "job_id": existing_job.get("job_id"),
            "project_id": file_id,
            "stage": existing_job.get("stage"),
            "message": existing_job.get("message", "Processing is actively in-flight for this media.")
        }

    job_id = str(uuid.uuid4())[:10]
    correlation_id = str(uuid.uuid4())[:8]

    # Chunked media (step 3) runs the stepped, resumable pipeline; every
    # other project keeps the original single-invocation pipeline.
    step_state = initial_step_state(file_id, summary_language)

    # Record job in database and update project status
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO processing_jobs (job_id, project_id, stage, progress_percent, message, correlation_id, step_state)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (job_id, file_id, "QUEUED", 5.0, "Job queued in VYORA background queue...", correlation_id,
              json.dumps(step_state) if step_state is not None else None))
        cursor.execute("UPDATE projects SET status = 'PROCESSING' WHERE id = %s", (file_id,))
        conn.commit()

    import time
    ACTIVE_JOBS[job_id] = {
        "job_id": job_id,
        "correlation_id": correlation_id,
        "project_id": file_id,
        "stage": "QUEUED",
        "progress_percent": 5.0,
        "message": "Job queued in VYORA background queue...",
        "error_message": None,
        "updated_at": time.time(),
    }

    log_diagnostic(
        event="REQUEST_RECEIVED",
        job_id=job_id,
        correlation_id=correlation_id,
        stage="QUEUED",
        elapsed_seconds=0.0,
        status="INFO",
        file_id=file_id,
    )

    if step_state is not None:
        # Stepped driver for this invocation; job-status polling resumes
        # any remaining steps in later invocations.
        background_tasks.add_task(run_stepped_job_loop, job_id=job_id, api_key=key)
        return {"job_id": job_id, "project_id": file_id, "stage": "QUEUED", "correlation_id": correlation_id, "summary_language": summary_language}

    # Dispatch background worker
    media_path = None
    try:
        media_path = get_media_path(file_id)
    except Exception:
        pass

    background_tasks.add_task(
        process_media_background_job,
        job_id=job_id,
        project_id=file_id,
        file_path=media_path,
        api_key=key,
        correlation_id=correlation_id,
        summary_language=summary_language,
    )

    return {"job_id": job_id, "project_id": file_id, "stage": "QUEUED", "correlation_id": correlation_id, "summary_language": summary_language}

@app.post("/api/jobs/{job_id}/advance")
async def advance_job(
    job_id: str,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Advance a stepped (chunked-media) job by one bounded step.

    Explicit counterpart of the poll-driven advance in GET /api/jobs/{id};
    a no-op returning current status for normal/terminal/leased jobs.
    """
    result = await advance_stepped_job(job_id, api_key=x_gemini_api_key or get_api_key())
    if result is None:
        raise HTTPException(status_code=404, detail="Job not found")
    result.pop("_advanced", None)
    result.pop("_phase", None)
    return result

@app.get("/api/jobs/{job_id}")
async def get_job_status(
    job_id: str,
    x_gemini_api_key: Optional[str] = Header(None),
):
    import time
    # Stepped (chunked-media) jobs resume across invocations: polling
    # advances one bounded step when no other invocation holds the lease,
    # and simply reports status while a step is running elsewhere. They
    # are never failed as "abandoned" the way single-invocation jobs are.
    if is_stepped_job(job_id):
        result = await advance_stepped_job(
            job_id, api_key=x_gemini_api_key or get_api_key()
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Job not found")
        result.pop("_advanced", None)
        result.pop("_phase", None)
        return result
    if job_id in ACTIVE_JOBS:
        job = ACTIVE_JOBS[job_id]
        # Inactivity timeout guard (15 minutes for long multimodal video inference)
        if job.get("stage") not in ("COMPLETED", "FAILED") and (time.time() - job.get("updated_at", 0) > 900.0):
            corr_id = job.get("correlation_id", job_id[:8])
            update_job_status(
                job_id,
                "FAILED",
                0.0,
                "Processing timed out after 15 minutes of inactivity. Ready to retry.",
                error="Worker timeout exceeded",
                correlation_id=corr_id,
            )
            log_diagnostic(
                event="JOB_TIMEOUT",
                job_id=job_id,
                correlation_id=corr_id,
                stage=job.get("stage", "UNKNOWN"),
                elapsed_seconds=time.time() - job.get("updated_at", 0),
                status="ERROR",
                error_class="InactivityTimeoutError",
                error_message="Worker timeout exceeded after 15 minutes",
                file_id=job.get("project_id"),
            )
            del ACTIVE_JOBS[job_id]
        else:
            return job

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM processing_jobs WHERE job_id = %s", (job_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Job not found")
        job_data = dict(row)
        job_data.pop("step_state", None)
        job_data.pop("step_lease_until", None)
        for _key in ("created_at", "updated_at"):
            if job_data.get(_key) is not None and not isinstance(job_data[_key], str):
                job_data[_key] = job_data[_key].isoformat()
        # If job is in DB as in-flight but not in ACTIVE_JOBS, it was abandoned on server restart
        if job_data.get("stage") not in ("COMPLETED", "FAILED"):
            cursor.execute("""
                UPDATE processing_jobs
                SET stage = 'FAILED',
                    progress_percent = 0.0,
                    message = 'Processing stopped unexpectedly (server restart). Ready to retry.',
                    error_message = 'Job interrupted by server restart. Please retry.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE job_id = %s
            """, (job_id,))
            conn.commit()
            job_data["stage"] = "FAILED"
            job_data["message"] = "Processing stopped unexpectedly (server restart). Ready to retry."
            job_data["error_message"] = "Job interrupted by server restart. Please retry."
        return job_data

# ----------------- Media Streaming & Chat -----------------
@app.post("/api/extract/{file_id}", response_model=MediaAnalysisResult)
async def extract_knowledge(
    file_id: str,
    x_gemini_api_key: Optional[str] = Header(None)
):
    result = await extract_media_knowledge(file_id, api_key=x_gemini_api_key)
    return result

@app.get("/api/analysis/{file_id}", response_model=MediaAnalysisResult)
async def get_analysis(file_id: str):
    cached = get_cached_result(file_id)
    if not cached:
        # Check database
        try:
            db_proj = await get_project_details(file_id)
            return MediaAnalysisResult(**db_proj)
        except Exception:
            raise HTTPException(status_code=404, detail="No extracted knowledge found for this media ID.")
    return cached

@app.post("/api/projects/{project_id}/localize")
async def localize_project_summary(
    project_id: str,
    req: LocalizeRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Localize an already-extracted summary into another language.

    Mechanism the frontend uses when the user switches their global
    summary language (localStorage `vyora-summary-language`) on an
    already-imported video. Loads the stored English executive summary +
    key takeaways, makes ONE lightweight Gemini translation call (the
    extraction pipeline is NOT re-run), saves summary_localized +
    key_takeaways_localized + summary_language back onto the stored
    result, and returns the updated fields.
    """
    # Same validation as StartProcessingRequest.summary_language (400 on unknown).
    try:
        language = normalize_summary_language(req.language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        if not summary_row or not summary_row.get("executive_summary"):
            raise HTTPException(status_code=404, detail=f"No extracted analysis found for project '{project_id}'.")

        executive_summary = summary_row["executive_summary"] or ""
        key_takeaways = json.loads(summary_row["key_takeaways"]) if summary_row.get("key_takeaways") else []

    key = x_gemini_api_key or get_api_key()
    localized = await localize_analysis_text(
        executive_summary=executive_summary,
        key_takeaways=key_takeaways,
        language=language,
        api_key=key,
    )

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE summaries
        SET summary_localized = %s,
            key_takeaways_localized = %s,
            summary_language = %s
        WHERE project_id = %s
        """, (
            localized.summary_localized,
            json.dumps(localized.key_takeaways_localized),
            language,
            project_id,
        ))
        conn.commit()

    # Keep the on-disk cache in sync when one exists.
    try:
        cached = get_cached_result(project_id)
        if cached:
            cached.summary_localized = localized.summary_localized
            cached.key_takeaways_localized = localized.key_takeaways_localized
            cached.summary_language = language
            save_cache_result(cached)
    except Exception:
        pass

    return {
        "project_id": project_id,
        "summary_language": language,
        "summary_localized": localized.summary_localized,
        "key_takeaways_localized": localized.key_takeaways_localized,
    }

@app.post("/api/projects/{project_id}/exam-note")
async def get_or_generate_exam_note(
    project_id: str,
    req: ExamNoteRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Generate (once per language) an exam-friendly revision note from the
    STORED analysis — executive summary, key takeaways, chapters, transcript.

    ONE lightweight Gemini call only; the extraction pipeline is NOT re-run.
    Language: ``req.language`` if given, else the project's stored
    ``summary_language`` (or "English"). Same accepted values/validation as
    the global summary-language setting (400 on unknown values).
    If a note already exists for the requested language it is returned
    without calling Gemini; a different language re-generates (one call)
    and overwrites the stored note.
    """
    # Resolve the effective language first (400 on unknown values).
    if req.language is not None:
        try:
            language = normalize_summary_language(req.language)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        language = None  # resolved from the stored record below

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        if not summary_row or not summary_row.get("executive_summary"):
            raise HTTPException(status_code=404, detail=f"No extracted analysis found for project '{project_id}'.")

        if language is None:
            stored_lang = summary_row.get("summary_language") if "summary_language" in summary_row.keys() else None
            try:
                language = normalize_summary_language(stored_lang)
            except ValueError:
                language = DEFAULT_SUMMARY_LANGUAGE

        # Re-use the stored note when it already matches the language.
        stored_note = None
        stored_note_lang = summary_row.get("exam_note_language") if "exam_note_language" in summary_row.keys() else None
        if stored_note_lang == language and summary_row.get("exam_note"):
            try:
                stored_note = json.loads(summary_row["exam_note"])
            except Exception:
                stored_note = None
        if stored_note is not None:
            return {"exam_note": stored_note, "exam_note_language": language}

        executive_summary = summary_row["executive_summary"] or ""
        key_takeaways = json.loads(summary_row["key_takeaways"]) if summary_row.get("key_takeaways") else []
        cursor.execute("SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        chapters = [
            {"title": c["title"], "summary": c["summary"] or ""}
            for c in cursor.fetchall()
        ]
        cursor.execute("SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        transcript = [{"text": t["text"]} for t in cursor.fetchall()]

    key = x_gemini_api_key or get_api_key()
    try:
        note = await generate_exam_note(
            executive_summary=executive_summary,
            key_takeaways=key_takeaways,
            chapters=chapters,
            transcript=transcript,
            language=language,
            api_key=key,
        )
    except HTTPException as e:
        # Clean, user-readable error (never a raw 500); nothing is stored.
        if e.status_code in (400, 401, 403, 404, 429):
            raise
        raise HTTPException(
            status_code=502,
            detail=f"Exam note generation failed: {e.detail} Please try again in a moment.",
        )
    except Exception as e:
        logger.warning(f"[VYORA AI] Exam note generation failed for project {project_id}: {sanitize_error_message(e)}")
        raise HTTPException(
            status_code=502,
            detail="Exam note generation failed — the AI service is unavailable. Please try again in a moment.",
        )

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE summaries
        SET exam_note = %s,
            exam_note_language = %s
        WHERE project_id = %s
        """, (
            json.dumps(note.model_dump()),
            language,
            project_id,
        ))
        conn.commit()

    mark_feature_ready(project_id, "exam_note")
    return {"exam_note": note.model_dump(), "exam_note_language": language}

@app.post("/api/projects/{project_id}/exam-questions")
async def get_or_generate_exam_questions(
    project_id: str,
    req: ExamQuestionsRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Generate (once per language) likely exam questions from the STORED
    analysis — executive summary, key takeaways, chapters, transcript.

    ONE lightweight Gemini call only; the extraction pipeline is NOT re-run.
    Language: ``req.summary_language`` if given, else the project's stored
    ``summary_language`` (or "English"). Same accepted values/validation as
    the global summary-language setting (400 on unknown values).
    If questions already exist for the requested language they are returned
    without calling Gemini; a different language re-generates (one call)
    and overwrites the stored set.
    """
    # Resolve the effective language first (400 on unknown values).
    if req.summary_language is not None:
        try:
            language = normalize_summary_language(req.summary_language)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        language = None  # resolved from the stored record below

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        if not summary_row or not summary_row.get("executive_summary"):
            raise HTTPException(status_code=404, detail=f"No extracted analysis found for project '{project_id}'.")

        if language is None:
            stored_lang = summary_row.get("summary_language") if "summary_language" in summary_row.keys() else None
            try:
                language = normalize_summary_language(stored_lang)
            except ValueError:
                language = DEFAULT_SUMMARY_LANGUAGE

        # Re-use the stored questions when they already match the language.
        stored_questions = None
        stored_q_lang = summary_row.get("exam_questions_language") if "exam_questions_language" in summary_row.keys() else None
        if stored_q_lang == language and summary_row.get("exam_questions"):
            try:
                stored_questions = json.loads(summary_row["exam_questions"])
            except Exception:
                stored_questions = None
        if stored_questions is not None:
            return {"exam_questions": stored_questions, "exam_questions_language": language}

        executive_summary = summary_row["executive_summary"] or ""
        key_takeaways = json.loads(summary_row["key_takeaways"]) if summary_row.get("key_takeaways") else []
        cursor.execute("SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        chapters = [
            {"title": c["title"], "summary": c["summary"] or "", "start_time": c["start_time"]}
            for c in cursor.fetchall()
        ]
        cursor.execute("SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        transcript = [{"text": t["text"]} for t in cursor.fetchall()]

    key = x_gemini_api_key or get_api_key()
    try:
        questions = await generate_exam_questions(
            executive_summary=executive_summary,
            key_takeaways=key_takeaways,
            chapters=chapters,
            transcript=transcript,
            language=language,
            api_key=key,
        )
    except HTTPException as e:
        # Clean, user-readable error (never a raw 500); nothing is stored.
        if e.status_code in (400, 401, 403, 404, 429):
            raise
        raise HTTPException(
            status_code=502,
            detail=f"Exam questions generation failed: {e.detail} Please try again in a moment.",
        )
    except Exception as e:
        logger.warning(f"[VYORA AI] Exam questions generation failed for project {project_id}: {sanitize_error_message(e)}")
        raise HTTPException(
            status_code=502,
            detail="Exam questions generation failed — the AI service is unavailable. Please try again in a moment.",
        )

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE summaries
        SET exam_questions = %s,
            exam_questions_language = %s
        WHERE project_id = %s
        """, (
            json.dumps([q.model_dump() for q in questions]),
            language,
            project_id,
        ))
        conn.commit()

    mark_feature_ready(project_id, "exam_questions")
    return {"exam_questions": [q.model_dump() for q in questions], "exam_questions_language": language}

@app.post("/api/projects/{project_id}/mindmap")
async def get_or_generate_mindmap(
    project_id: str,
    req: MindMapRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Generate (once per language) a mind-map tree from the STORED
    analysis — lecture title, executive summary, key takeaways, chapters.

    ONE lightweight Gemini call only; the extraction pipeline is NOT re-run.
    Language: ``req.summary_language`` if given, else the project's stored
    ``summary_language`` (or "English"). Same accepted values/validation as
    the global summary-language setting (400 on unknown values).
    If a map already exists for the requested language it is returned
    without calling Gemini; a different language re-generates (one call)
    and overwrites the stored map. A failed Gemini call (or an invalid
    tree) returns a clean 502 error and stores nothing.
    """
    # Resolve the effective language first (400 on unknown values).
    if req.summary_language is not None:
        try:
            language = normalize_summary_language(req.summary_language)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        language = None  # resolved from the stored record below

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        if not summary_row or not summary_row.get("executive_summary"):
            raise HTTPException(status_code=404, detail=f"No extracted analysis found for project '{project_id}'.")

        if language is None:
            stored_lang = summary_row.get("summary_language") if "summary_language" in summary_row.keys() else None
            try:
                language = normalize_summary_language(stored_lang)
            except ValueError:
                language = DEFAULT_SUMMARY_LANGUAGE

        # Re-use the stored map when it already matches the language.
        stored_map = None
        stored_map_lang = summary_row.get("mindmap_language") if "mindmap_language" in summary_row.keys() else None
        if stored_map_lang == language and summary_row.get("mindmap"):
            try:
                stored_map = json.loads(summary_row["mindmap"])
            except Exception:
                stored_map = None
        if stored_map is not None:
            return {"mindmap": stored_map, "mindmap_language": language}

        title = proj["title"] or ""
        executive_summary = summary_row["executive_summary"] or ""
        key_takeaways = json.loads(summary_row["key_takeaways"]) if summary_row.get("key_takeaways") else []
        cursor.execute("SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        chapters = [
            {"title": c["title"], "summary": c["summary"] or "", "start_time": c["start_time"]}
            for c in cursor.fetchall()
        ]

    key = x_gemini_api_key or get_api_key()
    try:
        tree = await generate_mindmap(
            title=title,
            executive_summary=executive_summary,
            key_takeaways=key_takeaways,
            chapters=chapters,
            language=language,
            api_key=key,
        )
    except HTTPException as e:
        # A Gemini failure (401/502 from the service, or an invalid tree)
        # is a generation failure: clean 502, clear message, nothing stored.
        if e.status_code in (400, 401, 403, 404, 429):
            raise
        raise HTTPException(
            status_code=502,
            detail=f"Mind-map generation failed: {e.detail} Please try again in a moment.",
        )
    except Exception as e:
        logger.warning(f"[VYORA AI] Mind-map generation failed for project {project_id}: {sanitize_error_message(e)}")
        raise HTTPException(
            status_code=502,
            detail="Mind-map generation failed — the AI service is unavailable. Please try again in a moment.",
        )

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE summaries
        SET mindmap = %s,
            mindmap_language = %s
        WHERE project_id = %s
        """, (
            json.dumps(tree.model_dump()),
            language,
            project_id,
        ))
        conn.commit()

    mark_feature_ready(project_id, "mindmap")
    return {"mindmap": tree.model_dump(), "mindmap_language": language}

@app.post("/api/projects/{project_id}/concept-graph")
async def get_or_generate_concept_graph(
    project_id: str,
    req: ConceptGraphRequest = ConceptGraphRequest(),
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Generate (once per language) an interactive concept graph from the
    STORED analysis — lecture title, executive summary, key takeaways,
    chapters, transcript (step 4, E-Cell EDT-013).

    ONE lightweight Gemini call only; the extraction pipeline is NOT
    re-run. Concepts carry explanations, importance, chapter/timestamp,
    and typed directed relations (parent_of / prerequisite_of / part_of /
    leads_to / example_of / related_to). Normally this is already
    auto-prepared in the background (preparation_service), so the stored
    graph is returned without calling Gemini; a different language — or
    ``force: true`` from the Regenerate button — re-generates (one call)
    and overwrites the stored graph. A failed Gemini call returns a
    clean 502 and stores nothing (a previously stored graph is kept).
    """
    # Resolve the effective language first (400 on unknown values).
    if req.summary_language is not None:
        try:
            language = normalize_summary_language(req.summary_language)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        language = None  # resolved from the stored record below

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        if not summary_row or not summary_row.get("executive_summary"):
            raise HTTPException(status_code=404, detail=f"No extracted analysis found for project '{project_id}'.")

        if language is None:
            stored_lang = summary_row.get("summary_language") if "summary_language" in summary_row.keys() else None
            try:
                language = normalize_summary_language(stored_lang)
            except ValueError:
                language = DEFAULT_SUMMARY_LANGUAGE

        # Re-use the stored graph when it already matches the language
        # (unless the Regenerate button forced a fresh one).
        stored_graph = None
        stored_graph_lang = summary_row.get("concept_graph_language") if "concept_graph_language" in summary_row.keys() else None
        if not req.force and stored_graph_lang == language and summary_row.get("concept_graph"):
            try:
                parsed_graph = ConceptGraph(**json.loads(summary_row["concept_graph"]))
                # A stored graph with no concepts is unusable — regenerate.
                stored_graph = parsed_graph.model_dump() if parsed_graph.concepts else None
            except Exception:
                stored_graph = None
        if stored_graph is not None:
            return {"concept_graph": stored_graph, "concept_graph_language": language}

        title = proj["title"] or ""
        executive_summary = summary_row["executive_summary"] or ""
        key_takeaways = json.loads(summary_row["key_takeaways"]) if summary_row.get("key_takeaways") else []
        cursor.execute("SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        chapters = [
            {"title": c["title"], "summary": c["summary"] or "", "start_time": c["start_time"]}
            for c in cursor.fetchall()
        ]
        cursor.execute("SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        transcript = [{"text": t["text"]} for t in cursor.fetchall()]

    key = x_gemini_api_key or get_api_key()
    generation_started = time.monotonic()
    try:
        graph = await generate_concept_graph(
            title=title,
            executive_summary=executive_summary,
            key_takeaways=key_takeaways,
            chapters=chapters,
            transcript=transcript,
            language=language,
            api_key=key,
        )
    except HTTPException as e:
        # Clean, user-readable error (never a raw 500); nothing is stored.
        if e.status_code in (400, 401, 403, 404, 429):
            raise
        raise HTTPException(
            status_code=502,
            detail=f"Concept graph generation failed: {e.detail} Please try again in a moment.",
        )
    except Exception as e:
        logger.warning(f"[VYORA AI] Concept graph generation failed for project {project_id}: {sanitize_error_message(e)}")
        raise HTTPException(
            status_code=502,
            detail="Concept graph generation failed — the AI service is unavailable. Please try again in a moment.",
        )
    generation_ms = int((time.monotonic() - generation_started) * 1000)

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE summaries
        SET concept_graph = %s,
            concept_graph_language = %s
        WHERE project_id = %s
        """, (
            json.dumps(graph.model_dump()),
            language,
            project_id,
        ))
        conn.commit()

    mark_feature_ready(project_id, "concept_graph")
    return {
        "concept_graph": graph.model_dump(),
        "concept_graph_language": language,
        # How long the single Gemini call took (absent on stored reuse);
        # preparation normally finishes this well inside ~3 minutes.
        "generation_ms": generation_ms,
    }

@app.post("/api/projects/{project_id}/doubt")
async def explain_project_doubt(
    project_id: str,
    req: DoubtRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Re-explain one specific part the user did not understand
    ("Samajh nahi aaya" button on a chapter, takeaway, or transcript line).

    ONE lightweight Gemini call only; the extraction pipeline is NOT re-run
    and nothing is stored — the explanation is generated on demand and
    returned directly as {explanation, language}. The surrounding
    transcript lines (near the timestamp, or inside the matching chapter)
    and the chapter the timestamp falls in are pulled from the stored
    analysis and passed to Gemini as context, so the re-explanation stays
    accurate to this lecture. A failed Gemini call becomes a clean 502
    with a friendly message, never a stack trace.
    """
    if not req.text or not req.text.strip():
        raise HTTPException(status_code=400, detail="Text to explain is required.")

    # Resolve the effective language first (400 on unknown values).
    raw_language = req.summary_language if req.summary_language is not None else req.language
    if raw_language is not None:
        try:
            language = normalize_summary_language(raw_language)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        language = None  # resolved from the stored record below

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary_row = cursor.fetchone()
        if not summary_row or not summary_row.get("executive_summary"):
            raise HTTPException(status_code=404, detail=f"No extracted analysis found for project '{project_id}'.")

        if language is None:
            stored_lang = summary_row.get("summary_language") if "summary_language" in summary_row.keys() else None
            try:
                language = normalize_summary_language(stored_lang)
            except ValueError:
                language = DEFAULT_SUMMARY_LANGUAGE

        # --- Gather surrounding context from the stored analysis. ---
        cursor.execute("SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        chapters = [dict(c) for c in cursor.fetchall()]
        cursor.execute("SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC", (project_id,))
        transcript = [dict(t) for t in cursor.fetchall()]

    text = req.text.strip()
    ts = req.timestamp_seconds

    # The chapter the timestamp falls in (or, without a timestamp, the
    # chapter whose title/summary the text looks like it came from).
    chapter = None
    if ts is not None:
        for c in chapters:
            if c["start_time"] <= ts < c["end_time"]:
                chapter = c
                break
    if chapter is None:
        probe = text[:80].lower()
        for c in chapters:
            hay = f"{c.get('title') or ''} {c.get('summary') or ''}".lower()
            if probe and (probe in hay or (c.get("title") or "").lower() in probe):
                chapter = c
                break

    # Transcript lines near the timestamp (±90s), or inside the matched
    # chapter, else the opening lines as a last resort.
    if ts is not None:
        nearby = [t for t in transcript if abs(t["start_time"] - ts) <= 90]
    elif chapter is not None:
        nearby = [t for t in transcript if chapter["start_time"] <= t["start_time"] < chapter["end_time"]]
    else:
        nearby = transcript[:5]
    nearby = nearby[:12]

    context_parts = []
    if chapter is not None:
        context_parts.append(
            f"CHAPTER: {chapter.get('title') or ''} — {chapter.get('summary') or ''}"
        )
    if nearby:
        lines = "\n".join(
            f"[{t.get('start_time_formatted') or ''}] {t.get('text') or ''}" for t in nearby
        )
        context_parts.append(f"TRANSCRIPT (near this part):\n{lines}")
    context = "\n\n".join(context_parts)[:4000]

    key = x_gemini_api_key or get_api_key()
    try:
        explanation = await explain_doubt(
            text=text,
            context=context,
            language=language,
            api_key=key,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"[VYORA AI] Doubt explanation failed for project {project_id}: {sanitize_error_message(e)}")
        raise HTTPException(
            status_code=502,
            detail="Couldn't explain this part right now — the AI service is unavailable. Please try again in a moment.",
        )

    return {"explanation": explanation, "language": language}

@app.post("/api/chat", response_model=ChatResponse)
async def chat_with_media(
    req: ChatRequest,
    x_gemini_api_key: Optional[str] = Header(None)
):
    key = req.api_key or x_gemini_api_key
    response = await answer_media_question(
        file_id=req.file_id,
        question=req.message,
        history=req.history,
        api_key=key
    )
    # Save chat messages to DB
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            user_msg_id = str(uuid.uuid4())[:8]
            ai_msg_id = str(uuid.uuid4())[:8]
            cursor.execute("""
            INSERT INTO chat_messages (id, project_id, user_id, role, content, citations)
            VALUES (%s, %s, %s, %s, %s, %s)
            """, (user_msg_id, req.file_id, "default_user", "user", req.message, "[]"))

            citations_json = json.dumps([c.model_dump() for c in response.citations])
            cursor.execute("""
            INSERT INTO chat_messages (id, project_id, user_id, role, content, citations)
            VALUES (%s, %s, %s, %s, %s, %s)
            """, (ai_msg_id, req.file_id, "default_user", "assistant", response.answer, citations_json))
            conn.commit()
    except Exception:
        pass

    return response

# ----------------- Quiz Generator -----------------
@app.post("/api/projects/{project_id}/quiz", response_model=Quiz)
async def generate_project_quiz(
    project_id: str,
    req: QuizGenerateRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Generate (or regenerate) a revision quiz for a processed project."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, status FROM projects WHERE id = %s", (project_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Project not found")
        if row["status"] != "COMPLETED":
            raise HTTPException(
                status_code=409,
                detail="Process the media before generating a quiz.",
            )

    key = req.api_key or x_gemini_api_key
    quiz = await generate_quiz(
        file_id=project_id,
        num_questions=req.num_questions,
        api_key=key,
    )
    mark_feature_ready(project_id, "quiz")
    return quiz


@app.get("/api/projects/{project_id}/quiz", response_model=Quiz)
async def get_project_quiz(project_id: str):
    """Return the stored quiz for a project (404 if none generated yet)."""
    quiz = get_saved_quiz(project_id)
    if not quiz:
        raise HTTPException(
            status_code=404,
            detail="No quiz has been generated for this project yet.",
        )
    return quiz

# ----------------- Flashcards (Batch 2 feature 3: KEYS -> FLASHCARD) -----------------
@app.post("/api/projects/{project_id}/flashcards", response_model=Flashcard, status_code=201)
async def create_project_flashcard(
    project_id: str,
    req: FlashcardCreateRequest,
    x_gemini_api_key: Optional[str] = Header(None),
):
    """Make one Q&A flashcard from a key takeaway and store it.

    ONE Gemini call turns the takeaway (+ the chapter it came from) into a
    question/prompt (front) and a concise answer (back), written in the
    requested summary language. If Gemini is unavailable a deterministic
    cloze-style card is stored instead, so creation never fails on model
    trouble. The extraction pipeline is NOT re-run.
    """
    takeaway_text = (req.takeaway_text or "").strip()
    if not takeaway_text:
        raise HTTPException(status_code=400, detail="takeaway_text must not be empty.")

    # Resolve the effective language first (400 on unknown values).
    # Explicit request language wins; else the project's stored
    # summary_language; else English.
    requested = req.language if req.language is not None else req.summary_language
    language = None
    if requested is not None:
        try:
            language = normalize_summary_language(requested)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM projects WHERE id = %s", (project_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Project not found")
        if language is None:
            cursor.execute(
                "SELECT summary_language FROM summaries WHERE project_id = %s",
                (project_id,),
            )
            row = cursor.fetchone()
            stored_lang = row["summary_language"] if row and "summary_language" in row.keys() else None
            try:
                language = normalize_summary_language(stored_lang)
            except ValueError:
                language = DEFAULT_SUMMARY_LANGUAGE

        # Chapter context: the chapter the takeaway's timestamp falls in
        # (or the first chapter when no timestamp is given) — grounds the
        # card without re-running extraction.
        chapter_context = ""
        cursor.execute(
            "SELECT title, summary, start_time, end_time FROM chapters "
            "WHERE project_id = %s ORDER BY start_time ASC",
            (project_id,),
        )
        chapters = cursor.fetchall()
        if chapters:
            chosen = chapters[0]
            if req.timestamp_seconds is not None:
                for ch in chapters:
                    if ch["start_time"] <= req.timestamp_seconds < ch["end_time"]:
                        chosen = ch
                        break
            chapter_context = f"{chosen['title']}: {chosen['summary'] or ''}"[:400]

    key = x_gemini_api_key
    content = await build_flashcard(
        takeaway_text=takeaway_text,
        chapter_context=chapter_context,
        language=language,
        api_key=key,
    )
    return save_flashcard(
        project_id=project_id,
        content=content,
        takeaway_text=takeaway_text,
        timestamp_seconds=req.timestamp_seconds,
    )


@app.get("/api/projects/{project_id}/flashcards", response_model=List[Flashcard])
async def list_project_flashcards(project_id: str):
    """List all flashcards for a project, newest first (empty list if none)."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM projects WHERE id = %s", (project_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Project not found")
    return get_flashcards(project_id)


@app.delete("/api/projects/{project_id}/flashcards/{card_id}")
async def delete_project_flashcard(project_id: str, card_id: str):
    """Delete one flashcard (404 when the card does not exist for this project)."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM projects WHERE id = %s", (project_id,))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Project not found")
    if not delete_flashcard(project_id, card_id):
        raise HTTPException(status_code=404, detail="Flashcard not found")
    return {"success": True}

@app.api_route("/api/media/{file_id}", methods=["GET", "HEAD"])
@app.api_route("/api/stream/{file_id}", methods=["GET", "HEAD"])
@app.api_route("/api/media/stream/{file_id}", methods=["GET", "HEAD"])
async def stream_media(file_id: str, request: Request):
    # Chunked media (step 3): stream straight from chunk storage with
    # Range support; the whole file is never assembled on disk.
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT file_path FROM projects WHERE id = %s", (file_id,))
        proj_row = cursor.fetchone()
    if proj_row and is_chunked_file_path(proj_row["file_path"]):
        range_header = request.headers.get("range")
        stream_generator, start, end, file_size, content_type = chunked_range_stream(
            upload_id_from_file_path(proj_row["file_path"]), range_header
        )
        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str((end - start) + 1),
            "Content-Type": content_type,
        }
        if request.method == "HEAD":
            return Response(status_code=status.HTTP_200_OK, headers=headers, media_type=content_type)
        status_code = status.HTTP_206_PARTIAL_CONTENT if range_header else status.HTTP_200_OK
        return StreamingResponse(
            stream_generator,
            status_code=status_code,
            headers=headers,
            media_type=content_type,
        )

    try:
        media_path = get_media_path(file_id)
    except HTTPException as e:
        # If local media not found on disk, check if it's a remote URL/YouTube project
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT source_url FROM projects WHERE id = %s", (file_id,))
            row = cursor.fetchone()
            if row and row["source_url"]:
                from fastapi.responses import RedirectResponse
                return RedirectResponse(url=row["source_url"], status_code=status.HTTP_307_TEMPORARY_REDIRECT)
        raise e

    range_header = request.headers.get("range")
    
    stream_generator, start, end, file_size, content_type = range_stream(media_path, range_header)

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str((end - start) + 1),
        "Content-Type": content_type,
    }

    if request.method == "HEAD":
        return Response(status_code=status.HTTP_200_OK, headers=headers, media_type=content_type)

    status_code = status.HTTP_206_PARTIAL_CONTENT if range_header else status.HTTP_200_OK

    iterator = stream_generator() if callable(stream_generator) else stream_generator

    return StreamingResponse(
        iterator,
        status_code=status_code,
        headers=headers,
        media_type=content_type
    )

@app.get("/api/samples")
async def list_sample_media():
    samples = []
    for f in SAMPLES_DIR.iterdir():
        if f.suffix.lower() in ['.mp4', '.webm', '.mov', '.mp3', '.wav']:
            samples.append({
                "id": f.stem,
                "name": f.name,
                "type": "video" if get_media_mime_type(f).startswith("video/") else "audio",
                "size": f.stat().st_size
            })
    return samples

@app.get("/api/samples/{filename}")
async def get_sample_media(filename: str):
    """Serve a bundled sample file (e.g. big_buck_bunny.mp4) for the landing
    page demo player. The filename must be a plain file name inside the
    samples directory; path traversal is rejected."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=404, detail="Sample not found")
    sample_path = (SAMPLES_DIR / filename).resolve()
    if SAMPLES_DIR.resolve() not in sample_path.parents:
        raise HTTPException(status_code=404, detail="Sample not found")
    if sample_path.suffix.lower() not in ['.mp4', '.webm', '.mov', '.mp3', '.wav']:
        raise HTTPException(status_code=404, detail="Sample not found")
    if not sample_path.is_file():
        raise HTTPException(status_code=404, detail="Sample not found")
    return FileResponse(str(sample_path), media_type=get_media_mime_type(sample_path))

# Optional unified SPA static assets serving
dist_dir = BASE_DIR.parent / "dist"
if not dist_dir.exists():
    dist_dir = BASE_DIR / "dist"

if dist_dir.exists() and (dist_dir / "index.html").exists():
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse

    assets_dir = dist_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa_frontend(full_path: str):
        if full_path.startswith("api"):
            raise HTTPException(status_code=404, detail="API route not found")
        requested = dist_dir / full_path
        if requested.exists() and requested.is_file():
            return FileResponse(requested)
        return FileResponse(dist_dir / "index.html")
else:
    @app.get("/", tags=["Health"])
    async def root():
        return {
            "service": "VYORA AI Backend",
            "status": "healthy",
            "version": "2.0.0",
            "docs": "/docs",
            "health": "/api/health",
            "ready": "/api/ready"
        }

