"""Batch 2 backend tests: POST /api/projects/{id}/exam-questions.

Verifies generation returns the structured questions, the stored set is
re-used on a repeat call in the same language (no second Gemini call),
and a language switch re-generates.
"""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import ExamQuestion

client = TestClient(app)


def _seed_project_with_summary(project_id: str, summary_language: str = "English"):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Exam Questions Test', 'video', 'examq.mp4', 'uploads/examq.mp4', 'COMPLETED')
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
                exam_questions = NULL,
                exam_questions_language = NULL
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


def _fake_questions(tag: str):
    return [
        ExamQuestion(
            question=f"What is quicksort? {tag}",
            answer="A divide-and-conquer sorting algorithm.",
            marks=5,
            chapter="Intro to Sorting",
            timestamp_seconds=0.0,
        ),
        ExamQuestion(
            question=f"State the average-case complexity of quicksort. {tag}",
            answer="O(n log n).",
            marks=2,
            chapter="Intro to Sorting",
            timestamp_seconds=0.0,
        ),
        ExamQuestion(
            question=f"Explain quicksort with an example. {tag}",
            answer="Pick a pivot, partition, recurse on both halves.",
            marks=10,
            chapter="Intro to Sorting",
            timestamp_seconds=None,
        ),
    ]


def test_exam_questions_unknown_project_404():
    response = client.post("/api/projects/no_such_project/exam-questions", json={})
    assert response.status_code == 404


def test_exam_questions_unknown_language_400():
    project_id = "exam_q_lang400"
    _seed_project_with_summary(project_id)
    response = client.post(f"/api/projects/{project_id}/exam-questions", json={"summary_language": "Klingon"})
    assert response.status_code == 400


def test_exam_questions_generate_reuse_and_language_switch():
    project_id = "exam_questions_flow"
    _seed_project_with_summary(project_id)

    english_qs = _fake_questions("EN")
    hindi_qs = _fake_questions("HI")

    # 1. First call generates via ONE Gemini call.
    mock_gen = AsyncMock(return_value=english_qs)
    with patch("app.main.generate_exam_questions", mock_gen):
        response = client.post(f"/api/projects/{project_id}/exam-questions", json={"summary_language": "English"})
    assert response.status_code == 200
    data = response.json()
    assert data["exam_questions_language"] == "English"
    questions = data["exam_questions"]
    assert len(questions) == 3
    assert questions[0]["question"] == "What is quicksort? EN"
    assert questions[0]["answer"] == "A divide-and-conquer sorting algorithm."
    assert questions[0]["marks"] == 5
    assert questions[0]["chapter"] == "Intro to Sorting"
    assert questions[0]["timestamp_seconds"] == 0.0
    assert questions[1]["marks"] == 2
    assert questions[2]["marks"] == 10
    assert questions[2]["timestamp_seconds"] is None
    assert mock_gen.call_count == 1

    # 2. Repeat call, same language: stored set returned, Gemini NOT called.
    mock_gen2 = AsyncMock(return_value=hindi_qs)
    with patch("app.main.generate_exam_questions", mock_gen2):
        response = client.post(f"/api/projects/{project_id}/exam-questions", json={"summary_language": "English"})
    assert response.status_code == 200
    assert response.json()["exam_questions"][0]["question"] == "What is quicksort? EN"
    assert mock_gen2.call_count == 0

    # 3. Language switch: re-generates (one call) and overwrites the stored set.
    mock_gen3 = AsyncMock(return_value=hindi_qs)
    with patch("app.main.generate_exam_questions", mock_gen3):
        response = client.post(f"/api/projects/{project_id}/exam-questions", json={"summary_language": "Hindi"})
    assert response.status_code == 200
    assert response.json()["exam_questions_language"] == "Hindi"
    assert response.json()["exam_questions"][0]["question"] == "What is quicksort? HI"
    assert mock_gen3.call_count == 1

    # Stored set now reflects the Hindi version.
    details = client.get(f"/api/projects/{project_id}")
    assert details.status_code == 200
    assert details.json()["exam_questions_language"] == "Hindi"
    assert details.json()["exam_questions"][0]["question"] == "What is quicksort? HI"


def test_exam_questions_falls_back_to_stored_summary_language():
    project_id = "exam_questions_fallback"
    _seed_project_with_summary(project_id, summary_language="Hinglish")

    mock_gen = AsyncMock(return_value=_fake_questions("HING"))
    with patch("app.main.generate_exam_questions", mock_gen):
        response = client.post(f"/api/projects/{project_id}/exam-questions", json={})
    assert response.status_code == 200
    assert response.json()["exam_questions_language"] == "Hinglish"
    assert mock_gen.call_count == 1
    assert mock_gen.call_args.kwargs["language"] == "Hinglish"


def test_exam_question_marks_coerced_to_valid_weights():
    # Odd model outputs snap to the nearest valid weight (2 / 5 / 10).
    assert ExamQuestion(question="q", answer="a", marks=3).marks == 2
    assert ExamQuestion(question="q", answer="a", marks=4).marks == 5
    assert ExamQuestion(question="q", answer="a", marks=8).marks == 10
    assert ExamQuestion(question="q", answer="a", marks=99).marks == 10
    assert ExamQuestion(question="q", answer="a").marks == 5
