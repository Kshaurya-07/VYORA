import base64
import json
import re
import time
import random
import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, Callable, List

logger = logging.getLogger("vyora.extractor")

from google import genai
from google.genai import types
from fastapi import HTTPException

from app.config import DEFAULT_MODEL, DATA_CACHE_DIR, get_api_key
from app.database import get_db
from app.services.diagnostic_logger import log_diagnostic
from app.services.model_discovery_service import (
    get_active_model_selection,
    blacklist_failed_model,
    format_model_display_name,
)
from app.models.schemas import (
    MediaAnalysisResult,
    Chapter,
    TranscriptSegment,
    VisualScene,
    EntityItem,
    ActionItem,
    MediaOverviewExtraction,
    MediaChaptersExtraction,
    MediaTranscriptAndScenesExtraction,
    ExtractionErrorDetail,
    SentimentAndTone,
    LocalizedSummaryExtraction,
    ExamNote,
    ExamQuestion,
    ExamQuestionsResult,
    MindMap,
    MindMapGenerationResult,
    prune_mindmap,
    ConceptGraph,
    sanitize_concept_graph,
    DEFAULT_SUMMARY_LANGUAGE,
    SUMMARY_LANGUAGE_DESCRIPTIONS,
    normalize_summary_language,
)
from app.services.media_service import (
    get_media_path,
    get_media_mime_type,
    format_seconds,
    SUPPORTED_MEDIA_EXTENSIONS,
)

# Map to store active file_refs for Q&A: file_id -> gemini_file_uri / name
FILE_REF_REGISTRY: Dict[str, str] = {}


class ExtractionStepPending(Exception):
    """A bounded extraction step finished; more work remains (step 3).

    Raised only when the caller opts into stepped processing
    (``stage_budget`` / ``wait_for_active=False`` / chunked media). The
    pipeline persists checkpoints and resumes in a later invocation.
    ``reason`` is one of: ``stage_budget`` (a stage checkpoint was saved,
    run the next stage later), ``processing`` (Gemini is still processing
    the uploaded file), ``missing_file`` (no usable Gemini file reference
    for chunked media; the bytes must be forwarded again).
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason

EXTRACTION_SYSTEM_PROMPT = """You are an expert Multimodal Video & Media Knowledge Extractor for VYORA AI.
Your goal is to deeply inspect and extract validated, high-fidelity knowledge from the provided media file.

You must generate a comprehensive, highly accurate JSON response with the following keys:
1. "title": A concise, descriptive title for the media content.
2. "duration_seconds": Total duration in seconds (estimate accurately from the media).
3. "duration_formatted": Formatted duration string (e.g. "04:15" or "01:23:45").
4. "overview": A 2-3 sentence high-level overview.
5. "executive_summary": A rich, detailed executive summary (2-4 paragraphs) covering all major themes, arguments, data, and conclusions.
6. "key_takeaways": A list of 4-8 bullet points highlighting the most important insights.
7. "chapters": A chronological list of logical chapters/sections throughout the media. Each chapter must have:
   - "start_time": float (seconds)
   - "start_time_formatted": "MM:SS" (e.g. "00:00", "01:30")
   - "end_time": float (seconds)
   - "end_time_formatted": "MM:SS"
   - "title": Chapter title
   - "summary": Summary of this segment
   - "key_moments": List of 2-4 key events or discussion points in this chapter
8. "transcript": A structured timestamped transcript of the spoken dialogue. Each entry must have:
   - "start_time": float (seconds)
   - "start_time_formatted": "MM:SS"
   - "end_time": float (seconds)
   - "end_time_formatted": "MM:SS"
   - "speaker": Name or label of the speaker (e.g., "Speaker 1", "Presenter", "Interviewer")
   - "text": Exact or cleaned spoken speech
9. "visual_scenes": For videos, extract chronological visual scenes, slides, screen captures, or diagrams. For audio-only, describe audio cues/phases. Each scene must have:
   - "start_time": float (seconds)
   - "start_time_formatted": "MM:SS"
   - "end_time": float (seconds)
   - "end_time_formatted": "MM:SS"
   - "description": Detailed description of what is visible or occurring
   - "visual_elements": List of visual tags (e.g. ["Code Editor", "Architecture Diagram", "Slide Presentation", "Webcam"])
   - "detected_text": OCR text visible on screen (slide titles, code lines, captions)
10. "entities": Key entities, technologies, metrics, concepts, and people mentioned. Each item:
    - "name": Entity name
    - "category": Category ("Technology", "Concept", "Person", "Metric", "Tool", "Company")
    - "description": Explanation in context
    - "mentions_count": Approximate frequency
    - "timestamps": List of timestamp strings where mentioned
11. "action_items": Actionable next steps, recommendations, homework, or takeaways explicitly stated or implied. Each item:
    - "task": Description of task
    - "assignee_or_speaker": Who should do it or who proposed it
    - "context": Context or why it matters
    - "timestamp": Timestamp string
12. "sentiment_and_tone": Object with:
    - "overall": "Positive", "Analytical", "Instructional", "Urgent", etc.
    - "energy_level": "High", "Moderate", "Calm"
    - "communication_style": Brief description

