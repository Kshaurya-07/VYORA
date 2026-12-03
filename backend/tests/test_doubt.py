"""Batch 2 backend tests: POST /api/projects/{id}/doubt.

Verifies the "Samajh nahi aaya" re-explain endpoint: one Gemini call with
the surrounding transcript/chapter as context, language handling (explicit
param, alias, and fallback to the project's stored summary_language),
and a clean 502 when Gemini fails.
"""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _seed_project_with_analysis(project_id: str, summary_language: str = "English"):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Doubt Test', 'video', 'doubt.mp4', 'uploads/doubt.mp4', 'COMPLETED')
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
                summary_language = EXCLUDED.summary_language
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
            VALUES (%s, 0, '00:00', 120, '02:00', 'Intro to Sorting', 'Why sorting matters and how quicksort works', '[]')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, 120, '02:00', 300, '05:00', 'Merge Sort Deep Dive', 'Merge sort divides and merges', '[]')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        # Transcript: one line near t=60 (inside chapter 1), one far away at t=200.
        cursor.execute("""
            INSERT INTO transcript_segments (project_id, start_time, start_time_formatted, end_time, end_time_formatted, speaker, text)
            VALUES (%s, 55, '00:55', 65, '01:05', 'Speaker', 'Quicksort picks a pivot and partitions the array around it.')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        cursor.execute("""
            INSERT INTO transcript_segments (project_id, start_time, start_time_formatted, end_time, end_time_formatted, speaker, text)
            VALUES (%s, 200, '03:20', 210, '03:30', 'Speaker', 'Merge sort needs extra memory for the temporary arrays.')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        conn.commit()


def test_doubt_unknown_project_404():
    response = client.post(
        "/api/projects/no_such_project/doubt",
        json={"text": "What is quicksort?"},
    )
    assert response.status_code == 404


def test_doubt_unknown_language_400():
    project_id = "doubt_lang400"
    _seed_project_with_analysis(project_id)
    response = client.post(
        f"/api/projects/{project_id}/doubt",
        json={"text": "What is quicksort?", "summary_language": "Klingon"},
    )
    assert response.status_code == 400
    # The `language` alias is validated the same way.
    response = client.post(
        f"/api/projects/{project_id}/doubt",
        json={"text": "What is quicksort?", "language": "Klingon"},
    )
    assert response.status_code == 400


def test_doubt_empty_text_400():
    project_id = "doubt_empty400"
    _seed_project_with_analysis(project_id)
    response = client.post(
        f"/api/projects/{project_id}/doubt",
        json={"text": "   "},
    )
    assert response.status_code == 400


def test_doubt_success_uses_nearby_context():
    project_id = "doubt_flow"
    _seed_project_with_analysis(project_id)

    mock_explain = AsyncMock(return_value="Quicksort ek sorting method hai.\nYe array ko pivot se do parts me baant ta hai.")
    with patch("app.main.explain_doubt", mock_explain):
        response = client.post(
            f"/api/projects/{project_id}/doubt",
            json={
                "text": "Quicksort averages O(n log n)",
                "timestamp_seconds": 60,
                "summary_language": "Hinglish",
            },
        )
    assert response.status_code == 200
    data = response.json()
    assert data["language"] == "Hinglish"
    assert data["explanation"].startswith("Quicksort ek sorting method hai.")
    assert mock_explain.call_count == 1
    kwargs = mock_explain.call_args.kwargs
    assert kwargs["text"] == "Quicksort averages O(n log n)"
    assert kwargs["language"] == "Hinglish"
    # Context: the nearby transcript line + its chapter, NOT the far line.
    context = kwargs["context"]
    assert "picks a pivot and partitions" in context
    assert "Intro to Sorting" in context
    assert "extra memory for the temporary arrays" not in context


def test_doubt_language_alias_and_stored_fallback():
    project_id = "doubt_fallback"
    _seed_project_with_analysis(project_id, summary_language="Hinglish")

    # `language` alias works.
    mock_explain = AsyncMock(return_value="Simple explanation.")
    with patch("app.main.explain_doubt", mock_explain):
        response = client.post(
            f"/api/projects/{project_id}/doubt",
            json={"text": "What is quicksort?", "language": "Hindi"},
        )
    assert response.status_code == 200
    assert response.json()["language"] == "Hindi"
    assert mock_explain.call_args.kwargs["language"] == "Hindi"

    # No language given: falls back to the project's stored summary_language.
    mock_explain2 = AsyncMock(return_value="Simple explanation.")
    with patch("app.main.explain_doubt", mock_explain2):
        response = client.post(
            f"/api/projects/{project_id}/doubt",
            json={"text": "What is quicksort?"},
        )
    assert response.status_code == 200
    assert response.json()["language"] == "Hinglish"
    assert mock_explain2.call_args.kwargs["language"] == "Hinglish"


def test_doubt_gemini_failure_returns_502():
    project_id = "doubt_fail502"
    _seed_project_with_analysis(project_id)

    mock_explain = AsyncMock(side_effect=Exception("Gemini overloaded"))
    with patch("app.main.explain_doubt", mock_explain):
        response = client.post(
            f"/api/projects/{project_id}/doubt",
            json={"text": "What is quicksort?", "timestamp_seconds": 60},
        )
    assert response.status_code == 502
    assert "try again" in response.json()["detail"].lower()
