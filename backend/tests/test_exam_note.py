"""Batch 1 backend tests: POST /api/projects/{id}/exam-note.

Verifies generation returns the structured note, the stored note is
re-used on a repeat call in the same language (no second Gemini call),
and a language switch re-generates.
"""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import ExamNote

client = TestClient(app)


def _seed_project_with_summary(project_id: str, summary_language: str = "English"):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Exam Note Test', 'video', 'exam.mp4', 'uploads/exam.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET status = 'COMPLETED'
        """, (project_id,))
        cursor.execute("""
            INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways, action_items, sentiment_and_tone, summary_language)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_id) DO UPDATE SET
                overview = EXCLUDED.overview,
                executive_summary = EXCLUDED.executive_summary,
                key_takeaways = EXCLUDED.key_takeaways,
                action_items = EXCLUDED.action_items,
                sentiment_and_tone = EXCLUDED.sentiment_and_tone,
                summary_language = EXCLUDED.summary_language,
                exam_note = NULL,
                exam_note_language = NULL
        """, (
            project_id,
            "Overview text",
            "The lecture explains sorting algorithms and their time complexity.",
            json.dumps(["Sorting is fundamental", "Quicksort averages O(n log n)"]),
            json.dumps([]),
            json.dumps({}),
            summary_language,
        ))
        cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, 0, '00:00', 60, '01:00', 'Intro to Sorting', 'Why sorting matters', '[]')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        conn.commit()


def _fake_note(tag: str) -> ExamNote:
    return ExamNote(
        definitions=[{"term": f"Sorting {tag}", "definition": "Arranging data in order."}],
        concepts=[{"title": f"Quicksort {tag}", "explanation": "Divide and conquer.\nPicks a pivot and partitions."}],
        formulas=["T(n) = 2T(n/2) + O(n)"],
        must_remember=[f"Quicksort average case is O(n log n) {tag}"],
        likely_questions=[{"question": "What is quicksort?", "answer": "A divide-and-conquer sorting algorithm."}],
    )


def test_exam_note_unknown_project_404():
    response = client.post("/api/projects/no_such_project/exam-note", json={})
    assert response.status_code == 404


def test_exam_note_unknown_language_400():
    project_id = "exam_lang400"
    _seed_project_with_summary(project_id)
    response = client.post(f"/api/projects/{project_id}/exam-note", json={"language": "Klingon"})
    assert response.status_code == 400


def test_exam_note_generate_reuse_and_language_switch():
    project_id = "exam_note_flow"
    _seed_project_with_summary(project_id)

    english_note = _fake_note("EN")
    hindi_note = _fake_note("HI")

    # 1. First call generates via ONE Gemini call.
    mock_gen = AsyncMock(return_value=english_note)
    with patch("app.main.generate_exam_note", mock_gen):
        response = client.post(f"/api/projects/{project_id}/exam-note", json={"language": "English"})
    assert response.status_code == 200
    data = response.json()
    assert data["exam_note_language"] == "English"
    note = data["exam_note"]
    assert note["definitions"][0]["term"] == "Sorting EN"
    assert note["concepts"][0]["title"] == "Quicksort EN"
    assert note["formulas"] == ["T(n) = 2T(n/2) + O(n)"]
    assert note["must_remember"] == ["Quicksort average case is O(n log n) EN"]
    assert len(note["likely_questions"]) == 1
    assert note["likely_questions"][0]["question"] == "What is quicksort?"
    assert mock_gen.call_count == 1

    # 2. Repeat call, same language: stored note returned, Gemini NOT called.
    mock_gen2 = AsyncMock(return_value=hindi_note)
    with patch("app.main.generate_exam_note", mock_gen2):
        response = client.post(f"/api/projects/{project_id}/exam-note", json={"language": "English"})
    assert response.status_code == 200
    assert response.json()["exam_note"]["definitions"][0]["term"] == "Sorting EN"
    assert mock_gen2.call_count == 0

    # 3. Language switch: re-generates (one call) and overwrites the stored note.
    mock_gen3 = AsyncMock(return_value=hindi_note)
    with patch("app.main.generate_exam_note", mock_gen3):
        response = client.post(f"/api/projects/{project_id}/exam-note", json={"language": "Hindi"})
    assert response.status_code == 200
    assert response.json()["exam_note_language"] == "Hindi"
    assert response.json()["exam_note"]["definitions"][0]["term"] == "Sorting HI"
    assert mock_gen3.call_count == 1

    # Stored note now reflects the Hindi version.
    details = client.get(f"/api/projects/{project_id}")
    assert details.status_code == 200
    assert details.json()["exam_note_language"] == "Hindi"
    assert details.json()["exam_note"]["definitions"][0]["term"] == "Sorting HI"


def test_exam_note_falls_back_to_stored_summary_language():
    project_id = "exam_note_fallback"
    _seed_project_with_summary(project_id, summary_language="Hinglish")

    mock_gen = AsyncMock(return_value=_fake_note("HING"))
    with patch("app.main.generate_exam_note", mock_gen):
        response = client.post(f"/api/projects/{project_id}/exam-note", json={})
    assert response.status_code == 200
    assert response.json()["exam_note_language"] == "Hinglish"
    assert mock_gen.call_count == 1
    assert mock_gen.call_args.kwargs["language"] == "Hinglish"
