"""Auto-preparation of every generate-gated feature (step 2, 2026-12-15).

After core analysis completes — and again whenever a completed project is
opened — VYORA pre-generates quiz, flashcards, exam note, exam questions,
mind-map and the interactive concept graph (step 4) in the background and
stores the results, so clicking a
feature tab shows ready content immediately. There is no "Generate"
click step any more; "Preparing" is shown only while generation is
genuinely still running.

Design (Vercel serverless friendly):
- Stored content is the source of truth for readiness (quizzes table,
  summaries.exam_note/exam_questions/mindmap/concept_graph columns,
  flashcards rows).
  Summaries, key takeaways, the revision checklist (built from the key
  takeaways) and the audio summary (browser TTS over the summary text)
  already exist from core analysis, so they need no preparation.
- ``feature_preparations`` tracks per-feature state (pending/running/
  ready/failed, attempts, last error) so work is resumable across
  function invocations: each ``prepare_project_features`` call claims
  the still-missing features (atomic claim, stale "running" rows are
  reclaimed) and generates them concurrently. If an invocation dies
  mid-way, the next status poll / project open continues the rest.
- Flashcards are the one feature whose readiness comes from the
  preparation row rather than row existence: once pre-generation has
  made a card per key takeaway, deleting cards must not resurrect them.
"""
import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from app.config import get_api_key
from app.database import get_db
from app.models.schemas import (
    DEFAULT_SUMMARY_LANGUAGE,
    normalize_summary_language,
)
from app.services.flashcard_service import build_flashcard, save_flashcard
from app.services.gemini_extractor import (
    generate_concept_graph,
    generate_exam_note,
    generate_exam_questions,
    generate_mindmap,
    sanitize_error_message,
)
from app.services.quiz_service import generate_quiz

logger = logging.getLogger("vyora.preparation")

FEATURES = ("quiz", "flashcards", "exam_note", "exam_questions", "mindmap",
            "concept_graph")

# A "running" claim older than this belongs to a dead invocation.
STALE_RUNNING_SECONDS = 120
# Automatic retries per feature before it stays "failed" (a manual retry
# from the UI resets the counter via retry_failed=True).
MAX_AUTO_ATTEMPTS = 3
# One card per key takeaway, capped so a long lecture stays bounded.
MAX_PREPARED_FLASHCARDS = 10
DEFAULT_QUIZ_QUESTIONS = 8


