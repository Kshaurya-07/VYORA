import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Model configuration
DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

# Upload and storage directories.
# On Vercel the function filesystem is read-only except /tmp, so uploads go
# to /tmp there (ephemeral, per-invocation). Locally they stay under backend/.
if os.environ.get("VERCEL") == "1":
    UPLOAD_DIR = Path("/tmp") / "vyora-uploads"
else:
    UPLOAD_DIR = BASE_DIR / "uploads"
try:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass  # read-only filesystem (e.g. Vercel bundle); uploads are /tmp there

SAMPLES_DIR = BASE_DIR / "samples"
try:
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass  # bundled read-only files; directory already exists in the bundle

DATA_CACHE_DIR = Path("/tmp") / "vyora-data-cache" if os.environ.get("VERCEL") == "1" else BASE_DIR / "data_cache"
try:
    DATA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass  # read-only filesystem (e.g. Vercel bundle); cache writes are best-effort

def get_api_key(explicit_key: str | None = None) -> str | None:
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
