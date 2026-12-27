"""Command-line interface.

    python -m evidica.cli init
    python -m evidica.cli search "hand hygiene adherence" --stream s1
    python -m evidica.cli triage-sync
    python -m evidica.cli download --triage core --limit 20
    python -m evidica.cli status
    python -m evidica.cli serve            # launches the web dashboard
    python -m evidica.cli verify evidence-chain.zip    # checks an exported Evidence Chain
    python -m evidica.cli manifest evidence-chain.zip --with project.json --out manifest/
"""
import argparse
import json
from pathlib import Path

from .pipeline import Pipeline


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evidica")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create the database")

    s = sub.add_parser("search", help="run one provider-native query")
    s.add_argument("query")
    s.add_argument("--stream", help="stream id, e.g. s1 or monitoring")
    s.add_argument("--retmax", type=int, default=500)
    s.add_argument("--engine", choices=["pubmed", "openalex", "europepmc"],
                   default="pubmed", help="search provider (default: pubmed)")

    t = sub.add_parser("triage-sync", help="pull triage tags from Obsidian (one-way)")
    t.add_argument("--vault")

    sy = sub.add_parser("sync",
                        help="bidirectional triage sync (Obsidian <-> Evidica)")
    sy.add_argument("--vault")
    sy.add_argument("--dry-run", action="store_true",
                    help="show what would change without writing anything")

    im = sub.add_parser("import-notes",
                        help="import papers from scraped Obsidian notes into the library")
    im.add_argument("--vault")

    ex = sub.add_parser("export",
                        help="export the library to .md (grouped by stream) or .csv")
    ex.add_argument("--format", choices=["md", "csv"], default="md")
    ex.add_argument("--out", required=True, help="destination folder")

    d = sub.add_parser("download", help="fetch OA PDFs")
    d.add_argument("--triage", choices=["core", "keep", "maybe"])
    d.add_argument("--stream")
    d.add_argument("--limit", type=int)

    sub.add_parser("status", help="show pipeline stats")

    sv = sub.add_parser("serve", help="run the web dashboard")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--no-browser", action="store_true",
                    help="don't open a browser window")
    sv.add_argument("--reload", action="store_true",
                    help="auto-restart the server on code changes (development)")

    vf = sub.add_parser("verify",
                        help="check an exported Evidence Chain; needs no database")
    vf.add_argument("export", help="the export zip, or the folder it was unpacked to")
    vf.add_argument("--json", action="store_true", help="print the result as JSON")

    mf = sub.add_parser("manifest",
                        help="project an exported Evidence Chain to an Evidence Manifest")
    mf.add_argument("export", help="the export zip, or the folder it was unpacked to")
    mf.add_argument("--with", dest="sidecar", required=True, metavar="FILE",
                    help="JSON file with what an export does not hold: project id, "
                         "contributors, statements on assistance, license")
    mf.add_argument("--out", required=True, metavar="FOLDER",
                    help="folder for the manifest; nothing in it is overwritten")
    mf.add_argument("--include-notes", action="store_true",
                    help="release the evidence notes too (left out by default)")

    args = ap.parse_args(argv)
    if args.cmd == "manifest":
        # Before Pipeline(), like verify: reads the export and the sidecar only.
        from .manifest import write_manifest
        code, text = write_manifest(args.export, args.sidecar, args.out,
                                    include_notes=args.include_notes)
        print(text)
        return code
    if args.cmd == "verify":
        # Before Pipeline(): this command must not create a database or a work folder.
        from .verify import report_text, verify_export
        report = verify_export(args.export)
        # As ASCII, so that no text of an export reaches the terminal raw.
        print(json.dumps(report, indent=2) if args.json else report_text(report))
        return 0 if report["verified"] else 1
    pipe = Pipeline()

    if args.cmd == "init":
        print("DB ready at", pipe.db.path)
    elif args.cmd == "search":
        print(json.dumps(pipe.search.run(
            query=args.query, stream=args.stream, retmax=args.retmax,
            engine=args.engine), indent=2))
    elif args.cmd == "triage-sync":
        kw = {"vault": args.vault} if args.vault else {}
        print(json.dumps(pipe.triage.run(**kw), indent=2))
    elif args.cmd == "sync":
        kw = {"dry_run": args.dry_run}
        if args.vault:
            kw["vault"] = args.vault
        print(json.dumps(pipe.sync.run(**kw), indent=2))
    elif args.cmd == "import-notes":
        kw = {"vault": args.vault} if args.vault else {}
        print(json.dumps(pipe.ingest.run(**kw), indent=2))
    elif args.cmd == "export":
        papers = pipe.db.list(scope="active", limit=100000)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        if args.format == "csv":
            f = out / "evidica_library.csv"
            f.write_text(pipe.export.to_csv(papers), encoding="utf-8")
            print("wrote", f)
        else:
            for name, content in pipe.export.to_markdown(papers).items():
                f = out / name
                f.write_text(content, encoding="utf-8")
                print("wrote", f)
    elif args.cmd == "download":
        print(json.dumps(pipe.download.run(
            triage=args.triage, stream=args.stream, limit=args.limit), indent=2))
    elif args.cmd == "status":
        print(json.dumps(pipe.stats(), indent=2))
    elif args.cmd == "serve":
        import uvicorn
        from .util import find_free_port, find_running_evidica
        # If Evidica is already running nearby, open it instead of stacking a
        # second copy on the next free port.
        if not args.no_browser:
            existing = find_running_evidica(args.port)
            if existing:
                import webbrowser
                url = f"http://localhost:{existing}"
                print(f"Evidica is already running at {url}. Opening it.", flush=True)
                webbrowser.open(url)
                return
        port = find_free_port(args.port)
        url = f"http://localhost:{port}"
        if port != args.port:
            print(f"Port {args.port} is busy. Using {port} instead.", flush=True)
        print(f"Evidica is running at {url}  (press Ctrl+C to stop)", flush=True)
        if not args.no_browser:
            import threading
            import webbrowser
            opener = threading.Timer(1.5, lambda: webbrowser.open(url))
            opener.daemon = True
            opener.start()
        uvicorn.run("evidica.web.app:app", host="127.0.0.1",
                    port=port, reload=args.reload)


if __name__ == "__main__":
    raise SystemExit(main())
