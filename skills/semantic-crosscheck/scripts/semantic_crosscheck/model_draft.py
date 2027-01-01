"""check-model --init: a first cube-check.toml, made from the names of columns, parameters and members only.

PostgreSQL describes every gold statement without running it. A file for which everything fits gets an entry that runs
as it is; a file that still needs something gets `skip` with the reason, and its proposal as comment lines.
"""

import json
import os
import re
from collections import Counter
from pathlib import Path

from . import numeric_oracle
from .compare import expected_errors
from .model_compare import GoldSql
from .model_config import Members
from .model_facts import pg_error

_BARE = re.compile(r"[A-Za-z0-9_-]+\Z")
HEAD = """# Draft of check-model --init, made from names only. Read every line before you trust a result:
# the same name does not mean the same definition. docs/check-model.md describes the format.
version = 1

[model]
path = {model}
gold = {gold}
# null_is_zero = true       # when NULL and 0 of a measure mean the same
# ignore_zero_rows = true   # when a missing row means 0
"""


def _quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _key(text: str) -> str:
    return text if _BARE.match(text) else _quoted(text)


def _inline(table: dict) -> str:
    return "{ " + ", ".join(f"{_key(name)} = {_quoted(value)}" for name, value in table.items()) + " }"


class _Matcher:
    """Finds the member of a name. A name that several cubes have goes to the cube with most of the certain matches."""

    def __init__(self, members: Members, usable):
        self.members = members
        self.by_name: dict[str, list[str]] = {}
        usable_names: list[str] = []
        for kind in ("dimension", "measure"):
            for member in members.public(kind):
                if usable(member):
                    self.by_name.setdefault(member.split(".")[1].lower(), []).append(member)
                    usable_names.append(member)
        self.ambiguous = numeric_oracle.detect_schema_ambiguity(usable_names)

    def candidates(self, name: str) -> list[str]:
        return self.by_name.get(name.lower(), [])

    def match(self, names: list[str], certain: Counter) -> dict[str, str]:
        """name -> member; adds the cubes of the certain matches to `certain`."""
        found = {name: self.candidates(name)[0] for name in names if len(self.candidates(name)) == 1}
        certain.update(member.split(".")[0] for member in found.values())
        for name in names:
            ranked = sorted(((certain[member.split(".")[0]], member) for member in self.candidates(name)), reverse=True)
            if len(ranked) > 1 and ranked[0][0] > ranked[1][0]:
                found[name] = ranked[0][1]
        return {name: found[name] for name in names if name in found}

    def why_not(self, name: str) -> str:
        found = self.candidates(name)
        return f"several members have this name: {', '.join(found)}" if found else "no member with this name"


def _entry(name: str, path: Path, conn, matcher: _Matcher) -> tuple[list[str], bool]:
    """The lines of one gold file, and whether the entry can run as it is."""
    head = f"[gold.{_key(name)}]"
    sql = GoldSql(path)
    try:
        columns = sql.columns(conn)
    except expected_errors() as e:
        detail = pg_error(e)
        why = f"PostgreSQL refuses this statement ({detail.get('sqlstate', 'no SQLSTATE')})"
        return [head, f"skip = {_quoted(': '.join(filter(None, (why, detail.get('message')))))}"], False
    columns = [column for column in columns if columns.count(column) == 1]
    certain: Counter = Counter()
    mapped = matcher.match(columns, certain)
    comments = [f"# column {_quoted(column)}: {matcher.why_not(column)}" for column in columns if column not in mapped]
    for column, member in mapped.items():
        peers = matcher.ambiguous.get(member)
        if peers:
            cube = member.split(".", 1)[0]
            if certain.get(cube):
                peers = [peer for peer in peers if peer.split(".", 1)[0] == cube]
            if peers:
                comments.append(f"# schema_ambiguity {_quoted(column)} -> {member}: also check {', '.join(peers)}")
    if not mapped:
        several = any(matcher.candidates(column) for column in columns)
        reason = "several members have the same name; choose one for each column" if several else "no member found, please map by hand"
        return [head, f"skip = {_quoted(reason)}", *comments], False
    dimensions = {parameter: member for parameter, member in matcher.match(sql.own_parameters, certain).items()
                  if matcher.members.by_name[member]["kind"] == "dimension"
                  and matcher.members.by_name[member]["type"] != "time"}
    lines = [f"map = {_inline(mapped)}"]
    if dimensions:
        lines.append(f"filter = {_inline({member: f':{parameter}' for parameter, member in dimensions.items()})}")
    if not sql.own_parameters or len(sql.own_parameters) == len(dimensions) == 1:
        return [head, *lines, *comments], True
    needs = f"cases for {', '.join(f':{parameter}' for parameter in sql.own_parameters)}"
    example = ", ".join(f'{parameter} = "..."' for parameter in sql.own_parameters)
    without = [f":{parameter}" for parameter in sql.own_parameters if parameter not in dimensions]
    if without:                                          # Cube would be asked without them
        needs += f", and a filter or dates entry that gives {', '.join(without)} to Cube"
        days = [without[0], without[-1]] if len(without) > 1 else [f"{without[0]}-01-01", f"{without[0]}-12-31"]
        lines.append(f'dates = {{ "cube.time_dimension" = {json.dumps(days)} }}   # what is no date goes into filter')
    return [head, f"skip = {_quoted(f'needs {needs}; fill them in below and remove this line')}",
            *(f"# {line}" for line in lines), f"# cases = [{{ {example} }}]", *comments], False


def _path(target: Path, folder: Path) -> str:
    """The folder relative to the draft; absolute only when it is on another drive."""
    try:
        return Path(os.path.relpath(folder.resolve(), target.resolve().parent)).as_posix()
    except ValueError:
        return folder.resolve().as_posix()


def write(target: Path, model: Path, gold: Path, files: dict[str, Path], conn, members: Members, usable) -> int:
    """Write the draft (never over an existing file); returns how many entries can run as they are."""
    matcher, ready = _Matcher(members, usable), 0
    text = HEAD.format(model=_quoted(_path(target, model)), gold=_quoted(_path(target, gold)))
    for name, path in files.items():
        lines, complete = _entry(name, path, conn, matcher)
        ready += complete
        text += "\n" + "\n".join(lines) + "\n"
    with open(target, "x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    return ready
