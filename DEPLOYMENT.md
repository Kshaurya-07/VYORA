# VYORA AI — Deployment Guide (Vercel-only)

The whole app runs on Vercel. Render is used nowhere.

Live site: https://vyora-6cis.vercel.app

---

## Project

- **Vercel project**: `vyora-6cis` (team `kumar-shaurya`)
- **Source**: GitHub repo `Kshaurya-07/Video-Media-Knowledge-Extractor`, branch `main` — pushes to `main` deploy automatically.
- **Frontend**: Vite + React, built from the repo root (`npm run build` → `dist/`).
- **API**: FastAPI as a Python serverless function — entrypoint `api/index.py`
  re-exports `backend/app/main.py:app`; `vercel.json` routes `/api/*` to it
  (max duration 300 s) and falls back to `/index.html` for the SPA.
- **Database**: Supabase Postgres via the transaction pooler
  (`POSTGRES_URL`, port 6543). The backend creates the tables itself on
  first run (`init_db()`), and seeds the demo project from
  `backend/data_cache/demo_presentation.json`.
- **AI**: Google Gemini. The backend reads `GEMINI_API_KEY` from the
  environment (Vercel dashboard). Users can also enter their own key in
  the app's Settings modal.

## Environment variables (Vercel dashboard, project `vyora-6cis`)

| Variable | Value / source |
|---|---|
| `GEMINI_API_KEY` | **Set manually in the Vercel dashboard** (Production). Never in the repo. |
| `GEMINI_MODEL` | `gemini-2.0-flash` (default in code; override here if needed) |
| `POSTGRES_URL` | Already set by the Supabase integration (pooler URL). The backend also accepts `DATABASE_URL`. |
| `VITE_API_URL` | Leave **unset** on Vercel — the frontend uses same-origin `/api`. (An old value pointing at Render must be removed.) |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, … | Already set by the Supabase integration; used for Storage (see `MIGRATION.md`). |

## Deploying

Push to `main`. Vercel builds the frontend and deploys the API function
automatically. Verify afterwards:

- `https://vyora-6cis.vercel.app/api/ready` → `{"status":"ready","database":"connected"}`
- `https://vyora-6cis.vercel.app/api/config` → `server_api_key_configured: true`
  (once `GEMINI_API_KEY` is set) and `configured_model: gemini-2.0-flash`
- `https://vyora-6cis.vercel.app/api/projects` → lists the demo project

## Local development

```bash
cd backend
pip install -r requirements.txt
export DATABASE_URL='postgresql://...'   # any local Postgres
uvicorn app.main:app --reload --port 8000
```

Frontend: `cd frontend && npm install && npm run dev` (uses `/api` proxy
to the local backend when `VITE_API_URL` is unset; set it to
`http://localhost:8000` for local dev if needed).

## Migration status

See `MIGRATION.md`. Phase 1 (Postgres DB port + FastAPI on Vercel) is done;
storage (direct-to-Supabase-Storage uploads) and the stepped pipeline for
long video jobs are next. Until those land, uploads above 4.5 MB and
minutes-long processing jobs will not work on the Vercel deployment —
those paths still need the rework described in `MIGRATION.md`.
