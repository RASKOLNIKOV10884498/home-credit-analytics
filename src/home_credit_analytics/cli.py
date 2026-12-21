"""Command-line front end for the R1 ingestion engine.

Every subcommand reuses the existing modules -- there is no second implementation of
discovery, admission, loading or reconciliation. The connection is always a ``db.Database``
built from a container/role, exactly as the loader and tests use, so the same procedures that
run against the disposable synthetic target run unchanged against an authorized real target.

Safety is explicit, not implicit:
* ``sources`` / ``validate`` / ``admission`` are read-only and never open a file transaction.
* ``ingest`` and ``rehearse`` require ``--authorize``; without it they print the plan and
  refuse. ``rehearse`` always rolls its file transactions back and never marks a run validated.
* The default target is the disposable synthetic container, never ``home-credit-postgres``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from typing import List, Optional, Tuple

from . import audit, db as _db, loader, reconciliation as _recon, sources as _sources
from . import source_contracts as _sc


def _docker() -> str:
    found = shutil.which("docker")
    if found:
        return found
    candidate = "/Applications/Docker.app/Contents/Resources/bin/docker"
    if os.path.exists(candidate):
        return candidate
    raise SystemExit("docker executable not found on PATH or at %s" % candidate)


def build_database(container: str, database_name: str, role: str) -> _db.Database:
    command = [_docker(), "exec", "-i", container]
    return _db.Database(command, database_name, role)


def _paths_for(directory: str) -> dict:
    paths = {}
    for name in _sources.R1_FILES:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            paths[name] = candidate
    return paths


def cmd_sources(args) -> Tuple[int, List[str]]:
    out = []
    manifest = _sources.discover(args.directory)
    out.append("sources ready in %s" % manifest.source_directory)
    out.append("manifest_sha256: %s" % manifest.manifest_sha256)
    for state in manifest.files:
        out.append("- %-26s %12d bytes  expected=%-8d  columns=%-4d  sha256=%s"
                    % (state.file_name, state.size_bytes, state.expected_records,
                       len(state.header), state.sha256))
    out.append("deferred (excluded): %s" % ", ".join(manifest.deferred_files_excluded))
    return 0, out


def cmd_validate(args) -> Tuple[int, List[str]]:
    out = []
    manifest = _sources.discover(args.directory, manifest_path=args.manifest)
    out.append("manifest matches recorded fingerprints: %s" % manifest.source_directory)
    out.append("manifest_sha256: %s" % manifest.manifest_sha256)
    return 0, out


def cmd_admission(args) -> Tuple[int, List[str]]:
    out = []
    database = build_database(args.container, args.db, args.role)
    probe = loader.ResourceProbe(database)
    try:
        probe.check_admission(path=args.directory)
    except Exception as failure:  # limits.LimitBreached or OSError
        out.append("ADMISSION REFUSED: %s" % failure)
        return 2, out
    out.append("ADMISSION OK: free disk, free host RAM and WAL reserve within approved floors")
    return 0, out


def cmd_ingest(args) -> Tuple[int, List[str]]:
    out = []
    paths = _paths_for(args.directory)
    if not paths:
        return 2, ["no approved R1 source files found in %s" % args.directory]
    if not args.authorize:
        out.append("DRY RUN -- would ingest the following, but --authorize was not given:")
        for name in _sources.R1_FILES:
            if name in paths:
                out.append("  %s" % name)
        out.append("target: container=%s db=%s role=%s" % (args.container, args.db, args.role))
        return 0, out
    database = build_database(args.container, args.db, args.role)
    run = loader.IngestionRun(database, args.label or "r1-cli-ingest")
    report = run.run(paths)
    out.extend(_render_report(report))
    return 0, out


def cmd_rehearse(args) -> Tuple[int, List[str]]:
    out = []
    paths = _paths_for(args.directory)
    if not paths:
        return 2, ["no approved R1 source files found in %s" % args.directory]
    if not args.authorize:
        out.append("DRY RUN -- would rehearse (rollback-only) but --authorize was not given:")
        for name in _sources.R1_FILES:
            if name in paths:
                out.append("  %s" % name)
        return 0, out
    database = build_database(args.container, args.db, args.role)
    run = loader.IngestionRun(database, args.label or "r1-cli-rehearse")
    report = run.rehearse(paths)
    out.extend(_render_report(report))
    out.append("rehearsal is rollback-only: no staging rows or validated run persist")
    return 0, out


def cmd_status(args) -> Tuple[int, List[str]]:
    out = []
    database = build_database(args.container, args.db, args.role)
    client = audit.AuditClient(database)
    if args.run is not None:
        rows = database.query(
            "SELECT load_run_id::text||'|'||load_status||'|'||coalesce(finished_at::text,'-')||'|'"
            "||active_for_reporting::text||'|'||event_count::text FROM audit.load_run "
            "WHERE load_run_id = %d" % args.run).strip()
        if not rows:
            return 1, ["run %d not found" % args.run]
        rid, status, finished, active, events = rows.split("|")
        out.append("run %s status=%s finished=%s reporting_active=%s events=%s"
                   % (rid, status, finished, active, events))
    else:
        raw = database.query(
            "SELECT load_run_id::text||'|'||load_status||'|'||active_for_reporting::text "
            "FROM audit.load_run ORDER BY load_run_id DESC LIMIT 10").strip()
        for line in raw.splitlines():
            rid, status, active = line.split("|")
            out.append("run %s status=%s reporting_active=%s" % (rid, status, active))
    return 0, out


def cmd_reconcile(args) -> Tuple[int, List[str]]:
    out = []
    database = build_database(args.container, args.db, args.role)
    client = audit.AuditClient(database)
    reconciler = _recon.Reconciler(database)
    files_arg = []
    for name, sfid in _source_files_for_run(database, args.run):
        role = _sc.role_for(name)
        files_arg.append((role, sfid, None, None))
    result = None
    try:
        result = reconciler.reconcile_run(
            args.run, files_arg,
            expected_file_names=[role.filename for role, _, _, _ in files_arg])
        reconciler.assert_complete(result)
    except _recon.ReconciliationError as failure:
        if result is not None:
            out.append(json.dumps(result.as_dict(), indent=2))
        out.append("RECONCILIATION FAILED: %s" % failure)
        return 1, out
    out.append(json.dumps(result.as_dict(), indent=2))
    out.append("RECONCILIATION OK")
    return 0, out


def cmd_recover(args) -> Tuple[int, List[str]]:
    out = []
    paths = _paths_for(args.directory)
    if not paths:
        return 2, ["no approved R1 source files found in %s" % args.directory]
    if not args.authorize:
        out.append("DRY RUN -- would close orphaned rehearsal attempts and return a stuck "
                   "run to 'pending', but --authorize was not given")
        return 0, out
    database = build_database(args.container, args.db, args.role)
    run = loader.IngestionRun(database, args.label or "r1-cli-recover")
    try:
        results = run.recover(paths)
    except _db.LoaderLockContention as error:
        return 1, ["RECOVERY REFUSED: a loader holds the project lock (%s)" % error.reason]
    for result in results:
        out.extend(_render_recovery(result))
    return (0 if all(result.ok for result in results) else 1), out


def _source_files_for_run(database, run_id):
    raw = database.query(
        "SELECT file_name, source_file_id::text FROM audit.source_file "
        "WHERE load_run_id = %d ORDER BY source_file_id" % run_id).strip()
    return [(name, int(sfid)) for name, sfid in (line.split("|") for line in raw.splitlines())
            if name in _sources.R1_FILES] if raw else []


def _render_report(report: loader.RunReport) -> List[str]:
    lines = ["run_id=%d attempt=%s closed=%s" % (report.load_run_id, report.attempt_id,
                                                 report.closed)]
    for file_report in report.files:
        lines.append("  %-26s state=%s rows=%d batches=%d"
                      % (file_report.role, file_report.state, file_report.rows,
                         file_report.batches))
        if file_report.failure:
            lines.append("    failure: %s" % file_report.failure)
    lines.append("events: %s" % ", ".join(report.events))
    return lines


def _render_recovery(result) -> List[str]:
    if result.load_run_id == 0:
        return ["no run recorded for this manifest: %s" % (result.note or "-")]
    lines = ["run %d: %s -> %s (ok=%s)" % (result.load_run_id, result.status_before,
                                           result.status_after, result.ok)]
    for attempt in result.attempts:
        detail = " (%s)" % attempt.detail if attempt.detail else ""
        lines.append("  attempt %s purpose=%s %s -> %s%s"
                     % (attempt.attempt_id, attempt.purpose, attempt.status_before,
                        attempt.action, detail))
    lines.append("  reserved before=%s after=%s"
                 % (result.reserved_before, result.reserved_after))
    lines.append("  staging=%s" % (result.staging or "{}"))
    for problem in result.problems:
        lines.append("  PROBLEM: %s" % problem)
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hca-ingest", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    default_container = "hc-dq-synthetic-postgres"
    default_db = "homecredit"
    default_role = "homecredit_app"

    p = sub.add_parser("sources", help="discover and fingerprint the four R1 sources")
    p.add_argument("directory")
    p.set_defaults(func=cmd_sources)

    p = sub.add_parser("validate", help="fingerprint + header-validate against a manifest")
    p.add_argument("directory")
    p.add_argument("--manifest", required=True)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("admission", help="run resource admission against the target")
    p.add_argument("directory")
    p.add_argument("--container", default=default_container)
    p.add_argument("--db", default=default_db)
    p.add_argument("--role", default=default_role)
    p.set_defaults(func=cmd_admission)

    p = sub.add_parser("ingest", help="run an authorized ingestion")
    p.add_argument("directory")
    p.add_argument("--container", default=default_container)
    p.add_argument("--db", default=default_db)
    p.add_argument("--role", default=default_role)
    p.add_argument("--label", default=None)
    p.add_argument("--authorize", action="store_true")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("rehearse", help="rollback-only rehearsal (never persists)")
    p.add_argument("directory")
    p.add_argument("--container", default=default_container)
    p.add_argument("--db", default=default_db)
    p.add_argument("--role", default=default_role)
    p.add_argument("--label", default=None)
    p.add_argument("--authorize", action="store_true")
    p.set_defaults(func=cmd_rehearse)

    p = sub.add_parser("status", help="inspect run/attempt state")
    p.add_argument("--container", default=default_container)
    p.add_argument("--db", default=default_db)
    p.add_argument("--role", default=default_role)
    p.add_argument("--run", type=int, default=None)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("reconcile", help="reconcile a run against the ledger")
    p.add_argument("--container", default=default_container)
    p.add_argument("--db", default=default_db)
    p.add_argument("--role", default=default_role)
    p.add_argument("--run", type=int, required=True)
    p.set_defaults(func=cmd_reconcile)

    p = sub.add_parser("recover", help="resume an interrupted run for the given sources")
    p.add_argument("directory")
    p.add_argument("--container", default=default_container)
    p.add_argument("--db", default=default_db)
    p.add_argument("--role", default=default_role)
    p.add_argument("--label", default=None)
    p.add_argument("--authorize", action="store_true")
    p.set_defaults(func=cmd_recover)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    code, lines = args.func(args)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
