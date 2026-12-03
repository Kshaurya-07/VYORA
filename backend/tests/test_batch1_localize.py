"""Batch 1 backend tests: structured key takeaways, TL;DR / simple /
localized summaries, the global summary-language setting, and the
POST /api/projects/{id}/localize endpoint."""
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import (
    DEFAULT_SUMMARY_LANGUAGE,
    SUPPORTED_SUMMARY_LANGUAGES,
    KeyTakeaway,
    LocalizedSummaryExtraction,
    MediaAnalysisResult,
    MediaOverviewExtraction,
    normalize_summary_language,
)

client = TestClient(app)


# ---------------- Schema: KeyTakeaway ----------------

def test_key_takeaway_defaults():
    kt = KeyTakeaway(text="Something important")
    assert kt.timestamp_seconds is None
    assert kt.priority == "good-to-know"


def test_key_takeaway_priority_validated():
    assert KeyTakeaway(text="x", priority="must-remember").priority == "must-remember"
    # Anything else falls back to the default instead of failing validation.
    assert KeyTakeaway(text="x", priority="bogus").priority == "good-to-know"
    assert KeyTakeaway(text="x", priority="").priority == "good-to-know"
    assert KeyTakeaway(text="x", priority=None).priority == "good-to-know"


def test_overview_loads_old_style_string_takeaways():
    """Old stored JSON (plain-string takeaways, no new fields) still loads."""
    o = MediaOverviewExtraction(**{
        "title": "T",
        "overview": "O",
        "executive_summary": "E",
        "key_takeaways": ["First point", "Second point"],
    })
    assert [k.text for k in o.key_takeaways] == ["First point", "Second point"]
    assert all(k.priority == "good-to-know" for k in o.key_takeaways)
    assert all(k.timestamp_seconds is None for k in o.key_takeaways)
    assert o.tldr_one_line == ""
    assert o.tldr_short == ""
    assert o.summary_localized == ""
    assert o.key_takeaways_localized == []
    assert o.simple_summary == ""
    assert o.summary_language == "English"


def test_overview_loads_new_style_object_takeaways():
    o = MediaOverviewExtraction(**{
        "title": "T",
        "overview": "O",
        "executive_summary": "E",
        "key_takeaways": [
            {"text": "Critical", "timestamp_seconds": 42.5, "priority": "must-remember"},
            {"text": "Nice to know", "timestamp_seconds": None, "priority": "good-to-know"},
        ],
        "tldr_one_line": "One line.",
        "tldr_short": "Two sentences. Really.",
        "summary_localized": "Localized summary",
        "key_takeaways_localized": ["Localized point"],
        "simple_summary": "Very simple explanation",
        "summary_language": "Hinglish",
    })
    assert o.key_takeaways[0].timestamp_seconds == 42.5
    assert o.key_takeaways[0].priority == "must-remember"
    assert o.tldr_one_line == "One line."
    assert o.summary_localized == "Localized summary"
    assert o.key_takeaways_localized == ["Localized point"]
    assert o.simple_summary == "Very simple explanation"
    assert o.summary_language == "Hinglish"


def test_analysis_result_loads_old_and_new_style():
    base = {
        "file_id": "f1", "filename": "v.mp4", "media_type": "video",
        "duration_seconds": 60.0, "duration_formatted": "01:00",
        "title": "T", "overview": "O", "executive_summary": "E",
        "key_takeaways": ["A"], "chapters": [], "transcript": [],
        "visual_scenes": [], "entities": [], "action_items": [],
        "created_at": "2026-12-03",
    }
    old = MediaAnalysisResult(**base)
    assert old.key_takeaways[0].text == "A"
    assert old.tldr_one_line == "" and old.summary_language == "English"

    new = MediaAnalysisResult(**{
        **base,
        "key_takeaways": [{"text": "Z", "timestamp_seconds": 10.0, "priority": "must-remember"}],
        "tldr_one_line": "TL", "tldr_short": "TL short",
        "summary_localized": "LOC", "key_takeaways_localized": ["L"],
        "simple_summary": "SIMPLE", "summary_language": "Tamil",
    })
    assert new.key_takeaways[0].priority == "must-remember"
    assert new.summary_language == "Tamil"


