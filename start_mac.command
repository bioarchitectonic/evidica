#!/bin/bash
# Double-click to launch Evidica. First run sets things up (~1 min).
# Safe to copy this folder between computers: if the bundled virtual
# environment is missing or was built on another machine, it is rebuilt here.
cd "$(dirname "$0")"

need_setup=0
if [ ! -x ".venv/bin/python" ]; then
  need_setup=1
elif ! ./.venv/bin/python -c "import fastapi, uvicorn, requests, pdfplumber, pypdfium2, reportlab" >/dev/null 2>&1; then
  need_setup=1
fi

if [ "$need_setup" -eq 1 ]; then
  echo "Setting up Evidica (first run, or environment needs rebuilding) — about a minute..."
  rm -rf .venv
  python3 -m venv .venv || { echo "Python 3 not found. Install it from python.org and try again."; read -r; exit 1; }
  # Invoke pip as a module: the generated pip script has an absolute shebang,
  # which cannot represent this folder's embedded quotes/spaces reliably.
  ./.venv/bin/python -m pip install --quiet --upgrade pip
  ./.venv/bin/python -m pip install --quiet -r requirements.txt
fi

echo "Starting Evidica — your browser will open in a moment."
PYTHONPATH=src exec ./.venv/bin/python -m evidica.cli serve