def _load_context(project_id: str) -> Optional[Dict[str, Any]]:
    """Project + summary + chapters + transcript + existing feature state."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM projects WHERE id = %s", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            return None
        cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (project_id,))
        summary = cursor.fetchone()
        cursor.execute(
            "SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC",
            (project_id,),
        )
        chapters = [dict(c) for c in cursor.fetchall()]
        cursor.execute(
            "SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC",
            (project_id,),
        )
        transcript = [dict(t) for t in cursor.fetchall()]
        cursor.execute("SELECT project_id FROM quizzes WHERE project_id = %s", (project_id,))
        has_quiz = cursor.fetchone() is not None
        cursor.execute(
            "SELECT source_text FROM flashcards WHERE project_id = %s", (project_id,)
        )
        flashcard_sources = [r["source_text"] for r in cursor.fetchall()]
        cursor.execute(
            "SELECT feature, status, attempts, error_message, "
            "EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - updated_at)) AS age_seconds "
            "FROM feature_preparations WHERE project_id = %s",
            (project_id,),
        )
        prep_rows = {r["feature"]: dict(r) for r in cursor.fetchall()}

    language = DEFAULT_SUMMARY_LANGUAGE
    if summary and summary.get("summary_language"):
        try:
            language = normalize_summary_language(summary["summary_language"])
        except ValueError:
            language = DEFAULT_SUMMARY_LANGUAGE

    key_takeaways: List[Dict[str, Any]] = []
    if summary and summary.get("key_takeaways"):
        try:
            raw = json.loads(summary["key_takeaways"])
            for item in raw if isinstance(raw, list) else []:
                if isinstance(item, dict) and item.get("text"):
                    key_takeaways.append(item)
                elif isinstance(item, str) and item.strip():
                    key_takeaways.append({"text": item})
        except Exception:
            key_takeaways = []

    return {
        "project": dict(proj),
        "summary": dict(summary) if summary else None,
        "chapters": chapters,
        "transcript": transcript,
        "has_quiz": has_quiz,
        "flashcard_sources": flashcard_sources,
        "prep_rows": prep_rows,
        "language": language,
        "key_takeaways": key_takeaways,
    }


def _stored_matches_language(summary: Optional[Dict[str, Any]], column: str,
                             language: str) -> bool:
    if not summary or not summary.get(column):
        return False
    stored_lang = summary.get(f"{column}_language")
    try:
        return normalize_summary_language(stored_lang) == language
    except ValueError:
        return stored_lang == language


def _feature_ready(feature: str, ctx: Dict[str, Any]) -> bool:
    summary = ctx["summary"]
    language = ctx["language"]
    if feature == "quiz":
        return ctx["has_quiz"]
    if feature == "flashcards":
        row = ctx["prep_rows"].get("flashcards")
        if row and row["status"] == "ready":
            return True
        # Nothing to make cards from — trivially ready.
        return len(ctx["key_takeaways"]) == 0
    if feature in ("exam_note", "exam_questions", "mindmap", "concept_graph"):
        return _stored_matches_language(summary, feature, language)
    return False


def get_preparation_status(project_id: str) -> Optional[Dict[str, Any]]:
    """Per-feature readiness for a project (None when project unknown)."""
    ctx = _load_context(project_id)
    if ctx is None:
        return None
    return _status_from_context(project_id, ctx)


def _status_from_context(project_id: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
    features: Dict[str, Dict[str, Any]] = {}
    for feature in FEATURES:
        row = ctx["prep_rows"].get(feature)
        if _feature_ready(feature, ctx):
            state = "ready"
        elif row and row["status"] == "running" and (row.get("age_seconds") or 0) < STALE_RUNNING_SECONDS:
            state = "preparing"
        elif row and row["status"] == "failed" and (row.get("attempts") or 0) >= MAX_AUTO_ATTEMPTS:
            state = "failed"
        else:
            # Missing, stale-running, or failed-but-retryable: the next
            # prepare call (project open / status poll) works on it.
            state = "preparing"
        features[feature] = {
            "status": state,
            "attempts": (row or {}).get("attempts") or 0,
            "error": (row or {}).get("error_message") if state == "failed" else None,
        }
    ready_count = sum(1 for f in features.values() if f["status"] == "ready")
    return {
        "project_id": project_id,
        "language": ctx["language"],
        "features": features,
        "ready_count": ready_count,
        "total": len(FEATURES),
        "all_ready": ready_count == len(FEATURES),
        "any_failed": any(f["status"] == "failed" for f in features.values()),
    }


def _claim_feature(project_id: str, feature: str, retry_failed: bool) -> bool:
    """Atomically claim one feature for generation in this invocation.

    Succeeds when no row exists, the row is pending/failed (within the
    auto-retry budget, or always when retry_failed), or a previous
    "running" claim has gone stale (its invocation died).
    """
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO feature_preparations (project_id, feature, status, attempts, updated_at)
            VALUES (%s, %s, 'running', 1, CURRENT_TIMESTAMP)
            ON CONFLICT (project_id, feature) DO UPDATE SET
                status = 'running',
                attempts = CASE WHEN %s THEN 1
                                ELSE feature_preparations.attempts + 1 END,
                error_message = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE feature_preparations.status IN ('pending', 'failed')
               OR (feature_preparations.status = 'running'
                   AND feature_preparations.updated_at
                       < CURRENT_TIMESTAMP - (%s || ' seconds')::interval)
            RETURNING feature
            """,
            (project_id, feature, retry_failed, str(STALE_RUNNING_SECONDS)),
        )
        claimed = cursor.fetchone() is not None
        conn.commit()
        return claimed


