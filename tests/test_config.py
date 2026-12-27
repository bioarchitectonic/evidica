"""Importing evidica must create no folders, and an installed copy (inside
site-packages) must never default to a work folder inside site-packages."""
import os
import subprocess
import sys
from pathlib import Path

from evidica import config


def test_import_creates_no_folders(tmp_path):
    work = tmp_path / "not-yet"
    env = dict(os.environ, EVIDICA_WORK_DIR=str(work))
    subprocess.run([sys.executable, "-c", "import evidica.cli"],
                   cwd=Path(__file__).resolve().parents[1] / "src", env=env, check=True)
    assert not work.exists()


def test_default_work_dir_installed_vs_source():
    home = Path.home() / "Evidica"
    assert config._default_work_dir(Path("/x/lib/python3.13/site-packages/evidica")) == home
    assert config._default_work_dir(Path("/usr/lib/python3/dist-packages/evidica")) == home
    assert (config._default_work_dir(Path("/srv/checkout/src/evidica"))
            == Path("/srv/checkout/evidica_work"))
