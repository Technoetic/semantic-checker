"""One-line forms of a check, shared by the console (sxc.py) and the report (report.py).

A check's detail holds counts and ids. Its dicts and lists stay out of the line because most of them are long, except the
few whose entries are names of columns or Cube members (NAMED): they say where a comparison differs, and they come from
crosscheck.toml or from the model generated from it, never from a row.
"""

LISTED = 5   # names in one line; the rest are counted
NAMED = ("mismatched_columns", "mismatched", "missing_members", "hidden_members", "gold_columns_missing")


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


def brief(detail, limit: int) -> str:
    """A check detail as one line: the named columns and members, then the single values cut to `limit` characters."""
    if not isinstance(detail, dict):
        return ""
    names = [f"{key}: {listed(_names(detail[key]))};" for key in NAMED if _names(detail.get(key))]
    values = " ".join(f"{k}={v}" for k, v in detail.items() if not isinstance(v, (dict, list)))[:limit]
    return " ".join([*names, values]).strip().removesuffix(";")


def check_line(label: str, check, limit: int) -> str:
    """One check on the console: a label, its id, its entry of the configuration and its detail in brief."""
    return (f"  {label:7} {check.id}" + (f"  [{check.config_ref}]" if check.config_ref else "")
            + (f"  {brief(check.detail, limit)}" if check.detail else ""))
