#!/bin/bash
# LocalLink launcher for macOS (10.15 Catalina or newer). Extra arguments are passed to app.py.
cd "$(dirname "$0")" || exit 1
# Homebrew may not be on PATH when launched from Finder.
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

# Flask 3.1 needs Python 3.9+. Catalina's built-in python3 is too old, so install one from python.org.
PYTHON=""
for candidate in python3.12 python3.11 python3.10 python3.9 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PYTHON="$candidate"
    break
  fi
done
if [ -z "$PYTHON" ]; then
  echo "LocalLink needs Python 3.9 or newer. Install it from https://www.python.org/downloads/macos/ and run this again."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  "$PYTHON" -m venv .venv || { echo "Could not create the virtual environment."; exit 1; }
fi
.venv/bin/python -m pip install -r requirements.txt || { echo "Could not install dependencies. Check your internet connection."; exit 1; }
exec .venv/bin/python app.py "$@"
