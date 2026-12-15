"""Auto-preparation (step 2): every generate-gated feature is pre-generated
and stored, so no Generate click is ever needed.

Covers: POST /prepare generating + storing quiz, flashcards (one per key
takeaway), exam note, exam questions, mind-map and concept graph (step 4);
readiness reported by
GET /preparation and inside project details; stored content served by the
existing endpoints without any generate call; idempotence (second prepare
generates nothing); a failing feature is recorded as failed/retryable
without blocking the others; deleted flashcards are not resurrected.
Gemini-facing generators are mocked — no network.
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import ConceptGraph, ExamNote, ExamQuestion, MindMapGenerationResult
from app.services import preparation_service as prep

client = TestClient(app)

TAKEAWAYS = [
    {"text": "Binary search halves the range", "timestamp_seconds": 10.0,
     "priority": "must-remember"},
    {"text": "Big-O describes growth", "timestamp_seconds": 40.0,
     "priority": "good-to-know"},
]


def _seed_project(project_id: str):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Prep Test Lecture', 'video', 'p.mp4', 'uploads/p.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET status = 'COMPLETED'
        """, (project_id,))
        cursor.execute("""
            INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways,
                                   action_items, sentiment_and_tone, summary_language)
            VALUES (%s, 'Overview', 'Summary of the lecture.', %s, '[]', '{}', 'English')
            ON CONFLICT (project_id) DO UPDATE SET
                executive_summary = EXCLUDED.executive_summary,
                key_takeaways = EXCLUDED.key_takeaways,
                summary_language = 'English',
                exam_note = NULL, exam_note_language = NULL,
                exam_questions = NULL, exam_questions_language = NULL,
                mindmap = NULL, mindmap_language = NULL,
                concept_graph = NULL, concept_graph_language = NULL
        """, (project_id, json.dumps(TAKEAWAYS)))
        cursor.execute("DELETE FROM quizzes WHERE project_id = %s", (project_id,))
        cursor.execute("DELETE FROM flashcards WHERE project_id = %s", (project_id,))
        cursor.execute(
            "DELETE FROM feature_preparations WHERE project_id = %s", (project_id,))
        cursor.execute("DELETE FROM chapters WHERE project_id = %s", (project_id,))
        cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted,
                                  end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, 0, '00:00', 120, '02:00', 'Searching', 'Binary search basics', '[]')
        """, (project_id,))
        conn.commit()


def _mock_generators(project_id: str, fail_mindmap: bool = False):
    """Patch every Gemini-facing generator used by preparation.

    The quiz mock stores a real quiz row (like generate_quiz does) so
    readiness-from-stored-content is exercised end to end.
    """
    from app.database import get_db

    async def fake_quiz(file_id, num_questions=8, api_key=None):
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO quizzes (project_id, questions, question_count, model)
                VALUES (%s, %s, 1, 'test-model')
                ON CONFLICT (project_id) DO UPDATE SET questions = EXCLUDED.questions
            """, (file_id, json.dumps([{
                "question": "What does binary search do?",
                "options": ["Halves the range", "Sorts", "Hashes", "Scans"],
                "correct_answer_index": 0,
                "explanation": "It halves the search range.",
                "timestamp": {"seconds": 10.0, "formatted": "00:10",
                              "context": "Searching"},
            }])))
            conn.commit()
        return SimpleNamespace(project_id=file_id)

    async def fake_flashcard(takeaway_text, chapter_context="", language="English",
                             api_key=None):
        return SimpleNamespace(front=f"Q: {takeaway_text}?", back=takeaway_text)

    mocks = {
        "quiz": AsyncMock(side_effect=fake_quiz),
        "flashcard": AsyncMock(side_effect=fake_flashcard),
        "exam_note": AsyncMock(return_value=ExamNote(
            definitions=[{"term": "Big-O", "definition": "Growth rate"}],
            must_remember=["Halve the range"],
        )),
        "exam_questions": AsyncMock(return_value=[
            ExamQuestion(question="Explain binary search.", answer="Halve it.",
                         marks=5, chapter="Searching", timestamp_seconds=10.0),
        ]),
        "mindmap": AsyncMock(
            side_effect=RuntimeError("503 UNAVAILABLE") if fail_mindmap else None,
            return_value=None if fail_mindmap else MindMapGenerationResult(
                root="Searching",
                children=[{"label": "Binary search", "timestamp_seconds": 10.0,
                           "children": []}],
            ),
        ),
        "concept_graph": AsyncMock(return_value=ConceptGraph(
            title="Searching",
            concepts=[
                {"id": "searching", "label": "Searching", "importance": 3,
                 "explanation": "Finding an item.", "timestamp_seconds": 0.0},
                {"id": "binary_search", "label": "Binary Search", "importance": 3,
                 "explanation": "Halve the range each step.",
                 "timestamp_seconds": 10.0},
                {"id": "big_o", "label": "Big-O", "importance": 2,
                 "explanation": "Growth rate.", "timestamp_seconds": 40.0},
            ],
            relations=[
                {"source": "searching", "target": "binary_search",
                 "type": "parent_of"},
                {"source": "binary_search", "target": "big_o",
                 "type": "leads_to"},
            ],
        )),
    }
    patches = [
        patch.object(prep, "generate_quiz", mocks["quiz"]),
        patch.object(prep, "build_flashcard", mocks["flashcard"]),
        patch.object(prep, "generate_exam_note", mocks["exam_note"]),
        patch.object(prep, "generate_exam_questions", mocks["exam_questions"]),
        patch.object(prep, "generate_mindmap", mocks["mindmap"]),
        patch.object(prep, "generate_concept_graph", mocks["concept_graph"]),
    ]
    return mocks, patches


