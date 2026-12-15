import re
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


class ExamQuestion(BaseModel):
    """One likely exam question (Exam Mode), generated once per language
    from the stored analysis and re-used until the language changes.
    ``marks`` is the likely weight of the question in the exam."""

    question: str = Field(default="", description="Likely exam question from the lecture")
    answer: str = Field(default="", description="One-line answer")
    marks: int = Field(default=5, description="Likely marks weight: 2, 5 or 10")
    chapter: str = Field(default="", description="Chapter/topic name the question comes from")
    timestamp_seconds: Optional[float] = Field(
        default=None,
        description="Timestamp in seconds where the topic is discussed (null if unknown)",
    )

    @field_validator("marks", mode="before")
    @classmethod
    def _coerce_marks(cls, v: Any) -> int:
        # Only 2 / 5 / 10 are valid weights; anything else snaps to the
        # nearest valid weight (default 5).
        try:
            n = int(v)
        except (TypeError, ValueError):
            return 5
        if n in (2, 5, 10):
            return n
        return min((2, 5, 10), key=lambda m: abs(m - n))


class ExamQuestionsResult(BaseModel):
    """Wrapper for the structured Exam Mode generation call."""

    questions: List[ExamQuestion] = Field(
        default_factory=list, description="8-10 likely exam questions from the lecture"
    )

class DoubtExplanation(BaseModel):
    """Result of POST /api/projects/{id}/doubt: a short, simple re-explanation
    of one specific part (chapter, takeaway, or transcript line), generated
    on demand — never stored."""

    explanation: str = Field(default="", description="Beginner-friendly re-explanation, 3-5 short lines")
    language: str = Field(default=DEFAULT_SUMMARY_LANGUAGE, description="Language the explanation is written in")


# ---------------------------------------------------------------------------
# Mind-map (Batch 3 feature 3) — POST /api/projects/{id}/mindmap.
#
# Stored shape is a recursive tree: the central topic (``root``) fans out
# into main chapters/concepts (level 1), each with sub-points (level 2) and
# optionally one more level of detail (level 3). Max 3 levels below the
# root, max ~20 nodes total, labels short (<= 6 words each). Nodes that
# correspond to a chapter carry its ``timestamp_seconds`` so the frontend
# can seek the video when the node is clicked.
#
# The Gemini structured-output call does NOT use this recursive model:
# Gemini's response_schema cannot express recursion, so the generation
# call uses the flat fixed-depth ``MindMapGenerationResult`` below and the
# service converts it into this tree.
# ---------------------------------------------------------------------------
MAX_MINDMAP_NODES = 20
MAX_MINDMAP_DEPTH = 3
MAX_MINDMAP_LABEL_WORDS = 6


def _truncate_label_words(label: Any) -> str:
    """Coerce a label to a short string of at most 6 words."""
    text = str(label or "").strip()
    words = text.split()
    if len(words) > MAX_MINDMAP_LABEL_WORDS:
        words = words[:MAX_MINDMAP_LABEL_WORDS]
    return " ".join(words)


class MindMapNode(BaseModel):
    """One node of the stored mind-map tree (levels 1-3 below the root)."""

    label: str = Field(default="", description="Short node label, at most 6 words")
    timestamp_seconds: Optional[float] = Field(
        default=None,
        description="Timestamp in seconds where this topic is discussed (null if unknown)",
    )
    children: List["MindMapNode"] = Field(
        default_factory=list, description="Sub-points of this node (empty for leaf nodes)"
    )

    @field_validator("label", mode="before")
    @classmethod
    def _shorten_label(cls, v: Any) -> str:
        return _truncate_label_words(v)

    @field_validator("timestamp_seconds", mode="before")
    @classmethod
    def _coerce_timestamp(cls, v: Any) -> Optional[float]:
        if v is None:
            return None
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        return n if n >= 0 else None


MindMapNode.model_rebuild()


class MindMap(BaseModel):
    """Stored mind-map tree for a project (POST /api/projects/{id}/mindmap)."""

    root: str = Field(default="", description="Central topic — the lecture title")
    children: List[MindMapNode] = Field(
        default_factory=list, description="Main chapters/concepts branching off the root"
    )

    @field_validator("root", mode="before")
    @classmethod
    def _shorten_root(cls, v: Any) -> str:
        return _truncate_label_words(v)


def count_mindmap_nodes(tree: MindMap) -> int:
    """Total node count of a mind-map tree, root included."""

    def _count(node: MindMapNode) -> int:
        return 1 + sum(_count(c) for c in node.children)

    return 1 + sum(_count(c) for c in tree.children)


