from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator

# ---------------------------------------------------------------------------
# Summary language — GLOBAL user setting (Batch 1 convention, reuse in
# Batch 2/3).
#
# The frontend stores the user's chosen language in localStorage
# (key ``vyora-summary-language``) and sends it as ``summary_language``
# with every request that generates user-facing text (process/start,
# localize, and — in later batches — quiz, exam questions, flashcards,
# doubt answers, audio summary, mind-map).
#
# Convention for every future endpoint that generates user-facing text:
# accept the same ``summary_language`` (or ``language`` on the localize
# endpoint) parameter, validate it with ``normalize_summary_language``,
# default to ``DEFAULT_SUMMARY_LANGUAGE`` ("English"), and generate the
# text in that language. Do NOT duplicate this list elsewhere.
# ---------------------------------------------------------------------------
SUPPORTED_SUMMARY_LANGUAGES: List[str] = [
    "English",
    "Hinglish",
    "Hindi",
    "Bengali",
    "Tamil",
    "Telugu",
    "Marathi",
    "Kannada",
    "Malayalam",
    "Punjabi",
    "Gujarati",
    "Urdu",
    "Odia",
    "Assamese",
]

DEFAULT_SUMMARY_LANGUAGE = "English"

# Short codes the frontend sends (LanguagePicker) -> canonical language name.
# The frontend stores/passes codes ('en', 'hinglish', 'hi', ...); the backend
# canonical form is the full name. normalize_summary_language accepts both.
SUMMARY_LANGUAGE_CODES: Dict[str, str] = {
    "en": "English",
    "hinglish": "Hinglish",
    "hi": "Hindi",
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "mr": "Marathi",
    "kn": "Kannada",
    "ml": "Malayalam",
    "pa": "Punjabi",
    "gu": "Gujarati",
    "ur": "Urdu",
    "or": "Odia",
    "as": "Assamese",
}

# How each language should be written (used in Gemini prompts).
SUMMARY_LANGUAGE_DESCRIPTIONS: Dict[str, str] = {
    "English": "English",
    "Hinglish": "Hinglish — Hindi-English mix written in Roman script",
    "Hindi": "Hindi in Devanagari script",
    "Bengali": "Bengali in its native script",
    "Tamil": "Tamil in its native script",
    "Telugu": "Telugu in its native script",
    "Marathi": "Marathi in its native script",
    "Kannada": "Kannada in its native script",
    "Malayalam": "Malayalam in its native script",
    "Punjabi": "Punjabi in its native script",
    "Gujarati": "Gujarati in its native script",
    "Urdu": "Urdu in its native script",
    "Odia": "Odia in its native script",
    "Assamese": "Assamese in its native script",
}


def normalize_summary_language(value: Optional[str]) -> str:
    """Validate a summary language; return the canonical full name.

    ``None``/empty/whitespace-only input falls back to the default
    ("English"). Accepts both the canonical names (e.g. "Hindi") and the
    short codes the frontend sends (e.g. "hi", "en", "hinglish") — codes are
    resolved via ``SUMMARY_LANGUAGE_CODES`` first. Unknown values raise
    ``ValueError`` — callers turn this into a 400 response.
    """
    if value is None or not str(value).strip():
        return DEFAULT_SUMMARY_LANGUAGE
    lang = str(value).strip()
    if lang in SUMMARY_LANGUAGE_CODES:
        return SUMMARY_LANGUAGE_CODES[lang]
    if lang not in SUPPORTED_SUMMARY_LANGUAGES:
        raise ValueError(
            f"Unsupported summary language: {lang!r}. "
            f"Supported: {', '.join(SUPPORTED_SUMMARY_LANGUAGES)}"
        )
    return lang


class KeyTakeaway(BaseModel):
    text: str = Field(..., description="The key insight or takeaway")
    timestamp_seconds: Optional[float] = Field(
        None, description="Timestamp in seconds where this point is discussed (null if unknown)"
    )
    priority: str = Field(
        default="good-to-know",
        description="Importance: 'must-remember' for exam/learning-critical points, 'good-to-know' for the rest",
    )

    @field_validator("priority", mode="before")
    @classmethod
    def _coerce_priority(cls, v: Any) -> str:
        # Anything other than the two known values falls back to the default.
        if v in ("must-remember", "good-to-know"):
            return v
        return "good-to-know"


