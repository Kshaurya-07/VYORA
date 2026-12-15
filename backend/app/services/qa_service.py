import json
import asyncio
import logging
import re
from typing import List, Optional
from google import genai
from google.genai import types
from fastapi import HTTPException

logger = logging.getLogger("vyora.qa")

from app.config import DEFAULT_MODEL, get_api_key
from app.database import get_db
from app.services.model_discovery_service import (
    get_active_model_selection,
    blacklist_failed_model,
    format_model_display_name,
)
from app.models.schemas import ChatMessage, ChatResponse, TimestampCitation
from app.services.gemini_extractor import (
    get_cached_result,
    FILE_REF_REGISTRY,
    clean_json_text,
    repair_truncated_json,
    sanitize_schema_for_gemini_api,
    sanitize_error_message,
    map_gemini_error,
    get_response_text,
    diagnose_empty_response,
    STANDARD_SAFETY_SETTINGS,
)

QA_SYSTEM_PROMPT = """You are an interactive AI Knowledge Assistant for VYORA AI analyzing a video/audio recording.
The user is asking questions about the contents, discussions, slides, demonstrations, or key points in this media.

You have access to:
1. The media file itself (if available).
2. The extracted metadata, executive summary, chapters, transcript, and visual scene analysis.

CRITICAL GROUNDING RULES:
- Answer the user's question thoroughly and accurately based exclusively on the media contents.
- Search the transcript, chapters, summary and visual scenes in the context carefully before deciding a topic is absent. If the asked term or topic appears anywhere in the context (even once, even with slightly different wording), it IS covered — answer from that part and cite its timestamp.
- Only if the question truly cannot be answered from the context, state clearly and concisely: "The provided recording does not discuss or cover this topic."
- Do NOT fabricate facts, claims, transcript lines, or citations.
- When referencing specific moments, quotes, slides, or demonstrations, include timestamp citations in your answer as `[MM:SS]` (e.g. "[02:15]").
- Populate the "citations" array with each cited timestamp (seconds as float, formatted string as "MM:SS", and a short phrase describing the context). If the topic is not covered, return an empty citations list.

Output JSON ONLY with this structure:
{
  "answer": "Markdown formatted answer with [MM:SS] timestamp references",
  "citations": [
    {
      "seconds": 135.0,
      "formatted": "02:15",
      "context": "Discussion of data pipeline architecture"
    }
  ]
}
"""


_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "what", "does", "do", "did",
    "in", "on", "of", "to", "for", "and", "or", "about", "say", "says", "said",
    "recording", "video", "lecture", "explain", "tell", "me", "this", "that",
    "it", "its", "how", "why", "when", "where", "which", "who",
}


def _question_terms(question: str):
    return [t for t in re.findall(r"[a-z0-9]+", (question or "").lower())
            if len(t) > 2 and t not in _STOPWORDS]


def _select_transcript_segments(segments, question, max_chars=12000):
    """Pick the transcript segments most relevant to the question.

    Previously only the first 50 segments were sent, so anything discussed
    later in the recording looked "not covered" to the model. Now segments
    matching the question's terms (with their neighbours for context) come
    first, then the opening segments, within a character budget that keeps
    the prompt small and fast. Short transcripts are sent in full.
    """
    if not segments:
        return []
    total = sum(len(seg.get("text") or "") for seg in segments)
    if total <= max_chars:
        return list(segments)
    terms = _question_terms(question)
    scored = []
    for i, seg in enumerate(segments):
        text = (seg.get("text") or "").lower()
        score = sum(text.count(t) for t in terms)
        if score:
            scored.append((score, i))
    scored.sort(reverse=True)
    chosen = {}
    budget = max_chars
    # Relevant segments + immediate neighbours first.
    for _score, i in scored:
        for j in (i - 1, i, i + 1):
            if 0 <= j < len(segments) and j not in chosen:
                size = len(segments[j].get("text") or "")
                if size <= budget:
                    chosen[j] = segments[j]
                    budget -= size
    # Then opening segments for overall context, while budget remains.
    for i, seg in enumerate(segments):
        if budget <= 0:
            break
        if i not in chosen:
            size = len(seg.get("text") or "")
            if size <= budget:
                chosen[i] = seg
                budget -= size
    return [chosen[i] for i in sorted(chosen)]


