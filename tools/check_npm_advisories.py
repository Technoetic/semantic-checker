#!/usr/bin/env python3
"""Compare `npm audit` of the adapters' lock files with the reviewed list tools/npm-advisories.json.

Every advisory that npm reports for a committed package-lock.json needs one entry in the list: its id, the package,
the installed versions, the severity, whether the adapter loads the package, the reason why it may stay and the date
of the review. The comparison fails on an advisory without an entry, on an entry that npm no longer reports, and on an
entry whose package, versions or severity have changed.

    python tools/check_npm_advisories.py

Exit codes: 0 the list is exact, 1 it differs, 2 no result (npm or the registry gave no report, or the list is not
valid). npm reads the lock files only: nothing is installed and no package code runs. The copies of the lock files
under antigravity/ are not audited again, because tools/build_antigravity_package.py keeps them equal.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = "skills/semantic-crosscheck/adapters"
LIST = "tools/npm-advisories.json"
SCHEMA = "semantic-crosscheck/npm-advisories/v1"
REGISTRY = "https://registry.npmjs.org/"
FIELDS = {"id", "package", "installed", "severity", "loaded", "reason", "reviewed"}
SEVERITIES = ("info", "low", "moderate", "high", "critical")
ATTEMPTS, PAUSE_S, TIMEOUT_S = 3, 10, 120
_GHSA = re.compile(r"GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}")


class NoResult(Exception):
    """npm, the registry or the list gave nothing that can be compared; the message says what to do."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key occurs twice")
    return out


def lock_files(root: Path) -> dict[str, dict[str, Any]]:
    """Adapter name -> its parsed package-lock.json."""
    found = {path.parent.name: json.loads(path.read_text(encoding="utf-8"))
             for path in sorted((root / ADAPTERS).glob("*/package-lock.json"))}
    if not found:
        raise NoResult(f"{ADAPTERS}: no package-lock.json found.")
    return found


def _check_entry(where: str, entry: Any) -> None:
    if not isinstance(entry, dict) or set(entry) != FIELDS:
        raise NoResult(f"{LIST}: {where} must have exactly the keys {', '.join(sorted(FIELDS))}.")
    if not isinstance(entry["id"], str) or not _GHSA.fullmatch(entry["id"]):
        raise NoResult(f"{LIST}: {where}: id must be a GHSA id.")
    where = f"{where} ({entry['id']})"
    if not all(isinstance(entry[key], str) and entry[key].strip() for key in ("package", "reason", "reviewed")):
        raise NoResult(f"{LIST}: {where}: package, reason and reviewed must be non-empty texts.")
    if entry["severity"] not in SEVERITIES or not isinstance(entry["loaded"], bool):
        raise NoResult(f"{LIST}: {where}: severity must be one of {', '.join(SEVERITIES)} and loaded true or false.")
    versions = entry["installed"]
    if not isinstance(versions, list) or not versions or not all(isinstance(v, str) for v in versions):
        raise NoResult(f"{LIST}: {where}: installed must be a list of versions.")
    try:
        datetime.date.fromisoformat(entry["reviewed"])
    except ValueError:
        raise NoResult(f"{LIST}: {where}: reviewed must be a date such as 2026-12-27.") from None


def load_list(root: Path, adapters: set[str]) -> dict[str, dict[str, dict[str, Any]]]:
    """Adapter name -> GHSA id -> entry. The list must name every adapter that has a lock file, and no other."""
    try:
        doc = json.loads((root / LIST).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError) as exc:
        raise NoResult(f"{LIST}: cannot be read ({type(exc).__name__}).") from None
    if not isinstance(doc, dict) or set(doc) != {"schema", "adapters"} or doc["schema"] != SCHEMA \
            or not isinstance(doc["adapters"], dict):
        raise NoResult(f"{LIST}: needs the keys schema ({SCHEMA}) and adapters.")
    if set(doc["adapters"]) != adapters:
        raise NoResult(f"{LIST}: adapters must name {', '.join(sorted(adapters))}.")
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for name, entries in doc["adapters"].items():
        if not isinstance(entries, list):
            raise NoResult(f"{LIST}: {name} must be a list.")
        out[name] = {}
        for position, entry in enumerate(entries, 1):
            _check_entry(f"{name}, entry {position}", entry)
            if entry["id"] in out[name]:
                raise NoResult(f"{LIST}: {name}: {entry['id']} is listed twice.")
            out[name][entry["id"]] = entry
    return out


