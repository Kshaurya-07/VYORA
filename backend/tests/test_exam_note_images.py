"""Backend tests: AI-generated pictures on exam-note concepts.

The Gemini text call and the image-model call are both mocked — no network.
Covers: flagged concepts get an image_data_uri, unflagged concepts get none,
the 3-image cap, a failing image call still returns the full text note, and
the image-response parsing in _generate_concept_image itself.
"""
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.schemas import ExamNote
from app.services import gemini_extractor as gx

FAKE_URI = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def _fake_note(flagged_titles=()):
    concepts = [
        {"title": "N-Queens", "explanation": "Place N queens so none attack each other."},
        {"title": "Backtracking", "explanation": "Try a move, undo it if it fails."},
        {"title": "Recursion", "explanation": "A function that calls itself."},
        {"title": "Sorting", "explanation": "Arranging data in order."},
        {"title": "Graphs", "explanation": "Nodes connected by edges."},
    ]
    for c in concepts:
        c["needs_visual"] = c["title"] in flagged_titles
    return ExamNote(
        definitions=[{"term": "Queen", "definition": "A chess piece."}],
        concepts=concepts,
        formulas=[],
        must_remember=["Queens must not share a row, column or diagonal."],
        likely_questions=[{"question": "What is N-Queens?", "answer": "Place N queens safely."}],
    )


def _patched_text_call(fake_note):
    """Patch the text side of generate_exam_note so only the image step is real/mocked."""
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = SimpleNamespace(candidates=[])
    patches = [
        patch.object(gx, "get_active_model_selection",
                     return_value=("gemini-3.5-flash-lite", "preferred_override", None)),
        patch.object(gx.genai, "Client", return_value=fake_client),
        patch.object(gx, "parse_structured_gemini_response", return_value=fake_note),
    ]
    return patches


@pytest.mark.asyncio
async def test_flagged_concepts_get_images_unflagged_get_none():
    note = _fake_note(flagged_titles={"N-Queens", "Graphs"})
    patches = _patched_text_call(note)
    for p in patches:
        p.start()
    try:
        with patch.object(gx, "_generate_concept_image",
                          AsyncMock(return_value=FAKE_URI)) as mock_img:
            result = await gx.generate_exam_note(
                executive_summary="Queens lecture",
                key_takeaways=["N-Queens uses backtracking"],
                chapters=[], transcript=[],
                language="English", api_key="test-key",
            )
        assert mock_img.call_count == 2
        called_titles = [c.kwargs["title"] for c in mock_img.call_args_list]
        assert called_titles == ["N-Queens", "Graphs"]
        by_title = {c.title: c for c in result.concepts}
        assert by_title["N-Queens"].image_data_uri == FAKE_URI
        assert by_title["Graphs"].image_data_uri == FAKE_URI
        assert by_title["Backtracking"].image_data_uri is None
        assert by_title["Recursion"].image_data_uri is None
        assert by_title["Sorting"].image_data_uri is None
        # Full text note intact.
        assert result.definitions[0]["term"] == "Queen" if isinstance(result.definitions[0], dict) else result.definitions[0].term == "Queen"
        assert result.must_remember == ["Queens must not share a row, column or diagonal."]
    finally:
        for p in patches:
            p.stop()


@pytest.mark.asyncio
async def test_image_failure_still_returns_full_note():
    note = _fake_note(flagged_titles={"N-Queens"})
    patches = _patched_text_call(note)
    for p in patches:
        p.start()
    try:
        with patch.object(gx, "_generate_concept_image",
                          AsyncMock(side_effect=RuntimeError("image model 503"))):
            result = await gx.generate_exam_note(
                executive_summary="Queens lecture",
                key_takeaways=[], chapters=[], transcript=[],
                language="English", api_key="test-key",
            )
        assert result.concepts[0].image_data_uri is None
        assert result.concepts[0].title == "N-Queens"
        assert result.definitions[0].term == "Queen"
        assert result.likely_questions[0].question == "What is N-Queens?"
    finally:
        for p in patches:
            p.stop()