# ---------------- Language validation ----------------

def test_supported_languages_list():
    assert DEFAULT_SUMMARY_LANGUAGE == "English"
    assert SUPPORTED_SUMMARY_LANGUAGES == [
        "English", "Hinglish", "Hindi", "Bengali", "Tamil", "Telugu",
        "Marathi", "Kannada", "Malayalam", "Punjabi", "Gujarati",
        "Urdu", "Odia", "Assamese",
    ]


def test_normalize_summary_language():
    assert normalize_summary_language(None) == "English"
    assert normalize_summary_language("") == "English"
    assert normalize_summary_language("  ") == "English"
    assert normalize_summary_language("Hinglish") == "Hinglish"
    with pytest.raises(ValueError):
        normalize_summary_language("Klingon")


# ---------------- Localize endpoint ----------------

def _seed_project_with_summary(project_id: str):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Localize Test', 'video', 'loc.mp4', 'uploads/loc.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET status = 'COMPLETED'
        """, (project_id,))
        cursor.execute("""
            INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways, action_items, sentiment_and_tone)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_id) DO UPDATE SET
                overview = EXCLUDED.overview,
                executive_summary = EXCLUDED.executive_summary,
                key_takeaways = EXCLUDED.key_takeaways,
                action_items = EXCLUDED.action_items,
                sentiment_and_tone = EXCLUDED.sentiment_and_tone
        """, (
            project_id,
            "Overview text",
            "The lecture explains sorting algorithms in depth.",
            json.dumps(["Sorting is fundamental", "Quicksort is fast"]),
            json.dumps([]),
            json.dumps({}),
        ))
        conn.commit()


def test_localize_unknown_project_404():
    response = client.post("/api/projects/no_such_project/localize", json={"language": "Hindi"})
    assert response.status_code == 404


def test_localize_unknown_language_400():
    project_id = "localize_lang400"
    _seed_project_with_summary(project_id)
    response = client.post(f"/api/projects/{project_id}/localize", json={"language": "Klingon"})
    assert response.status_code == 400


def test_localize_happy_path_saves_and_returns():
    project_id = "localize_happy"
    _seed_project_with_summary(project_id)

    fake = LocalizedSummaryExtraction(
        summary_localized="Localized executive summary in Hindi.",
        key_takeaways_localized=["Localized point one", "Localized point two"],
    )
    with patch("app.main.localize_analysis_text", new=AsyncMock(return_value=fake)):
        response = client.post(f"/api/projects/{project_id}/localize", json={"language": "Hindi"})
    assert response.status_code == 200
    data = response.json()
    assert data["project_id"] == project_id
    assert data["summary_language"] == "Hindi"
    assert data["summary_localized"] == "Localized executive summary in Hindi."
    assert data["key_takeaways_localized"] == ["Localized point one", "Localized point two"]

    # Persisted onto the stored result for the workspace to read back.
    details = client.get(f"/api/projects/{project_id}")
    assert details.status_code == 200
    body = details.json()
    assert body["summary_language"] == "Hindi"
    assert body["summary_localized"] == "Localized executive summary in Hindi."
    assert body["key_takeaways_localized"] == ["Localized point one", "Localized point two"]
    # English fields untouched.
    assert body["executive_summary"] == "The lecture explains sorting algorithms in depth."


def test_localize_missing_analysis_404():
    from app.database import get_db
    project_id = "localize_no_analysis"
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'No Analysis', 'video', 'na.mp4', 'uploads/na.mp4', 'COMPLETED')
            ON CONFLICT (id) DO NOTHING
        """, (project_id,))
        conn.commit()
    response = client.post(f"/api/projects/{project_id}/localize", json={"language": "Hindi"})
    assert response.status_code == 404


def test_process_start_rejects_unknown_language():
    response = client.post("/api/process/start", json={"file_id": "whatever", "summary_language": "Klingon"})
    assert response.status_code == 400
