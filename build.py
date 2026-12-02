"""Vercel build script: build the Vite frontend into dist/.

Runs after Python dependencies are installed and before the app is
deployed. Mirrors the root package.json "build" script.
"""
import shutil
import subprocess
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent
    subprocess.run(["npm", "--prefix", "frontend", "run", "build"], cwd=root, check=True)
    src = root / "frontend" / "dist"
    dst = root / "dist"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    print("frontend build done -> dist/")


if __name__ == "__main__":
    main()
