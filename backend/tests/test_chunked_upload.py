"""Chunked upload + stepped processing (step 3: unlimited-length media).

Covers: init with no total-size limit, chunk store/resume/idempotence,
per-chunk limit, completion validation + project creation, byte-exact
assembly across chunk boundaries, Range streaming from chunk storage,
the optional Supabase Storage backend (mocked transport), stepped
forwarding to the Gemini Files API resumable session (mocked transport,
bounded slices, offset query-sync on resume), lease exclusion,
extraction stage checkpoints, and the honest >2GB Gemini limit.
No network: Gemini/Supabase are httpx MockTransports / fakes.
"""
import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.services import chunked_upload_service as chunked
from app.services import pipeline_service as pipeline
from app.services.chunked_upload_service import CHUNK_SIZE_BYTES, read_range
from app.services.gemini_extractor import ExtractionStepPending

client = TestClient(app)

MP4_HEADER = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


def _media_bytes(total: int, seed: bytes = b"vyora") -> bytes:
    body = (seed * ((total // len(seed)) + 1))[:total]
    return MP4_HEADER + body[len(MP4_HEADER):]


def _init(filename: str, total: int, fingerprint=None):
    res = client.post(
        "/api/upload/chunked/init",
        json={"filename": filename, "total_size": total, "fingerprint": fingerprint},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _put(upload_id: str, index: int, data: bytes):
    return client.put(f"/api/upload/chunked/{upload_id}/chunks/{index}", content=data)


def _upload_all(filename: str, data: bytes, fingerprint=None):
    session = _init(filename, len(data), fingerprint)
    upload_id = session["upload_id"]
    for i in range(session["total_chunks"]):
        part = data[i * CHUNK_SIZE_BYTES:(i + 1) * CHUNK_SIZE_BYTES]
        res = _put(upload_id, i, part)
        assert res.status_code == 200, res.text
    return session


# ---------------------------------------------------------------------------
# Upload sessions / chunks
# ---------------------------------------------------------------------------

def test_init_has_no_total_size_limit():
    session = _init("huge-lecture.mp4", 10 * 1024 * 1024 * 1024)  # 10 GiB
    assert session["chunk_size"] == CHUNK_SIZE_BYTES
    assert session["total_chunks"] == (10 * 1024 * 1024 * 1024) // CHUNK_SIZE_BYTES
    assert session["received_chunks"] == []
    assert session["storage_backend"] == "postgres"  # no storage key in tests


def test_init_rejects_bad_extension_and_empty():
    res = client.post("/api/upload/chunked/init",
                      json={"filename": "notes.txt", "total_size": 100})
    assert res.status_code == 400
    res = client.post("/api/upload/chunked/init",
                      json={"filename": "a.mp4", "total_size": 0})
    assert res.status_code == 400


def test_chunk_store_resume_and_idempotent_resend():
    data = _media_bytes(CHUNK_SIZE_BYTES + 1000)
    session = _init("resume.mp4", len(data), fingerprint="resume.mp4:1:1")
    upload_id = session["upload_id"]
    assert session["total_chunks"] == 2

    res = _put(upload_id, 1, data[CHUNK_SIZE_BYTES:])  # out of order is fine
    assert res.status_code == 200
    assert res.json()["received_chunks"] == [1]

    # Re-init with the same fingerprint resumes the same session.
    again = _init("resume.mp4", len(data), fingerprint="resume.mp4:1:1")
    assert again["upload_id"] == upload_id
    assert again["resumed"] is True
    assert again["received_chunks"] == [1]
    assert again["received_bytes"] == 1000

    # Completing early is a clean 409 naming the missing chunk.
    res = client.post(f"/api/upload/chunked/{upload_id}/complete")
    assert res.status_code == 409
    assert "missing [0]" in res.json()["detail"]

    # Idempotent re-send of the same chunk, then finish.
    assert _put(upload_id, 1, data[CHUNK_SIZE_BYTES:]).status_code == 200
    assert _put(upload_id, 0, data[:CHUNK_SIZE_BYTES]).status_code == 200

    res = client.post(f"/api/upload/chunked/{upload_id}/complete")
    assert res.status_code == 200, res.text
    meta = res.json()
    assert meta["filename"] == "resume.mp4"
    assert meta["file_size_bytes"] == len(data)

    # Double-complete returns the same project.
    res2 = client.post(f"/api/upload/chunked/{upload_id}/complete")
    assert res2.json()["file_id"] == meta["file_id"]

    # Byte-exact assembly, including across the chunk boundary.
    assert read_range(upload_id, 0, len(data)) == data
    assert read_range(upload_id, CHUNK_SIZE_BYTES - 10, 20) == \
        data[CHUNK_SIZE_BYTES - 10:CHUNK_SIZE_BYTES + 10]


def test_chunk_size_validation():
    data = _media_bytes(5000)
    session = _init("small.mp4", len(data))
    upload_id = session["upload_id"]
    # Wrong exact size -> 400; over the per-chunk cap -> 413.
    assert _put(upload_id, 0, data[:100]).status_code == 400
    assert _put(upload_id, 0, b"x" * (CHUNK_SIZE_BYTES + 1)).status_code == 413
    assert _put(upload_id, 5, data).status_code == 400  # index out of range
    assert _put("nope", 0, data).status_code == 404


def test_complete_rejects_bad_container_header():
    data = b"not a real mp4 at all" + b"x" * 5000
    session = _upload_all("fake.mp4", data)
    res = client.post(f"/api/upload/chunked/{session['upload_id']}/complete")
    assert res.status_code == 400


def test_range_streaming_from_chunk_storage():
    data = _media_bytes(CHUNK_SIZE_BYTES + 5000, seed=b"stream")
    session = _upload_all("stream.mp4", data)
    meta = client.post(f"/api/upload/chunked/{session['upload_id']}/complete").json()
    file_id = meta["file_id"]

    res = client.get(f"/api/media/{file_id}",
                     headers={"Range": f"bytes={CHUNK_SIZE_BYTES - 5}-{CHUNK_SIZE_BYTES + 5}"})
    assert res.status_code == 206
    assert res.content == data[CHUNK_SIZE_BYTES - 5:CHUNK_SIZE_BYTES + 6]
    assert res.headers["content-range"] == \
        f"bytes {CHUNK_SIZE_BYTES - 5}-{CHUNK_SIZE_BYTES + 5}/{len(data)}"

    # Deleting the project removes its chunks too.
    assert client.delete(f"/api/projects/{file_id}").status_code == 200
    assert client.get(f"/api/upload/chunked/{session['upload_id']}").status_code == 404


def test_supabase_storage_backend_when_configured(monkeypatch):
    objects = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/storage/v1/bucket":
            return httpx.Response(200, json={"name": "vyora-uploads"})
        prefix = "/storage/v1/object/vyora-uploads/"
        assert path.startswith(prefix), path
        key = path[len(prefix):]
        if request.method == "POST":
            objects[key] = request.content
            return httpx.Response(200, json={"Key": key})
        if request.method == "GET":
            data = objects[key]
            range_header = request.headers.get("range", "")
            if range_header:
                start, end = range_header.replace("bytes=", "").split("-")
                return httpx.Response(206, content=data[int(start):int(end) + 1])
            return httpx.Response(200, content=data)
        return httpx.Response(200, json={})

    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-key")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(chunked, "_storage_transport", httpx.MockTransport(handler))

    data = _media_bytes(3000, seed=b"supa")
    session = _upload_all("supa.mp4", data)
    assert session["storage_backend"] == "supabase"
    assert len(objects) == 1  # bytes went to Storage, not Postgres

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT data FROM upload_chunks WHERE upload_id = %s",
            (session["upload_id"],),
        )
        assert cursor.fetchone()["data"] is None

    assert read_range(session["upload_id"], 10, 100) == data[10:110]
    res = client.post(f"/api/upload/chunked/{session['upload_id']}/complete")
    assert res.status_code == 200


# ---------------------------------------------------------------------------
# Stepped processing
# ---------------------------------------------------------------------------

class FakeGeminiFiles:
    """In-memory Gemini Files API resumable-upload endpoint."""

    def __init__(self):
        self.received = bytearray()
        self.offsets_seen = []
        self.started = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        command = request.headers.get("x-goog-upload-command", "")
        if command == "start":
            self.started += 1
            return httpx.Response(
                200, json={},
                headers={"x-goog-upload-url": "https://upload.example/session-1"},
            )
        if command == "query":
            return httpx.Response(
                200, json={},
                headers={
                    "x-goog-upload-status": "active",
                    "x-goog-upload-size-received": str(len(self.received)),
                },
            )
        offset = int(request.headers.get("x-goog-upload-offset", "0"))
        self.offsets_seen.append(offset)
        assert offset == len(self.received), (offset, len(self.received))
        self.received.extend(request.content)
        if "finalize" in command:
            return httpx.Response(
                200,
                json={"file": {"name": "files/fake123", "state": "PROCESSING"}},
                headers={"x-goog-upload-status": "final"},
            )
        return httpx.Response(
            200, json={}, headers={"x-goog-upload-status": "active"}
        )


def _make_stepped_job(project_id: str) -> str:
    state = pipeline.initial_step_state(project_id, "English")
    assert state is not None
    state["selected_model"] = "gemini-3.5-flash-lite"
    job_id = "stepjob" + project_id[:4]
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO processing_jobs
                (job_id, project_id, stage, progress_percent, message, step_state)
            VALUES (%s, %s, 'QUEUED', 5.0, 'queued', %s)
            ON CONFLICT (job_id) DO UPDATE SET step_state = EXCLUDED.step_state,
                stage = 'QUEUED', step_lease_until = NULL
            """,
            (job_id, project_id, json.dumps(state)),
        )
        conn.commit()
    return job_id


def _advance(job_id: str):
    return asyncio.run(pipeline.advance_stepped_job(job_id, api_key="test-key"))


def test_stepped_forwarding_bounded_and_resumable(monkeypatch):
    fake = FakeGeminiFiles()
    monkeypatch.setattr(pipeline, "_gemini_transport", httpx.MockTransport(fake.handler))
    # One 8MiB Gemini slice per step (Google resumable-upload
    # granularity; stored upload chunks stay 4MiB).
    slice_bytes = 8 * 1024 * 1024
    monkeypatch.setenv("VYORA_STEP_FORWARD_MAX_BYTES", str(slice_bytes))

    data = _media_bytes(2 * slice_bytes + 123, seed=b"step")
    session = _upload_all("step.mp4", data)
    meta = client.post(f"/api/upload/chunked/{session['upload_id']}/complete").json()
    job_id = _make_stepped_job(meta["file_id"])

    result = _advance(job_id)
    assert result["_advanced"] is True and result["_phase"] == "gemini_upload"
    assert len(fake.received) == slice_bytes
    # Internal state never leaks into the public status.
    assert "step_state" not in result and "step_lease_until" not in result

    # Simulate a lost offset write: rewind our DB offset; the next step
    # must query-sync with Gemini instead of re-sending chunk 0.
    state = pipeline._load_step_state(job_id)
    state["gemini_offset"] = 0
    pipeline._save_step_state(job_id, state)

    result = _advance(job_id)
    assert len(fake.received) == 2 * slice_bytes
    assert fake.offsets_seen == [0, slice_bytes]

    result = _advance(job_id)
    assert result["_phase"] == "gemini_wait"
    assert bytes(fake.received) == data  # byte-exact, in order
    state = pipeline._load_step_state(job_id)
    assert state["gemini_file_name"] == "files/fake123"


def test_stepped_lease_excludes_other_invocations(monkeypatch):
    fake = FakeGeminiFiles()
    monkeypatch.setattr(pipeline, "_gemini_transport", httpx.MockTransport(fake.handler))
    data = _media_bytes(2000)
    session = _upload_all("lease.mp4", data)
    meta = client.post(f"/api/upload/chunked/{session['upload_id']}/complete").json()
    job_id = _make_stepped_job(meta["file_id"])

    assert pipeline._claim_step(job_id) is True
    result = _advance(job_id)
    assert result["_advanced"] is False  # leased elsewhere: status only
    pipeline._release_step(job_id)
    result = _advance(job_id)
    assert result["_advanced"] is True
    assert result["_phase"] == "gemini_wait"


def test_stepped_job_over_gemini_limit_fails_clearly():
    # Upload accepted at any size; Gemini's 2GB/file cap is a clear
    # processing failure, not an upload rejection.
    session = _init("toobig.mp4", 3 * 1024 * 1024 * 1024)
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE upload_sessions SET status = 'complete', project_id = 'toobigproj1' "
            "WHERE upload_id = %s",
            (session["upload_id"],),
        )
        cursor.execute(
            """
            INSERT INTO projects (id, user_id, title, media_type, filename, file_path, status)
            VALUES ('toobigproj1', 'user', 'toobig.mp4', 'video', 'toobig.mp4', %s, 'QUEUED')
            ON CONFLICT (id) DO NOTHING
            """,
            (f"chunked://{session['upload_id']}",),
        )
        conn.commit()
    job_id = _make_stepped_job("toobigproj1")
    result = _advance(job_id)
    assert result["stage"] == "FAILED"
    assert "2GB" in result["error_message"]


def test_stepped_extract_checkpoints_and_completion(monkeypatch):
    data = _media_bytes(2000)
    session = _upload_all("extract.mp4", data)
    meta = client.post(f"/api/upload/chunked/{session['upload_id']}/complete").json()
    project_id = meta["file_id"]
    job_id = _make_stepped_job(project_id)

    # Jump straight to the extract phase with a Gemini reference.
    state = pipeline._load_step_state(job_id)
    state["phase"] = "extract"
    state["gemini_file_name"] = "files/fake123"
    pipeline._save_step_state(job_id, state)

    calls = []

    async def fake_extract(pid, **kwargs):
        checkpoints = kwargs["checkpoints"]
        calls.append(sorted(checkpoints.keys()))
        for key in ("overview", "chapters", "scenes"):
            if key not in checkpoints:
                kwargs["on_checkpoint"](key, {"stage": key})
                raise ExtractionStepPending("stage_budget")
        return SimpleNamespace(
            title="Extracted", overview="Ov", executive_summary="Ex",
            duration_seconds=60.0, duration_formatted="01:00",
            key_takeaways=[], action_items=[], sentiment_and_tone={},
            tldr_one_line="", tldr_short="", simple_summary="",
            summary_localized="", key_takeaways_localized=[],
            summary_language="English", chapters=[], transcript=[],
            visual_scenes=[], entities=[],
            selected_model="gemini-3.5-flash-lite",
            model_selection_mode="automatic",
        )

    monkeypatch.setattr(pipeline, "extract_media_knowledge", fake_extract)
    with patch(
        "app.services.preparation_service.prepare_project_features",
        new=AsyncMock(return_value={}),
    ):
        for _ in range(3):
            result = _advance(job_id)
            assert result["stage"] != "COMPLETED"
        result = _advance(job_id)

    assert result["stage"] == "COMPLETED"
    assert result["progress_percent"] == 100.0
    # Each step saw the previous stages' checkpoints (nothing regenerated).
    assert calls == [[], ["overview"], ["chapters", "overview"],
                     ["chapters", "overview", "scenes"]]
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT status, title FROM projects WHERE id = %s", (project_id,))
        row = cursor.fetchone()
        assert row["status"] == "COMPLETED" and row["title"] == "Extracted"


def test_polling_get_job_advances_stepped_job(monkeypatch):
    fake = FakeGeminiFiles()
    monkeypatch.setattr(pipeline, "_gemini_transport", httpx.MockTransport(fake.handler))
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    data = _media_bytes(2000)
    session = _upload_all("poll.mp4", data)
    meta = client.post(f"/api/upload/chunked/{session['upload_id']}/complete").json()
    job_id = _make_stepped_job(meta["file_id"])

    res = client.get(f"/api/jobs/{job_id}")
    assert res.status_code == 200
    body = res.json()
    assert body["stage"] == "SENDING_TO_AI"  # advanced, not failed as abandoned
    assert "step_state" not in body
    assert bytes(fake.received) == data


# ---------------------------------------------------------------------------
# Extraction stage checkpoints (real extractor, mocked Gemini client)
# ---------------------------------------------------------------------------

def test_extractor_stage_budget_checkpoints(monkeypatch):
    from app.services import gemini_extractor as extractor

    data = _media_bytes(2000)
    session = _upload_all("ckpt.mp4", data)
    meta = client.post(f"/api/upload/chunked/{session['upload_id']}/complete").json()
    project_id = meta["file_id"]
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE projects SET gemini_file_name = 'files/ckpt1' WHERE id = %s",
            (project_id,),
        )
        conn.commit()
    extractor.FILE_REF_REGISTRY.pop(project_id, None)

    stage_payloads = [
        {"title": "T", "duration_seconds": 60, "duration_formatted": "01:00",
         "overview": "Ov", "executive_summary": "Ex", "key_takeaways": [],
         "action_items": [], "sentiment_and_tone": {}},
        {"chapters": []},
        {"transcript": [], "visual_scenes": [], "entities": []},
    ]
    generate_calls = []

    class FakeFiles:
        def get(self, name):
            return SimpleNamespace(name=name, state="ACTIVE")

    class FakeModels:
        def generate_content(self, model, contents, config):
            payload = stage_payloads[len(generate_calls)]
            generate_calls.append(model)
            return SimpleNamespace(text=json.dumps(payload), candidates=[])

    class FakeClient:
        def __init__(self, **kwargs):
            self.files = FakeFiles()
            self.models = FakeModels()

    monkeypatch.setattr(extractor.genai, "Client", FakeClient)

    checkpoints = {}

    def on_checkpoint(key, payload):
        checkpoints[key] = payload

    async def run_once():
        return await extractor.extract_media_knowledge(
            project_id,
            api_key="test-key",
            selected_model_override="gemini-3.5-flash-lite",
            checkpoints=checkpoints,
            on_checkpoint=on_checkpoint,
            stage_budget=1,
            wait_for_active=False,
        )

    for expected_key in ("overview", "chapters"):
        with pytest.raises(ExtractionStepPending) as exc:
            asyncio.run(run_once())
        assert exc.value.reason == "stage_budget"
        assert expected_key in checkpoints

    result = asyncio.run(run_once())  # scenes stage + combine
    assert result.title == "T"
    assert len(generate_calls) == 3  # exactly one Gemini call per stage
