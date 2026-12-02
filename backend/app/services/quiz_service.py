"""Quiz generation for VYORA AI.

Generates a multiple-choice revision quiz from a processed project's
transcript and chapters, using the same Gemini setup, model fallback,
and JSON-repair helpers as the Q&A service (qa_service.py).

One quiz is stored per project (Postgres ``quizzes`` table); regenerating
overwrites the previous quiz. No new paid services or API keys are used:
generation reuses the configured Gemini key (server key or the user's
``X-Gemini-Api-Key`` header, same as Q&A).
"""

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from google import genai
from google.genai import types

from app.config import get_api_key
from app.database import get_db
from app.models.schemas import (
    Quiz,
    QuizGenerationResult,
    QuizQuestion,
)
from app.services.gemini_extractor import (
    clean_json_text,
    diagnose_empty_response,
    get_cached_result,
    get_response_text,
    map_gemini_error,
    repair_truncated_json,
    sanitize_error_message,
    sanitize_schema_for_gemini_api,
    STANDARD_SAFETY_SETTINGS,
)
from app.services.media_service import format_seconds
from app.services.model_discovery_service import (
    blacklist_failed_model,
    get_active_model_selection,
)

logger = logging.getLogger("vyora.quiz")

DEFAULT_NUM_QUESTIONS = 8
MIN_NUM_QUESTIONS = 3
MAX_NUM_QUESTIONS = 15
MAX_TRANSCRIPT_SEGMENTS = 150
MAX_QUIZ_TOKENS = 8192

QUIZ_SYSTEM_PROMPT = """You are a quiz author for VYORA AI, creating a revision quiz from a video/audio recording that has already been analysed.

You will receive the recording's title, chapters, and transcript excerpts with timestamps.

Rules:
- Write exactly __NUM_QUESTIONS__ multiple-choice questions covering DIFFERENT key concepts from across the whole recording, not just the beginning.
- Each question has exactly 4 options and exactly ONE correct answer. Distractors must be plausible and drawn from the recording's own topics, not absurd.
- Test understanding (why/how/what it means), not trivial recall of a single word.
- Each question must cite the timestamp where its answer is discussed: seconds as a float within the recording, formatted "MM:SS" (or "HH:MM:SS" for recordings over an hour), plus a short phrase describing the context.
- Never invent facts, quotes, or timestamps that are not supported by the provided transcript/chapters. If the recording is too thin for a question, skip it rather than inventing one — but always return as many as you can up to __NUM_QUESTIONS__.
- Keep the explanation to one or two sentences.

Output JSON ONLY with this structure:
{
  "questions": [
    {
      "question": "...",
      "options": ["...", "...", "...", "..."],
      "correct_answer_index": 0,
      "explanation": "...",
      "timestamp": {"seconds": 135.0, "formatted": "02:15", "context": "Discussion of ..."}
    }
  ]
}
"""


def _clamp_num_questions(num_questions: Any) -> int:
    """Clamp the requested question count to the supported range."""
    try:
        n = int(num_questions)
    except (TypeError, ValueError):
        return DEFAULT_NUM_QUESTIONS
    return max(MIN_NUM_QUESTIONS, min(MAX_NUM_QUESTIONS, n))


def _build_quiz_context(
    title: str,
    duration_formatted: str,
    chapters: List[Dict[str, Any]],
    transcript: List[Dict[str, Any]],
    max_segments: int = MAX_TRANSCRIPT_SEGMENTS,
) -> str:
    """Assemble the grounded context string for the quiz prompt."""
    lines = [
        f"Media Title: {title}",
        f"Duration: {duration_formatted}",
        "",
        "Chapters:",
    ]
    for ch in chapters:
        lines.append(
            f"- [{ch.get('start_time_formatted')} - {ch.get('end_time_formatted')}] "
            f"{ch.get('title')}: {ch.get('summary', '')}"
        )
    lines.append("")
    lines.append("Transcript Excerpts:")
    for seg in transcript[:max_segments]:
        lines.append(
            f"[{seg.get('start_time_formatted')}] "
            f"{seg.get('speaker') or 'Speaker'}: {seg.get('text')}"
        )
    return "\n".join(lines)