@pytest.mark.asyncio
async def test_image_generation_capped_at_three():
    note = _fake_note(flagged_titles={"N-Queens", "Backtracking", "Recursion", "Sorting", "Graphs"})
    patches = _patched_text_call(note)
    for p in patches:
        p.start()
    try:
        with patch.object(gx, "_generate_concept_image",
                          AsyncMock(return_value=FAKE_URI)) as mock_img:
            result = await gx.generate_exam_note(
                executive_summary="Queens lecture",
                key_takeaways=[], chapters=[], transcript=[],
                language="English", api_key="test-key",
            )
        assert mock_img.call_count == gx.MAX_EXAM_NOTE_IMAGES == 3
        with_images = [c for c in result.concepts if c.image_data_uri]
        assert len(with_images) == 3
        assert [c.title for c in with_images] == ["N-Queens", "Backtracking", "Recursion"]
    finally:
        for p in patches:
            p.stop()


@pytest.mark.asyncio
async def test_no_flagged_concepts_means_no_image_calls():
    note = _fake_note(flagged_titles=set())
    patches = _patched_text_call(note)
    for p in patches:
        p.start()
    try:
        with patch.object(gx, "_generate_concept_image",
                          AsyncMock(return_value=FAKE_URI)) as mock_img:
            result = await gx.generate_exam_note(
                executive_summary="Queens lecture",
                key_takeaways=[], chapters=[], transcript=[],
                language="English", api_key="test-key",
            )
        assert mock_img.call_count == 0
        assert all(c.image_data_uri is None for c in result.concepts)
    finally:
        for p in patches:
            p.stop()


@pytest.mark.asyncio
async def test_generate_concept_image_parses_inline_data():
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png-bytes"
    part = SimpleNamespace(inline_data=SimpleNamespace(data=png_bytes, mime_type="image/png"))
    candidate = SimpleNamespace(content=SimpleNamespace(parts=[part]))
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = SimpleNamespace(candidates=[candidate])

    uri = await gx._generate_concept_image(
        fake_client, title="N-Queens", explanation="Queens on a board.", lang_desc="English",
    )
    assert uri == "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    _, kwargs = fake_client.models.generate_content.call_args
    assert kwargs["model"] == gx.EXAM_NOTE_IMAGE_MODEL == "gemini-3.1-flash-image"
    assert kwargs["config"].response_modalities == ["TEXT", "IMAGE"]


@pytest.mark.asyncio
async def test_generate_concept_image_returns_none_when_no_image_part():
    fake_client = MagicMock()
    fake_client.models.generate_content.return_value = SimpleNamespace(candidates=[])
    uri = await gx._generate_concept_image(
        fake_client, title="X", explanation="Y.", lang_desc="English",
    )
    assert uri is None


@pytest.mark.asyncio
async def test_generate_concept_image_falls_back_to_second_model():
    """Primary image model failing must retry with the fallback model
    instead of silently attaching no image."""
    png_bytes = b"\x89PNG\r\n\x1a\nfallback-png"
    part = SimpleNamespace(inline_data=SimpleNamespace(data=png_bytes, mime_type="image/png"))
    candidate = SimpleNamespace(content=SimpleNamespace(parts=[part]))
    fake_client = MagicMock()
    fake_client.models.generate_content.side_effect = [
        RuntimeError("404 model not available for this key"),
        SimpleNamespace(candidates=[candidate]),
    ]
    uri = await gx._generate_concept_image(
        fake_client, title="N-Queens", explanation="Queens on a board.", lang_desc="English",
    )
    assert uri == "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    models = [c.kwargs["model"] for c in fake_client.models.generate_content.call_args_list]
    assert models == [gx.EXAM_NOTE_IMAGE_MODEL, gx.EXAM_NOTE_IMAGE_FALLBACK_MODEL]
