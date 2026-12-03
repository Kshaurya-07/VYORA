# VYORA AI — Migration to Vercel-only

Goal: the whole app runs on Vercel. **Render is used nowhere** — no Render
service, no Render URLs, no Render waiting UI.

Live site: https://vyora-6cis.vercel.app (Vercel project `vyora-6cis`)

## Architecture (target)

| Piece | Where | Notes |
|---|---|---|
| Frontend | Vercel project `vyora-6cis` (Vite) | Builds from repo root (`npm run build` → `dist/`) |
| API | Same project, Python serverless function `api/index.py` | FastAPI app re-exported; `/api/*` rewrites to it |
| Database | Supabase Postgres (transaction pooler, port 6543) | `DATABASE_URL` / `POSTGRES_URL` env var; same 11 tables as before |
| Media files | Supabase Storage | Browser uploads direct to Storage (phase 2) |
| Long jobs | Stepped processing, driven by frontend polling | One step per short invocation (phase 4) |
| AI | Google Gemini (`GEMINI_API_KEY` in Vercel env vars) | Server key; users can also bring their own key in Settings |

The frontend uses a relative `/api` base on Vercel (`VITE_API_URL` unset),
so there is no baked-in backend URL and no CORS surface.

## Status

**LIVE (2026-12-03):** the Vercel backend is up — `GET /api/ready` returns
`{"status":"ready","database":"connected"}`, `/api/config` shows
`server_api_key_configured: true`, and `/api/projects` returns the seeded
demo project. The frontend uses same-origin `/api` (`VITE_API_URL` cleared),
so no traffic goes to Render any more.

### Phase 1 — DONE (2026-12-02): DB port + FastAPI on Vercel

- `backend/app/database.py` ported from sqlite3 to psycopg2 + Supabase
  Postgres (same 11 tables: projects, processing_jobs, chapters,
  transcript_segments, visual_scenes, entities, summaries, notes,
  bookmarks, chat_messages, quizzes; demo seed from
  `backend/data_cache/demo_presentation.json` kept).
- All raw SQL ported: `?` → `%s`, `AUTOINCREMENT` → `BIGSERIAL`,
  `INSERT OR REPLACE` → `INSERT ... ON CONFLICT DO UPDATE`, PRAGMAs dropped.
- `api/index.py` entrypoint + `vercel.json` (`maxDuration: 300`,
  `/api/*` → function, SPA fallback to `/index.html`).
- Uploads directory repointed to `/tmp` when `VERCEL=1` (read-only
  filesystem otherwise); `requirements.txt` gains `psycopg2-binary`.
- Render cold-start / waiting UI removed from the frontend; docs updated.
- Verified locally against a real PostgreSQL 16 (pgserver):
  **pytest 77 passed, 3 failed** — the 3 failures are the known
  pre-existing missing-sample-media failures (same as the SQLite baseline);
  frontend `tsc --noEmit` clean. Live uvicorn run against Postgres:
  `/api/ready` → ready/connected, `/api/config` → gemini-2.0-flash,
  `server_api_key_configured: false` (no key on this machine),
  `/api/projects` → demo project with 4 chapters / 8 transcript segments,
  `GET .../quiz` → 404 no quiz yet, `POST .../quiz` → 401 key required.
- **Not yet verified live on Vercel** — needs a push to `main` (Vercel
  auto-deploys), then a live check of the same endpoints.

### Phase 2 — TODO: storage

- Browser uploads direct to Supabase Storage (a 4.5 MB function body cap
  makes uploads through the function impossible for large files).
- Backend stores only the storage path; playback becomes a signed-URL
  redirect (reusing the existing 307 pattern). Samples + demo seed move
  to Storage. `range_stream` and disk cleanup go away.

### Phase 3 — TODO: job state to DB-only

- Drop the in-memory `ACTIVE_JOBS` dict reads, `FILE_REF_REGISTRY`, and
  lifespan `recover_all_stale_jobs` (wrong under multi-instance
  serverless). DB heartbeat/lease column for stale detection.

### Phase 4 — TODO: split the pipeline into steps

- `process_media_background_job` (minutes long) becomes idempotent steps,
  each < 300 s, with state in Postgres; the frontend already polls
  `GET /api/jobs/{id}` every 2.5 s and renders stage/progress, so the UX
  stays the same. `POST /api/extract` (synchronous full pipeline) must be
  rewired to the job flow. Vercel Queues is a phase-2 trigger option only —
  its consumers are still 300 s functions, so it does not buy longer
  execution.

### Phase 5 — TODO: cutover

- Push → Vercel auto-deploy → live end-to-end test (upload → process →
  chat → quiz → playback) → then delete `render.yaml` and
  `test_live_render_integration.py` via the GitHub web UI (they cannot be
  deleted via snapshot push) → then delete the Render service.

## Environment variables (Vercel project `vyora-6cis`)

| Variable | Status |
|---|---|
| `GEMINI_API_KEY` | **MANUAL STEP — not set.** Enter the Gemini server key in the Vercel dashboard (Production). The backend reads it from env only; it is never in the repo. |
| `GEMINI_MODEL` | `gemini-2.0-flash` (set in code default; override in Vercel if needed) |
| `POSTGRES_URL` | Already set (Supabase pooler, via the Supabase integration). The backend also accepts `DATABASE_URL`. |
| `VITE_API_URL` | Was set to the Render backend; **remove it** once the API is live on Vercel so the frontend uses same-origin `/api`. |
| Supabase vars (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, …) | Already set (18 vars via the integration); needed for Storage in phase 2. |

## Hobby-plan limits that shaped this design

- Function max duration 300 s (default and max); memory 2 GB / 1 vCPU.
- Request body 4.5 MB (uploads must go direct to Storage).
- Filesystem read-only except `/tmp` (500 MB, per-invocation).
- Python bundle 500 MB; no ffmpeg in the runtime (VYORA needs none —
  whole files go to the Gemini Files API).
- Supabase Free: 500 MB DB, 1 GB storage, projects pause after 7 days idle.

## Local development

```bash
cd backend
pip install -r requirements.txt
# DATABASE_URL must point at a Postgres database. The test suite starts a
# local pgserver instance automatically when DATABASE_URL is unset.
# For the server: export DATABASE_URL='postgresql://...' first.
uvicorn app.main:app --reload --port 8000
```

Tests: `pytest` from `backend/` (uses pgserver automatically; 77 passed,
3 pre-existing failures for missing sample media files).