def _npm() -> str:
    scripts = str(ROOT / "skills" / "semantic-crosscheck" / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from semantic_crosscheck import procutil

    npm = procutil.which("npm")
    if npm is None:
        raise NoResult("npm is not on PATH. Install Node.js 22 or later.")
    return npm


def audit(directory: Path) -> dict[str, Any]:
    """The parsed `npm audit --json` report of one lock file; NoResult when npm gives none after some attempts."""
    command = [_npm(), "audit", "--package-lock-only", "--json", f"--registry={REGISTRY}"]
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(PAUSE_S)
        try:
            done = subprocess.run(command, cwd=directory, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=TIMEOUT_S)
            report = json.loads(done.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            continue
        # The exit code says only whether anything was found; a failed request is a document without the report keys.
        if isinstance(report, dict) and report.get("auditReportVersion") == 2 \
                and isinstance(report.get("vulnerabilities"), dict):
            return report
    raise NoResult(f"{directory.name}: npm audit gave no report. Check the access to {REGISTRY} and run it again.")


def reported(report: dict[str, Any], lock: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """GHSA id -> package, installed versions and severity, as npm reports them for this lock file."""
    found: dict[str, dict[str, Any]] = {}
    for item in report["vulnerabilities"].values():
        for via in item["via"]:
            if not isinstance(via, dict):
                continue                    # affected only through another package, which has its own item
            match = _GHSA.search(str(via.get("url", "")))
            if match is None:
                raise NoResult(f"npm reports an advisory for {via.get('name')} without a GHSA id. Read it by hand.")
            seen = found.setdefault(match[0], {"package": via["name"], "severity": via["severity"], "installed": set()})
            seen["installed"].update(lock["packages"][node]["version"] for node in item["nodes"])
    return {ghsa: {**seen, "installed": sorted(seen["installed"])} for ghsa, seen in found.items()}


def _facts(entry: dict[str, Any]) -> str:
    return f"{entry['package']} {', '.join(entry['installed'])}, {entry['severity']}"


def compare(adapter: str, listed: dict[str, dict[str, Any]], found: dict[str, dict[str, Any]]) -> list[str]:
    """One line per difference between the reviewed list and npm's report."""
    lines = []
    for ghsa in sorted(found.keys() - listed.keys()):
        lines.append(f"{adapter}: {ghsa} ({_facts(found[ghsa])}) is not in {LIST}. "
                     "Update the package, or add an entry that says why it may stay.")
    for ghsa in sorted(listed.keys() - found.keys()):
        lines.append(f"{adapter}: {ghsa} ({_facts(listed[ghsa])}) is listed, but npm no longer reports it. "
                     f"Remove the entry from {LIST}.")
    for ghsa in sorted(listed.keys() & found.keys()):
        old = {**listed[ghsa], "installed": sorted(listed[ghsa]["installed"])}
        if _facts(old) != _facts(found[ghsa]):
            lines.append(f"{adapter}: {ghsa} is listed as {_facts(old)}, but npm reports {_facts(found[ghsa])}. "
                         "Read the advisory again and correct the entry.")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repo", type=Path, default=ROOT, help="repository root (default: this checkout)")
    root = parser.parse_args(argv).repo.resolve()
    try:
        locks = lock_files(root)
        listed = load_list(root, set(locks))
        found = {name: reported(audit(root / ADAPTERS / name), lock) for name, lock in locks.items()}
    except NoResult as exc:
        print(f"npm advisories: no result. {exc}", file=sys.stderr)
        return 2
    lines = [line for name in locks for line in compare(name, listed[name], found[name])]
    for line in lines:
        print(line)
    counts = ", ".join(f"{name} {len(found[name])}" for name in locks)
    print(f"npm advisories: {counts}; " + (f"{len(lines)} differ from {LIST}" if lines else f"all listed in {LIST}"))
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
