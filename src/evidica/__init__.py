"""Evidica: provenance-first, multi-source literature-review work.

Single source of truth = SQLite (evidica.db). Every stage reads and writes
the same `papers` table. The legacy `pmid` primary-key column remains stable as
Evidica's local paper_id while external identifiers live in a v3 identity table.

Copyright (c) 2026 Jeong-Pyo Han. MIT License; see the LICENSE file.
"""
__version__ = "1.2.6.dev0"
__author__ = "Jeong-Pyo Han"
__license__ = "MIT"