def mindmap_depth(tree: MindMap) -> int:
    """Depth of a mind-map tree below the root (0 = root only)."""

    def _depth(node: MindMapNode) -> int:
        if not node.children:
            return 1
        return 1 + max(_depth(c) for c in node.children)

    if not tree.children:
        return 0
    return max(_depth(c) for c in tree.children)


def prune_mindmap(tree: MindMap) -> MindMap:
    """Enforce the mind-map shape limits: max 3 levels below the root,
    max ~20 nodes total (breadth-first, keeping earlier branches), labels
    already shortened by the MindMapNode validator. Returns a new tree."""
    kept = 1  # the root

    def _prune(node: MindMapNode, level: int) -> Optional[MindMapNode]:
        nonlocal kept
        if kept >= MAX_MINDMAP_NODES:
            return None
        kept += 1
        if level >= MAX_MINDMAP_DEPTH:
            return MindMapNode(label=node.label, timestamp_seconds=node.timestamp_seconds, children=[])
        children: List[MindMapNode] = []
        for child in node.children:
            pruned = _prune(child, level + 1)
            if pruned is not None:
                children.append(pruned)
            if kept >= MAX_MINDMAP_NODES:
                break
        return MindMapNode(label=node.label, timestamp_seconds=node.timestamp_seconds, children=children)

    children: List[MindMapNode] = []
    for child in tree.children:
        pruned = _prune(child, 1)
        if pruned is not None:
            children.append(pruned)
        if kept >= MAX_MINDMAP_NODES:
            break
    return MindMap(root=tree.root, children=children)


class _MindMapLeafNode(BaseModel):
    """Level-3 node in the flat Gemini generation schema (no children)."""

    label: str = Field(default="", description="Short node label, at most 6 words")
    timestamp_seconds: Optional[float] = Field(
        default=None, description="Timestamp in seconds where this topic is discussed (null if unknown)"
    )

    @field_validator("label", mode="before")
    @classmethod
    def _shorten_label(cls, v: Any) -> str:
        return _truncate_label_words(v)


class _MindMapMidNode(BaseModel):
    """Level-2 node in the flat Gemini generation schema."""

    label: str = Field(default="", description="Short node label, at most 6 words")
    timestamp_seconds: Optional[float] = Field(
        default=None, description="Timestamp in seconds where this topic is discussed (null if unknown)"
    )
    children: List[_MindMapLeafNode] = Field(
        default_factory=list, description="Detail points under this sub-point"
    )

    @field_validator("label", mode="before")
    @classmethod
    def _shorten_label(cls, v: Any) -> str:
        return _truncate_label_words(v)


class _MindMapTopNode(BaseModel):
    """Level-1 node in the flat Gemini generation schema (a main chapter/concept)."""

    label: str = Field(default="", description="Short node label, at most 6 words")
    timestamp_seconds: Optional[float] = Field(
        default=None, description="Timestamp in seconds where this topic is discussed (null if unknown)"
    )
    children: List[_MindMapMidNode] = Field(
        default_factory=list, description="Sub-points under this chapter/concept"
    )

    @field_validator("label", mode="before")
    @classmethod
    def _shorten_label(cls, v: Any) -> str:
        return _truncate_label_words(v)


class MindMapGenerationResult(BaseModel):
    """Flat fixed-depth schema sent to Gemini as the structured-output
    shape for mind-map generation. Converted into the recursive ``MindMap``
    tree by the service (Gemini structured output cannot express a
    recursive schema)."""

    root: str = Field(default="", description="Central topic — the lecture title")
    children: List[_MindMapTopNode] = Field(
        default_factory=list, description="Main chapters/concepts branching off the root"
    )

    @field_validator("root", mode="before")
    @classmethod
    def _shorten_root(cls, v: Any) -> str:
        return _truncate_label_words(v)

    def to_mindmap(self) -> MindMap:
        """Convert the flat generation result into the stored tree."""
        def _leaf(n: _MindMapLeafNode) -> MindMapNode:
            return MindMapNode(label=n.label, timestamp_seconds=n.timestamp_seconds, children=[])

        def _mid(n: _MindMapMidNode) -> MindMapNode:
            return MindMapNode(
                label=n.label,
                timestamp_seconds=n.timestamp_seconds,
                children=[_leaf(c) for c in n.children],
            )

        def _top(n: _MindMapTopNode) -> MindMapNode:
            return MindMapNode(
                label=n.label,
                timestamp_seconds=n.timestamp_seconds,
                children=[_mid(c) for c in n.children],
            )

        return MindMap(root=self.root, children=[_top(c) for c in self.children])


