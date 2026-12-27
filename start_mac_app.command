#!/bin/bash
# Evidica — native window (experiment). Opens Evidica in its own desktop window;
# close the window to quit. First run sets up a local environment (~1 min).
#
# pywebview's macOS backend (pyobjc) needs Python 3.11–3.13. Python 3.14 is too
# new for pyobjc right now (fails with "module 'objc' has no attribute 'arch'"),
# so we prefer an older interpreter if one is installed.
#
# Space/quote-safe: we never call the venv's `pip` script or `activate` (their
# shebang bakes in the absolute path, which breaks when the folder path contains
# spaces or quotes). We only use ./.venv/bin/python -m pip.
cd "$(dirname "$0")" || exit 1

# Pick a pyobjc-friendly Python (prefer 3.12/3.13/3.11 over whatever python3 is).
PY=""
for cand in python3.12 python3.13 python3.11 python3; do
  command -v "$cand" >/dev/null 2>&1 && { PY="$cand"; break; }
done
[ -z "$PY" ] && { echo "Python 3 not found. Install Python 3.12 from python.org and retry."; read -r; exit 1; }
want=$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')
if [ "$want" = "3.14" ]; then
  echo "Heads up: only Python $want was found, and pywebview/pyobjc may not work on 3.14 yet."
  echo "If the window fails to open, install Python 3.12 (python.org, or: brew install python@3.12) and run this again."
fi

# Rebuild the venv if it's missing, built with a different Python, broken, or copied.
need_setup=0
have=""
[ -x ".venv/bin/python" ] && have=$(./.venv/bin/python -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)
if [ "$have" != "$want" ]; then
  need_setup=1
elif ! ./.venv/bin/python -c "import fastapi, uvicorn, requests, webview, pdfplumber, pypdfium2, reportlab" >/dev/null 2>&1; then
  need_setup=1
fi

if [ "$need_setup" -eq 1 ]; then
  echo "Setting up Evidica with $PY (first run, or rebuilding) — about a minute…"
  rm -rf .venv
  "$PY" -m venv .venv || { echo "Could not create a virtual environment with $PY."; read -r; exit 1; }
  ./.venv/bin/python -m pip install --quiet --upgrade pip
  ./.venv/bin/python -m pip install --quiet -r requirements.txt -r requirements-app.txt \
    || { echo "Install failed. Check your internet connection and try again."; read -r; exit 1; }
fi

echo "Opening Evidica…  (close the window to quit)"
PYTHONPATH=src exec ./.venv/bin/python evidica_app.py
