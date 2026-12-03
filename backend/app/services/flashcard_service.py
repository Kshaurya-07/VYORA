"""Flashcards from key takeaways for VYORA AI (Batch 2 feature 3).

One Gemini call turns a single key takeaway (+ the chapter it came from)
into a Q&A card — front is a question/prompt about one concept, back is a
short answer. The card is stored in the Postgres ``flashcards`` table
(one row per card; deleting a card removes just that row).

If Gemini is unavailable the endpoint still succeeds: a deterministic
cloze-style card (blank out the most informative word) is built instead,
so creating a card never fails just because the model is down. The card
text is written in the user's selected summary language.
"""

import asyncio
import json
import logging
import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from google import genai
from google.genai import types

from app.config import get_api_key
from app.database import get_db
from app.models.schemas import (
    Flashcard,
    FlashcardContent,
    SUMMARY_LANGUAGE_DESCRIPTIONS,
    normalize_summary_language,
)
from app.services.gemini_extractor import (
    clean_json_text,
    get_response_text,
    map_gemini_error,
    repair_truncated_json,
    sanitize_error_message,
    sanitize_schema_for_gemini_api,
    STANDARD_SAFETY_SETTINGS,
)
from app.services.model_discovery_service import (
    blacklist_failed_model,
    get_active_model_selection,
)

logger = logging.getLogger("vyora.flashcards")

MAX_FLASHCARD_TOKENS = 1024
MAX_FALLBACKS = 3

FLASHCARD_SYSTEM_PROMPT = """You are a flashcard author for VYORA AI, turning ONE key takeaway from a lecture into a single revision flashcard.

Rules:
- The front is ONE short question or prompt about ONE concept from the takeaway — test understanding (why/how/what it means), not trivial recall of a single word.
- The back is a concise answer: 1-3 short sentences, using only facts from the takeaway and the chapter context given. Never invent facts, numbers, or examples that are not in the takeaway or its chapter context.
- Write the card in {lang_desc}.
- Output JSON ONLY with this structure:
{
  "front": "...",
  "back": "..."
}
"""

# Words never worth blanking out in the deterministic fallback card.
_CLOZE_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "of", "to", "in", "on", "for",
    "with", "by", "from", "at", "as", "is", "are", "was", "were", "be",
    "been", "it", "its", "this", "that", "these", "those", "which", "what",
    "when", "where", "how", "why", "can", "could", "will", "would", "should",
    "than", "then", "also", "into", "over", "under", "about", "after",
    "before", "between", "through", "during", "each", "more", "most", "such",
    "other", "some", "any", "all", "not", "no", "yes", "very", "just",
}


def deterministic_flashcard(takeaway_text: str, chapter_context: str = "") -> FlashcardContent:
    """Build a usable card without any model call (cloze deletion).

    Blanks out the most informative word in the takeaway — the longest
    non-stopword, preferring words with a digit or an uppercase letter
    (terms, names, formulas). The back gives the missing word plus the
    full takeaway so the card still teaches the point. Used when Gemini
    is unavailable; the endpoint never fails just because the model is down.
    """
    text = (takeaway_text or "").strip()
    if not text:
        return FlashcardContent(front="What is the key point here?", back="")

    best: Optional[str] = None
    best_score = -1
    for match in re.finditer(r"[A-Za-z][\w\-']*", text):
        word = match.group(0)
        if len(word) < 4 or word.lower() in _CLOZE_STOPWORDS:
            continue
        score = len(word)
        if any(ch.isdigit() for ch in word):
            score += 5
        if any(ch.isupper() for ch in word[1:]):
            score += 3
        if score > best_score:
            best_score = score
            best = word

    if not best:
        return FlashcardContent(
            front="What is the key point here?",
            back=text + (f"\n\nFrom: {chapter_context}" if chapter_context else ""),
        )

    blanked = re.sub(re.escape(best), "_____", text, count=1)
    back = f"{best} — {text}"
    if chapter_context:
        back += f"\n\nFrom: {chapter_context}"
    return FlashcardContent(front=blanked, back=back)