def coerce_key_takeaways(value: Any) -> List[Any]:
    """Coerce a mixed list of plain strings / dicts / KeyTakeaway objects
    into the shape ``List[KeyTakeaway]`` accepts.

    Old stored JSON keeps takeaways as plain strings — a string becomes
    ``{"text": <the string>}`` so old results still load. Dicts and
    already-valid objects pass through unchanged.
    """
    if value is None:
        return []
    if isinstance(value, (str, dict)):
        value = [value]
    coerced: List[Any] = []
    for item in value:
        if isinstance(item, str):
            coerced.append({"text": item})
        else:
            coerced.append(item)
    return coerced


class LocalizedSummaryExtraction(BaseModel):
    """Response shape for the single-call localize/translate step
    (POST /api/projects/{id}/localize): the stored English executive
    summary + takeaways rendered in the requested summary language."""

    summary_localized: str = Field(default="", description="Executive summary translated/localized into the requested language")
    key_takeaways_localized: List[str] = Field(default_factory=list, description="Key takeaways translated/localized into the requested language")


class ExamNoteDefinition(BaseModel):
    term: str = Field(default="", description="Term being defined")
    definition: str = Field(default="", description="Short one-line definition")


class ExamNoteConcept(BaseModel):
    title: str = Field(default="", description="Concept name")
    explanation: str = Field(default="", description="Simple explanation, 2-3 lines")
    needs_visual: bool = Field(
        default=False,
        description="True if a picture/diagram would genuinely help understand this concept",
    )
    image_data_uri: Optional[str] = Field(
        default=None,
        description="Full data URI (data:image/png;base64,...) of a generated educational illustration for this concept, if one was generated",
    )


class ExamNoteQuestion(BaseModel):
    question: str = Field(default="", description="Likely exam question")
    answer: str = Field(default="", description="One-line answer")


class ExamNote(BaseModel):
    """Exam-friendly revision note (Notes tab), generated once per language
    from the stored analysis and re-used until the language changes.
    All sections default to empty so partial/missing sections still load."""

    definitions: List[ExamNoteDefinition] = Field(default_factory=list, description="Key definitions, short one-line each")
    concepts: List[ExamNoteConcept] = Field(default_factory=list, description="Important concepts, simple 2-3 line explanations")
    formulas: List[str] = Field(default_factory=list, description="Formulas/rules if any (empty list if none)")
    must_remember: List[str] = Field(default_factory=list, description="Must-remember points")
    likely_questions: List[ExamNoteQuestion] = Field(default_factory=list, description="3-5 likely exam questions, each with a one-line answer")

class Chapter(BaseModel):
    start_time: float = Field(..., description="Start time in seconds")
    start_time_formatted: str = Field(..., description="Formatted timestamp (e.g., 01:23)")
    end_time: float = Field(..., description="End time in seconds")
    end_time_formatted: str = Field(..., description="Formatted timestamp (e.g., 02:45)")
    title: str = Field(..., description="Chapter title")
    summary: str = Field(..., description="Summary of this chapter")
    key_moments: List[str] = Field(default_factory=list, description="Key moments or bullet points")

class TranscriptSegment(BaseModel):
    start_time: float = Field(..., description="Start time in seconds")
    start_time_formatted: str = Field(..., description="Formatted timestamp")
    end_time: float = Field(..., description="End time in seconds")
    end_time_formatted: str = Field(..., description="Formatted timestamp")
    speaker: Optional[str] = Field("Speaker", description="Identified speaker name or ID")
    text: str = Field(..., description="Spoken dialogue or text")