# ---------------------------------------------------------------------------
# Interactive concept graph (step 4, E-Cell EDT-013) —
# POST /api/projects/{id}/concept-graph.
#
# Unlike the mind-map tree, this is a flat graph: concepts are nodes and
# typed, directed relations are edges, so a concept can have several
# parents / prerequisites / outcomes at once. Relation direction is fixed
# by type:
#   parent_of       source is the broader parent topic of target
#   prerequisite_of source must be understood before target
#   part_of         source is a component/part of target
#   leads_to        source leads to / causes / results in target
#   example_of      source is an example of target
#   related_to      source and target are related (no stronger type fits)
# The same flat model is the Gemini structured-output shape (no recursion
# needed) and the stored shape; ``sanitize_concept_graph`` enforces the
# size/validity limits on whatever Gemini returns before it is stored.
# ---------------------------------------------------------------------------
MAX_CONCEPT_GRAPH_CONCEPTS = 24
MAX_CONCEPT_GRAPH_RELATIONS = 40
CONCEPT_RELATION_TYPES = (
    "parent_of",
    "prerequisite_of",
    "part_of",
    "leads_to",
    "example_of",
    "related_to",
)

_RELATION_TYPE_ALIASES = {
    "parent_of": "parent_of",
    "parent": "parent_of",
    "parent_child": "parent_of",
    "parent-child": "parent_of",
    "has_child": "parent_of",
    "broader_than": "parent_of",
    "prerequisite_of": "prerequisite_of",
    "prerequisite": "prerequisite_of",
    "prerequisite_for": "prerequisite_of",
    "required_for": "prerequisite_of",
    "needed_for": "prerequisite_of",
    "part_of": "part_of",
    "component_of": "part_of",
    "belongs_to": "part_of",
    "leads_to": "leads_to",
    "causes": "leads_to",
    "results_in": "leads_to",
    "produces": "leads_to",
    "example_of": "example_of",
    "instance_of": "example_of",
    "related_to": "related_to",
    "related": "related_to",
    "associated_with": "related_to",
    "connected_to": "related_to",
}


def normalize_relation_type(value: Any) -> str:
    """Map a Gemini-supplied relation type onto the canonical set."""
    key = re.sub(r"[\s]+", "_", str(value or "").strip().lower())
    return _RELATION_TYPE_ALIASES.get(key, "related_to")