async def generate_flashcard_content(
    takeaway_text: str,
    chapter_context: str = "",
    language: str = "English",
    api_key: Optional[str] = None,
) -> FlashcardContent:
    """Turn one takeaway into a Q&A card with ONE Gemini call.

    Raises HTTPException (401/403/502) when the model cannot produce a
    card — the caller falls back to :func:`deterministic_flashcard`.
    """
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key:
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required for flashcard generation.",
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)
    prompt = (
        "Turn this key takeaway from a lecture into ONE flashcard, "
        f"written in {lang_desc}.\n\n"
        f"KEY TAKEAWAY:\n{takeaway_text.strip()}\n\n"
        f"CHAPTER CONTEXT:\n{chapter_context or '(none)'}\n\n"
        "Return the front (question/prompt) and back (concise answer) as JSON."
    )

    try:
        client = genai.Client(
            api_key=resolved_key,
            http_options=types.HttpOptions(timeout=60000),
        )
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to initialize Gemini Client: {sanitize_error_message(e)}",
        )

    active_model, _, _ = get_active_model_selection(resolved_key)
    fallback_attempts = 0
    response = None

    while True:
        logger.info(
            f"[VYORA AI] Generating flashcard with model='{active_model}'"
        )
        try:
            safe_schema = sanitize_schema_for_gemini_api(FlashcardContent)
            gen_config = types.GenerateContentConfig(
                system_instruction=FLASHCARD_SYSTEM_PROMPT.replace("{lang_desc}", lang_desc),
                response_mime_type="application/json",
                response_schema=safe_schema,
                temperature=0.3,
                max_output_tokens=MAX_FLASHCARD_TOKENS,
                safety_settings=STANDARD_SAFETY_SETTINGS,
            )
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=active_model,
                contents=[prompt],
                config=gen_config,
            )
            resp_text = get_response_text(response)
            if not resp_text:
                raise HTTPException(
                    status_code=502,
                    detail="Gemini returned an empty flashcard response.",
                )
            break
        except HTTPException:
            raise
        except Exception as e:
            clean_err = sanitize_error_message(e)
            err_lower = clean_err.lower()
            if "401" in clean_err or "api_key_invalid" in err_lower or "unauthenticated" in err_lower:
                raise map_gemini_error(e, action="Flashcard generation", model_name=active_model)
            if "403" in clean_err or "permission_denied" in err_lower:
                raise map_gemini_error(e, action="Flashcard generation", model_name=active_model)
            is_model_unavailable = (
                "404" in clean_err
                or "not_found" in err_lower
                or "no longer available" in err_lower
                or "not found" in err_lower
                or "429" in clean_err
                or "503" in clean_err
                or "unavailable" in err_lower
                or "overloaded" in err_lower
            )
            if is_model_unavailable and fallback_attempts < MAX_FALLBACKS:
                fallback_attempts += 1
                next_model = blacklist_failed_model(
                    active_model, api_key=resolved_key, reason=clean_err
                )
                if next_model and next_model != active_model:
                    logger.warning(
                        f"[VYORA AI] Flashcard model '{active_model}' unavailable. "
                        f"Falling back to '{next_model}'"
                    )
                    active_model = next_model
                    continue
            raise map_gemini_error(e, action="Flashcard generation", model_name=active_model)

    try:
        resp_text = get_response_text(response)
        clean_text = clean_json_text(resp_text)
        try:
            data = json.loads(clean_text)
        except json.JSONDecodeError:
            data = json.loads(repair_truncated_json(clean_text))
        content = FlashcardContent(**data)
    except (json.JSONDecodeError, TypeError, ValueError):
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an unreadable flashcard response. Please try again.",
        )
    if not content.front.strip() or not content.back.strip():
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an empty flashcard. Please try again.",
        )
    return content


async def build_flashcard(
    takeaway_text: str,
    chapter_context: str = "",
    language: str = "English",
    api_key: Optional[str] = None,
) -> FlashcardContent:
    """Best-effort card content: one Gemini call, deterministic fallback.

    The endpoint never fails on model trouble — a cloze card is still a
    usable revision card, and the failure is logged for diagnosis.
    """
    try:
        return await generate_flashcard_content(
            takeaway_text=takeaway_text,
            chapter_context=chapter_context,
            language=language,
            api_key=api_key,
        )
    except Exception as e:
        logger.warning(
            "[VYORA AI] Flashcard Gemini call failed (%s); using deterministic card.",
            sanitize_error_message(e),
        )
        return deterministic_flashcard(takeaway_text, chapter_context)


def save_flashcard(
    project_id: str,
    content: FlashcardContent,
    takeaway_text: str,
    timestamp_seconds: Optional[float] = None,
) -> Flashcard:
    """Insert one card and return it (newest first is by created_at)."""
    card_id = str(uuid.uuid4())
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO flashcards (id, project_id, front, back, source_timestamp_seconds, source_text)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                card_id,
                project_id,
                content.front.strip(),
                content.back.strip(),
                timestamp_seconds,
                takeaway_text.strip(),
            ),
        )
        conn.commit()
        cursor.execute(
            "SELECT id, front, back, source_timestamp_seconds, source_text, created_at "
            "FROM flashcards WHERE id = %s",
            (card_id,),
        )
        row = cursor.fetchone()
    return Flashcard(
        id=row["id"],
        front=row["front"],
        back=row["back"],
        source_timestamp_seconds=row["source_timestamp_seconds"],
        source_text=row["source_text"],
        created_at=str(row["created_at"]),
    )


def get_flashcards(project_id: str) -> List[Flashcard]:
    """All cards for a project, newest first."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, front, back, source_timestamp_seconds, source_text, created_at "
            "FROM flashcards WHERE project_id = %s "
            "ORDER BY created_at DESC, id DESC",
            (project_id,),
        )
        return [
            Flashcard(
                id=row["id"],
                front=row["front"],
                back=row["back"],
                source_timestamp_seconds=row["source_timestamp_seconds"],
                source_text=row["source_text"],
                created_at=str(row["created_at"]),
            )
            for row in cursor.fetchall()
        ]


def delete_flashcard(project_id: str, card_id: str) -> bool:
    """Delete one card; True when a row was removed, False when not found."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM flashcards WHERE id = %s AND project_id = %s",
            (card_id, project_id),
        )
        removed = cursor.rowcount > 0
        conn.commit()
    return removed
