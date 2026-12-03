"""Batch 3 backend tests: CROSS-VIDEO SEARCH endpoint.

GET /api/projects/search?q=<query>&language=<lang> searches title,
executive summary, key takeaways, chapter titles/summaries and transcript
text across ALL projects (SQL ILIKE, no embeddings) and returns matches
grouped by project, most matches first, up to 3 matches per project.
"""
import json

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _seed_project(project_id: str, title: str, executive_summary: str,
                  takeaways, chapters, transcript):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', %s, 'video', 'search.mp4', 'uploads/search.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, status = 'COMPLETED'
        """, (project_id, title))
        cursor.execute("""
            INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways, action_items, sentiment_and_tone)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_id) DO UPDATE SET
                overview = EXCLUDED.overview,
                executive_summary = EXCLUDED.executive_summary,
                key_takeaways = EXCLUDED.key_takeaways
        """, (
            project_id,
            "Overview text",
            executive_summary,
            json.dumps(takeaways),
            json.dumps([]),
            json.dumps({}),
        ))
        cursor.execute("DELETE FROM chapters WHERE project_id = %s", (project_id,))
        for ch in chapters:
            cursor.execute("""
                INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
                VALUES (%s, %s, %s, %s, %s, %s, %s, '[]')
            """, (project_id, ch["start"], "00:00", ch["end"], "01:00", ch["title"], ch["summary"]))
        cursor.execute("DELETE FROM transcript_segments WHERE project_id = %s", (project_id,))
        for seg in transcript:
            cursor.execute("""
                INSERT INTO transcript_segments (project_id, start_time, start_time_formatted, end_time, end_time_formatted, speaker, text)
                VALUES (%s, %s, %s, %s, %s, 'Speaker', %s)
            """, (project_id, seg["start"], "00:00", seg["start"] + 10, "00:10", seg["text"]))
        conn.commit()


def _seed_fixture():
    _seed_project(
        "search_proj_a",
        "Zorblex Sorting Masterclass",
        "This zorblex lecture covers quicksort and mergesort in depth.",
        [
            {"text": "Zorblex quicksort averages O(n log n)", "timestamp_seconds": 42},
            "Mergesort is flibberty and stable",
        ],
        [{"start": 30, "end": 90, "title": "Quicksort Deep Dive",
          "summary": "How the zorblex quicksort pivot works"}],
        [
            {"start": 45, "text": "Zorblex quicksort picks a pivot element and partitions the array around it."},
            {"start": 120, "text": "Mergesort divides the array into halves and merges them back."},
        ],
    )
    _seed_project(
        "search_proj_b",
        "Cooking Basics",
        "A gentle introduction to boiling pasta and making sauce.",
        ["Always salt the pasta water"],
        [{"start": 0, "end": 60, "title": "Boiling Pasta",
          "summary": "Getting the water to a rolling boil"}],
        [{"start": 10, "text": "Boil the pasta until al dente, then drain it."}],
    )


def test_search_empty_and_short_query_400():
    _seed_fixture()
    assert client.get("/api/projects/search").status_code == 400
    assert client.get("/api/projects/search?q=").status_code == 400
    assert client.get("/api/projects/search?q=%20%20").status_code == 400
    assert client.get("/api/projects/search?q=a").status_code == 400
    assert client.get("/api/projects/search?q=" + "x" * 201).status_code == 400


def test_search_unknown_language_400():
    _seed_fixture()
    assert client.get("/api/projects/search?q=zorblex&language=Klingon").status_code == 400
    assert client.get("/api/projects/search?q=zorblex&language=hi").status_code == 200


def test_search_match_in_title():
    _seed_fixture()
    # "Zorblex" is unique to this fixture, so no other seeded project matches.
    response = client.get("/api/projects/search?q=Zorblex")
    assert response.status_code == 200
    results = response.json()
    assert isinstance(results, list)
    assert len(results) == 1
    entry = results[0]
    assert entry["project_id"] == "search_proj_a"
    assert entry["title"] == "Zorblex Sorting Masterclass"
    title_matches = [m for m in entry["matches"] if m["source"] == "title"]
    assert len(title_matches) == 1
    assert "Zorblex" in title_matches[0]["snippet"]
    assert title_matches[0]["timestamp_seconds"] is None
    assert title_matches[0]["chapter_title"] is None


def test_search_match_in_transcript_with_timestamp_and_chapter():
    _seed_fixture()
    # "pivot" also appears in other test fixtures' seeded projects, so
    # assert on membership, not on the exact project list.
    response = client.get("/api/projects/search?q=pivot")
    assert response.status_code == 200
    results = response.json()
    project_ids = [r["project_id"] for r in results]
    assert "search_proj_a" in project_ids
    assert "search_proj_b" not in project_ids
    entry = next(r for r in results if r["project_id"] == "search_proj_a")
    transcript_matches = [m for m in entry["matches"] if m["source"] == "transcript"]
    assert len(transcript_matches) == 1
    match = transcript_matches[0]
    assert "pivot" in match["snippet"].lower()
    assert match["timestamp_seconds"] == 45
    assert match["chapter_title"] == "Quicksort Deep Dive"


def test_search_match_in_takeaway_and_chapter():
    _seed_fixture()
    # "flibberty" is unique to one takeaway of project A.
    response = client.get("/api/projects/search?q=flibberty")
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["project_id"] == "search_proj_a"
    takeaway_matches = [m for m in results[0]["matches"] if m["source"] == "takeaway"]
    assert len(takeaway_matches) == 1
    assert "flibberty" in takeaway_matches[0]["snippet"].lower()
    # "Deep Dive" is only in a chapter title of project A.
    response = client.get("/api/projects/search?q=Deep%20Dive")
    assert response.status_code == 200
    results = response.json()
    entry = next(r for r in results if r["project_id"] == "search_proj_a")
    chapter_matches = [m for m in entry["matches"] if m["source"] == "chapter"]
    assert len(chapter_matches) == 1
    assert chapter_matches[0]["chapter_title"] == "Quicksort Deep Dive"
    assert chapter_matches[0]["timestamp_seconds"] == 30


def test_search_no_matches_empty_list():
    _seed_fixture()
    response = client.get("/api/projects/search?q=zzzzqqqq")
    assert response.status_code == 200
    assert response.json() == []


def test_search_most_matches_first_and_three_match_cap():
    _seed_fixture()
    # "zorblex" is unique to project A and matches it in title, summary,
    # takeaway, chapter summary and transcript (5 sources).
    response = client.get("/api/projects/search?q=zorblex")
    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    entry = results[0]
    assert entry["project_id"] == "search_proj_a"
    assert entry["match_count"] >= 4
    assert len(entry["matches"]) == 3  # capped at 3 per project
    sources = {m["source"] for m in entry["matches"]}
    assert sources <= {"title", "summary", "takeaway", "chapter", "transcript"}


def test_search_case_insensitive_and_like_wildcards_literal():
    _seed_fixture()
    # Upper-case query still matches (ILIKE).
    assert len(client.get("/api/projects/search?q=ZORBLEX").json()) == 1
    # A literal "%" in the query must not act as a wildcard: "%" alone is
    # too short anyway, so use a 2-char query containing "%" — it matches
    # nothing instead of matching everything.
    response = client.get("/api/projects/search?q=%25q")
    assert response.status_code == 200
    assert response.json() == []
