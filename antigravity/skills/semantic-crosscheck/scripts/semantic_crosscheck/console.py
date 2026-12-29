"""One-line forms of a check, shared by the console (sxc.py) and the report (report.py), and the commands that are printed.

A check's detail holds counts and ids. Its dicts and lists stay out of the line because most of them are long, except the
few whose entries are names of columns or Cube members (NAMED): they say where a comparison differs, and they come from
crosscheck.toml or from the model generated from it, never from a row.
"""

import os
import re
import shlex
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[4]
LISTED = 5   # names in one line; the rest are counted
NAMED = ("mismatched_columns", "mismatched", "missing_members", "hidden_members", "gold_columns_missing")
POWERSHELL = "\n        A command that starts with & is for PowerShell. In cmd, leave out this &."


def _python() -> str:
    """The running interpreter as the first word of a command to paste. PowerShell takes a path in quotes for a text and
    Git Bash drops single backslashes, while cmd, PowerShell and Git Bash all run a path with forward slashes. A path that
    needs quotes goes through cmd, which cmd and PowerShell run. PowerShell hands a path without a blank to cmd without its
    quotes, and `call` changes ^ and %NAME% even inside quotes: when that would break the path of the interpreter or of the
    plugin, the command is the one of PowerShell, and expand() adds the line that says so."""
    path = sys.executable or "python"
    if os.name != "nt":
        return shlex.quote(path)
    if path == "python" or re.fullmatch(r"[A-Za-z]:[\\/][\w.~+@\\/-]*", path):
        return path.replace("\\", "/")
    if any(re.search(r"\^|%.+%|^[^ ]*[&();,=][^ ]*$", p) for p in (path, str(PLUGIN_ROOT))):
        return f'& "{path}"'
    return f'cmd /c call "{path}"'


def expand(text: str) -> str:
    """The path tokens that results use instead of local paths, replaced for the console: <python> is the running
    interpreter and <plugin> the plugin root, so a printed command can be pasted while result.json stays path-free. The
    text ends with one more line when its commands are for PowerShell only."""
    python = _python()
    below = POWERSHELL if python.startswith("& ") and "<python>" in text else ""
    return text.replace("<python>", python).replace("<plugin>", str(PLUGIN_ROOT)) + below


def listed(items: list, limit: int = LISTED) -> str:
    """At most `limit` items separated by commas, then how many more there are."""
    text = ", ".join(items[:limit])
    return f"{text}, +{len(items) - limit} more" if len(items) > limit else text


def _names(found) -> list[str]:
    """The entries of a NAMED value: name=count with the highest counts first, or the names of a list."""
    if isinstance(found, dict) and all(type(n) is int for n in found.values()):
        return [f"{name}={n}" for name, n in sorted(found.items(), key=lambda item: (-item[1], item[0]))]
    if isinstance(found, list) and all(isinstance(name, str) for name in found):
        return found
    return []


def brief(detail, limit: int | None) -> str:
    """A check detail as one line: the named columns and members, then the single values cut to `limit` characters (None:
    whole)."""
    if not isinstance(detail, dict):
        return ""
    names = [f"{key}: {listed(_names(detail[key]))};" for key in NAMED if _names(detail.get(key))]
    values = " ".join(f"{k}={v}" for k, v in detail.items() if not isinstance(v, (dict, list)))[:limit]
    return " ".join([*names, values]).strip().removesuffix(";")


def check_line(label: str, check, limit: int | None) -> str:
    """One check on the console: a label, its id, its entry of the configuration and its detail in brief. The message of a
    stopped stage is one sentence about one entry, so it stays whole."""
    if check.id == "stage" and "message" in (check.detail or {}):
        limit = None
    return (f"  {label:7} {check.id}" + (f"  [{check.config_ref}]" if check.config_ref else "")
            + (f"  {brief(check.detail, limit)}" if check.detail else ""))


def is_warning(status, detail) -> bool:
    """A passed check of a rule with severity = "warning" that found violations: it needs a line of its own, because
    neither the status nor the exit code shows it."""
    return (status == "pass" and isinstance(detail, dict) and detail.get("severity") == "warning"
            and type(detail.get("violations")) is int and detail["violations"] > 0)


def warnings(results: dict) -> list[dict]:
    """The warning rules with violations in {stage: checks of its result.json}, each rule once: build and reason record
    the same shape."""
    found: dict[str, dict] = {}
    for stage, checks in results.items():
        for c in checks:
            if is_warning(c.get("status"), c.get("detail")):
                ref = " ".join(str(c.get("config_ref") or c.get("id")).split())
                found.setdefault(ref, {"stage": stage, "id": " ".join(str(c.get("id")).split()), "config_ref": ref,
                                       "violations": c["detail"]["violations"]})
    return list(found.values())


def warnings_md(found: list[dict]) -> list[str]:
    """The `## Warnings` section of report.md without the empty line before it, for report.py and for the rendering that
    report-audit compares with it."""
    spelled = [w for w in found if w["id"].startswith("cube:filter_spelling:")]
    alone = [w for w in found if w["id"].startswith("lookup:")]
    said = ["Rows violate these rules, which pass because of `severity = \"warning\"`."] if len(spelled) + len(alone) < len(found) else []
    said += ["Rows hold a value of these filters in another spelling, and `filter` and `filter_not` compare text exactly. If "
             "such rows are meant too, use `filter_normalized`, or list the spellings in `filter` or `filter_not`."] if spelled else []
    said += ["Rows hold a key that the looked-up table does not have. The columns of the lookup are NULL for them, so filters "
             "leave them out."] if alone else []
    return ["## Warnings", "", *said, "",
            *(f"- {w['stage']}: `{w['id']}`, see `{w['config_ref']}`: violations={w['violations']}" for w in found)]


def warning_line(warning: dict) -> str:
    """An entry of warnings() on the report's console, in the form of check_line."""
    return (f"  {'WARN':7} {warning['id']}  [{warning['config_ref']}]  violations={warning['violations']} "
            f"stage={warning['stage']}")