def _load_db_context(file_id: str):
    """Load the stored analysis from Postgres (the durable source).

    The on-disk cache and the in-memory file registry do not survive
    serverless invocations, so chat previously ran with NO context at all
    on Vercel and wrongly answered "not covered". Returns None when the
    project/analysis is not in the DB.
    """
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM projects WHERE id = %s", (file_id,))
            proj = cursor.fetchone()
            if not proj:
                return None
            cursor.execute("SELECT * FROM summaries WHERE project_id = %s", (file_id,))
            summary_row = cursor.fetchone()
            cursor.execute(
                "SELECT * FROM chapters WHERE project_id = %s ORDER BY start_time ASC",
                (file_id,),
            )
            chapters = [dict(c) for c in cursor.fetchall()]
            cursor.execute(
                "SELECT * FROM transcript_segments WHERE project_id = %s ORDER BY start_time ASC",
                (file_id,),
            )
            transcript = [dict(t) for t in cursor.fetchall()]
            cursor.execute(
                "SELECT * FROM visual_scenes WHERE project_id = %s ORDER BY start_time ASC",
                (file_id,),
            )
            visual_scenes = [dict(v) for v in cursor.fetchall()]
    except Exception as e:
        logger.warning(f"[VYORA AI] Q&A DB context load failed for {file_id}: {sanitize_error_message(e)}")
        return None

    def _loads(raw, default):
        try:
            return json.loads(raw) if raw else default
        except Exception:
            return default

    return {
        "title": proj.get("title") or "",
        "duration_formatted": proj.get("duration_formatted") or "",
        "selected_model": proj.get("selected_model") if "selected_model" in proj.keys() else None,
        "executive_summary": (summary_row.get("executive_summary") if summary_row else "") or "",
        "key_takeaways": _loads(summary_row.get("key_takeaways"), []) if summary_row else [],
        "chapters": chapters,
        "transcript": transcript,
        "visual_scenes": [
            {
                **v,
                "visual_elements": _loads(v.get("visual_elements"), []),
                "detected_text": _loads(v.get("detected_text"), []),
            }
            for v in visual_scenes
        ],
    }


def _build_context_str(ctx, question):
    parts = [
        f"Media Title: {ctx['title']}",
        f"Duration: {ctx['duration_formatted']}",
        f"Summary: {ctx['executive_summary']}",
    ]
    takeaways = [
        (t.get("text") if isinstance(t, dict) else str(t))
        for t in (ctx.get("key_takeaways") or [])
    ]
    if takeaways:
        parts.append("Key Takeaways:\n" + "\n".join(f"- {t}" for t in takeaways))
    if ctx.get("chapters"):
        lines = [
            f"- [{c.get('start_time_formatted') or ''} - {c.get('end_time_formatted') or ''}] "
            f"{c.get('title') or ''}: {c.get('summary') or ''}"
            for c in ctx["chapters"]
        ]
        parts.append("Chapters:\n" + "\n".join(lines))
    segments = _select_transcript_segments(ctx.get("transcript") or [], question)
    if segments:
        lines = [
            f"[{seg.get('start_time_formatted') or ''}] {seg.get('speaker') or 'Speaker'}: {seg.get('text') or ''}"
            for seg in segments
        ]
        parts.append("Transcript:\n" + "\n".join(lines))
    if ctx.get("visual_scenes"):
        lines = [
            f"[{v.get('start_time_formatted') or ''}] {v.get('description') or ''}. "
            f"Elements: {', '.join(v.get('visual_elements') or [])}. "
            f"Detected Text: {', '.join(v.get('detected_text') or [])}"
            for v in ctx["visual_scenes"][:20]
        ]
        parts.append("Visual Scenes & Slides:\n" + "\n".join(lines))
    return "\n\n".join(parts)