class VisualScene(BaseModel):
    start_time: float = Field(..., description="Start time in seconds")
    start_time_formatted: str = Field(..., description="Formatted timestamp")
    end_time: float = Field(..., description="End time in seconds")
    end_time_formatted: str = Field(..., description="Formatted timestamp")
    description: str = Field(..., description="Visual scene description")
    visual_elements: List[str] = Field(default_factory=list, description="Visual objects, slide types, diagrams")
    detected_text: List[str] = Field(default_factory=list, description="OCR text detected on screen")

class EntityItem(BaseModel):
    name: str = Field(..., description="Entity or concept name")
    category: str = Field(..., description="Category: Person, Technology, Concept, Metric, Tool")
    description: str = Field(..., description="Brief explanation in context")
    mentions_count: int = Field(1, description="Approximate frequency of mention")
    timestamps: List[str] = Field(default_factory=list, description="Associated timestamps")

class ActionItem(BaseModel):
    task: str = Field(..., description="Actionable item, next step, or recommendation")
    assignee_or_speaker: Optional[str] = Field(None, description="Responsible person or speaker")
    context: str = Field(..., description="Context of the task")
    timestamp: Optional[str] = Field(None, description="Timestamp where this was mentioned")

class MediaMetadata(BaseModel):
    file_id: str
    filename: str
    media_type: str  # 'video' or 'audio'
    duration_seconds: float
    duration_formatted: str
    file_size_bytes: int
    source_url: Optional[str] = None

class SentimentAndTone(BaseModel):
    overall: str = Field(default="Informative", description="Overall sentiment: Positive, Analytical, Instructional, Serious, etc.")
    energy_level: str = Field(default="Moderate", description="Energy level: High, Moderate, Calm")
    communication_style: str = Field(default="Conversational", description="Brief description of communication style")

class MediaAnalysisResult(BaseModel):
    file_id: str
    filename: str
    media_type: str
    duration_seconds: float
    duration_formatted: str
    title: str
    overview: str
    executive_summary: str
    key_takeaways: List[KeyTakeaway]

    @field_validator("key_takeaways", mode="before")
    @classmethod
    def _coerce_takeaway_strings(cls, v: Any) -> List[Any]:
        return coerce_key_takeaways(v)
    tldr_one_line: str = Field(default="", description="One-sentence TL;DR of the media")
    tldr_short: str = Field(default="", description="2-3 sentence TL;DR of the media")
    summary_localized: str = Field(default="", description="Executive summary in the user's chosen summary_language")
    key_takeaways_localized: List[str] = Field(default_factory=list, description="Key takeaways in the user's chosen summary_language")
    simple_summary: str = Field(default="", description="Lecture explained in very simple words, beginner-friendly")
    summary_language: str = Field(default=DEFAULT_SUMMARY_LANGUAGE, description="Language used for summary_localized / key_takeaways_localized")
    chapters: List[Chapter]
    transcript: List[TranscriptSegment]
    visual_scenes: List[VisualScene]
    entities: List[EntityItem]
    action_items: List[ActionItem]
    sentiment_and_tone: Any = Field(default_factory=dict)
    created_at: str
    selected_model: Optional[str] = Field(None, description="Gemini model selected for analysis")
    model_selection_mode: Optional[str] = Field("automatic", description="Model selection mode (automatic or preferred_override)")
    fallback_history: List[Dict[str, Any]] = Field(default_factory=list, description="Audit trail of model failovers during analysis")
    source_url: Optional[str] = Field(None, description="Optional remote stream/YouTube URL")

