import os
import json
import psycopg2
from psycopg2.extras import RealDictCursor
from pathlib import Path
from typing import Optional, List, Dict, Any
from contextlib import contextmanager
from app.config import BASE_DIR


def _get_dsn() -> str:
    """Postgres connection string, from the environment only.

    On Vercel this is the Supabase transaction pooler URL (POSTGRES_URL,
    port 6543). Locally, set DATABASE_URL to a Postgres DSN (e.g. the
    pgserver instance used by the test suite). There is intentionally no
    SQLite fallback: Vercel functions have no persistent disk, so a local
    database file cannot survive between invocations.
    """
    dsn = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not dsn:
        raise RuntimeError(
            "DATABASE_URL (or POSTGRES_URL) is not set. "
            "Set it to the Supabase Postgres connection string."
        )
    return dsn


def _get_conn_kwargs() -> Optional[dict]:
    """Keyword-argument connection params, from the individual POSTGRES_* vars.

    Preferred on Vercel: passing the password as a keyword argument avoids
    URI-parsing the Supabase connection URL, whose password may contain
    characters (e.g. '?', '&', '#') that break psycopg2's DSN parser
    ("invalid URI query parameter"). Uses the Supabase transaction pooler
    (port 6543, IPv4) because the direct host resolves to an IPv6 address
    that Vercel functions cannot reach ("Cannot assign requested address").
    The pooler username is ``postgres.<project-ref>``. Falls back to the
    direct host (port 5432) when no pooler host is configured.
    POSTGRES_PORT overrides the port (used by the local test suite).
    """
    password = os.environ.get("POSTGRES_PASSWORD")
    dbname = os.environ.get("POSTGRES_DATABASE")
    user = os.environ.get("POSTGRES_USER")
    if not (password and dbname and user):
        return None
    pooler_host = os.environ.get("POSTGRES_POOLER_HOST")
    if pooler_host:
        ref = os.environ.get("SUPABASE_PROJECT_REF")
        if not ref:
            # Derive the ref from the direct host: db.<ref>.supabase.co
            direct = os.environ.get("POSTGRES_HOST", "")
            parts = direct.split(".")
            ref = parts[1] if len(parts) > 2 and parts[0] == "db" else ""
        pooler_user = f"{user}.{ref}" if ref and "." not in user else user
        try:
            port = int(os.environ.get("POSTGRES_PORT", "6543"))
        except ValueError:
            port = 6543
        return {
            "host": pooler_host,
            "port": port,
            "dbname": dbname,
            "user": pooler_user,
            "password": password,
        }
    host = os.environ.get("POSTGRES_HOST")
    if host:
        try:
            port = int(os.environ.get("POSTGRES_PORT", "5432"))
        except ValueError:
            port = 5432
        return {
            "host": host,
            "port": port,
            "dbname": dbname,
            "user": user,
            "password": password,
        }
    return None