def _finish_feature(project_id: str, feature: str, ok: bool,
                    error: Optional[str] = None) -> None:
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO feature_preparations
                (project_id, feature, status, attempts, error_message, updated_at)
            VALUES (%s, %s, %s, 1, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (project_id, feature) DO UPDATE SET
                status = EXCLUDED.status,
                error_message = EXCLUDED.error_message,
                updated_at = CURRENT_TIMESTAMP
            """,
            (project_id, feature, "ready" if ok else "failed", error),
        )
        conn.commit()


def mark_feature_ready(project_id: str, feature: str) -> None:
    """Record readiness after a manual (re)generation via the old endpoints."""
    try:
        _finish_feature(project_id, feature, ok=True)
    except Exception:
        logger.warning("[VYORA AI] Could not mark %s ready for %s", feature, project_id)


async def _prepare_quiz(project_id: str, ctx: Dict[str, Any],
                        api_key: Optional[str]) -> None:
    await generate_quiz(
        file_id=project_id,
        num_questions=DEFAULT_QUIZ_QUESTIONS,
        api_key=api_key,
    )


async def _prepare_flashcards(project_id: str, ctx: Dict[str, Any],
                              api_key: Optional[str]) -> None:
    existing = {s.strip() for s in ctx["flashcard_sources"]}
    chapters = ctx["chapters"]
    todo = []
    for takeaway in ctx["key_takeaways"][:MAX_PREPARED_FLASHCARDS]:
        text = (takeaway.get("text") or "").strip()
        if text and text not in existing:
            todo.append(takeaway)

    semaphore = asyncio.Semaphore(4)

    async def _one(takeaway: Dict[str, Any]) -> None:
        text = (takeaway.get("text") or "").strip()
        ts = takeaway.get("timestamp_seconds")
        chapter_context = ""
        if chapters:
            chosen = chapters[0]
            if ts is not None:
                for ch in chapters:
                    if ch["start_time"] <= ts < ch["end_time"]:
                        chosen = ch
                        break
            chapter_context = f"{chosen['title']}: {chosen.get('summary') or ''}"[:400]
        async with semaphore:
            content = await build_flashcard(
                takeaway_text=text,
                chapter_context=chapter_context,
                language=ctx["language"],
                api_key=api_key,
            )
        save_flashcard(
            project_id=project_id,
            content=content,
            takeaway_text=text,
            timestamp_seconds=ts,
        )

    if todo:
        await asyncio.gather(*(_one(t) for t in todo))


def _summary_inputs(ctx: Dict[str, Any]) -> Dict[str, Any]:
    summary = ctx["summary"] or {}
    return {
        "executive_summary": summary.get("executive_summary") or "",
        "key_takeaways": ctx["key_takeaways"],
        "chapters": [
            {"title": c["title"], "summary": c.get("summary") or "",
             "start_time": c["start_time"]}
            for c in ctx["chapters"]
        ],
        "transcript": [{"text": t["text"]} for t in ctx["transcript"]],
        "language": ctx["language"],
    }


async def _prepare_exam_note(project_id: str, ctx: Dict[str, Any],
                             api_key: Optional[str]) -> None:
    inputs = _summary_inputs(ctx)
    note = await generate_exam_note(
        executive_summary=inputs["executive_summary"],
        key_takeaways=inputs["key_takeaways"],
        chapters=inputs["chapters"],
        transcript=inputs["transcript"],
        language=inputs["language"],
        api_key=api_key,
    )
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE summaries SET exam_note = %s, exam_note_language = %s "
            "WHERE project_id = %s",
            (json.dumps(note.model_dump()), inputs["language"], project_id),
        )
        conn.commit()


async def _prepare_exam_questions(project_id: str, ctx: Dict[str, Any],
                                  api_key: Optional[str]) -> None:
    inputs = _summary_inputs(ctx)
    questions = await generate_exam_questions(
        executive_summary=inputs["executive_summary"],
        key_takeaways=inputs["key_takeaways"],
        chapters=inputs["chapters"],
        transcript=inputs["transcript"],
        language=inputs["language"],
        api_key=api_key,
    )
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE summaries SET exam_questions = %s, exam_questions_language = %s "
            "WHERE project_id = %s",
            (
                json.dumps([q.model_dump() for q in questions]),
                inputs["language"],
                project_id,
            ),
        )
        conn.commit()


async def _prepare_mindmap(project_id: str, ctx: Dict[str, Any],
                           api_key: Optional[str]) -> None:
    inputs = _summary_inputs(ctx)
    tree = await generate_mindmap(
        title=ctx["project"].get("title") or "",
        executive_summary=inputs["executive_summary"],
        key_takeaways=inputs["key_takeaways"],
        chapters=inputs["chapters"],
        language=inputs["language"],
        api_key=api_key,
    )
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE summaries SET mindmap = %s, mindmap_language = %s "
            "WHERE project_id = %s",
            (json.dumps(tree.model_dump()), inputs["language"], project_id),
        )
        conn.commit()


async def _prepare_concept_graph(project_id: str, ctx: Dict[str, Any],
                                 api_key: Optional[str]) -> None:
    inputs = _summary_inputs(ctx)
    graph = await generate_concept_graph(
        title=ctx["project"].get("title") or "",
        executive_summary=inputs["executive_summary"],
        key_takeaways=inputs["key_takeaways"],
        chapters=inputs["chapters"],
        transcript=inputs["transcript"],
        language=inputs["language"],
        api_key=api_key,
    )
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE summaries SET concept_graph = %s, concept_graph_language = %s "
            "WHERE project_id = %s",
            (json.dumps(graph.model_dump()), inputs["language"], project_id),
        )
        conn.commit()


_PREPARERS = {
    "quiz": _prepare_quiz,
    "flashcards": _prepare_flashcards,
    "exam_note": _prepare_exam_note,
    "exam_questions": _prepare_exam_questions,
    "mindmap": _prepare_mindmap,
    "concept_graph": _prepare_concept_graph,
}


async def prepare_project_features(
    project_id: str,
    api_key: Optional[str] = None,
    retry_failed: bool = False,
) -> Optional[Dict[str, Any]]:
    """Generate every still-missing feature for a completed project.

    Claims each missing feature atomically (concurrent invocations split
    the work instead of duplicating it), generates the claimed ones
    concurrently, records per-feature success/failure, and returns the
    fresh preparation status. Returns None for an unknown project and a
    plain status (no generation) when core analysis is not complete yet.
    Never raises for a single feature's failure.
    """
    ctx = _load_context(project_id)
    if ctx is None:
        return None
    project = ctx["project"]
    summary = ctx["summary"]
    if project.get("status") != "COMPLETED" or not summary \
            or not summary.get("executive_summary"):
        return _status_from_context(project_id, ctx)

    resolved_key = api_key or get_api_key()

    missing = []
    for feature in FEATURES:
        if _feature_ready(feature, ctx):
            continue
        row = ctx["prep_rows"].get(feature)
        if row and row["status"] == "failed" \
                and (row.get("attempts") or 0) >= MAX_AUTO_ATTEMPTS \
                and not retry_failed:
            continue
        missing.append(feature)

    claimed = [f for f in missing if _claim_feature(project_id, f, retry_failed)]
    if claimed:
        logger.info(
            "[VYORA AI] Preparing features %s for project %s", claimed, project_id
        )

        async def _run(feature: str) -> None:
            try:
                await _PREPARERS[feature](project_id, ctx, resolved_key)
                _finish_feature(project_id, feature, ok=True)
            except Exception as exc:
                detail = getattr(exc, "detail", None) \
                    if isinstance(exc, HTTPException) else None
                message = str(detail) if detail else sanitize_error_message(exc)
                logger.warning(
                    "[VYORA AI] Preparation of %s failed for project %s: %s",
                    feature, project_id, message,
                )
                _finish_feature(project_id, feature, ok=False, error=message[:500])

        await asyncio.gather(*(_run(f) for f in claimed))

    return get_preparation_status(project_id)