class MediaOverviewExtraction(BaseModel):
    title: str = Field(..., description="A concise, descriptive title for the media content")
    duration_seconds: float = Field(default=120.0, description="Estimated total duration in seconds")
    duration_formatted: str = Field(default="02:00", description="Formatted duration string (e.g. '04:15' or '01:23:45')")
    overview: str = Field(..., description="2-3 sentence high-level overview")
    executive_summary: str = Field(..., description="Rich, detailed executive summary covering major themes, arguments, and conclusions")
    key_takeaways: List[KeyTakeaway] = Field(default_factory=list, description="4-8 bullet points highlighting key insights, each with timestamp and priority")
    tldr_one_line: str = Field(default="", description="One-sentence TL;DR of the media")
    tldr_short: str = Field(default="", description="2-3 sentence TL;DR of the media")
    summary_localized: str = Field(default="", description="Executive summary in the user's chosen summary_language")
    key_takeaways_localized: List[str] = Field(default_factory=list, description="Key takeaways in the user's chosen summary_language")
    simple_summary: str = Field(default="", description="Lecture explained in very simple words, beginner-friendly")
    summary_language: str = Field(default=DEFAULT_SUMMARY_LANGUAGE, description="Language used for summary_localized / key_takeaways_localized")
    action_items: List[ActionItem] = Field(default_factory=list, description="Actionable next steps or takeaways")
    sentiment_and_tone: SentimentAndTone = Field(default_factory=SentimentAndTone, description="Overall tone, energy level, and communication style")

    @field_validator("key_takeaways", mode="before")
    @classmethod
    def _coerce_takeaway_strings(cls, v: Any) -> List[Any]:
        return coerce_key_takeaways(v)

class MediaChaptersExtraction(BaseModel):
    chapters: List[Chapter] = Field(default_factory=list, description="Chronological chapters covering the entire duration with key moments")

class MediaTranscriptAndScenesExtraction(BaseModel):
    transcript: List[TranscriptSegment] = Field(default_factory=list, description="Timestamped spoken dialogue segments")
    visual_scenes: List[VisualScene] = Field(default_factory=list, description="Chronological visual scene descriptions and OCR")
    entities: List[EntityItem] = Field(default_factory=list, description="Key entities and technologies mentioned")

class ExtractionErrorDetail(BaseModel):
    error_code: str = Field(..., description="Machine-readable error code: e.g. GEMINI_RESPONSE_TRUNCATED, GEMINI_TOKEN_LIMIT")
    message: str = Field(..., description="User-safe descriptive message")
    job_id: Optional[str] = None
    stage: Optional[str] = None
    retryable: bool = True

class ChatMessage(BaseModel):
    role: str  # 'user' or 'assistant'
    content: str

class ChatRequest(BaseModel):
    file_id: str
    message: str
    history: List[ChatMessage] = Field(default_factory=list)
    api_key: Optional[str] = None

class TimestampCitation(BaseModel):
    seconds: float
    formatted: str
    context: str

class ChatResponse(BaseModel):
    answer: str
    citations: List[TimestampCitation] = Field(default_factory=list)

class VerifyKeyRequest(BaseModel):
    api_key: str

class VerifyKeyResponse(BaseModel):
    valid: bool
    message: str

class QuizQuestion(BaseModel):
    question: str = Field(..., description="Multiple-choice question about the media")
    options: List[str] = Field(
        ..., min_length=4, max_length=4,
        description="Exactly 4 answer options, only one correct",
    )
    correct_answer_index: int = Field(
        ..., ge=0, le=3, description="Index (0-3) of the correct option",
    )
    explanation: str = Field(
        default="", description="One or two sentences explaining the answer",
    )
    timestamp: TimestampCitation = Field(
        ..., description="Where the answer is discussed in the media",
    )


class QuizGenerationResult(BaseModel):
    """Schema sent to Gemini as the structured-output shape for quiz generation."""

    questions: List[QuizQuestion] = Field(
        default_factory=list, description="Generated multiple-choice questions",
    )


class Quiz(BaseModel):
    project_id: str = Field(..., description="Project (media) the quiz belongs to")
    questions: List[QuizQuestion] = Field(
        default_factory=list, description="Quiz questions with answers and citations",
    )
    question_count: int = Field(default=0, description="Number of questions in the quiz")
    model: Optional[str] = Field(
        None, description="Gemini model that generated the quiz",
    )
    created_at: str = Field(default="", description="When the quiz was generated")


class QuizGenerateRequest(BaseModel):
    num_questions: int = Field(
        default=8, ge=3, le=15,
        description="How many questions to generate (3-15, default 8)",
    )
    api_key: Optional[str] = Field(
        None, description="Optional Gemini API key override (else server key)",
    )
