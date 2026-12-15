"""Regression tests for the 2026-12-15 live failures.

- Exam note: deterministic 500 — the Gemini schema still listed
  ``image_data_uri`` in ``property_ordering`` after the property itself
  was stripped, so Gemini rejected every request.
- Exam note/questions endpoints: Gemini failures must return a clean
  502 JSON error, never a raw 500.
- Mind-map: a transient Gemini failure (503) is retried once inside the
  service instead of failing the request.
- Chat Q&A: context must come from the stored DB analysis (the on-disk
  cache does not survive serverless), and transcript segments relevant
  to the question must be included even when they are not among the
  first segments ("goal test" wrongly answered as not covered).
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import ExamNote, MindMapGenerationResult
from app.services import gemini_extractor as gx
from app.services import qa_service as qa

client = TestClient(app)


def _seed_project(project_id: str):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Resilience Test Lecture', 'video', 'r.mp4', 'uploads/r.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET status = 'COMPLETED'
        """, (project_id,))
        cursor.execute("""
            INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways, action_items, sentiment_and_tone, summary_language)
            VALUES (%s, 'Overview', 'Summary of the lecture.', '[]', '[]', '{}', 'English')
            ON CONFLICT (project_id) DO UPDATE SET
                executive_summary = EXCLUDED.executive_summary,
                summary_language = 'English',
                exam_note = NULL, exam_note_language = NULL,
                exam_questions = NULL, exam_questions_language = NULL,
                mindmap = NULL, mindmap_language = NULL
        """, (project_id,))
        conn.commit()


def test_exam_note_schema_has_no_dangling_property_ordering():
    schema = gx.sanitize_schema_for_gemini_api(ExamNote)
    gx._strip_image_data_uri_from_schema(schema)
    concepts_items = schema.properties["concepts"].items
    assert "image_data_uri" not in (concepts_items.properties or {})
    assert "image_data_uri" not in (concepts_items.property_ordering or [])
    assert "image_data_uri" not in (concepts_items.required or [])


@pytest.mark.parametrize("endpoint,attr,label", [
    ("exam-note", "generate_exam_note", "Exam note generation failed"),
    ("exam-questions", "generate_exam_questions", "Exam questions generation failed"),
])
def test_exam_endpoints_return_clean_502_on_gemini_failure(endpoint, attr, label):
    project_id = f"resil_{endpoint.replace('-', '_')}"
    _seed_project(project_id)
    mock_gen = AsyncMock(side_effect=RuntimeError("503 UNAVAILABLE: model overloaded"))
    with patch(f"app.main.{attr}", mock_gen):
        response = client.post(f"/api/projects/{project_id}/{endpoint}", json={})
    assert response.status_code == 502
    assert label in response.json()["detail"]


@pytest.mark.asyncio
async def test_mindmap_retries_once_on_transient_gemini_failure():
    fake_client = MagicMock()
    ok_response = SimpleNamespace(candidates=[])
    fake_client.models.generate_content.side_effect = [
        RuntimeError("503 UNAVAILABLE: model overloaded"),
        ok_response,
    ]
    parsed = MindMapGenerationResult(root="Sorting", children=[
        {"label": "Intro", "timestamp_seconds": 0.0, "children": []},
    ])
    with patch.object(gx, "get_active_model_selection",
                      return_value=("gemini-3.5-flash-lite", "preferred_override", None)), \
         patch.object(gx.genai, "Client", return_value=fake_client), \
         patch.object(gx, "parse_structured_gemini_response", return_value=parsed), \
         patch.object(gx.asyncio, "sleep", AsyncMock()):
        tree = await gx.generate_mindmap(
            title="Sorting", executive_summary="Summary", key_takeaways=[],
            chapters=[], language="English", api_key="test-key",
        )
    assert fake_client.models.generate_content.call_count == 2
    assert tree.root == "Sorting"
    assert len(tree.children) == 1


def test_select_transcript_segments_includes_relevant_late_segment():
    segments = [
        {"start_time_formatted": f"{i:02d}:00", "speaker": "Speaker",
         "text": ("filler words about nothing in particular " * 10)}
        for i in range(60)
    ]
    segments[55] = {
        "start_time_formatted": "55:00", "speaker": "Speaker",
        "text": "The goal test checks whether all queens are placed safely.",
    }
    selected = qa._select_transcript_segments(
        segments, "What does the recording say about the goal test?")
    texts = [s["text"] for s in selected]
    assert any("goal test" in t for t in texts)


@pytest.mark.asyncio
async def test_chat_uses_db_transcript_context():
    project_id = "resil_chat_db"
    _seed_project(project_id)
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM transcript_segments WHERE project_id = %s", (project_id,))
        cursor.execute("""
            INSERT INTO transcript_segments
                (project_id, start_time, start_time_formatted, end_time, end_time_formatted, speaker, text)
            VALUES (%s, 250, '04:10', 300, '05:00', 'Speaker',
                    'Problem components: states, initial state, successor function, goal test and path cost.')
        """, (project_id,))
        conn.commit()

    captured = {}

    def fake_generate(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            text=json.dumps({
                "answer": "The goal test checks the placed queens [04:10].",
                "citations": [{"seconds": 250.0, "formatted": "04:10",
                               "context": "Goal test discussed"}],
            }),
            candidates=[],
        )

    fake_client = MagicMock()
    fake_client.models.generate_content.side_effect = fake_generate
    with patch.object(qa.genai, "Client", return_value=fake_client), \
         patch.object(qa, "get_cached_result", return_value=None):
        response = await qa.answer_media_question(
            file_id=project_id,
            question="What does the recording say about the goal test?",
            history=[],
            api_key="test-key",
        )
    assert "goal test" in response.answer.lower()
    prompt = captured["contents"][-1]
    assert "goal test and path cost" in prompt
    # No media file attached when stored context exists (fast text path).
    assert len(captured["contents"]) == 1
