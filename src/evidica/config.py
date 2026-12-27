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
# A source checkout (the package sits in `<checkout>/src/`) keeps it in an
# `evidica_work` folder *inside the checkout*, so copying that folder hands off
# the whole install. Any other copy is an installed one, and its folder (for
# example site-packages) is not user data, so it uses ~/Evidica.
# Override with EVIDICA_WORK_DIR to point somewhere else. Nothing is created at
# import; each folder appears when something is first written to it.
def _default_work_dir(pkg_dir: Path) -> Path:
    if pkg_dir.parent.name == "src":
        return pkg_dir.parent.parent / "evidica_work"
    return Path.home() / "Evidica"


WORK_DIR = Path(os.environ.get("EVIDICA_WORK_DIR",
                               _default_work_dir(Path(__file__).resolve().parent)))

DB_PATH = Path(os.environ.get("EVIDICA_DB", WORK_DIR / "evidica.db"))
PDF_DIR = Path(os.environ.get("EVIDICA_PDF_DIR", WORK_DIR / "pdfs"))
INDEX_DB_PATH = Path(os.environ.get("EVIDICA_INDEX_DB", WORK_DIR / "evidica_index.db"))
MANUSCRIPT_DB_PATH = Path(os.environ.get(
    "EVIDICA_MANUSCRIPT_DB", WORK_DIR / "evidica_manuscripts.db"))

# Triage verdicts are a fixed vocabulary (the Library chips and Obsidian tags).
TRIAGE_TAGS = ["core", "keep", "maybe"]
