"""Batch 3 backend tests: POST /api/projects/{id}/mindmap.

Verifies generation returns a valid tree and stores it, the stored map is
re-used on a repeat call in the same language (no second Gemini call), a
language switch re-generates, a Gemini failure returns a clean 502 and stores
nothing, and an unknown project id returns 404.
"""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import (
    MindMap,
    MindMapNode,
    count_mindmap_nodes,
    mindmap_depth,
    prune_mindmap,
)

client = TestClient(app)


def _seed_project_with_summary(project_id: str, summary_language: str = "English"):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Mind-Map Test Lecture', 'video', 'mindmap.mp4', 'uploads/mindmap.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET status = 'COMPLETED', title = 'Mind-Map Test Lecture'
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
                mindmap = NULL,
                mindmap_language = NULL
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
        cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, 60, '01:00', 120, '02:00', 'Quicksort', 'Divide and conquer sorting', '[]')
            ON CONFLICT DO NOTHING
        """, (project_id,))
        conn.commit()


def _fake_mindmap(tag: str) -> MindMap:
    return MindMap(
        root=f"Sorting Algorithms {tag}",
        children=[
            MindMapNode(
                label="Intro to Sorting",
                timestamp_seconds=0.0,
                children=[
                    MindMapNode(label="Why sorting matters", children=[
                        MindMapNode(label="Faster searching"),
                    ]),
                    MindMapNode(label="Common use cases"),
                ],
            ),
            MindMapNode(
                label="Quicksort",
                timestamp_seconds=60.0,
                children=[
                    MindMapNode(label="Pick a pivot"),
                    MindMapNode(label="Partition and recurse"),
                ],
            ),
        ],
    )


def test_mindmap_unknown_project_404():
    response = client.post("/api/projects/no_such_project/mindmap", json={})
    assert response.status_code == 404


def test_mindmap_unknown_language_400():
    project_id = "mindmap_lang400"
    _seed_project_with_summary(project_id)
    response = client.post(f"/api/projects/{project_id}/mindmap", json={"summary_language": "Klingon"})
    assert response.status_code == 400


def test_mindmap_generate_reuse_and_language_switch():
    project_id = "mindmap_flow"
    _seed_project_with_summary(project_id)

    english_map = _fake_mindmap("EN")
    hindi_map = _fake_mindmap("HI")

    # 1. First call generates via ONE Gemini call and stores a valid tree.
    mock_gen = AsyncMock(return_value=english_map)
    with patch("app.main.generate_mindmap", mock_gen):
        response = client.post(f"/api/projects/{project_id}/mindmap", json={"summary_language": "English"})
    assert response.status_code == 200
    data = response.json()
    assert data["mindmap_language"] == "English"
    tree = data["mindmap"]
    assert tree["root"] == "Sorting Algorithms EN"
    assert len(tree["children"]) == 2
    assert tree["children"][0]["label"] == "Intro to Sorting"
    assert tree["children"][0]["timestamp_seconds"] == 0.0
    assert tree["children"][1]["timestamp_seconds"] == 60.0
    # Shape limits hold on the stored tree.
    stored = MindMap(**tree)
    assert count_mindmap_nodes(stored) <= 20
    assert mindmap_depth(stored) <= 3
    assert all(len(n.label.split()) <= 6 for n in stored.children)
    assert mock_gen.call_count == 1

    # 2. Repeat call, same language: stored map returned, Gemini NOT called.
    mock_gen2 = AsyncMock(return_value=hindi_map)
    with patch("app.main.generate_mindmap", mock_gen2):
        response = client.post(f"/api/projects/{project_id}/mindmap", json={"summary_language": "English"})
    assert response.status_code == 200
    assert response.json()["mindmap"]["root"] == "Sorting Algorithms EN"
    assert mock_gen2.call_count == 0

    # 3. Language switch: re-generates (one call) and overwrites the stored map.
    mock_gen3 = AsyncMock(return_value=hindi_map)
    with patch("app.main.generate_mindmap", mock_gen3):
        response = client.post(f"/api/projects/{project_id}/mindmap", json={"summary_language": "Hindi"})
    assert response.status_code == 200
    assert response.json()["mindmap_language"] == "Hindi"
    assert response.json()["mindmap"]["root"] == "Sorting Algorithms HI"
    assert mock_gen3.call_count == 1

    # Stored map now reflects the Hindi version.
    details = client.get(f"/api/projects/{project_id}")
    assert details.status_code == 200
    assert details.json()["mindmap_language"] == "Hindi"
    assert details.json()["mindmap"]["root"] == "Sorting Algorithms HI"


def test_mindmap_falls_back_to_stored_summary_language():
    project_id = "mindmap_fallback"
    _seed_project_with_summary(project_id, summary_language="Hinglish")

    mock_gen = AsyncMock(return_value=_fake_mindmap("HING"))
    with patch("app.main.generate_mindmap", mock_gen):
        response = client.post(f"/api/projects/{project_id}/mindmap", json={})
    assert response.status_code == 200
    assert response.json()["mindmap_language"] == "Hinglish"
    assert mock_gen.call_count == 1
    assert mock_gen.call_args.kwargs["language"] == "Hinglish"


def test_mindmap_gemini_failure_returns_502_and_stores_nothing():
    project_id = "mindmap_failure"
    _seed_project_with_summary(project_id)

    mock_gen = AsyncMock(side_effect=Exception("Gemini is down"))
    with patch("app.main.generate_mindmap", mock_gen):
        response = client.post(f"/api/projects/{project_id}/mindmap", json={"summary_language": "English"})
    assert response.status_code == 502
    assert "Mind-map generation failed" in response.json()["detail"]
    assert mock_gen.call_count == 1

    # Nothing stored: a repeat call still tries Gemini (no cached map).
    mock_gen2 = AsyncMock(return_value=_fake_mindmap("EN"))
    with patch("app.main.generate_mindmap", mock_gen2):
        response = client.post(f"/api/projects/{project_id}/mindmap", json={"summary_language": "English"})
    assert response.status_code == 200
    assert mock_gen2.call_count == 1


def test_mindmap_label_truncation_and_pruning():
    # Labels longer than 6 words are shortened by the model validator.
    node = MindMapNode(label="one two three four five six seven eight")
    assert node.label == "one two three four five six"

    # A too-deep / too-wide tree is pruned to max 3 levels, max 20 nodes.
    def _deep(level: int) -> MindMapNode:
        if level == 0:
            return MindMapNode(label=f"leaf {level}")
        return MindMapNode(label=f"level {level}", children=[_deep(level - 1)])

    wide = MindMap(
        root="Root topic",
        children=[MindMapNode(label=f"branch {i}", children=[_deep(4)]) for i in range(8)],
    )
    pruned = prune_mindmap(wide)
    assert mindmap_depth(pruned) <= 3
    assert count_mindmap_nodes(pruned) <= 20
    assert pruned.root == "Root topic"