@contextmanager
def get_db():
    kwargs = _get_conn_kwargs()
    if kwargs is not None:
        conn = psycopg2.connect(
            connect_timeout=15, cursor_factory=RealDictCursor, **kwargs
        )
    else:
        conn = psycopg2.connect(_get_dsn(), connect_timeout=15, cursor_factory=RealDictCursor)
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def init_db():
    with get_db() as conn:
        cursor = conn.cursor()

        # 1. Projects Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            media_type TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_path TEXT NOT NULL,
            source_url TEXT,
            duration_seconds REAL DEFAULT 0,
            duration_formatted TEXT DEFAULT '00:00',
            status TEXT DEFAULT 'COMPLETED', -- 'QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED'
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # 2. Processing Jobs Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS processing_jobs (
            job_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            stage TEXT NOT NULL, -- 'QUEUED', 'UPLOADING', 'EXTRACTING_AUDIO', 'TRANSCRIBING', 'IDENTIFYING_CHAPTERS', 'INDEXING', 'FINALIZING', 'COMPLETED', 'FAILED'
            progress_percent REAL DEFAULT 0,
            message TEXT,
            error_message TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 3. Chapters Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS chapters (
            id BIGSERIAL PRIMARY KEY,
            project_id TEXT NOT NULL,
            start_time REAL NOT NULL,
            start_time_formatted TEXT NOT NULL,
            end_time REAL NOT NULL,
            end_time_formatted TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT,
            key_moments TEXT, -- JSON string
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 4. Transcript Segments Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS transcript_segments (
            id BIGSERIAL PRIMARY KEY,
            project_id TEXT NOT NULL,
            start_time REAL NOT NULL,
            start_time_formatted TEXT NOT NULL,
            end_time REAL NOT NULL,
            end_time_formatted TEXT NOT NULL,
            speaker TEXT,
            text TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 5. Visual Scenes Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS visual_scenes (
            id BIGSERIAL PRIMARY KEY,
            project_id TEXT NOT NULL,
            start_time REAL NOT NULL,
            start_time_formatted TEXT NOT NULL,
            end_time REAL NOT NULL,
            end_time_formatted TEXT NOT NULL,
            description TEXT NOT NULL,
            visual_elements TEXT, -- JSON string
            detected_text TEXT, -- JSON string
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 6. Entities Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS entities (
            id BIGSERIAL PRIMARY KEY,
            project_id TEXT NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT,
            mentions_count INTEGER DEFAULT 1,
            timestamps TEXT, -- JSON string
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 7. Summaries Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS summaries (
            project_id TEXT PRIMARY KEY,
            overview TEXT NOT NULL,
            executive_summary TEXT NOT NULL,
            key_takeaways TEXT, -- JSON string
            action_items TEXT, -- JSON string
            sentiment_and_tone TEXT, -- JSON string
            tldr_one_line TEXT,
            tldr_short TEXT,
            simple_summary TEXT,
            summary_localized TEXT,
            key_takeaways_localized TEXT, -- JSON string
            summary_language TEXT DEFAULT 'English',
            exam_note TEXT, -- JSON string of the generated ExamNote
            exam_note_language TEXT,
            exam_questions TEXT, -- JSON string of the generated ExamQuestion list
            exam_questions_language TEXT,
            mindmap TEXT, -- JSON string of the generated MindMap tree
            mindmap_language TEXT,
            concept_graph TEXT, -- JSON string of the generated ConceptGraph
            concept_graph_language TEXT,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 8. User Notes Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS notes (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            timestamp_seconds REAL,
            timestamp_formatted TEXT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 9. Bookmarks Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS bookmarks (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            timestamp_seconds REAL NOT NULL,
            timestamp_formatted TEXT NOT NULL,
            label TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 10. Chat Messages Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            citations TEXT, -- JSON string
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 11. Quizzes Table (one quiz per project; regenerating overwrites)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS quizzes (
            project_id TEXT PRIMARY KEY,
            questions TEXT NOT NULL, -- JSON string of QuizQuestion list
            question_count INTEGER NOT NULL,
            model TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 12. Flashcards Table (Batch 2 feature 3: KEYS -> FLASHCARD).
        # One row per card, made from a key takeaway; deleting a card
        # removes just that row. Cards are listed newest first.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS flashcards (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            front TEXT NOT NULL,
            back TEXT NOT NULL,
            source_timestamp_seconds REAL,
            source_text TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 13. Feature Preparations Table (auto-preparation, step 2).
        # One row per (project, feature): quiz / flashcards / exam_note /
        # exam_questions / mindmap / concept_graph are pre-generated after
        # processing (and backfilled on project open) so no feature needs
        # a Generate click.
        # This table only tracks generation state (pending/running/ready/
        # failed + attempts) for resumability across serverless
        # invocations; the generated content itself lives in the existing
        # quizzes / flashcards / summaries storage.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS feature_preparations (
            project_id TEXT NOT NULL,
            feature TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'running', 'ready', 'failed'
            attempts INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (project_id, feature),
            FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
        """)

        # 14. Chunked Upload Sessions Table (unlimited-length media, step 3).
        # A large file arrives as <=4MiB chunks (Vercel's ~4.5MB function
        # body limit) across many requests. The session row is the durable
        # upload state: filename, total size, chunk geometry, which storage
        # backend holds the bytes, and the project created on completion.
        # There is deliberately NO total-size limit here.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS upload_sessions (
            upload_id TEXT PRIMARY KEY,
            fingerprint TEXT,
            filename TEXT NOT NULL,
            media_type TEXT NOT NULL,
            total_size BIGINT NOT NULL,
            chunk_size BIGINT NOT NULL,
            total_chunks BIGINT NOT NULL,
            storage_backend TEXT NOT NULL DEFAULT 'postgres', -- 'postgres' | 'supabase'
            status TEXT NOT NULL DEFAULT 'uploading', -- 'uploading', 'complete', 'failed'
            project_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)

        # 15. Upload Chunks Table. One row per received chunk: this is the
        # resume map (which indices the server already holds). `data` holds
        # the bytes only for the Postgres backend; for the optional Supabase
        # Storage backend the bytes live in a storage bucket and data is
        # NULL. Rows are kept after completion so the assembled media can be
        # streamed back with Range requests and forwarded to Gemini without
        # ever materialising the whole file on the ephemeral function disk.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS upload_chunks (
            upload_id TEXT NOT NULL,
            chunk_index BIGINT NOT NULL,
            size BIGINT NOT NULL,
            data BYTEA,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (upload_id, chunk_index),
            FOREIGN KEY (upload_id) REFERENCES upload_sessions(upload_id) ON DELETE CASCADE
        )
        """)

        # Indexes for fast querying
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_transcripts_pid ON transcript_segments(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_chapters_pid ON chapters(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_notes_pid ON notes(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_bookmarks_pid ON bookmarks(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_chat_pid ON chat_messages(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_quizzes_pid ON quizzes(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_flashcards_pid ON flashcards(project_id)")

        # Enable Row Level Security on all VYORA tables. The backend
        # connects as the postgres table owner (Supabase pooler user
        # postgres.<project-ref>), and RLS does not apply to the table
        # owner, so backend reads/writes are unaffected. With RLS on
        # and NO policies, the public PostgREST anon/authenticated
        # surface — which nothing in VYORA uses (frontend talks only
        # to this FastAPI backend) — can no longer read or write any
        # row. This closes the Supabase Advisors "RLS Disabled in
        # Public" (CRITICAL) warnings. Do NOT add permissive policies
        # (e.g. USING true) — that would leave the hole open.
        # ALTER TABLE ... ENABLE ROW LEVEL SECURITY is idempotent.
        for _table in (
            "projects",
            "processing_jobs",
            "chapters",
            "transcript_segments",
            "visual_scenes",
            "entities",
            "summaries",
            "notes",
            "bookmarks",
            "chat_messages",
            "quizzes",
            "flashcards",
            "feature_preparations",
            "upload_sessions",
            "upload_chunks",
        ):
            cursor.execute(f"ALTER TABLE {_table} ENABLE ROW LEVEL SECURITY")

        # Ensure schema migrations for model discovery & selection metadata
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'processing_jobs'"
        )
        job_cols = [row["column_name"] for row in cursor.fetchall()]
        if "selected_model" not in job_cols:
            cursor.execute("ALTER TABLE processing_jobs ADD COLUMN selected_model TEXT")
        if "model_selection_mode" not in job_cols:
            cursor.execute("ALTER TABLE processing_jobs ADD COLUMN model_selection_mode TEXT")
        if "fallback_history" not in job_cols:
            cursor.execute("ALTER TABLE processing_jobs ADD COLUMN fallback_history TEXT")
        if "correlation_id" not in job_cols:
            cursor.execute("ALTER TABLE processing_jobs ADD COLUMN correlation_id TEXT")
        # Stepped processing (step 3): JSON state for chunked-media jobs
        # (Gemini resumable-upload offset, extraction stage checkpoints)
        # plus a lease so exactly one invocation advances the job at a
        # time and a later invocation can resume after a kill/restart.
        # step_state is internal only — never returned by the jobs API
        # (it holds the Gemini resumable-upload session URL).
        if "step_state" not in job_cols:
            cursor.execute("ALTER TABLE processing_jobs ADD COLUMN step_state TEXT")
        if "step_lease_until" not in job_cols:
            cursor.execute("ALTER TABLE processing_jobs ADD COLUMN step_lease_until TIMESTAMP")

        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'projects'"
        )
        proj_cols = [row["column_name"] for row in cursor.fetchall()]
        if "selected_model" not in proj_cols:
            cursor.execute("ALTER TABLE projects ADD COLUMN selected_model TEXT")
        if "source_url" not in proj_cols:
            cursor.execute("ALTER TABLE projects ADD COLUMN source_url TEXT")
        if "gemini_file_name" not in proj_cols:
            cursor.execute("ALTER TABLE projects ADD COLUMN gemini_file_name TEXT")

        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'summaries'"
        )
        summary_cols = [row["column_name"] for row in cursor.fetchall()]
        if "tldr_one_line" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN tldr_one_line TEXT")
        if "tldr_short" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN tldr_short TEXT")
        if "simple_summary" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN simple_summary TEXT")
        if "summary_localized" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN summary_localized TEXT")
        if "key_takeaways_localized" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN key_takeaways_localized TEXT")
        if "summary_language" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN summary_language TEXT DEFAULT 'English'")
        if "exam_note" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN exam_note TEXT")
        if "exam_note_language" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN exam_note_language TEXT")
        if "exam_questions" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN exam_questions TEXT")
        if "exam_questions_language" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN exam_questions_language TEXT")
        if "mindmap" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN mindmap TEXT")
        if "mindmap_language" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN mindmap_language TEXT")
        if "concept_graph" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN concept_graph TEXT")
        if "concept_graph_language" not in summary_cols:
            cursor.execute("ALTER TABLE summaries ADD COLUMN concept_graph_language TEXT")

        conn.commit()


# Seed default demo project into DB if empty
def seed_demo_project_if_needed():
    cache_path = BASE_DIR / "data_cache" / "demo_presentation.json"
    if not cache_path.exists():
        return

    with open(cache_path, "r", encoding="utf-8") as f:
        demo = json.load(f)

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM projects WHERE id = %s", (demo["file_id"],))
        if cursor.fetchone():
            return  # Already seeded

        # Insert project
        cursor.execute("""
        INSERT INTO projects (id, user_id, title, description, media_type, filename, file_path, duration_seconds, duration_formatted, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            demo["file_id"],
            "default_user",
            demo["title"],
            demo["overview"],
            demo["media_type"],
            demo["filename"],
            str(BASE_DIR / "samples" / demo["filename"]),
            demo["duration_seconds"],
            demo["duration_formatted"],
            "COMPLETED"
        ))

        # Insert summary
        cursor.execute("""
        INSERT INTO summaries (project_id, overview, executive_summary, key_takeaways, action_items, sentiment_and_tone)
        VALUES (%s, %s, %s, %s, %s, %s)
        """, (
            demo["file_id"],
            demo["overview"],
            demo["executive_summary"],
            json.dumps(demo["key_takeaways"]),
            json.dumps(demo.get("action_items", [])),
            json.dumps(demo.get("sentiment_and_tone", {}))
        ))

        # Insert chapters
        for ch in demo["chapters"]:
            cursor.execute("""
            INSERT INTO chapters (project_id, start_time, start_time_formatted, end_time, end_time_formatted, title, summary, key_moments)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                demo["file_id"],
                ch["start_time"],
                ch["start_time_formatted"],
                ch["end_time"],
                ch["end_time_formatted"],
                ch["title"],
                ch["summary"],
                json.dumps(ch.get("key_moments", []))
            ))

        # Insert transcript
        for tr in demo["transcript"]:
            cursor.execute("""
            INSERT INTO transcript_segments (project_id, start_time, start_time_formatted, end_time, end_time_formatted, speaker, text)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (
                demo["file_id"],
                tr["start_time"],
                tr["start_time_formatted"],
                tr["end_time"],
                tr["end_time_formatted"],
                tr.get("speaker", "Speaker"),
                tr["text"]
            ))

        # Insert visual scenes
        for vs in demo.get("visual_scenes", []):
            cursor.execute("""
            INSERT INTO visual_scenes (project_id, start_time, start_time_formatted, end_time, end_time_formatted, description, visual_elements, detected_text)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                demo["file_id"],
                vs["start_time"],
                vs["start_time_formatted"],
                vs["end_time"],
                vs["end_time_formatted"],
                vs["description"],
                json.dumps(vs.get("visual_elements", [])),
                json.dumps(vs.get("detected_text", []))
            ))

        # Insert entities
        for ent in demo.get("entities", []):
            cursor.execute("""
            INSERT INTO entities (project_id, name, category, description, mentions_count, timestamps)
            VALUES (%s, %s, %s, %s, %s, %s)
            """, (
                demo["file_id"],
                ent["name"],
                ent["category"],
                ent["description"],
                ent.get("mentions_count", 1),
                json.dumps(ent.get("timestamps", []))
            ))

        # Seed sample note and bookmark
        cursor.execute("""
        INSERT INTO notes (id, project_id, user_id, timestamp_seconds, timestamp_formatted, title, content)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (
            "note_1",
            demo["file_id"],
            "default_user",
            25.0,
            "00:25",
            "Pydantic Validation Architecture",
            "Using strict Pydantic schemas reduces extraction errors to zero and standardizes downstream consumption."
        ))

        cursor.execute("""
        INSERT INTO bookmarks (id, project_id, user_id, timestamp_seconds, timestamp_formatted, label)
        VALUES (%s, %s, %s, %s, %s, %s)
        """, (
            "bm_1",
            demo["file_id"],
            "default_user",
            12.0,
            "00:12",
            "Benchmark: 4x Latency Drop"
        ))

        conn.commit()


# Ensure tables and migrations are initialized on module load
init_db()
