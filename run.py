#!/usr/bin/env python3
"""Cybersmith MVP — Entry Point"""
import os, sys, subprocess
from pathlib import Path

def main():
    if sys.version_info < (3, 8):
        print("❌ Python 3.8+ required"); sys.exit(1)

    # Ensure we're in the right directory
    script_dir = Path(__file__).parent.resolve()
    os.chdir(script_dir)

    # Check structure
    missing = []
    if not (script_dir / "backend" / "server.py").exists(): missing.append("backend/server.py")
    if not (script_dir / "frontend" / "index.html").exists(): missing.append("frontend/index.html")
    if not (script_dir / "data" / "lessons").exists(): missing.append("data/lessons/")
    if missing:
        print(f"❌ Missing files: {', '.join(missing)}")
        print(f"   Run from the cybersmith-mvp directory.")
        sys.exit(1)

    # Check dependencies
    try:
        import fastapi, uvicorn
    except ImportError:
        print("📦 Installing dependencies...")
        subprocess.check_call([sys.executable, "-m", "pip", "install",
            "fastapi", "uvicorn", "anthropic", "-q"])

    # Check lesson files
    lessons = list((script_dir / "data" / "lessons").glob("lesson_*.json"))
    print(f"📚 Found {len(lessons)} lesson files")
    if not lessons:
        print("   ⚠️  No lesson files in data/lessons/ — add lesson JSON files")

    # API key
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if api_key:
        print("✅ API key detected — live AI responses")
    else:
        print("ℹ️  No ANTHROPIC_API_KEY — demo mode (pre-written responses)")
        print("   export ANTHROPIC_API_KEY='sk-ant-...' for live AI\n")

    print("🚀 Starting Cybersmith...")
    print("   ➜ http://localhost:8000\n")

    import uvicorn
    uvicorn.run("backend.server:app", host="0.0.0.0", port=8000, reload=True, log_level="info")

if __name__ == "__main__":
    main()
