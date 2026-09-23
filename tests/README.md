# Tests

Smoke tests covering Evidica's core logic: year parsing, PDF validation,
stream normalisation, the "search never clobbers curation" invariant, and the
main API routes (papers list, CSV export, triage).

Run them from the project folder:

    ./.venv/bin/pip install -r requirements-dev.txt
    ./.venv/bin/python -m pytest

They use a throwaway temporary database, so they never touch your real library
in `~/Desktop/evidica_work`.
