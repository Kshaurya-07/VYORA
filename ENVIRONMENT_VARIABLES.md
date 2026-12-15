# VYORA AI — Environment Variables Specification

This document details every environment variable utilized across VYORA AI services.

---

## Backend API (Vercel serverless function, `api/index.py`)

| Variable | Required | Default | Scope | Purpose & Behavior |
| :--- | :--- | :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Yes** (in production) | `None` | **Secret** (Server-side) | Primary Google Gemini API key used for multimodal video ingestion, chapter generation, and Q&A inference. |
| `DATABASE_URL` | **Yes** | `None` | **Secret** (Server-side) | Postgres connection string (Supabase transaction pooler, port 6543, on Vercel). `POSTGRES_URL` is accepted as an alias. No SQLite fallback exists — Vercel functions have no persistent disk. |
| `GEMINI_MODEL` | No | `gemini-2.0-flash` | Public / Non-secret | Preferred default model for inference. If unavailable to the key, the dynamic model discovery service automatically falls back to compatible verified models (`gemini-2.0-flash`, `gemini-1.5-flash`, etc.). |
| `MODEL_CACHE_TTL_SECONDS` | No | `3600` (1 hour) | Non-secret | Duration to cache compatible Gemini models from the Google Model Listing API to avoid redundant requests on page load. |
| `PORT` | Local dev only | `8000` | Non-secret | TCP port for the local FastAPI Uvicorn server. Not used on Vercel (serverless). |
| `SUPABASE_SERVICE_ROLE_KEY` | No | `None` | **Secret** (Server-side) | Optional (step 3): when set, chunked-upload bytes for large media are stored as objects in a Supabase Storage bucket instead of Postgres `bytea`. When unset, chunk storage uses the existing Postgres credentials — no setup needed. Never expose to the frontend. |
| `SUPABASE_URL` | No | Derived from `POSTGRES_HOST` / `SUPABASE_PROJECT_REF` | Non-secret | Supabase project URL (`https://<project-ref>.supabase.co`) for the optional Storage backend above. Only needed if it cannot be derived. |
| `SUPABASE_STORAGE_BUCKET` | No | `vyora-uploads` | Non-secret | Private bucket for chunk objects; created automatically if missing (service-role key required). |
| `VYORA_STEP_FORWARD_MAX_BYTES` | No | `67108864` (64MiB) | Non-secret | Max bytes one stepped-processing invocation forwards to the Gemini Files API. |
| `VYORA_STEP_TIME_BUDGET_SECONDS` | No | `45` | Non-secret | Time budget for one forwarding step. |
| `VYORA_STEP_INVOCATION_BUDGET_SECONDS` | No | `240` | Non-secret | How long the background stepped driver keeps advancing steps in one invocation; job-status polling resumes the rest. |

---

## Frontend (Vercel)

| Variable | Required | Default | Scope | Purpose & Behavior |
| :--- | :--- | :--- | :--- | :--- |
| `VITE_API_URL` | No — leave unset on Vercel | Local `/api` proxy | Public / Client-side | The public base URL pointing to the deployed backend service. On Vercel the API is same-origin (`/api`), so this stays unset. **Never contains secret API keys.** |

---

## Security Invariants

1. **Client Isolation**: The `GEMINI_API_KEY` is **strictly server-side** and is never passed in client HTML or Vite public bundles (`VITE_GEMINI_API_KEY` is never used).
2. **Dynamic Fallbacks**: If `GEMINI_API_KEY` is missing in the environment, the application still boots cleanly into interactive demo mode and prompts the user in Settings rather than crashing.
3. **SSRF Restrictions**: Remote video downloads enforce a 500 MB hard limit (direct file uploads have no total-size limit — large files use the chunked upload, step 3) and reject all private, loopback, link-local, and cloud metadata (`169.254.169.254`) IP addresses.