async def answer_media_question(
    file_id: str,
    question: str,
    history: List[ChatMessage],
    api_key: Optional[str] = None
) -> ChatResponse:
    resolved_key = get_api_key(api_key)
    if not resolved_key:
        raise HTTPException(status_code=401, detail="Google Gemini API Key is required for Q&A.")

    try:
        client = genai.Client(api_key=resolved_key)
    except Exception as e:
        clean_err = sanitize_error_message(e)
        raise HTTPException(status_code=400, detail=f"Failed to initialize Gemini Client: {clean_err}")

    # Grounded context: durable DB analysis first (survives serverless),
    # on-disk cache as a fallback for not-yet-stored extractions.
    ctx = _load_db_context(file_id)
    if ctx is None or not (ctx.get("transcript") or ctx.get("executive_summary")):
        cached_analysis = get_cached_result(file_id)
        if cached_analysis:
            ctx = {
                "title": cached_analysis.title,
                "duration_formatted": cached_analysis.duration_formatted,
                "selected_model": getattr(cached_analysis, "selected_model", None),
                "executive_summary": cached_analysis.executive_summary,
                "key_takeaways": cached_analysis.key_takeaways,
                "chapters": [c.model_dump() for c in cached_analysis.chapters],
                "transcript": [t.model_dump() for t in cached_analysis.transcript],
                "visual_scenes": [v.model_dump() for v in cached_analysis.visual_scenes],
            }
    context_str = _build_context_str(ctx, question) if ctx else ""

    # Attach the media file itself only when we have no stored context —
    # re-processing the media on every question is the slow path (~26s),
    # while the transcript/chapters/scenes context answers grounded
    # questions in a few seconds.
    contents = []
    if not context_str:
        file_ref_name = FILE_REF_REGISTRY.get(file_id)
        if file_ref_name:
            try:
                file_ref = await asyncio.to_thread(client.files.get, name=file_ref_name)
                contents.append(file_ref)
            except Exception:
                pass  # Fallback to context string

    user_prompt = f"""
Context about this media:
{context_str}

Conversation History:
"""
    for msg in history[-6:]:  # last 6 messages
        user_prompt += f"{msg.role.capitalize()}: {msg.content}\n"

    user_prompt += f"\nUser Question: {question}\n\nAnswer in the requested JSON format."
    contents.append(user_prompt)

    # Determine active model (prefer model used during extraction if available)
    active_model = (ctx or {}).get("selected_model")
    if not active_model:
        active_model, _, _ = get_active_model_selection(resolved_key, allow_network=False)

    max_fallbacks = 3
    fallback_attempts = 0
    response = None

    while True:
        logger.info(f"[VYORA AI] Running grounded Q&A inference with model='{active_model}' for file_id={file_id}")
        try:
            safe_schema = sanitize_schema_for_gemini_api(ChatResponse)
            gen_config = types.GenerateContentConfig(
                system_instruction=QA_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=safe_schema,
                temperature=0.2,
                max_output_tokens=2048,
                safety_settings=STANDARD_SAFETY_SETTINGS,
            )
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=active_model,
                contents=contents,
                config=gen_config,
            )

            resp_text = get_response_text(response)
            if not resp_text:
                diag = diagnose_empty_response(response, model_name=active_model)
                logger.warning(f"[VYORA AI] Q&A Model '{active_model}' returned empty text ({diag})")
                if fallback_attempts < max_fallbacks:
                    fallback_attempts += 1
                    next_model = blacklist_failed_model(active_model, api_key=resolved_key, reason=diag)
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
                raise map_gemini_error(e, action="Q&A generation", model_name=active_model)
            if "403" in clean_err or "permission_denied" in err_lower:
                raise map_gemini_error(e, action="Q&A generation", model_name=active_model)

            is_model_unavailable = (
                "404" in clean_err or
                "not_found" in err_lower or
                "no longer available" in err_lower or
                "not found" in err_lower
            )

            if is_model_unavailable and fallback_attempts < max_fallbacks:
                fallback_attempts += 1
                next_model = blacklist_failed_model(active_model, api_key=resolved_key, reason=clean_err)
                if next_model and next_model != active_model:
                    logger.warning(f"[VYORA AI] Q&A Model '{active_model}' unavailable. Falling back to '{next_model}'")
                    active_model = next_model
                    continue

            if ("429" in clean_err or "503" in clean_err or "unavailable" in err_lower or "overloaded" in err_lower):
                if fallback_attempts < 1:
                    fallback_attempts += 1
                    backoff = 2.0
                    logger.warning(f"[VYORA AI] Q&A transient error ({clean_err}). Retrying in {backoff}s...")
                    await asyncio.sleep(backoff)
                    continue
                elif fallback_attempts < max_fallbacks:
                    fallback_attempts += 1
                    next_model = blacklist_failed_model(active_model, api_key=resolved_key, reason=clean_err)
                    if next_model and next_model != active_model:
                        logger.warning(f"[VYORA AI] Q&A Model '{active_model}' returned 503/429. Failing over to '{next_model}'")
                        active_model = next_model
                        continue

            raise map_gemini_error(e, action="Q&A generation", model_name=active_model)

    try:
        resp_text = get_response_text(response)
        clean_text = clean_json_text(resp_text)
        try:
            data = json.loads(clean_text)
        except json.JSONDecodeError:
            repaired = repair_truncated_json(clean_text)
            data = json.loads(repaired)
        return ChatResponse(**data)

    except json.JSONDecodeError:
        # Fallback if model returned plain text markdown
        return ChatResponse(
            answer=get_response_text(response),
            citations=[]
        )
    except HTTPException:
        raise
    except Exception as e:
        raise map_gemini_error(e, action="Q&A generation", model_name=active_model)
