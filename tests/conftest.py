"""Point Evidica at a throwaway work dir BEFORE any evidica import, so the
test suite never touches a real library.

config.py honours EVIDICA_DB, EVIDICA_PDF_DIR, EVIDICA_INDEX_DB and
EVIDICA_MANUSCRIPT_DB as well as EVIDICA_WORK_DIR, and test_api wipes the
papers table; so every storage override inherited from the shell is cleared
here, not only the work dir. Real credentials and the real vault are cleared
for the same reason (settings.py lets environment variables win)."""
import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="evidica_test_")
for _var in ("EVIDICA_DB", "EVIDICA_PDF_DIR", "EVIDICA_INDEX_DB",
             "EVIDICA_MANUSCRIPT_DB", "EVIDICA_OBSIDIAN",
             "NCBI_API_KEY", "OPENALEX_API_KEY"):
    os.environ.pop(_var, None)
os.environ["EVIDICA_WORK_DIR"] = _TMP
os.environ["EVIDICA_EMAIL"] = "test@example.com"
