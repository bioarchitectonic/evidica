"""Install-level configuration: filesystem paths and fixed constants.

Paths can be overridden with environment variables (handy for the CLI). The
user-editable runtime values live in `settings.py`, saved to
`evidica_settings.json` by the Settings screen: contact email, NCBI key,
Obsidian vault, and search streams. Keeping those there gives them a single
source of truth; this module is just paths + constants.
"""
from pathlib import Path
import os

# Working directory holding the database, downloaded PDFs, settings, backups.
# Defaults to an `evidica_work` folder *inside this app folder*, so everything
# Evidica creates stays in one place, so copying that folder hands off the
# whole install.
# Override with EVIDICA_WORK_DIR to point somewhere else.
_APP_DIR = Path(__file__).resolve().parent.parent
WORK_DIR = Path(os.environ.get("EVIDICA_WORK_DIR", _APP_DIR / "evidica_work"))

DB_PATH = Path(os.environ.get("EVIDICA_DB", WORK_DIR / "evidica.db"))
PDF_DIR = Path(os.environ.get("EVIDICA_PDF_DIR", WORK_DIR / "pdfs"))
INDEX_DB_PATH = Path(os.environ.get("EVIDICA_INDEX_DB", WORK_DIR / "evidica_index.db"))
MANUSCRIPT_DB_PATH = Path(os.environ.get(
    "EVIDICA_MANUSCRIPT_DB", WORK_DIR / "evidica_manuscripts.db"))

# Triage verdicts are a fixed vocabulary (the Library chips and Obsidian tags).
TRIAGE_TAGS = ["core", "keep", "maybe"]

PDF_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
