"""Batch 2 backend tests: KEYS -> FLASHCARD endpoints.

POST /api/projects/{id}/flashcards (create from a takeaway, one Gemini
call, deterministic fallback when Gemini fails), GET (newest first) and
DELETE (404 when the card is not there). The Gemini call is mocked,
following backend/tests/test_exam_note.py.
"""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import FlashcardContent

client = TestClient(app)


def _seed_project(project_id: str, summary_language: str = "English"):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Flashcard Test', 'video', 'flash.mp4', 'uploads/flash.mp4', 'COMPLETED')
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
            VALUES (%s, 0, '00:00', 60, '01:00', 'Intro to Sorting', 'Why sorting matters', '[]')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        cursor.execute("DELETE FROM flashcards WHERE project_id = %s", (project_id,))
        conn.commit()


def _fake_card(front: str = "What is quicksort?", back: str = "A divide-and-conquer sorting algorithm.") -> FlashcardContent:
    return FlashcardContent(front=front, back=back)


def test_flashcards_unknown_project_404():
    assert client.post("/api/projects/no_such_project/flashcards", json={"takeaway_text": "x"}).status_code == 404
    assert client.get("/api/projects/no_such_project/flashcards").status_code == 404
    assert client.delete("/api/projects/no_such_project/flashcards/any-id").status_code == 404


def test_flashcards_empty_takeaway_400():
    project_id = "fc_empty400"
    _seed_project(project_id)
    assert client.post(f"/api/projects/{project_id}/flashcards", json={"takeaway_text": "   "}).status_code == 400
    assert client.post(f"/api/projects/{project_id}/flashcards", json={}).status_code == 422


def test_flashcards_unknown_language_400():
    project_id = "fc_lang400"
    _seed_project(project_id)
    response = client.post(
        f"/api/projects/{project_id}/flashcards",
        json={"takeaway_text": "Quicksort averages O(n log n)", "language": "Klingon"},
    )
    assert response.status_code == 400


def test_flashcards_create_list_delete_flow():
    project_id = "fc_flow"
    _seed_project(project_id)

    # 1. Empty list first.
    response = client.get(f"/api/projects/{project_id}/flashcards")
    assert response.status_code == 200
    assert response.json() == []

    # 2. Create a card via ONE mocked Gemini call.
    mock_build = AsyncMock(return_value=_fake_card())
    with patch("app.main.build_flashcard", mock_build):
        response = client.post(
            f"/api/projects/{project_id}/flashcards",
            json={
                "takeaway_text": "Quicksort averages O(n log n)",
                "timestamp_seconds": 42.0,
                "language": "English",
            },
        )
    assert response.status_code == 201
    card = response.json()
    assert card["front"] == "What is quicksort?"
    assert card["back"] == "A divide-and-conquer sorting algorithm."
    assert card["source_timestamp_seconds"] == 42.0
    assert card["source_text"] == "Quicksort averages O(n log n)"
    assert card["id"]
    assert mock_build.call_count == 1
    assert mock_build.call_args.kwargs["language"] == "English"
    assert mock_build.call_args.kwargs["takeaway_text"] == "Quicksort averages O(n log n)"

    # 3. A second card, then GET lists newest first.
    mock_build2 = AsyncMock(return_value=_fake_card("What is mergesort?", "A stable divide-and-conquer sort."))
    with patch("app.main.build_flashcard", mock_build2):
        response2 = client.post(
            f"/api/projects/{project_id}/flashcards",
            json={"takeaway_text": "Mergesort is stable", "language": "English"},
        )
    assert response2.status_code == 201
    second_id = response2.json()["id"]

    listed = client.get(f"/api/projects/{project_id}/flashcards").json()
    assert len(listed) == 2
    assert listed[0]["id"] == second_id  # newest first
    assert listed[1]["id"] == card["id"]
    assert listed[0]["front"] == "What is mergesort?"

    # 4. Delete the newest card; the other one stays.
    assert client.delete(f"/api/projects/{project_id}/flashcards/{second_id}").status_code == 200
    remaining = client.get(f"/api/projects/{project_id}/flashcards").json()
    assert [c["id"] for c in remaining] == [card["id"]]

    # 5. Deleting again (or an unknown id) is a 404.
    assert client.delete(f"/api/projects/{project_id}/flashcards/{second_id}").status_code == 404
    assert client.delete(f"/api/projects/{project_id}/flashcards/nope").status_code == 404


def test_flashcards_language_falls_back_to_stored_summary_language():
    project_id = "fc_fallback"
    _seed_project(project_id, summary_language="Hinglish")

    mock_build = AsyncMock(return_value=_fake_card("Quicksort kya hai?", "Ek divide-and-conquer sorting algorithm."))
    with patch("app.main.build_flashcard", mock_build):
        response = client.post(
            f"/api/projects/{project_id}/flashcards",
            json={"takeaway_text": "Quicksort averages O(n log n)"},
        )
    assert response.status_code == 201
    assert response.json()["front"] == "Quicksort kya hai?"
    assert mock_build.call_count == 1
    assert mock_build.call_args.kwargs["language"] == "Hinglish"


def test_flashcards_gemini_failure_still_creates_deterministic_card():
    """When the Gemini call raises, the endpoint falls back to the
    deterministic cloze card instead of failing (build_flashcard itself
    does the fallback — here the real one runs with a failing generator)."""
    project_id = "fc_gemini_down"
    _seed_project(project_id)

    with patch(
        "app.services.flashcard_service.generate_flashcard_content",
        AsyncMock(side_effect=Exception("Gemini overloaded")),
    ):
        response = client.post(
            f"/api/projects/{project_id}/flashcards",
            json={"takeaway_text": "Quicksort averages O(n log n) time", "language": "English"},
        )
    assert response.status_code == 201
    card = response.json()
    # Cloze fallback: the most informative word is blanked on the front...
    assert "_____" in card["front"]
    # ...and named on the back with the full takeaway.
    assert "Quicksort averages O(n log n) time" in card["back"]
    assert card["source_text"] == "Quicksort averages O(n log n) time"


def test_deterministic_flashcard_cloze():
    from app.services.flashcard_service import deterministic_flashcard

    content = deterministic_flashcard("Quicksort averages O(n log n) time complexity")
    assert "_____" in content.front
    assert "Quicksort" in content.back or "complexity" in content.back
    assert "Quicksort averages O(n log n) time complexity" in content.back

    # No blankable word (all stopwords / too short) -> question fallback.
    content = deterministic_flashcard("It is ok")
    assert content.front == "What is the key point here?"
    assert content.back == "It is ok"
