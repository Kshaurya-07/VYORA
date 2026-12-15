"""Step 4 backend tests: POST /api/projects/{id}/concept-graph (EDT-013).

Verifies generation returns + stores a valid typed concept graph, the
stored graph is re-used on a repeat call in the same language (no second
Gemini call), a language switch and ``force`` (Regenerate) re-generate, a
Gemini failure returns a clean 502 and stores nothing (and keeps a
previously stored graph), an unknown project returns 404, the sanitizer
enforces validity/size limits, and the Gemini-facing generator makes
exactly one structured call. Gemini is mocked — no network; generation
timing is measured against the mocked call (real Gemini latency is not
exercised here).
"""
import json
import time
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.models.schemas import (
    MAX_CONCEPT_GRAPH_CONCEPTS,
    MAX_CONCEPT_GRAPH_RELATIONS,
    ConceptGraph,
    sanitize_concept_graph,
)
from app.services import gemini_extractor as extractor

client = TestClient(app)


def _seed_project_with_summary(project_id: str, summary_language: str = "English"):
    from app.database import get_db
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES (%s, 'user', 'Concept Graph Test Lecture', 'video', 'cg.mp4', 'uploads/cg.mp4', 'COMPLETED')
            ON CONFLICT (id) DO UPDATE SET status = 'COMPLETED', title = 'Concept Graph Test Lecture'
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
                concept_graph = NULL,
                concept_graph_language = NULL
        """, (
            project_id,
            "Overview text",
            "The lecture explains sorting algorithms and their time complexity.",
            json.dumps([
                {"text": "Quicksort averages O(n log n)", "timestamp_seconds": 60.0},
            ]),
            json.dumps([]),
            json.dumps({}),
            summary_language,
        ))
        cursor.execute("DELETE FROM chapters WHERE project_id = %s", (project_id,))
        cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, 0, '00:00', 60, '01:00', 'Intro to Sorting', 'Why sorting matters', '[]')
        """, (project_id,))
        cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, 60, '01:00', 120, '02:00', 'Quicksort', 'Divide and conquer sorting', '[]')
        """, (project_id,))
        cursor.execute(
            "DELETE FROM feature_preparations WHERE project_id = %s", (project_id,))
        conn.commit()


def _fake_graph(tag: str) -> ConceptGraph:
    return ConceptGraph(
        title=f"Sorting Algorithms {tag}",
        concepts=[
            {"id": "sorting", "label": "Sorting", "importance": 3,
             "explanation": "Putting items in order.",
             "chapter": "Intro to Sorting", "timestamp_seconds": 0.0},
            {"id": "quicksort", "label": "Quicksort", "importance": 3,
             "explanation": "Divide and conquer sorting around a pivot.",
             "chapter": "Quicksort", "timestamp_seconds": 60.0},
            {"id": "pivot", "label": "Pivot", "importance": 2,
             "explanation": "The element the array is partitioned around.",
             "chapter": "Quicksort", "timestamp_seconds": 60.0},
            {"id": "time_complexity", "label": "Time Complexity", "importance": 2,
             "explanation": "How running time grows with input size.",
             "chapter": "Quicksort", "timestamp_seconds": 60.0},
        ],
        relations=[
            {"source": "sorting", "target": "quicksort", "type": "parent_of"},
            {"source": "pivot", "target": "quicksort", "type": "prerequisite_of"},
            {"source": "quicksort", "target": "time_complexity", "type": "leads_to"},
        ],
    )


def test_concept_graph_unknown_project_404():
    response = client.post("/api/projects/no_such_project/concept-graph", json={})
    assert response.status_code == 404


def test_concept_graph_unknown_language_400():
    project_id = "concept_graph_lang400"
    _seed_project_with_summary(project_id)
    response = client.post(
        f"/api/projects/{project_id}/concept-graph",
        json={"summary_language": "Klingon"},
    )
    assert response.status_code == 400


def test_concept_graph_generate_reuse_language_switch_and_force():
    project_id = "concept_graph_flow"
    _seed_project_with_summary(project_id)

    # 1. First call generates via ONE Gemini call and stores the graph.
    mock_gen = AsyncMock(return_value=_fake_graph("EN"))
    started = time.monotonic()
    with patch("app.main.generate_concept_graph", mock_gen):
        response = client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "English"},
        )
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    data = response.json()
    assert data["concept_graph_language"] == "English"
    graph = data["concept_graph"]
    assert graph["title"] == "Sorting Algorithms EN"
    assert [c["id"] for c in graph["concepts"]] == [
        "sorting", "quicksort", "pivot", "time_complexity"]
    assert graph["concepts"][1]["timestamp_seconds"] == 60.0
    assert {r["type"] for r in graph["relations"]} == {
        "parent_of", "prerequisite_of", "leads_to"}
    assert mock_gen.call_count == 1
    # The endpoint reports the single-call generation time; with Gemini
    # mocked this only proves the plumbing is fast — the ~3-minute
    # readiness budget is about the one bounded Gemini call + storage.
    assert isinstance(data["generation_ms"], int)
    assert elapsed < 180

    # Stored graph is served inside project details, and preparation
    # reports the feature ready.
    details = client.get(f"/api/projects/{project_id}").json()
    assert details["concept_graph"]["title"] == "Sorting Algorithms EN"
    assert details["concept_graph_language"] == "English"
    assert details["preparation"]["features"]["concept_graph"]["status"] == "ready"

    # 2. Repeat call, same language: stored graph, Gemini NOT called.
    mock_gen2 = AsyncMock(return_value=_fake_graph("XX"))
    with patch("app.main.generate_concept_graph", mock_gen2):
        response = client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "English"},
        )
    assert response.status_code == 200
    assert response.json()["concept_graph"]["title"] == "Sorting Algorithms EN"
    assert "generation_ms" not in response.json()
    assert mock_gen2.call_count == 0

    # 3. force=true (Regenerate button): fresh graph, same language.
    mock_gen3 = AsyncMock(return_value=_fake_graph("EN2"))
    with patch("app.main.generate_concept_graph", mock_gen3):
        response = client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "English", "force": True},
        )
    assert response.status_code == 200
    assert response.json()["concept_graph"]["title"] == "Sorting Algorithms EN2"
    assert mock_gen3.call_count == 1

    # 4. Language switch: re-generates and overwrites the stored graph.
    mock_gen4 = AsyncMock(return_value=_fake_graph("HI"))
    with patch("app.main.generate_concept_graph", mock_gen4):
        response = client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "Hindi"},
        )
    assert response.status_code == 200
    assert response.json()["concept_graph_language"] == "Hindi"
    assert response.json()["concept_graph"]["title"] == "Sorting Algorithms HI"
    assert mock_gen4.call_count == 1


def test_concept_graph_falls_back_to_stored_summary_language():
    project_id = "concept_graph_fallback"
    _seed_project_with_summary(project_id, summary_language="Hinglish")

    mock_gen = AsyncMock(return_value=_fake_graph("HING"))
    with patch("app.main.generate_concept_graph", mock_gen):
        response = client.post(f"/api/projects/{project_id}/concept-graph", json={})
    assert response.status_code == 200
    assert response.json()["concept_graph_language"] == "Hinglish"
    assert mock_gen.call_args.kwargs["language"] == "Hinglish"


def test_concept_graph_failure_502_stores_nothing_and_keeps_old_graph():
    project_id = "concept_graph_failure"
    _seed_project_with_summary(project_id)

    mock_gen = AsyncMock(side_effect=Exception("Gemini is down"))
    with patch("app.main.generate_concept_graph", mock_gen):
        response = client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "English"},
        )
    assert response.status_code == 502
    assert "Concept graph generation failed" in response.json()["detail"]
    details = client.get(f"/api/projects/{project_id}").json()
    assert details["concept_graph"] is None

    # Generate a good graph, then a failing forced regenerate must keep it.
    with patch("app.main.generate_concept_graph",
               AsyncMock(return_value=_fake_graph("EN"))):
        assert client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "English"},
        ).status_code == 200
    with patch("app.main.generate_concept_graph",
               AsyncMock(side_effect=Exception("Gemini is down"))):
        response = client.post(
            f"/api/projects/{project_id}/concept-graph",
            json={"summary_language": "English", "force": True},
        )
    assert response.status_code == 502
    details = client.get(f"/api/projects/{project_id}").json()
    assert details["concept_graph"]["title"] == "Sorting Algorithms EN"


def test_sanitize_concept_graph_validity_and_caps():
    messy = ConceptGraph(
        title="Messy",
        concepts=[
            {"id": "Binary Search", "label": "Binary Search", "importance": 9},
            {"id": "binary_search", "label": "Halving", "importance": 1},
            {"id": "dup", "label": "binary search"},          # duplicate label
            {"id": "blank", "label": "   "},                   # blank label
            {"id": "big_o", "label": "Big O Notation", "importance": 3},
        ],
        relations=[
            {"source": "Binary Search", "target": "binary_search",
             "type": "parent-child"},                          # alias -> parent_of
            {"source": "Binary Search", "target": "big_o", "type": "causes"},
            {"source": "Binary Search", "target": "big_o", "type": "leads_to"},
            {"source": "big_o", "target": "big_o", "type": "related"},   # self-loop
            {"source": "ghost", "target": "big_o", "type": "related"},   # unknown
            {"source": "dup", "target": "big_o", "type": "related"},     # dropped node
        ],
    )
    clean = sanitize_concept_graph(messy)
    assert [c.id for c in clean.concepts] == [
        "binary_search", "binary_search_2", "big_o"]
    assert clean.concepts[0].importance == 3  # clamped
    assert [(r.source, r.target, r.type) for r in clean.relations] == [
        ("binary_search", "binary_search_2", "parent_of"),
        ("binary_search", "big_o", "leads_to"),
    ]

    # Caps: too many concepts/relations are trimmed, core concepts kept.
    many = ConceptGraph(
        title="Many",
        concepts=[
            {"id": f"c{i}", "label": f"Concept {i}",
             "importance": 3 if i >= 30 else 1}
            for i in range(40)
        ],
        relations=[
            {"source": f"c{i}", "target": f"c{j}", "type": "related_to"}
            for i in range(40) for j in range(40) if i != j
        ],
    )
    capped = sanitize_concept_graph(many)
    assert len(capped.concepts) == MAX_CONCEPT_GRAPH_CONCEPTS
    assert len(capped.relations) == MAX_CONCEPT_GRAPH_RELATIONS
    kept_ids = {c.id for c in capped.concepts}
    assert all(f"c{i}" in kept_ids for i in range(30, 40))  # core kept
    assert all(r.source in kept_ids and r.target in kept_ids
               for r in capped.relations)


@pytest.mark.asyncio
async def test_generate_concept_graph_one_call_and_sanitized():
    raw = ConceptGraph(
        title="",
        concepts=[
            {"id": "sorting", "label": "Sorting", "importance": 3},
            {"id": "quicksort", "label": "Quicksort", "importance": 3},
            {"id": "pivot", "label": "Pivot"},
            {"id": "sorting", "label": "Sorting Again"},
        ],
        relations=[
            {"source": "sorting", "target": "quicksort", "type": "parent-child"},
            {"source": "pivot", "target": "quicksort", "type": "prerequisite"},
            {"source": "ghost", "target": "pivot", "type": "related"},
        ],
    )
    mock_call = AsyncMock(return_value=raw)
    started = time.monotonic()
    with patch.object(extractor, "_generate_structured_resilient", mock_call):
        graph = await extractor.generate_concept_graph(
            title="Sorting Lecture",
            executive_summary="Sorting explained.",
            key_takeaways=[{"text": "Quicksort is fast", "timestamp_seconds": 60.0}],
            chapters=[{"title": "Quicksort", "summary": "Divide and conquer",
                       "start_time": 60.0}],
            transcript=[{"text": "Today we sort things."}],
            language="English",
            api_key="test-key",
        )
    elapsed = time.monotonic() - started
    assert mock_call.call_count == 1  # exactly one Gemini call
    prompt = mock_call.call_args.args[2]
    for rel_type in ("parent_of", "prerequisite_of", "part_of",
                     "leads_to", "example_of", "related_to"):
        assert rel_type in prompt
    assert graph.title == "Sorting Lecture"  # fell back to lecture title
    assert [c.id for c in graph.concepts] == ["sorting", "quicksort", "pivot"]
    assert [r.type for r in graph.relations] == ["parent_of", "prerequisite_of"]
    assert elapsed < 180  # mocked call; plumbing only


@pytest.mark.asyncio
async def test_generate_concept_graph_unusable_reply_502():
    empty = ConceptGraph(title="Empty", concepts=[], relations=[])
    with patch.object(extractor, "_generate_structured_resilient",
                      AsyncMock(return_value=empty)):
        with pytest.raises(HTTPException) as excinfo:
            await extractor.generate_concept_graph(
                title="Lecture",
                executive_summary="Summary.",
                key_takeaways=[],
                chapters=[],
                transcript=[],
                language="English",
                api_key="test-key",
            )
    assert excinfo.value.status_code == 502
