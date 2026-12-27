"""Stage base. Every pipeline step is a Stage that operates on the DB.

Stages expose a `run(**kwargs) -> dict` method (export instead exposes
to_csv/to_markdown), so this base just shares the db handle + name.
"""
from ..db import Database


class Stage:
    name = "stage"

    def __init__(self, db: Database):
        self.db = db