def _slugify_concept_id(value: Any, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return (slug or fallback)[:64]


class ConceptNode(BaseModel):
    """One concept in the interactive concept graph."""

    id: str = Field(default="", description="Stable short slug id, unique in the graph (e.g. 'binary_search')")
    label: str = Field(default="", description="Concept name, short (at most 6 words)")
    explanation: str = Field(default="", description="Simple explanation of the concept, 1-2 lines")
    importance: int = Field(default=2, description="Importance: 3 = core concept, 2 = important, 1 = supporting detail")
    chapter: str = Field(default="", description="Chapter/topic title this concept comes from (empty if unknown)")
    timestamp_seconds: Optional[float] = Field(
        default=None,
        description="Timestamp in seconds where this concept is discussed (null if unknown)",
    )

    @field_validator("label", mode="before")
    @classmethod
    def _shorten_label(cls, v: Any) -> str:
        return _truncate_label_words(v)

    @field_validator("explanation", mode="before")
    @classmethod
    def _trim_explanation(cls, v: Any) -> str:
        return str(v or "").strip()[:400]

    @field_validator("importance", mode="before")
    @classmethod
    def _coerce_importance(cls, v: Any) -> int:
        try:
            n = int(v)
        except (TypeError, ValueError):
            return 2
        return min(3, max(1, n))

    @field_validator("timestamp_seconds", mode="before")
    @classmethod
    def _coerce_timestamp(cls, v: Any) -> Optional[float]:
        if v is None:
            return None
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        return n if n >= 0 else None


class ConceptRelation(BaseModel):
    """One typed, directed relation between two concepts (by id)."""

    source: str = Field(default="", description="Id of the source concept")
    target: str = Field(default="", description="Id of the target concept")
    type: str = Field(
        default="related_to",
        description="Relation type: parent_of, prerequisite_of, part_of, leads_to, example_of or related_to",
    )
    label: str = Field(default="", description="Optional very short edge label (at most 4 words)")

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_type(cls, v: Any) -> str:
        return normalize_relation_type(v)

    @field_validator("label", mode="before")
    @classmethod
    def _shorten_label(cls, v: Any) -> str:
        words = str(v or "").strip().split()
        return " ".join(words[:4])


class ConceptGraph(BaseModel):
    """Stored interactive concept graph for a project
    (POST /api/projects/{id}/concept-graph)."""

    title: str = Field(default="", description="Central topic — the lecture title")
    concepts: List[ConceptNode] = Field(
        default_factory=list, description="Concepts extracted from the lecture (12-18)"
    )
    relations: List[ConceptRelation] = Field(
        default_factory=list, description="Typed relations between the concepts"
    )


def sanitize_concept_graph(graph: ConceptGraph) -> ConceptGraph:
    """Enforce concept-graph validity/size limits on a generated graph.

    Drops blank/duplicate concepts (ids are slugified and de-duplicated,
    relation endpoints are remapped to the final ids), caps the graph at
    MAX_CONCEPT_GRAPH_CONCEPTS concepts (core concepts first) and
    MAX_CONCEPT_GRAPH_RELATIONS relations, and drops self-loops,
    duplicate edges and edges pointing at unknown/dropped concepts.
    Returns a new graph; the caller decides whether what remains is
    usable (enough concepts/relations) or a generation failure.
    """
    # Pass 1: unique, non-blank concepts; remember id remapping so
    # relations written against Gemini's raw ids still resolve.
    concepts: List[ConceptNode] = []
    seen_labels = set()
    seen_exact_ids = set()
    # Exact raw ids win over slugified ones when resolving relations
    # (two raw ids can slugify to the same value).
    exact_id_remap: Dict[str, str] = {}
    slug_id_remap: Dict[str, str] = {}
    used_ids = set()
    for raw in graph.concepts or []:
        label = (raw.label or "").strip()
        if not label or label.lower() in seen_labels:
            continue
        # A repeated exact id is the same concept emitted twice (relations
        # referencing it resolve to the first copy).
        if raw.id and str(raw.id) in seen_exact_ids:
            continue
        seen_labels.add(label.lower())
        if raw.id:
            seen_exact_ids.add(str(raw.id))
        base_id = _slugify_concept_id(raw.id or label, f"concept_{len(concepts) + 1}")
        final_id = base_id
        suffix = 2
        while final_id in used_ids:
            final_id = f"{base_id}_{suffix}"
            suffix += 1
        used_ids.add(final_id)
        if raw.id:
            exact_id_remap.setdefault(str(raw.id), final_id)
        slug_id_remap.setdefault(base_id, final_id)
        concepts.append(ConceptNode(
            id=final_id,
            label=label,
            explanation=raw.explanation,
            importance=raw.importance,
            chapter=(raw.chapter or "").strip()[:120],
            timestamp_seconds=raw.timestamp_seconds,
        ))

    # Cap concepts, keeping core (importance 3) ones first; original
    # order is preserved within each importance band.
    if len(concepts) > MAX_CONCEPT_GRAPH_CONCEPTS:
        ranked = sorted(range(len(concepts)),
                        key=lambda i: (-concepts[i].importance, i))
        keep = set(ranked[:MAX_CONCEPT_GRAPH_CONCEPTS])
        concepts = [c for i, c in enumerate(concepts) if i in keep]
    valid_ids = {c.id for c in concepts}

    relations: List[ConceptRelation] = []
    seen_edges = set()
    for raw in graph.relations or []:
        source = exact_id_remap.get(
            str(raw.source or ""),
            slug_id_remap.get(_slugify_concept_id(raw.source, ""), ""),
        )
        target = exact_id_remap.get(
            str(raw.target or ""),
            slug_id_remap.get(_slugify_concept_id(raw.target, ""), ""),
        )
        rel_type = normalize_relation_type(raw.type)
        if not source or not target or source == target:
            continue
        if source not in valid_ids or target not in valid_ids:
            continue
        edge_key = (source, target, rel_type)
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)
        relations.append(ConceptRelation(
            source=source, target=target, type=rel_type, label=raw.label,
        ))
        if len(relations) >= MAX_CONCEPT_GRAPH_RELATIONS:
            break

    return ConceptGraph(
        title=str(graph.title or "").strip()[:120],
        concepts=concepts,
        relations=relations,
    )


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


class FlashcardContent(BaseModel):
    """Structured-output shape for the single Gemini call that turns one
    key takeaway into a Q&A flashcard (Batch 2 feature 3)."""

    front: str = Field(
        ..., description="The question/prompt on the front of the card — asks about one concept only",
    )
    back: str = Field(
        ..., description="The concise answer/explanation on the back — 1-3 short sentences, no new facts beyond the takeaway and its chapter context",
    )


class Flashcard(BaseModel):
    """One stored flashcard for a project (Postgres ``flashcards`` table)."""

    id: str = Field(..., description="UUID of the card")
    front: str = Field(..., description="Question/prompt shown on the front")
    back: str = Field(..., description="Answer/explanation shown on the back")
    source_timestamp_seconds: Optional[float] = Field(
        None, description="Timestamp in the media the takeaway came from (null if unknown)",
    )
    source_text: str = Field(
        default="", description="The key takeaway text this card was made from",
    )
    created_at: str = Field(default="", description="When the card was created")