IMPORTANT:
- Respond ONLY with valid, raw JSON matching this structure.
- Do NOT fabricate or invent transcript lines if audio is silent.
- Ensure all start_time and end_time values are strictly non-negative numbers.
"""

STANDARD_SAFETY_SETTINGS = [
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
    ),
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
    ),
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
        threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
    ),
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
        threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
    ),
    types.SafetySetting(
        category=types.HarmCategory.HARM_CATEGORY_CIVIC_INTEGRITY,
        threshold=types.HarmBlockThreshold.BLOCK_ONLY_HIGH,
    ),
]

def clean_json_text(text: str) -> str:
    """Strip markdown code fence and extract valid JSON."""
    if not text:
        return ""
    clean = text.strip()
    if clean.startswith("```json"):
        clean = clean[7:]
    elif clean.startswith("```"):
        clean = clean[3:]
    if clean.endswith("```"):
        clean = clean[:-3]
    clean = clean.strip()

    if clean.startswith("{") and clean.endswith("}"):
        return clean

    # Look for outer JSON object if wrapped in thoughts or explanation
    match = re.search(r'(\{[\s\S]*\})', text)
    if match:
        return match.group(1).strip()

    # If starts with opening brace but was cut off mid-stream, strip leading non-JSON text
    first_brace = clean.find("{")
    if first_brace != -1:
        return clean[first_brace:]

    return clean

def repair_truncated_json(raw: str) -> str:
    """
    Attempts to repair a truncated JSON string caused by output token limits
    by closing unclosed strings, removing dangling commas/colons, and closing
    open brackets and braces in proper reverse-stack order.
    """
    if not raw or not raw.strip():
        return "{}"
    text = clean_json_text(raw)
    try:
        json.loads(text)
        return text
    except json.JSONDecodeError:
        pass

    in_string = False
    escape = False
    stack = []
    for ch in text:
        if escape:
            escape = False
            continue
        if ch == '\\' and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if not in_string:
            if ch in ('{', '['):
                stack.append(ch)
            elif ch == '}':
                if stack and stack[-1] == '{':
                    stack.pop()
            elif ch == ']':
                if stack and stack[-1] == '[':
                    stack.pop()

    repaired = text
    if in_string:
        repaired += '"'
    repaired = repaired.rstrip()
    while repaired and repaired[-1] in (',', ':', ' '):
        repaired = repaired[:-1].rstrip()
    while stack:
        opener = stack.pop()
        if opener == '{':
            repaired += '}'
        elif opener == '[':
            repaired += ']'
    return repaired

def sanitize_schema_for_gemini_api(schema_input: Any) -> Any:
    """
    Validates and sanitizes a schema for Gemini Developer API mode.
    Converts Pydantic models or dicts to types.Schema and recursively strips
    unsupported keywords like 'additional_properties' / 'additionalProperties'
    which cause 400 'additionalProperties is only supported in Gemini Enterprise Agent Platform mode'.
    """
    from google.genai._transformers import t_schema
    
    try:
        schema_obj = t_schema(None, schema_input)
    except Exception as e:
        logger.warning(f"[VYORA AI] Schema transformation via t_schema failed: {e}. Passing raw schema.")
        return schema_input

    def _strip_recursively(node: Any):
        if node is None:
            return
        if hasattr(node, "additional_properties"):
            node.additional_properties = None
        if hasattr(node, "properties") and node.properties:
            for child in node.properties.values():
                _strip_recursively(child)
        if hasattr(node, "items") and node.items:
            _strip_recursively(node.items)
        if hasattr(node, "any_of") and node.any_of:
            for child in node.any_of:
                _strip_recursively(child)

    _strip_recursively(schema_obj)
    return schema_obj

def validate_schema_compatibility(schema_obj: Any) -> tuple[bool, str]:
    """
    Inspects a transformed schema to ensure zero occurrences of 'additional_properties=True'
    or 'additionalProperties' before transmitting to Google Gemini Developer API.
    """
    schema_str = str(schema_obj)
    if "additional_properties=True" in schema_str or "additionalProperties" in schema_str:
        return False, "Detected unsupported 'additionalProperties' in schema for Gemini Developer API mode."
    return True, "Schema is 100% compatible with Gemini Developer API mode."

def sanitize_error_message(err: Exception) -> str:
    """Strip any API keys or sensitive auth tokens from error message."""
    msg = str(err)
    # Redact key=... parameters first
    msg = re.sub(r'key=[0-9A-Za-z_-]+', 'key=[REDACTED]', msg)
    # Redact common Gemini API key pattern (AIzaSy...)
    msg = re.sub(r'AIzaSy[0-9A-Za-z_-]{33}', '[REDACTED_API_KEY]', msg)
    return msg

def map_gemini_error(e: Exception, action: str = "Extraction", model_name: Optional[str] = None, is_youtube: bool = False) -> HTTPException:
    """Map Google Gemini API exceptions into clear, structured HTTPExceptions with safe messages."""
    clean_err = sanitize_error_message(e)
    err_lower = clean_err.lower()
    target_model = model_name or DEFAULT_MODEL

    if is_youtube and (
        "invalid_argument" in err_lower
        or "400" in clean_err
        or "cannot retrieve" in err_lower
        or "unsupported uri" in err_lower
        or "unable to retrieve" in err_lower
        or "resource has been exhausted" not in err_lower and "uri" in err_lower
    ):
        return HTTPException(
            status_code=400,
            detail="The YouTube video is restricted or inaccessible to the AI model. Please verify the video is Public (not Private or Unlisted with restriction) and does not require age-verification sign-in."
        )

    if "404" in clean_err or "not_found" in err_lower or "no longer available" in err_lower or "not found" in err_lower:
        return HTTPException(
            status_code=404,
            detail=f"{action} failed: Model '{target_model}' is not found or unavailable to your project. Please verify GEMINI_MODEL or allow automatic selection. (Error: {clean_err})"
        )
    if "401" in clean_err or "api_key_invalid" in err_lower or "api key not valid" in err_lower or "unauthenticated" in err_lower or "invalid api key" in err_lower:
        return HTTPException(
            status_code=401,
            detail="Google Gemini API Key is invalid or unauthenticated. Please verify your key in Settings."
        )
    if "403" in clean_err or "permission_denied" in err_lower or "forbidden" in err_lower:
        return HTTPException(
            status_code=403,
            detail=f"Gemini API permission denied for model '{target_model}'. Please check project permissions and billing status."
        )
    if "429" in clean_err or "resource_exhausted" in err_lower or "quota" in err_lower or "rate limit" in err_lower:
        return HTTPException(
            status_code=429,
            detail="Gemini API rate limit or quota exceeded. Please try again in a few moments."
        )
    if "503" in clean_err or "unavailable" in err_lower:
        return HTTPException(
            status_code=503,
            detail="Google Gemini service is temporarily unavailable. Please retry shortly."
        )
    if "504" in clean_err or "deadline_exceeded" in err_lower or "timed out" in err_lower:
        return HTTPException(
            status_code=504,
            detail=f"{action} timed out contacting Gemini API."
        )

    return HTTPException(status_code=500, detail=f"{action} failed: {clean_err}")

def diagnose_empty_response(response: Any, model_name: str = "") -> str:
    """Diagnose the root cause of an empty response from Gemini."""
    if response is None:
        return f"Gemini ({model_name}) returned None instead of a response object."

    # Check prompt feedback
    pf = getattr(response, "prompt_feedback", None)
    if pf:
        block_reason = getattr(pf, "block_reason", None)
        if block_reason:
            return f"Gemini ({model_name}) blocked media prompt (reason: {block_reason})."

    # Check candidates and finish reasons
    candidates = getattr(response, "candidates", None)
    if not candidates or len(candidates) == 0:
        return f"Gemini ({model_name}) generated 0 candidate responses for this media."

    cand = candidates[0]
    finish_reason = getattr(cand, "finish_reason", None)
    if finish_reason:
        fr_str = str(finish_reason)
        if "SAFETY" in fr_str:
            return f"Gemini ({model_name}) response was blocked by safety filters ({fr_str})."
        if "RECITATION" in fr_str:
            return f"Gemini ({model_name}) response was blocked by copyright/recitation policy ({fr_str})."
        if "MAX_TOKENS" in fr_str:
            return f"Gemini ({model_name}) reached maximum token limit during generation."
        if "BLOCKLIST" in fr_str or "PROHIBITED" in fr_str:
            return f"Gemini ({model_name}) response was blocked by content policy ({fr_str})."
        if "STOP" not in fr_str:
            return f"Gemini ({model_name}) stopped generation with finish_reason: {fr_str}."

    return f"Gemini ({model_name}) returned an empty response with no content parts."

def get_response_text(response: Any) -> str:
    """
    Robustly extract generated text across all Google GenAI response formats,
    thinking models (where parts have thought=True), and legacy interactions.
    """
    if response is None:
        return ""

    # 1. Standard text property
    try:
        if hasattr(response, "text") and response.text:
            return response.text
    except Exception as e:
        logger.debug(f"Accessing response.text failed: {e}")

    # 2. Output text property (Interactions API)
    try:
        if hasattr(response, "output_text") and response.output_text:
            return response.output_text
    except Exception:
        pass

    # 3. Direct inspection of candidates and content parts
    candidates = getattr(response, "candidates", None)
    if candidates and isinstance(candidates, list) and len(candidates) > 0:
        for cand in candidates:
            content = getattr(cand, "content", None)
            if not content:
                continue
            parts = getattr(content, "parts", None)
            if not parts or not isinstance(parts, list):
                continue

            # First pass: standard non-thought text parts
            non_thought_parts = []
            for part in parts:
                p_text = getattr(part, "text", None)
                is_thought = getattr(part, "thought", False)
                if isinstance(p_text, str) and p_text and not is_thought:
                    non_thought_parts.append(p_text)

            if non_thought_parts:
                return "".join(non_thought_parts)

            # Second pass: if only thought parts are present (thinking models like Gemini 2.0 / 3.8)
            all_parts = []
            for part in parts:
                p_text = getattr(part, "text", None)
                if isinstance(p_text, str) and p_text:
                    all_parts.append(p_text)

            if all_parts:
                return "".join(all_parts)

    return ""

def parse_structured_gemini_response(
    response: Any,
    schema_model: Any,
    stage_name: str,
    job_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Any:
    """
    Parses and validates a structured Gemini response against a Pydantic schema model.
    Checks candidate finish reasons (e.g. MAX_TOKENS), strips markdown fences,
    detects truncation, attempts smart JSON repair if needed, and logs diagnostics.
    """
    candidates = getattr(response, "candidates", None) or []
    finish_reason = None
    if candidates and len(candidates) > 0:
        finish_reason = getattr(candidates[0], "finish_reason", None)

    is_truncated_by_tokens = False
    if finish_reason:
        fr_str = str(finish_reason).upper()
        if "MAX_TOKENS" in fr_str or (hasattr(types, "FinishReason") and finish_reason == types.FinishReason.MAX_TOKENS):
            is_truncated_by_tokens = True
            logger.warning(f"[VYORA AI] Gemini generation for stage '{stage_name}' was truncated (finish_reason=MAX_TOKENS).")
            log_diagnostic(
                event="GEMINI_TOKEN_LIMIT",
                job_id=job_id,
                correlation_id=correlation_id,
                stage=stage_name,
                status="WARNING",
                model_id=model_name,
                details={"stage": stage_name, "finish_reason": str(finish_reason)},
            )

    resp_text = get_response_text(response)
    if not resp_text or not resp_text.strip():
        diag = diagnose_empty_response(response, model_name=model_name or "gemini")
        log_diagnostic(
            event="GEMINI_RESPONSE_EMPTY",
            job_id=job_id,
            correlation_id=correlation_id,
            stage=stage_name,
            status="ERROR",
            model_id=model_name,
            error_class="EmptyResponse",
            error_message=diag,
        )
        raise HTTPException(
            status_code=502,
            detail=f"Gemini returned an empty response during {stage_name}: {diag}"
        )

    clean_text = clean_json_text(resp_text)

    # 1. Try direct Pydantic JSON validation
    try:
        return schema_model.model_validate_json(clean_text)
    except Exception as initial_err:
        logger.warning(f"[VYORA AI] Direct schema validation failed for stage '{stage_name}' ({initial_err}). Attempting repair...")

    # 2. Attempt smart JSON repair
    try:
        repaired_text = repair_truncated_json(clean_text)
        parsed_dict = json.loads(repaired_text)
        validated = schema_model.model_validate(parsed_dict)
        logger.info(f"[VYORA AI] Successfully recovered and validated partial JSON for stage '{stage_name}'.")
        log_diagnostic(
            event="GEMINI_RESPONSE_REPAIRED",
            job_id=job_id,
            correlation_id=correlation_id,
            stage=stage_name,
            status="RECOVERED",
            model_id=model_name,
            details={"stage": stage_name, "is_truncated_by_tokens": is_truncated_by_tokens},
        )
        return validated
    except Exception as repair_err:
        err_msg = sanitize_error_message(repair_err)
        logger.error(f"[VYORA AI] JSON parsing failed for stage '{stage_name}': {err_msg}")

        err_code = "GEMINI_TOKEN_LIMIT" if is_truncated_by_tokens else "GEMINI_RESPONSE_INVALID"
        if "delimiter" in err_msg.lower() or "unterminated" in err_msg.lower():
            err_code = "GEMINI_RESPONSE_TRUNCATED"

        log_diagnostic(
            event=err_code,
            job_id=job_id,
            correlation_id=correlation_id,
            stage=stage_name,
            status="ERROR",
            model_id=model_name,
            error_class=type(repair_err).__name__,
            error_message=err_msg,
            details={"snippet": clean_text[:300] if clean_text else ""}
        )

        raise HTTPException(
            status_code=500,
            detail=f"Failed to parse Gemini JSON response in stage '{stage_name}': {err_msg}. Code: {err_code}"
        )

def get_cached_result(file_id: str) -> Optional[MediaAnalysisResult]:
    cache_file = DATA_CACHE_DIR / f"{file_id}.json"
    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return MediaAnalysisResult(**data)
        except Exception:
            return None
    return None

def save_cache_result(result: MediaAnalysisResult):
    # Best-effort only: a cache write must never fail the extraction job
    # (e.g. read-only filesystem on serverless).
    try:
        cache_file = DATA_CACHE_DIR / f"{result.file_id}.json"
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(result.model_dump(), f, indent=2)
    except Exception:
        pass

# --- Resilient lightweight generation -------------------------------------
# The exam-note / exam-questions / mind-map / doubt / localize calls are
# single lightweight text calls. Previously a transient Gemini failure
# (503/429/timeout/empty reply) surfaced as a raw 500 and the user had to
# retry manually (mind-map 500 once, worked on retry). This helper retries
# ONCE on transient failures, falls back to the next curated model when the
# selected model is unavailable, and maps everything else to a clean
# HTTPException via map_gemini_error — never a raw stack-trace 500.
_TRANSIENT_MARKERS = (
    "429", "503", "504", "resource_exhausted", "unavailable", "overloaded",
    "deadline_exceeded", "timed out", "timeout", "rate limit", "quota",
)
_MODEL_UNAVAILABLE_MARKERS = ("404", "not_found", "not found", "no longer available")
GENERATION_ATTEMPT_TIMEOUT_SECONDS = 45


def _is_transient_gemini_error(err_text: str) -> bool:
    low = err_text.lower()
    return any(m in low for m in _TRANSIENT_MARKERS)


def _is_model_unavailable_error(err_text: str) -> bool:
    low = err_text.lower()
    return any(m in low for m in _MODEL_UNAVAILABLE_MARKERS)


async def _call_gemini_resilient(client, model, contents, config, action, api_key=None):
    """One Gemini generate_content call with a single retry/fallback.

    Returns (response, model_used). Raises a clean HTTPException on failure.
    """
    current_model = model
    retried_transient = False
    fell_back_model = False
    while True:
        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    client.models.generate_content,
                    model=current_model,
                    contents=contents,
                    config=config,
                ),
                timeout=GENERATION_ATTEMPT_TIMEOUT_SECONDS,
            )
            return response, current_model
        except asyncio.TimeoutError:
            if not retried_transient:
                retried_transient = True
                logger.warning(f"[VYORA AI] {action} timed out on '{current_model}'; retrying once.")
                continue
            raise HTTPException(
                status_code=504,
                detail=f"{action} timed out contacting the AI service. Please try again in a moment.",
            )
        except HTTPException:
            raise
        except Exception as e:
            clean_err = sanitize_error_message(e)
            if _is_model_unavailable_error(clean_err) and not fell_back_model:
                fell_back_model = True
                next_model = blacklist_failed_model(current_model, api_key=api_key, reason=clean_err)
                if next_model and next_model != current_model:
                    logger.warning(f"[VYORA AI] {action}: model '{current_model}' unavailable; falling back to '{next_model}'.")
                    current_model = next_model
                    continue
            if _is_transient_gemini_error(clean_err) and not retried_transient:
                retried_transient = True
                logger.warning(f"[VYORA AI] {action} transient failure on '{current_model}' ({clean_err}); retrying once.")
                await asyncio.sleep(1.5)
                continue
            raise map_gemini_error(e, action=action, model_name=current_model)


async def _generate_structured_resilient(client, model, prompt, config, schema_model, stage_name, action, api_key=None):
    """Structured-output call + parse, retrying once on an empty/invalid reply."""
    current_model = model
    for attempt in (1, 2):
        response, current_model = await _call_gemini_resilient(
            client, current_model, prompt, config, action, api_key=api_key,
        )
        try:
            return parse_structured_gemini_response(
                response=response,
                schema_model=schema_model,
                stage_name=stage_name,
                model_name=current_model,
            )
        except HTTPException as e:
            # Empty (502) / unparseable (500) model reply: one fresh attempt
            # usually succeeds; after that, surface a clean 502.
            if attempt == 1:
                logger.warning(f"[VYORA AI] {action}: unusable Gemini reply ({e.detail}); retrying once.")
                continue
            raise HTTPException(
                status_code=502,
                detail=f"{action} failed — the AI returned an unusable response. Please try again in a moment.",
            )

async def localize_analysis_text(
    executive_summary: str,
    key_takeaways: Any,
    language: str,
    api_key: Optional[str] = None,
) -> LocalizedSummaryExtraction:
    """Translate/localize an already-extracted English executive summary and
    key takeaways into the requested summary language.

    ONE lightweight Gemini text call only — the extraction pipeline is NOT
    re-run. Used by POST /api/projects/{id}/localize when the user switches
    language on an already-imported video.
    """
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)
    takeaway_texts = [
        (t.text if hasattr(t, "text") else str(t)) for t in (key_takeaways or [])
    ]

    model, _selection_mode, _ = get_active_model_selection(api_key=resolved_key, allow_network=False)
    client = genai.Client(
        api_key=resolved_key.strip(),
        http_options=types.HttpOptions(timeout=60000),
    )

    safe_schema = sanitize_schema_for_gemini_api(LocalizedSummaryExtraction)
    is_compat, compat_msg = validate_schema_compatibility(safe_schema)
    if not is_compat:
        raise HTTPException(status_code=500, detail=f"Schema validation error for localize: {compat_msg}")

    prompt = (
        f"Translate/localize the following lecture summary and key takeaways into {lang_desc}.\n"
        "Keep the meaning, facts, and technical terms accurate. "
        "Return the same number of key takeaways, in the same order, translated into the requested language.\n"
        "If the requested language is English, return the original English text unchanged.\n\n"
        f"EXECUTIVE SUMMARY:\n{executive_summary or ''}\n\n"
        "KEY TAKEAWAYS:\n"
        + ("\n".join(f"- {t}" for t in takeaway_texts) if takeaway_texts else "- (none)")
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=(
            "You are a precise translator for VYORA AI. "
            "Localize the given lecture summary and takeaways into the requested language, "
            "preserving meaning and technical terms. Respond ONLY with valid JSON matching the schema."
        ),
        response_mime_type="application/json",
        response_schema=safe_schema,
        temperature=0.2,
        max_output_tokens=4096,
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    parsed = await _generate_structured_resilient(
        client, model, prompt, gen_config,
        schema_model=LocalizedSummaryExtraction,
        stage_name="LOCALIZE_SUMMARY", action="Localization",
        api_key=resolved_key,
    )
    if not isinstance(parsed, LocalizedSummaryExtraction):
        parsed = LocalizedSummaryExtraction(**parsed)
    return parsed


# --- Exam-note concept images -------------------------------------------------
# One small educational illustration per flagged concept, generated with a
# Gemini image model and stored as a data URI on the concept itself (inside
# the stored exam_note JSON — no extra DB columns). Image generation is
# best-effort: any failure is swallowed and the text note is returned as-is.
EXAM_NOTE_IMAGE_MODEL = "gemini-3.1-flash-image"
# Fallback if the primary image model errors or returns no image (the
# primary ID is a valid GA model, but image quota/availability varies by
# key tier — silently attaching 0 images was the observed failure).
EXAM_NOTE_IMAGE_FALLBACK_MODEL = "gemini-2.5-flash-image"
MAX_EXAM_NOTE_IMAGES = 3
EXAM_NOTE_IMAGE_TIMEOUT_SECONDS = 15


def _strip_image_data_uri_from_schema(schema_obj: Any) -> None:
    """Remove the ``image_data_uri`` field from the response schema sent to
    Gemini for the exam-note text call. Gemini only decides ``needs_visual``;
    the image bytes are generated afterwards by the image model, so the text
    model must never be asked to produce a (huge, fake) data URI."""
    try:
        concepts_schema = (schema_obj.properties or {}).get("concepts")
        items_schema = getattr(concepts_schema, "items", None)
        props = getattr(items_schema, "properties", None)
        if props and "image_data_uri" in props:
            del props["image_data_uri"]
        required = getattr(items_schema, "required", None)
        if required and "image_data_uri" in required:
            required.remove("image_data_uri")
        # Gemini rejects a schema whose property_ordering names a property
        # that no longer exists (fast 400) — strip it there too. This was
        # the deterministic exam-note 500.
        ordering = getattr(items_schema, "property_ordering", None)
        if ordering and "image_data_uri" in ordering:
            ordering.remove("image_data_uri")
    except Exception as e:
        logger.warning(f"[VYORA AI] Could not strip image_data_uri from exam-note schema: {e}")


def _build_concept_image_prompt(title: str, explanation: str, lang_desc: str) -> str:
    return (
        "Create a clean, simple educational diagram or illustration for a student revision note. "
        "The picture must help a student understand this concept at a glance.\n\n"
        f"Concept: {title}\n"
        f"Meaning: {explanation}\n\n"
        "Style: minimal flat illustration, white background, clear bold labels for the important parts, "
        "very little text (labels only, no paragraphs), no watermark, no logo. "
        "If the concept is in a language other than English, keep any labels in that same language. "
        f"Language of the note: {lang_desc}. Square image, about 512 pixels."
    )


async def _generate_concept_image(
    client: Any,
    title: str,
    explanation: str,
    lang_desc: str,
    model: str = EXAM_NOTE_IMAGE_MODEL,
    timeout_seconds: float = EXAM_NOTE_IMAGE_TIMEOUT_SECONDS,
) -> Optional[str]:
    """Generate ONE small educational image for a concept.

    Returns a full ``data:image/png;base64,...`` URI, or None if the model
    returns no image. Raises on API/timeout errors — callers must catch.
    """
    prompt = _build_concept_image_prompt(title, explanation, lang_desc)
    # TEXT+IMAGE: some image models reject an IMAGE-only modality list.
    config = types.GenerateContentConfig(
        response_modalities=["TEXT", "IMAGE"],
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    models_to_try = [model]
    if model != EXAM_NOTE_IMAGE_FALLBACK_MODEL:
        models_to_try.append(EXAM_NOTE_IMAGE_FALLBACK_MODEL)
    last_error: Optional[Exception] = None
    for attempt_model in models_to_try:
        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    client.models.generate_content,
                    model=attempt_model,
                    contents=prompt,
                    config=config,
                ),
                timeout=timeout_seconds,
            )
        except Exception as e:
            last_error = e
            logger.warning(
                "[VYORA AI] Exam-note image model %s failed for '%s': %s",
                attempt_model, title, sanitize_error_message(e),
            )
            continue
        candidates = getattr(response, "candidates", None) or []
        for candidate in candidates:
            content = getattr(candidate, "content", None)
            for part in getattr(content, "parts", None) or []:
                inline = getattr(part, "inline_data", None)
                if inline and getattr(inline, "data", None):
                    mime = getattr(inline, "mime_type", None) or "image/png"
                    raw = inline.data
                    b64 = raw if isinstance(raw, str) else base64.b64encode(raw).decode("ascii")
                    return f"data:{mime};base64,{b64}"
        logger.warning(
            "[VYORA AI] Exam-note image model %s returned no image for '%s'",
            attempt_model, title,
        )
    if last_error is not None:
        raise last_error
    return None


async def _attach_exam_note_images(
    note: ExamNote,
    client: Any,
    lang_desc: str,
) -> ExamNote:
    """Generate images concurrently for the concepts flagged ``needs_visual``
    (max MAX_EXAM_NOTE_IMAGES) and store each as ``image_data_uri`` on its
    concept. Never raises: a failed/timed-out image is skipped and the note
    is returned unchanged for that concept.
    """
    flagged = [c for c in (note.concepts or []) if getattr(c, "needs_visual", False)]
    flagged = flagged[:MAX_EXAM_NOTE_IMAGES]
    if not flagged:
        return note

    async def _one(concept: Any) -> None:
        try:
            uri = await _generate_concept_image(
                client,
                title=getattr(concept, "title", "") or "",
                explanation=getattr(concept, "explanation", "") or "",
                lang_desc=lang_desc,
            )
            if uri:
                concept.image_data_uri = uri
        except Exception as e:
            logger.warning(
                "[VYORA AI] Exam-note image skipped for concept "
                f"'{getattr(concept, 'title', '')}': {sanitize_error_message(e)}"
            )

    await asyncio.gather(*(_one(c) for c in flagged))
    return note


async def generate_exam_note(
    executive_summary: str,
    key_takeaways: Any,
    chapters: Any,
    transcript: Any,
    language: str,
    api_key: Optional[str] = None,
) -> ExamNote:
    """Generate an exam-friendly revision note from the STORED analysis.

    ONE lightweight Gemini text call only — the extraction pipeline is NOT
    re-run. Used by POST /api/projects/{id}/exam-note. The note is kept
    concise (a revision note, not a full summary) and written in simple,
    easy language in the requested summary language.
    """
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)
    takeaway_texts = [
        (t.text if hasattr(t, "text") else str(t)) for t in (key_takeaways or [])
    ]

    def _get(item: Any, key: str, default: str = "") -> str:
        if isinstance(item, dict):
            return str(item.get(key) or default)
        return str(getattr(item, key, default) or default)

    chapter_lines = [
        f"- {_get(c, 'title')}: {_get(c, 'summary')}" for c in (chapters or [])
    ]
    transcript_text = " ".join(_get(t, "text") for t in (transcript or []))

    # Keep the source compact so the single call stays fast and cheap.
    source_parts = [
        f"EXECUTIVE SUMMARY:\n{executive_summary or ''}",
        "KEY TAKEAWAYS:\n" + ("\n".join(f"- {t}" for t in takeaway_texts) if takeaway_texts else "- (none)"),
        "CHAPTERS:\n" + ("\n".join(chapter_lines) if chapter_lines else "- (none)"),
        f"TRANSCRIPT (excerpt):\n{transcript_text[:8000]}",
    ]
    source_text = "\n\n".join(source_parts)[:12000]

    model, _selection_mode, _ = get_active_model_selection(api_key=resolved_key, allow_network=False)
    client = genai.Client(
        api_key=resolved_key.strip(),
        http_options=types.HttpOptions(timeout=60000),
    )

    safe_schema = sanitize_schema_for_gemini_api(ExamNote)
    # The text model only decides needs_visual; it must never be asked to
    # emit image_data_uri (generated afterwards by the image model).
    _strip_image_data_uri_from_schema(safe_schema)
    is_compat, compat_msg = validate_schema_compatibility(safe_schema)
    if not is_compat:
        raise HTTPException(status_code=500, detail=f"Schema validation error for exam note: {compat_msg}")

    prompt = (
        f"Write a concise exam revision note in {lang_desc} from the lecture material below. "
        "Use SIMPLE, easy language a student can revise quickly. Keep it short — a revision note, not a full summary.\n"
        "Sections (exactly these):\n"
        "1. 'definitions': key definitions, one short line each.\n"
        "2. 'concepts': important concepts, simple explanation of 2-3 lines each. "
        "For each concept set 'needs_visual' to true ONLY if a picture or diagram would genuinely help a student "
        "understand it (for example a chessboard diagram for N-Queens, a flowchart, or a labelled diagram). "
        f"Flag at most {MAX_EXAM_NOTE_IMAGES} concepts; leave it false for the rest.\n"
        "3. 'formulas': formulas/rules if any — empty list if the lecture has none.\n"
        "4. 'must_remember': must-remember points (the most exam-critical facts).\n"
        "5. 'likely_questions': 3-5 likely exam questions, each with a one-line answer.\n\n"
        f"{source_text}"
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=(
            "You are an expert exam-prep tutor for VYORA AI. "
            "Turn lecture material into a short, simple, exam-friendly revision note. "
            "Respond ONLY with valid JSON matching the schema."
        ),
        response_mime_type="application/json",
        response_schema=safe_schema,
        temperature=0.2,
        max_output_tokens=4096,
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    parsed = await _generate_structured_resilient(
        client, model, prompt, gen_config,
        schema_model=ExamNote,
        stage_name="EXAM_NOTE", action="Exam note generation",
        api_key=resolved_key,
    )
    if not isinstance(parsed, ExamNote):
        parsed = ExamNote(**parsed)
    # Best-effort concept images: never block or break the text note.
    try:
        await _attach_exam_note_images(parsed, client, lang_desc)
    except Exception as e:
        logger.warning(f"[VYORA AI] Exam-note image step skipped: {sanitize_error_message(e)}")
    return parsed


async def generate_exam_questions(
    executive_summary: str,
    key_takeaways: Any,
    chapters: Any,
    transcript: Any,
    language: str,
    api_key: Optional[str] = None,
) -> List[ExamQuestion]:
    """Generate likely exam questions from the STORED analysis.

    ONE lightweight Gemini text call only — the extraction pipeline is NOT
    re-run. Used by POST /api/projects/{id}/exam-questions. Produces 8-10
    questions in the requested summary language, each with a one-line
    answer, a likely marks weight (2, 5 or 10), the chapter/topic it comes
    from, and — when known — the timestamp where that topic is discussed.
    """
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)
    takeaway_texts = [
        (t.text if hasattr(t, "text") else str(t)) for t in (key_takeaways or [])
    ]

    def _get(item: Any, key: str, default: str = "") -> str:
        if isinstance(item, dict):
            return str(item.get(key) or default)
        return str(getattr(item, key, default) or default)

    def _get_num(item: Any, key: str) -> Optional[float]:
        raw = item.get(key) if isinstance(item, dict) else getattr(item, key, None)
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    chapter_lines = []
    for c in (chapters or []):
        start = _get_num(c, "start_time")
        start_label = f" (starts at {start:.0f}s)" if start is not None else ""
        chapter_lines.append(f"- {_get(c, 'title')}{start_label}: {_get(c, 'summary')}")
    transcript_text = " ".join(_get(t, "text") for t in (transcript or []))

    # Keep the source compact so the single call stays fast and cheap.
    source_parts = [
        f"EXECUTIVE SUMMARY:\n{executive_summary or ''}",
        "KEY TAKEAWAYS:\n" + ("\n".join(f"- {t}" for t in takeaway_texts) if takeaway_texts else "- (none)"),
        "CHAPTERS:\n" + ("\n".join(chapter_lines) if chapter_lines else "- (none)"),
        f"TRANSCRIPT (excerpt):\n{transcript_text[:8000]}",
    ]
    source_text = "\n\n".join(source_parts)[:12000]

    model, _selection_mode, _ = get_active_model_selection(api_key=resolved_key, allow_network=False)
    client = genai.Client(
        api_key=resolved_key.strip(),
        http_options=types.HttpOptions(timeout=60000),
    )

    safe_schema = sanitize_schema_for_gemini_api(ExamQuestionsResult)
    is_compat, compat_msg = validate_schema_compatibility(safe_schema)
    if not is_compat:
        raise HTTPException(status_code=500, detail=f"Schema validation error for exam questions: {compat_msg}")

    prompt = (
        f"Write 8-10 likely exam questions in {lang_desc} from the lecture material below. "
        "These are the questions a student is most likely to be asked in an exam on this lecture. "
        "Mix short questions and long questions: use 'marks' 2 for short one-line questions, "
        "5 for medium explain/describe questions, and 10 for the big, most important questions. "
        "Spread the questions across the chapters — do not take them all from one chapter.\n"
        "For each question:\n"
        "- 'question': the exam question, written the way it would appear in a question paper.\n"
        "- 'answer': a ONE-LINE answer (the core point, not a full essay).\n"
        "- 'marks': 2, 5 or 10 — the likely marks weight.\n"
        "- 'chapter': the name of the chapter/topic the question comes from (use the chapter titles given below).\n"
        "- 'timestamp_seconds': the second where that topic is discussed in the video "
        "(use the chapter start time given below; null only if you genuinely cannot place it).\n\n"
        f"{source_text}"
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=(
            "You are an expert exam-prep tutor for VYORA AI. "
            "Turn lecture material into the most likely exam questions, each with a one-line answer. "
            "Respond ONLY with valid JSON matching the schema."
        ),
        response_mime_type="application/json",
        response_schema=safe_schema,
        temperature=0.2,
        max_output_tokens=4096,
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    parsed = await _generate_structured_resilient(
        client, model, prompt, gen_config,
        schema_model=ExamQuestionsResult,
        stage_name="EXAM_QUESTIONS", action="Exam questions generation",
        api_key=resolved_key,
    )
    if not isinstance(parsed, ExamQuestionsResult):
        parsed = ExamQuestionsResult(**parsed)
    return parsed.questions


async def generate_mindmap(
    title: str,
    executive_summary: str,
    key_takeaways: Any,
    chapters: Any,
    language: str,
    api_key: Optional[str] = None,
) -> MindMap:
    """Generate a mind-map tree from the STORED analysis.

    ONE lightweight Gemini text call only — the extraction pipeline is NOT
    re-run. Used by POST /api/projects/{id}/mindmap. The tree is built
    from the lecture title (root), chapters, key takeaways and executive
    summary, in the requested summary language: central topic -> main
    chapters/concepts -> sub-points -> detail points (max 3 levels below
    the root, max ~20 nodes, labels of at most 6 words). Chapter nodes
    carry the chapter start time so the frontend can seek on click.

    Raises HTTPException (401 no key / 502 bad Gemini response) on
    failure; the caller turns failures into a 500 and stores nothing.
    """
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)
    takeaway_texts = [
        (t.text if hasattr(t, "text") else str(t)) for t in (key_takeaways or [])
    ]

    def _get(item: Any, key: str, default: str = "") -> str:
        if isinstance(item, dict):
            return str(item.get(key) or default)
        return str(getattr(item, key, default) or default)

    def _get_num(item: Any, key: str) -> Optional[float]:
        raw = item.get(key) if isinstance(item, dict) else getattr(item, key, None)
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    chapter_lines = []
    for c in (chapters or []):
        start = _get_num(c, "start_time")
        start_label = f" (starts at {start:.0f}s)" if start is not None else ""
        chapter_lines.append(f"- {_get(c, 'title')}{start_label}: {_get(c, 'summary')}")

    # Keep the source compact so the single call stays fast and cheap.
    source_parts = [
        f"LECTURE TITLE:\n{title or ''}",
        f"EXECUTIVE SUMMARY:\n{executive_summary or ''}",
        "KEY TAKEAWAYS:\n" + ("\n".join(f"- {t}" for t in takeaway_texts) if takeaway_texts else "- (none)"),
        "CHAPTERS:\n" + ("\n".join(chapter_lines) if chapter_lines else "- (none)"),
    ]
    source_text = "\n\n".join(source_parts)[:12000]

    model, _selection_mode, _ = get_active_model_selection(api_key=resolved_key, allow_network=False)
    client = genai.Client(
        api_key=resolved_key.strip(),
        http_options=types.HttpOptions(timeout=60000),
    )

    safe_schema = sanitize_schema_for_gemini_api(MindMapGenerationResult)
    is_compat, compat_msg = validate_schema_compatibility(safe_schema)
    if not is_compat:
        raise HTTPException(status_code=500, detail=f"Schema validation error for mind-map: {compat_msg}")

    prompt = (
        f"Build a mind-map tree in {lang_desc} from the lecture material below. "
        "The root is the central topic (the lecture title). "
        "Its children are the main chapters/concepts (one per chapter where possible, at most 7). "
        "Each main node has 2-4 sub-points, and a sub-point may have 1-3 detail points. "
        "Keep the whole tree small: at most 3 levels below the root and at most 20 nodes in total. "
        "Every label must be SHORT — at most 6 words. "
        "On every node that corresponds to a chapter, set 'timestamp_seconds' to that chapter's start time "
        "(given below); leave it null only when the node does not map to a chapter.\n\n"
        f"{source_text}"
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=(
            "You are an expert tutor for VYORA AI. "
            "Turn lecture material into a compact mind-map tree: central topic, main concepts, sub-points. "
            "Respond ONLY with valid JSON matching the schema."
        ),
        response_mime_type="application/json",
        response_schema=safe_schema,
        temperature=0.2,
        max_output_tokens=4096,
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    parsed = await _generate_structured_resilient(
        client, model, prompt, gen_config,
        schema_model=MindMapGenerationResult,
        stage_name="MINDMAP", action="Mind-map generation",
        api_key=resolved_key,
    )
    if not isinstance(parsed, MindMapGenerationResult):
        parsed = MindMapGenerationResult(**parsed)
    tree = prune_mindmap(parsed.to_mindmap())
    if not tree.root or not tree.children:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an empty mind-map. Please try generating it again.",
        )
    return tree


async def generate_concept_graph(
    title: str,
    executive_summary: str,
    key_takeaways: Any,
    chapters: Any,
    transcript: Any,
    language: str,
    api_key: Optional[str] = None,
) -> ConceptGraph:
    """Extract an interactive concept graph from the STORED analysis.

    ONE lightweight Gemini text call only — the extraction pipeline is NOT
    re-run. Used by POST /api/projects/{id}/concept-graph (step 4,
    E-Cell EDT-013) and by auto-preparation. Concepts come with a simple
    explanation, an importance level, the chapter/timestamp they are
    discussed at, and typed directed relations between them
    (parent_of / prerequisite_of / part_of / leads_to / example_of /
    related_to — see schemas.ConceptGraph for direction semantics).
    The raw reply is run through ``sanitize_concept_graph`` so what is
    stored is always a valid, bounded graph.

    Raises HTTPException (400 bad language / 401 no key / 502 unusable
    graph) on failure; the caller stores nothing on failure.
    """
    started = time.monotonic()
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)

    def _get(item: Any, key: str, default: str = "") -> str:
        if isinstance(item, dict):
            return str(item.get(key) or default)
        return str(getattr(item, key, default) or default)

    def _get_num(item: Any, key: str) -> Optional[float]:
        raw = item.get(key) if isinstance(item, dict) else getattr(item, key, None)
        try:
            return float(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    takeaway_lines = []
    for t in (key_takeaways or []):
        text = _get(t, "text") if isinstance(t, dict) or hasattr(t, "text") else str(t)
        if not text.strip():
            continue
        ts = _get_num(t, "timestamp_seconds")
        ts_label = f" (at {ts:.0f}s)" if ts is not None else ""
        takeaway_lines.append(f"- {text}{ts_label}")

    chapter_lines = []
    for c in (chapters or []):
        start = _get_num(c, "start_time")
        start_label = f" (starts at {start:.0f}s)" if start is not None else ""
        chapter_lines.append(f"- {_get(c, 'title')}{start_label}: {_get(c, 'summary')}")

    transcript_text = " ".join(_get(t, "text") for t in (transcript or []))

    # Keep the source compact so the single call stays fast and cheap
    # (same ~12k budget as exam note / mind-map; the graph is normally
    # ready well inside the ~3-minute preparation window).
    source_parts = [
        f"LECTURE TITLE:\n{title or ''}",
        f"EXECUTIVE SUMMARY:\n{executive_summary or ''}",
        "KEY TAKEAWAYS:\n" + ("\n".join(takeaway_lines) if takeaway_lines else "- (none)"),
        "CHAPTERS:\n" + ("\n".join(chapter_lines) if chapter_lines else "- (none)"),
        f"TRANSCRIPT (excerpt):\n{transcript_text[:6000]}",
    ]
    source_text = "\n\n".join(source_parts)[:12000]

    model, _selection_mode, _ = get_active_model_selection(api_key=resolved_key, allow_network=False)
    client = genai.Client(
        api_key=resolved_key,
        http_options=types.HttpOptions(timeout=60000),
    )

    safe_schema = sanitize_schema_for_gemini_api(ConceptGraph)
    is_compat, compat_msg = validate_schema_compatibility(safe_schema)
    if not is_compat:
        raise HTTPException(status_code=500, detail=f"Schema validation error for concept graph: {compat_msg}")

    prompt = (
        f"Build an interactive concept graph in {lang_desc} from the lecture material below. "
        "Extract the key concepts a student must understand, and the relations BETWEEN them — "
        "this is a graph, not a tree: a concept may have several parents, prerequisites and outcomes.\n"
        "Concepts ('concepts', 12-18 of them):\n"
        "- 'id': a short unique slug in lowercase snake_case (e.g. 'binary_search'). "
        "Relations must reference these exact ids.\n"
        "- 'label': the concept name, at most 6 words.\n"
        "- 'explanation': a simple 1-2 line explanation in easy language.\n"
        "- 'importance': 3 for core concepts, 2 for important ones, 1 for supporting details.\n"
        "- 'chapter': the chapter title (from below) the concept comes from; empty if unsure.\n"
        "- 'timestamp_seconds': the second where the concept is discussed "
        "(use the chapter start / takeaway times given below; null only if you cannot place it).\n"
        "Relations ('relations', about 15-30): connect concepts with a typed, directed edge. "
        "'type' must be exactly one of:\n"
        "- 'parent_of': source is the broader parent topic of target.\n"
        "- 'prerequisite_of': source must be understood before target.\n"
        "- 'part_of': source is a component/part of target.\n"
        "- 'leads_to': source leads to / causes / results in target.\n"
        "- 'example_of': source is an example of target.\n"
        "- 'related_to': related, but no stronger type fits (use sparingly).\n"
        "Prefer the specific types over 'related_to'. Every concept should take part in at "
        "least one relation, and the graph should hang together as one connected whole. "
        "'label' is an optional edge label of at most 4 words (empty is fine). "
        "Do not invent concepts or relations that the material does not support. "
        f"Set 'title' to the lecture title.\n\n"
        f"{source_text}"
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=(
            "You are an expert tutor for VYORA AI. "
            "Turn lecture material into a concept graph: key concepts plus the typed relations between them, "
            "so a student can see how the ideas connect. "
            "Respond ONLY with valid JSON matching the schema."
        ),
        response_mime_type="application/json",
        response_schema=safe_schema,
        temperature=0.2,
        max_output_tokens=4096,
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    parsed = await _generate_structured_resilient(
        client, model, prompt, gen_config,
        schema_model=ConceptGraph,
        stage_name="CONCEPT_GRAPH", action="Concept graph generation",
        api_key=resolved_key,
    )
    if not isinstance(parsed, ConceptGraph):
        parsed = ConceptGraph(**parsed)
    graph = sanitize_concept_graph(parsed)
    if not graph.title:
        graph.title = str(title or "").strip()[:120]
    if len(graph.concepts) < 3 or len(graph.relations) < 2:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an unusable concept graph. Please try generating it again.",
        )
    logger.info(
        "[VYORA AI] Concept graph generated: %d concepts, %d relations in %.1fs",
        len(graph.concepts), len(graph.relations), time.monotonic() - started,
    )
    return graph


async def explain_doubt(
    text: str,
    context: str = "",
    language: str = DEFAULT_SUMMARY_LANGUAGE,
    api_key: Optional[str] = None,
) -> str:
    """Re-explain one specific part of a lecture in SIMPLE words.

    ONE lightweight Gemini text call only — the extraction pipeline is NOT
    re-run. Used by POST /api/projects/{id}/doubt ("Samajh nahi aaya" button).
    ``text`` is the part the user did not understand (a chapter title/summary,
    a takeaway, or a transcript line); ``context`` is the surrounding
    transcript/chapter material the endpoint pulled from the stored analysis.
    Returns 3-5 short, beginner-friendly lines in the requested language.
    Raises HTTPException(502) when Gemini returns nothing usable; other
    Gemini errors propagate so the endpoint can turn them into a clean 502.
    """
    try:
        lang = normalize_summary_language(language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(lang, lang)

    model, _selection_mode, _ = get_active_model_selection(api_key=resolved_key, allow_network=False)
    client = genai.Client(
        api_key=resolved_key.strip(),
        http_options=types.HttpOptions(timeout=60000),
    )

    prompt = (
        "A student did not understand this part of a lecture. Re-explain it in SIMPLE, "
        "beginner-friendly words, in "
        f"{lang_desc}. Use a small everyday example if it helps. "
        "Keep it SHORT: 3-5 short lines only, plain lines (no headings, no bullet list, no extra sections). "
        "Stick to what the context below says — do not invent facts, formulas, or examples "
        "that are not supported by it. If the context does not cover the part, say so in one line "
        "and give the simplest general meaning.\n\n"
        f"PART THE STUDENT DID NOT UNDERSTAND:\n{text}\n\n"
        f"SURROUNDING CONTEXT FROM THE LECTURE:\n{context or '(no surrounding context available)'}"
    )

    gen_config = types.GenerateContentConfig(
        system_instruction=(
            "You are a patient, friendly tutor for VYORA AI. "
            "Explain lecture material in the simplest possible words for a beginner student. "
            "Respond with plain text only — 3-5 short lines, no markdown headings, no lists."
        ),
        temperature=0.3,
        max_output_tokens=1024,
        safety_settings=STANDARD_SAFETY_SETTINGS,
    )
    explanation = ""
    current_model = model
    for attempt in (1, 2):
        response, current_model = await _call_gemini_resilient(
            client, current_model, prompt, gen_config,
            action="Doubt explanation", api_key=resolved_key,
        )
        explanation = get_response_text(response).strip()
        if explanation:
            break
        if attempt == 1:
            logger.warning("[VYORA AI] Doubt explanation returned empty text; retrying once.")
    if not explanation:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an empty explanation. Please try again.",
        )
    return explanation


async def extract_media_knowledge(
    file_id: str,
    api_key: Optional[str] = None,
    on_stage: Optional[Callable[[str, float, str], None]] = None,
    selected_model_override: Optional[str] = None,
    job_id: Optional[str] = None,
    correlation_id: Optional[str] = None,
    summary_language: str = DEFAULT_SUMMARY_LANGUAGE,
    checkpoints: Optional[Dict[str, Any]] = None,
    on_checkpoint: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    stage_budget: Optional[int] = None,
    wait_for_active: bool = True,
) -> MediaAnalysisResult:
    # Stepped processing (step 3, chunked media): `checkpoints` carries
    # already-finished stage results ({overview|chapters|scenes: dict}) so
    # they are not regenerated; `on_checkpoint` persists each new stage
    # result; `stage_budget` bounds how many NEW stages this invocation
    # runs before raising ExtractionStepPending. All default to the
    # original single-invocation behaviour for existing callers.
    try:
        summary_language = normalize_summary_language(summary_language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    ext_start_time = time.time()
    jid = job_id or f"job_{file_id[:8]}"
    cid = correlation_id or f"corr_{file_id[:8]}"

    # 1. Check cache first
    cached = get_cached_result(file_id)
    if cached:
        return cached

    # 2. Resolve & Validate API Key
    resolved_key = get_api_key(api_key)
    if not resolved_key or not resolved_key.strip():
        raise HTTPException(
            status_code=401,
            detail="Google Gemini API Key is required. Please set GEMINI_API_KEY in environment or configure it in Settings."
        )

    # 3. Locate media file or inspect remote stream project
    source_url = None
    media_display_name = "media_file.mp4"
    is_video = True
    media_path = None
    project_file_path = None
    try:
        from app.database import get_db
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT source_url, filename, media_type, file_path FROM projects WHERE id = %s", (file_id,))
            prow = cursor.fetchone()
            if prow:
                source_url = prow["source_url"]
                if prow["filename"]:
                    media_display_name = prow["filename"]
                is_video = prow["media_type"] == "video"
                project_file_path = prow["file_path"]
    except Exception as e:
        logger.debug(f"[VYORA AI] Project lookup info: {e}")

    is_youtube = bool(source_url and ("youtube.com" in source_url or "youtu.be" in source_url))
    # Chunked media (step 3) has no local file: its bytes live in chunk
    # storage and reach Gemini via the stepped resumable forwarding in
    # pipeline_service, which persists projects.gemini_file_name. Here we
    # only reuse that reference.
    is_chunked = bool(project_file_path and project_file_path.startswith("chunked://"))

    if is_chunked and not is_youtube:
        suffix = Path(media_display_name).suffix.lower()
        mime_type = SUPPORTED_MEDIA_EXTENSIONS.get(suffix, "application/octet-stream")
        is_video = mime_type.startswith("video/")
    elif not is_youtube:
        try:
            media_path = get_media_path(file_id)
        except Exception as e:
            raise HTTPException(status_code=404, detail=f"Media file not found: {str(e)}")

        if not media_path.exists() or media_path.stat().st_size == 0:
            raise HTTPException(status_code=400, detail="Media file is empty or missing on disk.")

        mime_type = get_media_mime_type(media_path)
        is_video = mime_type.startswith("video/")
        media_display_name = media_path.name

    # 4. Initialize Google GenAI client with explicit 10-minute HTTP timeout for large video understanding
    try:
        client = genai.Client(
            api_key=resolved_key.strip(),
            http_options=types.HttpOptions(timeout=600000)
        )
    except Exception as e:
        clean_err = sanitize_error_message(e)
        raise HTTPException(status_code=400, detail=f"Failed to initialize Gemini Client: {clean_err}")

    # 5. Connect media to Gemini Multimodal Engine
    uploaded_content = None

    if is_youtube:
        if on_stage:
            on_stage("EXTRACTING_MEDIA", 35.0, f"Connecting Gemini multimodal engine to YouTube stream ({source_url})...")
        uploaded_content = types.Part.from_uri(
            file_uri=source_url,
            mime_type="video/mp4"
        )
        if on_stage:
            on_stage("SENDING_TO_AI", 50.0, "Synchronizing video stream tokens with Gemini multimodal engine...")
    else:
        # Optimization: Reuse valid existing Gemini file references
        existing_ref = FILE_REF_REGISTRY.get(file_id)
        if not existing_ref:
            try:
                with get_db() as conn:
                    cursor = conn.cursor()
                    cursor.execute("SELECT gemini_file_name FROM projects WHERE id = %s", (file_id,))
                    row = cursor.fetchone()
                    if row and row["gemini_file_name"]:
                        existing_ref = row["gemini_file_name"]
            except Exception:
                pass

        uploaded_file = None
        file_name = None

        if existing_ref:
            try:
                if on_stage:
                    on_stage("SENDING_TO_AI", 45.0, f"Checking existing Gemini file reference ({existing_ref})...")
                candidate = await asyncio.to_thread(client.files.get, name=existing_ref)
                if candidate and hasattr(candidate, "state"):
                    state_str = str(candidate.state)
                    if not (candidate.state == types.FileState.FAILED or state_str.endswith("FAILED")):
                        uploaded_file = candidate
                        uploaded_content = candidate
                        file_name = existing_ref
                        FILE_REF_REGISTRY[file_id] = file_name
                        if on_stage:
                            on_stage("SENDING_TO_AI", 50.0, f"Reusing cached Gemini file reference ({file_name})...")
            except Exception as e:
                logger.info(f"Cached Gemini file reference {existing_ref} expired or unreachable: {e}")
                uploaded_file = None

        if not uploaded_file and media_path is None:
            # Chunked media without a usable Gemini reference: the stepped
            # pipeline must (re-)forward the chunks first.
            raise ExtractionStepPending("missing_file")

        if not uploaded_file:
            # Note: google-genai SDK requires passing mime_type via types.UploadFileConfig
            if on_stage:
                on_stage("EXTRACTING_MEDIA", 35.0, f"Validating media streams and preparing {media_path.name}...")

            try:
                if on_stage:
                    on_stage("SENDING_TO_AI", 45.0, f"Uploading {media_path.name} to Gemini Files API...")

                upload_config = types.UploadFileConfig(
                    mime_type=mime_type,
                    display_name=media_path.name[:100]
                )
                uploaded_file = await asyncio.to_thread(
                    client.files.upload,
                    file=str(media_path),
                    config=upload_config
                )
                if not uploaded_file or not getattr(uploaded_file, "name", None):
                    raise HTTPException(status_code=500, detail="Gemini Files API upload failed (empty response received).")

                uploaded_content = uploaded_file
                file_name = uploaded_file.name
                FILE_REF_REGISTRY[file_id] = file_name
                log_diagnostic(
                    event="GEMINI_FILE_CREATED",
                    job_id=jid,
                    correlation_id=cid,
                    stage="SENDING_TO_AI",
                    elapsed_seconds=time.time() - ext_start_time,
                    status="INFO",
                    file_id=file_id,
                    details={"gemini_file_name": file_name},
                )

                # Persist to database so subsequent retries reuse it across restarts
                try:
                    with get_db() as conn:
                        cursor = conn.cursor()
                        cursor.execute("UPDATE projects SET gemini_file_name = %s WHERE id = %s", (file_name, file_id))
                        conn.commit()
                except Exception as e:
                    logger.warning(f"Could not persist gemini_file_name in projects: {e}")

            except HTTPException:
                raise
            except Exception as e:
                raise map_gemini_error(e, action="Media upload", is_youtube=is_youtube)

        # For video/large files, poll file state until ACTIVE asynchronously
        if is_video or (hasattr(uploaded_file, "state") and uploaded_file.state):
            if not wait_for_active and uploaded_file and uploaded_file.state and (
                uploaded_file.state == types.FileState.PROCESSING
                or str(uploaded_file.state).endswith("PROCESSING")
            ):
                # Stepped mode: don't hold this invocation open polling;
                # the pipeline's wait phase checks again next step.
                raise ExtractionStepPending("processing")
            max_wait = 360  # up to 6 minutes
            start_wait = time.time()
            if on_stage:
                on_stage("SENDING_TO_AI", 50.0, "Gemini processing video frames & audio tracks...")

            while uploaded_file and uploaded_file.state and (
                uploaded_file.state == types.FileState.PROCESSING or
                str(uploaded_file.state).endswith("PROCESSING")
            ):
                if time.time() - start_wait > max_wait:
                    raise HTTPException(status_code=504, detail="Video processing timed out on Gemini Files API")
                await asyncio.sleep(3)
                refreshed = await asyncio.to_thread(client.files.get, name=file_name)
                if refreshed:
                    uploaded_file = refreshed
                if on_stage:
                    elapsed = int(time.time() - start_wait)
                    pct = min(50.0 + (elapsed / max_wait) * 15.0, 65.0)
                    on_stage("SENDING_TO_AI", pct, f"Ingesting multimodal temporal features ({elapsed}s)...")

            if uploaded_file and uploaded_file.state and (
                uploaded_file.state == types.FileState.FAILED or
                str(uploaded_file.state).endswith("FAILED")
            ):
                err_info = getattr(uploaded_file, 'error', 'Internal error')
                raise HTTPException(status_code=500, detail=f"Gemini failed to process media: {err_info}")

        log_diagnostic(
            event="GEMINI_FILE_READY",
            job_id=jid,
            correlation_id=cid,
            stage="SENDING_TO_AI",
            elapsed_seconds=time.time() - ext_start_time,
            status="INFO",
            file_id=file_id,
            details={"gemini_file_name": file_name},
        )

    # 6. Resolve Model (Automatic Discovery or Configured)
    active_model = selected_model_override
    selection_mode = "automatic"
    if not active_model:
        active_model, selection_mode, _ = get_active_model_selection(resolved_key)

    max_fallbacks = 3
    fallback_attempts = 0
    fallback_history = []
    media_name_display = media_path.name if media_path else media_display_name

    async def _execute_gemini_stage(
        stage_name: str,
        system_instruction: str,
        prompt_text: str,
        schema_model: Any,
        progress_start: float,
        progress_end: float,
        progress_label: str,
        max_tokens: int = 4096,
    ) -> Any:
        nonlocal active_model, selection_mode, fallback_attempts
        disp_name = format_model_display_name(active_model)

        if on_stage:
            on_stage(stage_name, progress_start, f"{progress_label} with {disp_name}...")

        log_diagnostic(
            event="INFERENCE_STAGE_STARTED",
            job_id=jid,
            correlation_id=cid,
            stage=stage_name,
            elapsed_seconds=time.time() - ext_start_time,
            status="INFO",
            model_id=active_model,
            file_id=file_id,
            details={"stage": stage_name},
        )

        heartbeat_cancelled = asyncio.Event()

        async def _heartbeat_worker():
            h_start = time.time()
            while not heartbeat_cancelled.is_set():
                try:
                    await asyncio.wait_for(heartbeat_cancelled.wait(), timeout=5.0)
                    break
                except asyncio.TimeoutError:
                    pass
                elapsed = int(time.time() - h_start)
                if on_stage:
                    pct = min(progress_start + (elapsed / 180.0) * (progress_end - progress_start), progress_end - 1.0)
                    on_stage(stage_name, round(pct, 1), f"{progress_label} with {disp_name} (elapsed: {elapsed}s)...")

        heartbeat_task = asyncio.create_task(_heartbeat_worker())

        # Pre-validate and sanitize schema for Gemini Developer API mode
        safe_schema = sanitize_schema_for_gemini_api(schema_model)
        is_compat, compat_msg = validate_schema_compatibility(safe_schema)
        if not is_compat:
            log_diagnostic(
                event="SCHEMA_VALIDATION_FAILED",
                job_id=jid,
                correlation_id=cid,
                stage=stage_name,
                elapsed_seconds=time.time() - ext_start_time,
                status="ERROR",
                model_id=active_model,
                details={"reason": compat_msg},
            )
            raise HTTPException(
                status_code=500,
                detail=f"Schema validation error for stage '{stage_name}': {compat_msg}"
            )

        log_diagnostic(
            event="SCHEMA_VALIDATED",
            job_id=jid,
            correlation_id=cid,
            stage=stage_name,
            elapsed_seconds=time.time() - ext_start_time,
            status="SUCCESS",
            model_id=active_model,
            details={"schema": schema_model.__name__ if hasattr(schema_model, "__name__") else str(schema_model)},
        )

        try:
            gen_config = types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                response_schema=safe_schema,
                temperature=0.2,
                max_output_tokens=max_tokens,
                safety_settings=STANDARD_SAFETY_SETTINGS,
            )
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=active_model,
                contents=[uploaded_content, prompt_text],
                config=gen_config,
            )
        finally:
            heartbeat_cancelled.set()
            await heartbeat_task

        parsed = parse_structured_gemini_response(
            response=response,
            schema_model=schema_model,
            stage_name=stage_name,
            job_id=jid,
            correlation_id=cid,
            model_name=active_model,
        )

        log_diagnostic(
            event="INFERENCE_STAGE_COMPLETED",
            job_id=jid,
            correlation_id=cid,
            stage=stage_name,
            elapsed_seconds=time.time() - ext_start_time,
            status="SUCCESS",
            model_id=active_model,
            file_id=file_id,
            details={"stage": stage_name},
        )
        return parsed

    async def _run_stage_with_recovery(
        stage_name: str,
        system_instruction: str,
        prompt_text: str,
        schema_model: Any,
        progress_start: float,
        progress_end: float,
        progress_label: str,
        max_tokens: int = 4096,
    ) -> Any:
        nonlocal active_model, selection_mode, fallback_attempts, fallback_history
        stage_attempt = 0
        max_same_model_attempts = 2  # 1 initial attempt + 1 retry with exponential backoff & jitter

        while True:
            try:
                return await _execute_gemini_stage(
                    stage_name=stage_name,
                    system_instruction=system_instruction,
                    prompt_text=prompt_text,
                    schema_model=schema_model,
                    progress_start=progress_start,
                    progress_end=progress_end,
                    progress_label=progress_label,
                    max_tokens=max_tokens,
                )
            except HTTPException as he:
                # Fatal client errors that cannot succeed on any model or retry
                if he.status_code in (401, 403):
                    raise he
                # Schema validation failure in our own code (500)
                if he.status_code == 500 and "Schema validation error" in str(he.detail):
                    raise he

                clean_err = str(he.detail)
                err_lower = clean_err.lower()
                status = he.status_code

                is_not_found = (status == 404 or "not found" in err_lower or "not_found" in err_lower or "no longer available" in err_lower)
                is_transient = (
                    status in (429, 503, 504)
                    or "unavailable" in err_lower
                    or "overloaded" in err_lower
                    or "rate limit" in err_lower
                    or "quota" in err_lower
                    or "deadline_exceeded" in err_lower
                    or "timed out" in err_lower
                )

                if is_not_found:
                    if fallback_attempts < max_fallbacks:
                        fallback_attempts += 1
                        old_model = active_model
                        next_model = blacklist_failed_model(old_model, api_key=resolved_key, reason=clean_err)
                        if next_model and next_model != old_model:
                            fallback_history.append({"from": old_model, "to": next_model, "reason": clean_err})
                            log_diagnostic(
                                event="MODEL_FAILOVER",
                                job_id=jid,
                                correlation_id=cid,
                                stage=stage_name,
                                elapsed_seconds=time.time() - ext_start_time,
                                status="WARN",
                                model_id=next_model,
                                details={"from": old_model, "to": next_model, "reason": clean_err, "stage": stage_name},
                            )
                            logger.warning(f"[VYORA AI] Model '{old_model}' not found (404). Auto-switching to '{next_model}'.")
                            if on_stage:
                                on_stage(stage_name, progress_start, f"Model '{format_model_display_name(old_model)}' unavailable. Auto-switching to '{format_model_display_name(next_model)}'...")
                            active_model = next_model
                            selection_mode = "fallback"
                            stage_attempt = 0
                            continue
                    raise he

                if is_transient:
                    stage_attempt += 1
                    if stage_attempt < max_same_model_attempts:
                        # Exponential backoff with random jitter
                        backoff = min(1.5 * (2 ** (stage_attempt - 1)) + random.uniform(0.5, 1.2), 8.0)
                        logger.warning(f"[VYORA AI] Transient error ({status}) on model '{active_model}'. Retrying stage '{stage_name}' in {backoff:.1f}s (attempt {stage_attempt}/{max_same_model_attempts})...")
                        if on_stage:
                            on_stage(stage_name, progress_start, f"Gemini is temporarily busy ({status}). Retrying in {backoff:.1f}s...")
                        await asyncio.sleep(backoff)
                        continue
                    else:
                        # Retries on this model exhausted -> trigger intelligent failover!
                        if fallback_attempts < max_fallbacks:
                            fallback_attempts += 1
                            old_model = active_model
                            next_model = blacklist_failed_model(old_model, api_key=resolved_key, reason=f"Persistent {status} error: {clean_err}")
                            if next_model and next_model != old_model:
                                fallback_history.append({"from": old_model, "to": next_model, "reason": f"Persistent {status}"})
                                log_diagnostic(
                                    event="MODEL_FAILOVER",
                                    job_id=jid,
                                    correlation_id=cid,
                                    stage=stage_name,
                                    elapsed_seconds=time.time() - ext_start_time,
                                    status="WARN",
                                    model_id=next_model,
                                    details={"from": old_model, "to": next_model, "status": status, "reason": clean_err, "stage": stage_name},
                                )
                                logger.info(f"[VYORA AI] Model '{old_model}' returned persistent {status}. Intelligently failing over to '{next_model}'...")
                                if on_stage:
                                    on_stage(stage_name, progress_start, f"Gemini {format_model_display_name(old_model)} is busy. Auto-switching to fallback candidate {format_model_display_name(next_model)}...")
                                active_model = next_model
                                selection_mode = "fallback"
                                stage_attempt = 0
                                await asyncio.sleep(1.0)
                                continue
                        raise he

                # For empty response (502) or parse failure (500), try fallback if retries exhausted
                stage_attempt += 1
                if stage_attempt < max_same_model_attempts:
                    logger.warning(f"[VYORA AI] Stage '{stage_name}' failed with {status}. Retrying in 2.0s...")
                    await asyncio.sleep(2.0)
                    continue
                elif fallback_attempts < max_fallbacks:
                    fallback_attempts += 1
                    old_model = active_model
                    next_model = blacklist_failed_model(old_model, api_key=resolved_key, reason=clean_err)
                    if next_model and next_model != old_model:
                        fallback_history.append({"from": old_model, "to": next_model, "reason": clean_err})
                        log_diagnostic(
                            event="MODEL_FAILOVER",
                            job_id=jid,
                            correlation_id=cid,
                            stage=stage_name,
                            elapsed_seconds=time.time() - ext_start_time,
                            status="WARN",
                            model_id=next_model,
                            details={"from": old_model, "to": next_model, "reason": clean_err, "stage": stage_name},
                        )
                        logger.info(f"[VYORA AI] Model '{old_model}' produced {status}. Failing over to '{next_model}'...")
                        if on_stage:
                            on_stage(stage_name, progress_start, f"Switching AI model to {format_model_display_name(next_model)}...")
                        active_model = next_model
                        selection_mode = "fallback"
                        stage_attempt = 0
                        await asyncio.sleep(1.0)
                        continue

                raise he

            except Exception as e:
                clean_err = sanitize_error_message(e)
                err_lower = clean_err.lower()

                # Auth / permission failures: immediate fail
                if "401" in clean_err or "unauthenticated" in err_lower or "api_key_invalid" in err_lower or "403" in clean_err or "permission_denied" in err_lower:
                    raise map_gemini_error(e, action="Extraction", model_name=active_model, is_youtube=is_youtube)

                is_not_found = ("404" in clean_err or "not_found" in err_lower or "no longer available" in err_lower or "not found" in err_lower)
                is_transient = (
                    "503" in clean_err
                    or "unavailable" in err_lower
                    or "overloaded" in err_lower
                    or "429" in clean_err
                    or "resource_exhausted" in err_lower
                    or "quota" in err_lower
                    or "rate limit" in err_lower
                    or "504" in clean_err
                    or "deadline_exceeded" in err_lower
                    or "timed out" in err_lower
                )

                if is_not_found:
                    if fallback_attempts < max_fallbacks:
                        fallback_attempts += 1
                        old_model = active_model
                        next_model = blacklist_failed_model(old_model, api_key=resolved_key, reason=clean_err)
                        if next_model and next_model != old_model:
                            fallback_history.append({"from": old_model, "to": next_model, "reason": clean_err})
                            log_diagnostic(
                                event="MODEL_FAILOVER",
                                job_id=jid,
                                correlation_id=cid,
                                stage=stage_name,
                                elapsed_seconds=time.time() - ext_start_time,
                                status="WARN",
                                model_id=next_model,
                                details={"from": old_model, "to": next_model, "reason": clean_err, "stage": stage_name},
                            )
                            logger.warning(f"[VYORA AI] Model '{old_model}' not found (404). Failing over to '{next_model}'.")
                            if on_stage:
                                on_stage(stage_name, progress_start, f"Model '{format_model_display_name(old_model)}' not found. Auto-switching to '{format_model_display_name(next_model)}'...")
                            active_model = next_model
                            selection_mode = "fallback"
                            stage_attempt = 0
                            continue
                    raise map_gemini_error(e, action="Extraction", model_name=active_model, is_youtube=is_youtube)

                if is_transient:
                    stage_attempt += 1
                    if stage_attempt < max_same_model_attempts:
                        # Extract Retry-After if present in exception
                        retry_after = None
                        if hasattr(e, "retry_after"):
                            retry_after = getattr(e, "retry_after")
                        elif hasattr(e, "response") and hasattr(e.response, "headers"):
                            retry_after = e.response.headers.get("retry-after")

                        if retry_after and str(retry_after).isdigit():
                            backoff = min(float(retry_after) + random.uniform(0.2, 1.0), 10.0)
                        else:
                            backoff = min(1.5 * (2 ** (stage_attempt - 1)) + random.uniform(0.5, 1.2), 8.0)

                        logger.warning(f"[VYORA AI] Transient error on model '{active_model}': {clean_err}. Retrying in {backoff:.1f}s (attempt {stage_attempt}/{max_same_model_attempts})...")
                        if on_stage:
                            on_stage(stage_name, progress_start, f"Gemini is temporarily busy. Retrying in {backoff:.1f}s...")
                        await asyncio.sleep(backoff)
                        continue
                    else:
                        # Retries on this model exhausted -> trigger intelligent failover!
                        if fallback_attempts < max_fallbacks:
                            fallback_attempts += 1
                            old_model = active_model
                            next_model = blacklist_failed_model(old_model, api_key=resolved_key, reason=clean_err)
                            if next_model and next_model != old_model:
                                fallback_history.append({"from": old_model, "to": next_model, "reason": clean_err})
                                log_diagnostic(
                                    event="MODEL_FAILOVER",
                                    job_id=jid,
                                    correlation_id=cid,
                                    stage=stage_name,
                                    elapsed_seconds=time.time() - ext_start_time,
                                    status="WARN",
                                    model_id=next_model,
                                    details={"from": old_model, "to": next_model, "reason": clean_err, "stage": stage_name},
                                )
                                logger.info(f"[VYORA AI] Model '{old_model}' failed persistently ({clean_err}). Intelligently failing over to '{next_model}'...")
                                if on_stage:
                                    on_stage(stage_name, progress_start, f"Gemini {format_model_display_name(old_model)} is busy. Auto-switching to fallback candidate {format_model_display_name(next_model)}...")
                                active_model = next_model
                                selection_mode = "fallback"
                                stage_attempt = 0
                                await asyncio.sleep(1.0)
                                continue
                    raise map_gemini_error(e, action="Extraction", model_name=active_model, is_youtube=is_youtube)

                # For unknown errors, retry once; if failed again, attempt failover or raise
                stage_attempt += 1
                if stage_attempt < max_same_model_attempts:
                    logger.warning(f"[VYORA AI] Unexpected error on stage '{stage_name}': {clean_err}. Retrying once...")
                    await asyncio.sleep(2.0)
                    continue
                elif fallback_attempts < max_fallbacks:
                    fallback_attempts += 1
                    old_model = active_model
                    next_model = blacklist_failed_model(old_model, api_key=resolved_key, reason=clean_err)
                    if next_model and next_model != old_model:
                        fallback_history.append({"from": old_model, "to": next_model, "reason": clean_err})
                        log_diagnostic(
                            event="MODEL_FAILOVER",
                            job_id=jid,
                            correlation_id=cid,
                            stage=stage_name,
                            elapsed_seconds=time.time() - ext_start_time,
                            status="WARN",
                            model_id=next_model,
                            details={"from": old_model, "to": next_model, "reason": clean_err, "stage": stage_name},
                        )
                        logger.info(f"[VYORA AI] Failing over to next model '{next_model}' after unexpected error on '{old_model}'...")
                        if on_stage:
                            on_stage(stage_name, progress_start, f"Switching AI model to {format_model_display_name(next_model)}...")
                        active_model = next_model
                        selection_mode = "fallback"
                        stage_attempt = 0
                        await asyncio.sleep(1.0)
                        continue

                raise map_gemini_error(e, action="Extraction", model_name=active_model, is_youtube=is_youtube)

    # Checkpointed stage runner (step 3): reuse a persisted stage result
    # instead of regenerating it, persist each new result, and stop after
    # `stage_budget` new stages so one invocation stays bounded. With no
    # checkpoints/budget this is exactly the original behaviour.
    _stages_run = 0

    async def _checkpointed_stage(key: str, schema_model: Any, **stage_kwargs) -> Any:
        nonlocal _stages_run
        if checkpoints and checkpoints.get(key):
            return schema_model(**checkpoints[key])
        if stage_budget is not None and _stages_run >= stage_budget:
            raise ExtractionStepPending("stage_budget")
        result = await _run_stage_with_recovery(schema_model=schema_model, **stage_kwargs)
        _stages_run += 1
        if on_checkpoint is not None:
            on_checkpoint(key, result.model_dump(mode="json"))
        if stage_budget is not None and _stages_run >= stage_budget:
            # More stages may remain; the caller decides by re-invoking —
            # if this was the last stage, the next call reuses every
            # checkpoint and completes without new Gemini calls. Only
            # signal pending when a later stage is actually missing.
            remaining = [k for k in ("overview", "chapters", "scenes")
                         if k != key and not (checkpoints or {}).get(k)]
            # Stages run in order, so anything after `key` is still ahead.
            order = ("overview", "chapters", "scenes")
            if any(order.index(k) > order.index(key) for k in remaining):
                raise ExtractionStepPending("stage_budget")
        return result

    # -------------------------------------------------------------
    # STAGE A: Core Overview & Executive Summary & Action Items
    # -------------------------------------------------------------
    # Localized summary language (global user setting; default English).
    lang_desc = SUMMARY_LANGUAGE_DESCRIPTIONS.get(summary_language, summary_language)
    overview_sys_instruction = (
        "You are an expert Media Knowledge Extractor for VYORA AI.\n"
        "Your task is to analyze the high-level themes, arguments, overview, duration, and key takeaways.\n"
        "Generate a structured JSON overview matching the schema strictly.\n"
        "For every key takeaway, give 'timestamp_seconds' (seconds where that point is discussed, null if unknown) "
        "and 'priority': 'must-remember' for the most exam/learning-critical points (roughly half or fewer of the "
        "takeaways) and 'good-to-know' for the rest.\n"
        "Also return 'tldr_one_line' (exactly one sentence capturing the whole media), "
        "'tldr_short' (2-3 sentences capturing the whole media), and 'simple_summary' "
        "(the lecture explained in very simple words for a complete beginner, no jargon).\n"
        f"Also return a localized version of the executive summary ('summary_localized', a concise 1-2 paragraph "
        f"version) and of the key takeaways ('key_takeaways_localized', same points, same order) in {lang_desc}. "
        "If the requested language is English, the localized summary and takeaways simply mirror the English "
        "executive summary and key takeaways."
    )
    overview_prompt = (
        f"Analyze this {'video' if is_video else 'audio'} file '{media_display_name}'.\n"
        "Extract the concise title, total duration in seconds and formatted (MM:SS), "
        "a 2-3 sentence overview, a rich executive summary (2-4 paragraphs), "
        "4-8 key takeaways (each with its timestamp in seconds and a must-remember/good-to-know priority), "
        "actionable next steps, and sentiment/tone analysis.\n"
        "Also return 'tldr_one_line' (one sentence), 'tldr_short' (2-3 sentences), "
        f"'summary_localized' (the executive summary in {lang_desc}), "
        f"'key_takeaways_localized' (the key takeaways in {lang_desc}), "
        "and 'simple_summary' (the lecture explained in very simple words for a beginner)."
    )
    overview_res: MediaOverviewExtraction = await _checkpointed_stage(
        "overview", MediaOverviewExtraction,
        stage_name="ANALYZING_VIDEO",
        system_instruction=overview_sys_instruction,
        prompt_text=overview_prompt,
        progress_start=68.0,
        progress_end=76.0,
        progress_label="Analyzing video overview & executive summary",
        max_tokens=6144,
    )

    # -------------------------------------------------------------
    # STAGE B: Timestamped Chapters & Key Moments
    # -------------------------------------------------------------
    chapters_sys_instruction = (
        "You are an expert Video Segmentation specialist for VYORA AI.\n"
        "Your task is to identify the logical, chronological chapters throughout the media.\n"
        "Return at most 10 chapters. Each chapter must have start_time, end_time, title, a one-sentence summary, and 1-2 key moments."
    )
    chapters_prompt = (
        f"Analyze the chronological structure of '{media_display_name}'.\n"
        "Generate a chronological list of at most 10 distinct, non-overlapping chapters covering the entire duration from 00:00 to the end.\n"
        "Keep each chapter summary to one short sentence and give only 1-2 key moments per chapter.\n"
        "Ensure all start_time and end_time values are strictly non-negative numbers and formatted correctly as MM:SS."
    )
    chapters_res: MediaChaptersExtraction = await _checkpointed_stage(
        "chapters", MediaChaptersExtraction,
        stage_name="GENERATING_CHAPTERS",
        system_instruction=chapters_sys_instruction,
        prompt_text=chapters_prompt,
        progress_start=76.0,
        progress_end=84.0,
        progress_label="Synthesizing chronological chapters & key moments",
        max_tokens=2048,
    )

    # -------------------------------------------------------------
    # STAGE C: Spoken Dialogue Transcript, Visual Scenes & Entities
    # -------------------------------------------------------------
    scenes_sys_instruction = (
        "You are an expert Multimodal Knowledge Extractor for VYORA AI.\n"
        "Your task is to extract timestamped dialogue segments, visual scene descriptions with OCR text, and key entities.\n"
        "Group spoken dialogue into meaningful segment chunks (approx 60-120 seconds per segment) to keep the scan fast.\n"
        "For videos, describe visible slides, code, diagrams, or presentations.\n"
        "For audio-only, describe audio cues and tone phases."
    )
    scenes_prompt = (
        f"Analyze the spoken dialogue and visual content of '{media_display_name}'.\n"
        "Extract:\n"
        "1. 'transcript': chronological spoken dialogue segments with timestamps and speaker labels.\n"
        "2. 'visual_scenes': chronological visual scene descriptions with OCR text visible on screen.\n"
        "3. 'entities': key technologies, concepts, and people mentioned."
    )
    scenes_res: MediaTranscriptAndScenesExtraction = await _checkpointed_stage(
        "scenes", MediaTranscriptAndScenesExtraction,
        stage_name="SYNTHESIZING_INTELLIGENCE",
        system_instruction=scenes_sys_instruction,
        prompt_text=scenes_prompt,
        progress_start=84.0,
        progress_end=92.0,
        progress_label="Extracting spoken dialogue, visual scenes & entities",
        max_tokens=4096,
    )

    # -------------------------------------------------------------
    # STAGE D: Combine, Validate & Persist
    # -------------------------------------------------------------
    if on_stage:
        on_stage("SAVING_RESULTS", 94.0, "Synthesizing and validating combined knowledge graph...")

    # Validate duration
    duration_sec = getattr(overview_res, "duration_seconds", 120.0) or 120.0
    if duration_sec <= 0:
        duration_sec = 120.0
    duration_fmt = getattr(overview_res, "duration_formatted", "") or format_seconds(duration_sec)

    # Validate chapters
    chapters = getattr(chapters_res, "chapters", []) or []
    if len(chapters) == 0:
        chapters = [
            Chapter(
                start_time=0.0,
                start_time_formatted="00:00",
                end_time=duration_sec,
                end_time_formatted=duration_fmt,
                title=getattr(overview_res, "title", "Full Presentation") or "Full Presentation",
                summary=getattr(overview_res, "overview", "Complete recording") or "Complete recording",
                key_moments=[(t.text if hasattr(t, "text") else str(t)) for t in getattr(overview_res, "key_takeaways", [])][:3] or ["Key discussion"],
            )
        ]
    else:
        for ch in chapters:
            if ch.start_time is None:
                ch.start_time = 0.0
            if not ch.start_time_formatted:
                ch.start_time_formatted = format_seconds(ch.start_time)
            if ch.end_time is None:
                ch.end_time = duration_sec
            if not ch.end_time_formatted:
                ch.end_time_formatted = format_seconds(ch.end_time)

    # Validate transcript segments
    transcript = getattr(scenes_res, "transcript", []) or []
    for tr in transcript:
        if tr.start_time is None:
            tr.start_time = 0.0
        if not tr.start_time_formatted:
            tr.start_time_formatted = format_seconds(tr.start_time)
        if tr.end_time is None:
            tr.end_time = tr.start_time + 5.0
        if not tr.end_time_formatted:
            tr.end_time_formatted = format_seconds(tr.end_time)

    # Validate visual scenes
    visual_scenes = getattr(scenes_res, "visual_scenes", []) or []
    for vs in visual_scenes:
        if vs.start_time is None:
            vs.start_time = 0.0
        if not vs.start_time_formatted:
            vs.start_time_formatted = format_seconds(vs.start_time)
        if vs.end_time is None:
            vs.end_time = vs.start_time + 10.0
        if not vs.end_time_formatted:
            vs.end_time_formatted = format_seconds(vs.end_time)

    entities = getattr(scenes_res, "entities", []) or []
    action_items = getattr(overview_res, "action_items", []) or []
    key_takeaways = getattr(overview_res, "key_takeaways", []) or []
    sentiment_and_tone = getattr(overview_res, "sentiment_and_tone", {}) or {}

    combined_data = {
        "file_id": file_id,
        "filename": media_display_name,
        "media_type": "video" if is_video else "audio",
        "duration_seconds": duration_sec,
        "duration_formatted": duration_fmt,
        "title": getattr(overview_res, "title", media_display_name) or media_display_name,
        "overview": getattr(overview_res, "overview", "Video overview") or "Video overview",
        "executive_summary": getattr(overview_res, "executive_summary", "") or getattr(overview_res, "overview", ""),
        "key_takeaways": key_takeaways,
        "tldr_one_line": getattr(overview_res, "tldr_one_line", "") or "",
        "tldr_short": getattr(overview_res, "tldr_short", "") or "",
        "summary_localized": getattr(overview_res, "summary_localized", "") or "",
        "key_takeaways_localized": getattr(overview_res, "key_takeaways_localized", []) or [],
        "simple_summary": getattr(overview_res, "simple_summary", "") or "",
        "summary_language": summary_language,
        "chapters": [c.model_dump() for c in chapters],
        "transcript": [t.model_dump() for t in transcript],
        "visual_scenes": [v.model_dump() for v in visual_scenes],
        "entities": [e.model_dump() for e in entities],
        "action_items": [a.model_dump() for a in action_items],
        "sentiment_and_tone": sentiment_and_tone.model_dump() if hasattr(sentiment_and_tone, "model_dump") else (sentiment_and_tone or {}),
        "created_at": datetime.now().isoformat(),
        "selected_model": active_model,
        "model_selection_mode": selection_mode,
        "fallback_history": fallback_history,
        "source_url": source_url,
    }

    result = MediaAnalysisResult(**combined_data)
    save_cache_result(result)

    log_diagnostic(
        event="JOB_COMPLETED",
        job_id=jid,
        correlation_id=cid,
        stage="SAVING_RESULTS",
        elapsed_seconds=time.time() - ext_start_time,
        status="SUCCESS",
        model_id=active_model,
        file_id=file_id,
        details={
            "chapters_count": len(result.chapters),
            "transcript_count": len(result.transcript),
            "scenes_count": len(result.visual_scenes),
            "entities_count": len(result.entities),
        }
    )

    import gc
    gc.collect()

    return result