def test_prepare_generates_and_stores_everything():
    project_id = "prep_all"
    _seed_project(project_id)

    # Before preparation: everything reports preparing, nothing ready.
    status = client.get(f"/api/projects/{project_id}/preparation").json()
    assert status["all_ready"] is False
    assert all(f["status"] == "preparing" for f in status["features"].values())

    mocks, patches = _mock_generators(project_id)
    for p in patches:
        p.start()
    try:
        response = client.post(f"/api/projects/{project_id}/prepare", json={})
    finally:
        for p in patches:
            p.stop()
    assert response.status_code == 200
    status = response.json()
    assert status["all_ready"] is True, status
    assert status["ready_count"] == status["total"] == 6
    assert mocks["flashcard"].call_count == len(TAKEAWAYS)

    # Stored content is served with NO generate call.
    quiz = client.get(f"/api/projects/{project_id}/quiz")
    assert quiz.status_code == 200
    assert quiz.json()["questions"][0]["question"] == "What does binary search do?"

    cards = client.get(f"/api/projects/{project_id}/flashcards").json()
    assert len(cards) == len(TAKEAWAYS)
    assert {c["source_text"] for c in cards} == {t["text"] for t in TAKEAWAYS}

    details = client.get(f"/api/projects/{project_id}").json()
    assert details["exam_note"]["must_remember"] == ["Halve the range"]
    assert details["exam_questions"][0]["question"] == "Explain binary search."
    assert details["mindmap"]["root"] == "Searching"
    assert details["concept_graph"]["title"] == "Searching"
    assert details["concept_graph"]["relations"][0]["type"] == "parent_of"
    assert details["preparation"]["all_ready"] is True

    # The stored concept graph is served with NO generate call.
    graph = client.post(f"/api/projects/{project_id}/concept-graph", json={})
    assert graph.status_code == 200
    assert graph.json()["concept_graph"]["title"] == "Searching"
    assert mocks["concept_graph"].call_count == 1


def test_prepare_is_idempotent_and_deleted_cards_stay_deleted():
    project_id = "prep_idem"
    _seed_project(project_id)
    mocks, patches = _mock_generators(project_id)
    for p in patches:
        p.start()
    try:
        assert client.post(f"/api/projects/{project_id}/prepare", json={}).json()["all_ready"]
        # Delete every card — preparation must not resurrect them.
        for card in client.get(f"/api/projects/{project_id}/flashcards").json():
            client.delete(f"/api/projects/{project_id}/flashcards/{card['id']}")
        again = client.post(f"/api/projects/{project_id}/prepare", json={}).json()
    finally:
        for p in patches:
            p.stop()
    assert again["all_ready"] is True
    assert client.get(f"/api/projects/{project_id}/flashcards").json() == []
    # Generators ran exactly once (first prepare only).
    assert mocks["quiz"].call_count == 1
    assert mocks["exam_note"].call_count == 1
    assert mocks["flashcard"].call_count == len(TAKEAWAYS)


def test_failed_feature_is_retryable_and_does_not_block_others():
    project_id = "prep_fail"
    _seed_project(project_id)
    mocks, patches = _mock_generators(project_id, fail_mindmap=True)
    for p in patches:
        p.start()
    try:
        status = client.post(f"/api/projects/{project_id}/prepare", json={}).json()
        assert status["features"]["mindmap"]["status"] == "preparing"  # retryable
        assert status["features"]["quiz"]["status"] == "ready"
        assert status["features"]["exam_note"]["status"] == "ready"
        assert status["all_ready"] is False

        # Next prepare retries only the missing feature; now it succeeds.
        mocks["mindmap"].side_effect = None
        mocks["mindmap"].return_value = MindMapGenerationResult(
            root="Searching", children=[])
        status = client.post(f"/api/projects/{project_id}/prepare", json={}).json()
    finally:
        for p in patches:
            p.stop()
    assert status["all_ready"] is True
    assert mocks["quiz"].call_count == 1  # ready features not regenerated
    assert mocks["mindmap"].call_count == 2


def test_prepare_unknown_project_404():
    assert client.post("/api/projects/nope_missing/prepare", json={}).status_code == 404
    assert client.get("/api/projects/nope_missing/preparation").status_code == 404
