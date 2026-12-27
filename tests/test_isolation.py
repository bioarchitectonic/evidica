"""Regression test: a database inherited through EVIDICA_DB must survive the
suite untouched (conftest clears the storage overrides before evidica loads).

Runs the one test that wipes the papers table in a child pytest with
EVIDICA_DB pointing at a sentinel database, then checks the sentinel row."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_inherited_evidica_db_is_left_alone(tmp_path):
    sentinel = tmp_path / "external.db"
    env = dict(os.environ, EVIDICA_WORK_DIR=str(tmp_path / "work"), EVIDICA_DB=str(sentinel))
    root = Path(__file__).resolve().parents[1]
    make = ("from evidica.db import Database; from evidica.models import Paper; "
            "from evidica import config; d = Database(config.DB_PATH); d.init(); "
            "d.upsert_paper(Paper(pmid='9990001', title='sentinel'))")
    subprocess.run([sys.executable, "-c", make], cwd=root / "src", env=env, check=True)

    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        "tests/test_api.py::test_papers_endpoint"],
                       cwd=root, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr

    con = sqlite3.connect(sentinel)
    try:
        rows = con.execute("SELECT COUNT(*) FROM papers WHERE pmid='9990001'").fetchone()[0]
    finally:
        con.close()
    assert rows == 1, "the suite wiped a database it inherited from the environment"
