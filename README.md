# VYORA AI — Video and Media Knowledge Extractor

Turns long video and audio content into structured, searchable knowledge, with chapters, transcripts, and timestamped question answering.

Repository: VYORA (formerly Video-Media-Knowledge-Extractor)

Live site: https://vyora-6cis.vercel.app

Deployment: Vercel-only — see [MIGRATION.md](MIGRATION.md) for the current status.

## Table of Contents

- [Overview](#overview)
- [How to use](#how-to-use)
- [Screenshots](#screenshots)
- [Features](#features)
- [System Architecture](#system-architecture)
- [Project Structure](#project-structure)
- [Getting Started](#getting-started)
- [Environment Variables](#environment-variables)
- [API Reference](#api-reference)
- [Testing](#testing)
- [Security](#security)
- [Contributing](#contributing)
- [License](#license)
- [Author](#author)

## Overview

VYORA AI is a full-stack platform for analysing video and audio. Instead of treating video only as audio to transcribe, it combines visual scene analysis, audio transcripts, on-screen text, speaker sentiment, and structured entities into chapters, summaries, and a question-and-answer interface.

It is powered by Google Gemini, FastAPI, Three.js, and React, with a dual-engine media player, a 3D timeline view, and source-grounded Q&A with clickable timestamp references.

## How to use

1. Open the [live site](https://vyora-6cis.vercel.app) and import a YouTube lecture, a video or audio file, or a classroom recording. Long recordings upload in resumable chunks.
2. Wait for processing to finish. Chapters, the timestamped transcript, summaries, and key takeaways are prepared from the recording.
3. Open the workspace to ask questions with timestamp citations, and use the study tools that are prepared automatically — quiz, flashcards, exam note, exam questions, mind-map, and the interactive concept graph — with no separate Generate step.

## Screenshots

![VYORA AI landing page](screenshots/vyora_homepage.png)

![VYORA AI dashboard](screenshots/vyora_dashboard.png)

![VYORA AI workspace](screenshots/vyora_workspace.png)

## Features

### Video and speech analysis

- Ingests MP4, WebM, MOV, AVI, MP3, WAV, and remote video streams
- Long recordings upload in resumable chunks, so an interrupted upload can continue instead of starting over
- Visual analysis, including slide changes, presentations, on-screen code and diagrams, and OCR text
- Chapter segmentation with start and end timestamps and takeaways
- Named entity extraction for people, technologies, and organisations, and action-item extraction (task, assignee/speaker, context, and timestamp)

### Media playback and timestamps

- Local media playback with HTTP range streaming (`206 Partial Content`)
- Remote YouTube playback through the YouTube IFrame player, synchronised bidirectionally via `postMessage`
- Clickable `[MM:SS]` timestamp references that seek to the relevant moment in the video

### Question answering

- A question-and-answer interface grounded in the video's transcripts, visual descriptions, and OCR content
- Answers include timestamp citations, so claims can be checked against the source material

### Quiz generation

A multiple-choice revision quiz is prepared automatically for every processed recording — no separate Generate step.
Each question has four options, one correct answer, a short
explanation, and a timestamp citation that seeks the player to the
moment the answer is discussed. One quiz is stored per project;
regenerating replaces it. Available in the workspace under the Quiz tab.

### Study and revision

- TL;DR and simple-words summaries, plus summaries in 14 languages (workspace language picker)
- Key takeaways with timestamps and priority, and a revision checklist
- Exam notes, exam questions, and an Exam Mode for focused revision
- A Doubt button to ask a follow-up question about any part of a processed video
- Flashcards generated from a processed project
- An audio summary that reads the summary aloud
- Cross-video search across all projects (titles, summaries, takeaways, and chapters)
- A mind-map view linking a project's chapters and concepts
- An interactive concept graph: selecting a concept node shows its detail, chapter, and a timestamp jump into the recording
- Quiz, flashcards, exam note, exam questions, mind-map, and concept graph are prepared automatically once processing finishes, ready when the workspace opens
- Export chooser: pick sections and export as Markdown, JSON, or image

### 3D interface

Four Three.js visualisers support the workspace and library views:

| Component | Role |
| --- | --- |
| VyoraIntelligenceOrbit | Icosahedron core with gimbal rings and a starfield particle swarm |
| SpatialTimeline3D | Curved 3D timeline with chapter nodes, hover tooltips, and click-to-seek |
| ProcessingCore3D | Visualiser that changes with each pipeline extraction stage |
| KnowledgeMap3D | Radial topology linking projects to chapter and concept nodes |

### Model handling

- Dynamic model discovery from the Google API, listing the models accessible to the configured API key
- The preferred model is configurable with `GEMINI_MODEL` and defaults to `gemini-3.5-flash-lite`; if the listing API is unreachable, the service falls back through a curated order (`gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-3.1-flash-lite`)
- Retired models (`gemini-2.0-flash`, `gemini-2.5-flash`, `gemini-1.5-flash` and earlier) are filtered out of discovery, so failover never picks a model Google has retired
- Retry handling with exponential backoff for rate limits (HTTP 429) and upstream disruptions (HTTP 503)
- A model-discovery cache with a configurable TTL and manual invalidation

### Background pipeline

- Asynchronous processing, decoupled from HTTP request timeouts
- Job stages: `QUEUED`, `UPLOADING`, `EXTRACTING_AUDIO`, `TRANSCRIBING`, `IDENTIFYING_CHAPTERS`, `FINALIZING`, and `COMPLETED`
- Postgres-backed job persistence (Supabase), designed to survive server restarts

## System Architecture

The system has four main parts:

- **Frontend:** React with Vite and Three.js visualisations, including landing, dashboard, import, workspace, and library views
- **Backend:** FastAPI with REST endpoints, SSRF validation, a background job engine, range streaming, and model discovery
- **Storage:** Postgres (Supabase) for projects, jobs, notes, and bookmarks, plus a local disk cache for uploads (moving to Supabase Storage)
- **Google GenAI:** Gemini models and the Gemini Files API for multimodal analysis

## Project Structure

```text
VYORA-AI/
├── .env.example
├── .gitignore
├── .node-version
├── DEPLOYMENT.md
├── ENVIRONMENT_VARIABLES.md
├── LICENSE
├── MIGRATION.md
├── README.md
├── api/
│   ├── index.py
│   └── requirements.txt
├── backend/
│   ├── .env.example
│   ├── app/
│   │   ├── config.py
│   │   ├── database.py
│   │   ├── main.py
│   │   ├── models/
│   │   │   └── schemas.py
│   │   └── services/
│   │       ├── diagnostic_logger.py
│   │       ├── flashcard_service.py
│   │       ├── gemini_extractor.py
│   │       ├── media_service.py
│   │       ├── model_discovery_service.py
│   │       ├── pipeline_service.py
│   │       ├── qa_service.py
│   │       ├── quiz_service.py
│   │       └── url_ingestion_service.py
│   ├── data_cache/
│   │   └── demo_presentation.json
│   ├── generate_demo_media.py
│   ├── migrations/
│   │   └── 001_initial_schema.sql
│   ├── requirements.txt
│   ├── run.py
│   ├── samples/
│   │   ├── big_buck_bunny.mp4
│   │   └── demo_presentation.wav
│   ├── tests/
│   │   ├── __init__.py
│   │   ├── conftest.py
│   │   ├── test_api_endpoints.py
│   │   ├── test_batch1_localize.py
│   │   ├── test_cross_video_search.py
│   │   ├── test_doubt.py
│   │   ├── test_e2e_video_pipeline.py
│   │   ├── test_exam_note.py
│   │   ├── test_exam_note_images.py
│   │   ├── test_exam_questions.py
│   │   ├── test_failure_recovery_scenarios.py
│   │   ├── test_flashcards.py
│   │   ├── test_gemini_upload.py
│   │   ├── test_json_repair.py
│   │   ├── test_media_formats.py
│   │   ├── test_mindmap.py
│   │   ├── test_model_discovery.py
│   │   ├── test_quiz_service.py
│   │   ├── test_schema_compatibility.py
│   │   └── test_url_ingestion.py
│   └── uploads/
├── build.py
├── frontend/
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── postcss.config.js
│   ├── tailwind.config.js
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── src/
│       ├── App.tsx
│       ├── index.css
│       ├── main.tsx
│       ├── vite-env.d.ts
│       ├── components/
│       │   ├── 3d/
│       │   │   ├── KnowledgeMap3D.tsx
│       │   │   ├── ProcessingCore3D.tsx
│       │   │   ├── SpatialTimeline3D.tsx
│       │   │   └── VyoraIntelligenceOrbit.tsx
│       │   ├── pages/
│       │   │   ├── AuthPage.tsx
│       │   │   ├── DashboardPage.tsx
│       │   │   ├── ImportPage.tsx
│       │   │   ├── LandingPage.tsx
│       │   │   ├── LibraryPage.tsx
│       │   │   └── WorkspacePage.tsx
│       │   ├── AudioPlayer.tsx
│       │   ├── ChapterDetailModal.tsx
│       │   ├── DoubtButton.tsx
│       │   ├── ExamMode.tsx
│       │   ├── ExportModal.tsx
│       │   ├── Flashcards.tsx
│       │   ├── LanguagePicker.tsx
│       │   ├── LatencyChart.tsx
│       │   ├── MindMap.tsx
│       │   ├── ModelStatusModal.tsx
│       │   ├── QuizPanel.tsx
│       │   ├── ScrollParticlePhases.tsx
│       │   ├── SettingsModal.tsx
│       │   └── VideoPlayer.tsx
│       └── lib/
│           ├── api.ts
│           └── types.ts
├── package.json
├── pyproject.toml
├── requirements.txt
├── screenshots/
│   ├── vyora_homepage.png
│   ├── vyora_dashboard.png
│   └── vyora_workspace.png
├── server.py
└── vercel.json
```

## Getting Started

### Prerequisites

- Python 3.10 or higher (Python 3.12 verified)
- Node.js 20 or higher (20.18.0 pinned in `.node-version`), and npm
- A Google Gemini API key

### Backend setup

```bash
git clone https://github.com/Kshaurya-07/VYORA.git Vyora-AI
cd Vyora-AI/backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

On Windows PowerShell, activate the virtual environment with `.\.venv\Scripts\Activate.ps1` instead of the `source` command above.

Edit `.env` and add your `GEMINI_API_KEY` before starting the server.

Once the backend is running, interactive API documentation is available at http://127.0.0.1:8000/docs.

### Frontend setup

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173 in your browser.

## Environment Variables

For full specifications, see `ENVIRONMENT_VARIABLES.md` in the repository.

### Backend

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `GEMINI_API_KEY` | Yes | — | Google Gemini API key for extraction and Q&A |
| `DATABASE_URL` | Yes | — | Postgres connection string (local dev; on Vercel the backend connects via the individual `POSTGRES_POOLER_HOST` / `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DATABASE` vars instead, so a special character in the password cannot break DSN parsing) |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Preferred Gemini model, with curated fallback (`gemini-3.5-flash`, `gemini-3.1-flash-lite`) if the listing API is unreachable |
| `MODEL_CACHE_TTL_SECONDS` | No | `3600` | Model discovery cache TTL in seconds |
| `PORT` | No | `8000` | Local HTTP port for the backend server |

### Frontend

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `VITE_API_URL` | No | `http://localhost:8000` | Base URL of the backend API service; leave unset on Vercel (same-origin `/api`) |

## API Reference

### System and diagnostics

- `GET /health` or `GET /api/health` — Backend status, database connection, and uptime
- `GET /ready` or `GET /api/ready` — Readiness check; verifies the Postgres database with `SELECT 1`
- `GET /api/system/model-status` — Active model, discovery roster, and key health status
- `GET /api/system/gemini-live-check` — Dry-run check against the Google GenAI API
- `GET /api/config` — Configured model, provider, and API key status
- `POST /api/system/model-cache/refresh` — Refresh the model discovery cache
- `POST /api/verify-key` — Validate an API key provided in the request body

### Ingestion and jobs

- `POST /api/upload` — Upload a local video or audio file, with validation and duration inspection
- `POST /api/ingest/url` — Ingest a public YouTube URL or direct video stream, with SSRF validation
- `POST /api/process/start` — Start an asynchronous extraction job
- `GET /api/jobs/{job_id}` — Poll job status, stage, progress, and diagnostic messages

### Extraction and analysis

- `POST /api/extract/{file_id}` — Run extraction for an uploaded file and return chapters, transcript, and analysis
- `GET /api/analysis/{file_id}` — Retrieve the cached extraction result for a media file

### Knowledge and analytics

- `GET /api/projects` — List media projects
- `GET /api/projects/{project_id}` — Retrieve a project's metadata, chapters, OCR, and analysis
- `DELETE /api/projects/{project_id}` — Delete a project, its database records (cascaded), and its uploaded file
- `GET /api/projects/{project_id}/search` — Search transcript text (`text LIKE ?` on transcript segments)
- `GET /api/projects/search` — Cross-video search across all projects (titles, summaries, takeaways, chapters)
- `POST /api/chat` — Question answering against a processed project
- `POST /api/projects/{project_id}/localize` — Summary in one of 14 languages; body `{ "language": "hi" }`
- `POST /api/projects/{project_id}/exam-note` — Exam notes for a processed project
- `POST /api/projects/{project_id}/exam-questions` — Exam questions for a processed project
- `POST /api/projects/{project_id}/mindmap` — Mind-map of a project's chapters and concepts
- `POST /api/projects/{project_id}/doubt` — Ask a follow-up question about part of a processed video
- `POST /api/projects/{project_id}/flashcards` — Generate flashcards for a processed project
- `GET /api/projects/{project_id}/flashcards` — Retrieve the stored flashcards for a project
- `POST /api/projects/{project_id}/quiz` — Generate (or regenerate) a revision quiz for a processed project; body `{ "num_questions": 8 }` (3–15, default 8)
- `GET /api/projects/{project_id}/quiz` — Retrieve the stored quiz for a project (404 if none generated yet)
- `GET /api/knowledge-graph` — Knowledge map connecting projects and tags

### Streaming, notes, and bookmarks

- `GET /api/media/{file_id}` — Stream video or audio with HTTP range support
- `GET /api/projects/{id}/notes` and `POST /api/projects/{id}/notes` — Timestamped notes
- `DELETE /api/notes/{note_id}` — Delete a note
- `GET /api/projects/{id}/bookmarks` and `POST /api/projects/{id}/bookmarks` — Timestamped bookmarks
- `DELETE /api/bookmarks/{bookmark_id}` — Delete a bookmark

### Samples

- `GET /api/samples` — List the bundled demo media files
- `GET /api/samples/{filename}` — Serve a bundled sample file for the demo player

## Testing

The backend test suite comprises 134 test functions across 18 modules, covering API endpoints, Gemini uploads, model discovery, URL ingestion, failure recovery, end-to-end pipeline behaviour, media formats, schema compatibility, JSON repair, quiz generation, and the Batch 1–3 study features (localisation, exam notes, exam questions, doubt, flashcards, mind-map, cross-video search).

| Test module | Coverage |
| --- | --- |
| `test_api_endpoints.py` | Health probes, project CRUD, notes, bookmarks, and upload validation |
| `test_batch1_localize.py` | Localised summaries, TL;DR, and simple-words summaries |
| `test_cross_video_search.py` | Search across all projects |
| `test_doubt.py` | Doubt button follow-up explanations |
| `test_e2e_video_pipeline.py` | End-to-end ingestion, background processing, and output schemas |
| `test_exam_note.py` | Exam note generation |
| `test_exam_note_images.py` | Exam-note image handling |
| `test_exam_questions.py` | Exam question generation |
| `test_failure_recovery_scenarios.py` | Recovery from corrupt files, 503 errors, and interrupted jobs |
| `test_flashcards.py` | Flashcard generation |
| `test_gemini_upload.py` | Gemini file uploads, timeout handling, and model fallback |
| `test_json_repair.py` | Resilience to truncated or malformed JSON from model responses |
| `test_media_formats.py` | MIME detection, magic-byte validation, and range streaming |
| `test_mindmap.py` | Mind-map generation |
| `test_model_discovery.py` | Model rating, discovery logic, and TTL cache invalidation |
| `test_quiz_service.py` | Quiz generation and storage |
| `test_schema_compatibility.py` | Pydantic serialisation, migration integrity, and backward compatibility |
| `test_url_ingestion.py` | YouTube URL parsing, parameter scrubbing, and SSRF loopback rejection |

```bash
python -m pytest backend/tests -v
npm --prefix frontend run build
```

## Security

1. The Gemini API key is kept server-side and is not injected into client bundles.
2. Remote URLs undergo DNS pre-flight checks, blocking loopback addresses (`127.0.0.1`, `::1`), private subnets, and cloud metadata endpoints (`169.254.169.254`).
3. Remote downloads enforce a 500 MB streaming limit.
4. Uploaded media is checked by MIME type and file headers.
5. Row Level Security is enabled on all 12 database tables with no public policies, so the public Supabase (PostgREST) surface cannot read or write any row; the frontend talks only to the FastAPI backend, which connects as the table owner and is unaffected.

## Contributing

Issues, suggestions, and pull requests are welcome. Please keep API keys and other secrets out of pull requests and test fixtures.

## License

This project is licensed under the MIT License. See the LICENSE file in the repository for details.

## Author

Kumar Shaurya — https://github.com/Kshaurya-07