def _normalize_questions(raw_questions: Any, duration_seconds: float) -> List[QuizQuestion]:
    """Leniently validate model output: keep only well-formed questions.

    Drops questions with anything other than exactly 4 non-empty options,
    an out-of-range correct-answer index, or an empty question. Timestamp
    seconds are clamped into the recording and re-formatted with the
    shared ``format_seconds`` helper so citations always seek correctly.
    """
    if not isinstance(raw_questions, list):
        return []
    valid: List[QuizQuestion] = []
    for item in raw_questions:
        if not isinstance(item, dict):
            continue
        try:
            options = item.get("options") or []
            if len(options) != 4 or any(
                not isinstance(o, str) or not o.strip() for o in options
            ):
                continue
            idx = item.get("correct_answer_index")
            if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0 or idx > 3:
                continue
            question = (item.get("question") or "").strip()
            if not question:
                continue
            ts = item.get("timestamp") or {}
            if not isinstance(ts, dict):
                ts = {}
            try:
                seconds = float(ts.get("seconds", 0) or 0)
            except (TypeError, ValueError):
                seconds = 0.0
            seconds = max(0.0, min(float(duration_seconds or 0.0), seconds))
            valid.append(
                QuizQuestion(
                    question=question,
                    options=[o.strip() for o in options],
                    correct_answer_index=idx,
                    explanation=(item.get("explanation") or "").strip(),
                    timestamp={
                        "seconds": seconds,
                        "formatted": format_seconds(seconds),
                        "context": (ts.get("context") or "").strip()
                        or "Covered in this section",
                    },
                )
            )
        except (TypeError, ValueError):
            continue
    return valid


def _load_analysis_context(file_id: str) -> Dict[str, Any]:
    """Return title/duration/chapters/transcript/selected_model for a project.

    Prefers the cached extraction result; falls back to the Postgres tables
    so quizzes still work when the JSON cache has expired or was removed.
    Raises 404 when the project does not exist.
    """
    cached = get_cached_result(file_id)
    if cached is not None:
        return {
            "title": cached.title,
            "duration_seconds": cached.duration_seconds,
            "duration_formatted": cached.duration_formatted,
            "chapters": [c.model_dump() for c in cached.chapters],
            "transcript": [s.model_dump() for s in cached.transcript],
            "selected_model": cached.selected_model,
        }

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, title, duration_seconds, duration_formatted, selected_model "
            "FROM projects WHERE id = %s",
            (file_id,),
        )
        proj = cursor.fetchone()
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        cursor.execute(
            "SELECT start_time_formatted, end_time_formatted, title, summary "
            "FROM chapters WHERE project_id = %s ORDER BY start_time ASC",
            (file_id,),
        )
        chapters = [dict(r) for r in cursor.fetchall()]
        cursor.execute(
            "SELECT start_time_formatted, speaker, text "
            "FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC",
            (file_id,),
        )
        transcript = [dict(r) for r in cursor.fetchall()]
        return {
            "title": proj["title"],
            "duration_seconds": proj["duration_seconds"],
            "duration_formatted": proj["duration_formatted"],
            "chapters": chapters,
            "transcript": transcript,
            "selected_model": proj["selected_model"] if "selected_model" in proj.keys() else None,
        }


def save_quiz(quiz: Quiz) -> None:
    """Persist a quiz (one per project; regenerating overwrites)."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO quizzes (project_id, questions, question_count, model)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (project_id) DO UPDATE SET
                questions = EXCLUDED.questions,
                question_count = EXCLUDED.question_count,
                model = EXCLUDED.model
            """,
            (
                quiz.project_id,
                json.dumps([q.model_dump() for q in quiz.questions]),
                quiz.question_count,
                quiz.model,
            ),
        )
        conn.commit()


def get_saved_quiz(file_id: str) -> Optional[Quiz]:
    """Return the stored quiz for a project, or None if none was generated."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT project_id, questions, question_count, model, created_at "
            "FROM quizzes WHERE project_id = %s",
            (file_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        questions = [QuizQuestion(**q) for q in json.loads(row["questions"])]
        return Quiz(
            project_id=row["project_id"],
            questions=questions,
            question_count=row["question_count"],
            model=row["model"],
            created_at=str(row["created_at"]),
        )


async def generate_quiz(
    file_id: str,
    num_questions: int = DEFAULT_NUM_QUESTIONS,
    api_key: Optional[str] = None,
) -> Quiz:
    """Generate (or regenerate) a revision quiz for a processed project."""
    n = _clamp_num_questions(num_questions)
    resolved_key = get_api_key(api_key)
    if not resolved_key:
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required for quiz generation.",
        )

    context = _load_analysis_context(file_id)
    if not context["transcript"]:
        raise HTTPException(
            status_code=409,
            detail="This media has no transcript yet. Process it before generating a quiz.",
        )

    context_str = _build_quiz_context(
        title=context["title"],
        duration_formatted=context["duration_formatted"],
        chapters=context["chapters"],
        transcript=context["transcript"],
    )
    user_prompt = (
        f"Context about this media:\n{context_str}\n\n"
        f"Generate exactly {n} multiple-choice questions in the requested JSON format."
    )

    try:
        client = genai.Client(api_key=resolved_key)
    except Exception as e:
        clean_err = sanitize_error_message(e)
        raise HTTPException(
            status_code=400, detail=f"Failed to initialize Gemini Client: {clean_err}"
        )

    # Prefer the model used during extraction, like Q&A does.
    active_model = context.get("selected_model")
    if not active_model:
        active_model, _, _ = get_active_model_selection(resolved_key)

    max_fallbacks = 3
    fallback_attempts = 0
    response = None

    while True:
        logger.info(
            f"[VYORA AI] Generating quiz with model='{active_model}' for file_id={file_id}"
        )
        try:
            safe_schema = sanitize_schema_for_gemini_api(QuizGenerationResult)
            gen_config = types.GenerateContentConfig(
                system_instruction=QUIZ_SYSTEM_PROMPT.replace("__NUM_QUESTIONS__", str(n)),
                response_mime_type="application/json",
                response_schema=safe_schema,
                temperature=0.4,
                max_output_tokens=MAX_QUIZ_TOKENS,
                safety_settings=STANDARD_SAFETY_SETTINGS,
            )
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=active_model,
                contents=[user_prompt],
                config=gen_config,
            )

            resp_text = get_response_text(response)
            if not resp_text:
                diag = diagnose_empty_response(response, model_name=active_model)
                logger.warning(
                    f"[VYORA AI] Quiz model '{active_model}' returned empty text ({diag})"
                )
                if fallback_attempts < max_fallbacks:
                    fallback_attempts += 1
                    next_model = blacklist_failed_model(
                        active_model, api_key=resolved_key, reason=diag
                    )
                    if next_model and next_model != active_model:
                        active_model = next_model
                        continue
                raise HTTPException(status_code=500, detail=diag)

            break
        except HTTPException:
            raise
        except Exception as e:
            clean_err = sanitize_error_message(e)
            err_lower = clean_err.lower()

            if "401" in clean_err or "api_key_invalid" in err_lower or "unauthenticated" in err_lower:
                raise map_gemini_error(e, action="Quiz generation", model_name=active_model)
            if "403" in clean_err or "permission_denied" in err_lower:
                raise map_gemini_error(e, action="Quiz generation", model_name=active_model)

            is_model_unavailable = (
                "404" in clean_err
                or "not_found" in err_lower
                or "no longer available" in err_lower
                or "not found" in err_lower
            )

            if is_model_unavailable and fallback_attempts < max_fallbacks:
                fallback_attempts += 1
                next_model = blacklist_failed_model(
                    active_model, api_key=resolved_key, reason=clean_err
                )
                if next_model and next_model != active_model:
                    logger.warning(
                        f"[VYORA AI] Quiz model '{active_model}' unavailable. "
                        f"Falling back to '{next_model}'"
                    )
                    active_model = next_model
                    continue

            if "429" in clean_err or "503" in clean_err or "unavailable" in err_lower or "overloaded" in err_lower:
                if fallback_attempts < 1:
                    fallback_attempts += 1
                    backoff = 2.0
                    logger.warning(
                        f"[VYORA AI] Quiz transient error ({clean_err}). Retrying in {backoff}s..."
                    )
                    await asyncio.sleep(backoff)
                    continue
                elif fallback_attempts < max_fallbacks:
                    fallback_attempts += 1
                    next_model = blacklist_failed_model(
                        active_model, api_key=resolved_key, reason=clean_err
                    )
                    if next_model and next_model != active_model:
                        logger.warning(
                            f"[VYORA AI] Quiz model '{active_model}' returned 503/429. "
                            f"Failing over to '{next_model}'"
                        )
                        active_model = next_model
                        continue

            raise map_gemini_error(e, action="Quiz generation", model_name=active_model)

    try:
        resp_text = get_response_text(response)
        clean_text = clean_json_text(resp_text)
        try:
            data = json.loads(clean_text)
        except json.JSONDecodeError:
            data = json.loads(repair_truncated_json(clean_text))
        questions = _normalize_questions(
            data.get("questions"), context["duration_seconds"]
        )
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an unreadable quiz response. Please try regenerating.",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise map_gemini_error(e, action="Quiz generation", model_name=active_model)

    if not questions:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned a quiz with no valid questions. Please try regenerating.",
        )

    quiz = Quiz(
        project_id=file_id,
        questions=questions,
        question_count=len(questions),
        model=active_model,
        created_at="",
    )
    save_quiz(quiz)
    saved = get_saved_quiz(file_id)
    return saved or quiz
