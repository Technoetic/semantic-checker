"""Which tables a query reads, told from its text, so that a search on generated rows never runs on real tables.

`counterexample` puts its generated tables in front of a query as WITH items. PostgreSQL looks for a table there only when
its name has no schema and no nearer WITH item has the same name; for every other name it reads the real table, and the
answer then says nothing about the generated rows. refuse() reads the text before anything is sent and stops with the
option, the file and the names.

The rules are those of PostgreSQL 17. A table can stand after FROM, after a comma or JOIN in such a list, and after TABLE,
in a query or in a bracket that holds one. A WITH item is known to the items after it and to its query; with RECURSIVE
to all items of the list. FROM in IS DISTINCT FROM and in extract, substring, trim and overlay names no table. A text
that does not fit these rules is refused as well, never waved through.

Not seen: what a function reads. A function of the user can read real tables.
"""

import re
from pathlib import Path

from . import console, origin
from .result import EXIT_CONFIG, StageError

SET_WORDS = ("union", "intersect", "except")
LIST_ENDS = ("where", "having", "window", "limit", "offset", "fetch", "returning")
FROM_IN_ARGUMENTS = ("extract", "substring", "trim", "overlay")
_PRINTABLE = re.compile(r"[\w$ .-]{1,200}")


class OutsideFixture(StageError):
    """The refusal of a query that reads, or could read, something else than the generated tables. Its texts hold names
    only, so every mode may print them: the option, the file's own name, relations and parameters of the query."""

    def __init__(self, option: str, path, problem: str, step: str):
        super().__init__(f"{option} ({Path(path).name}): {problem}, so nothing was run", EXIT_CONFIG)
        self.names, self.next_action = {"option": option}, f"{step}, then rerun counterexample"


class _Unreadable(ValueError):
    """The text has a form that the rules of this module do not know."""


class _Bracket:
    """The items between two brackets: tokens of origin.tokens and further brackets."""

    def __init__(self, opened: str = ""):
        self.opened, self.items = opened, []

    def finish(self):
        """Marks the words that are only names because `.` or AS stands before them, as in `t.order` or `AS from`."""
        self.is_name = []
        for i, item in enumerate(self.items):
            before = self.items[i - 1] if i else None
            self.is_name.append(before == ("symbol", ".") or (before == ("word", "as") and not self.is_name[i - 1]))
        return self

    def at(self, i: int):
        return self.items[i] if 0 <= i < len(self.items) else None

    def word(self, i: int) -> str:
        """The key word at i, "" for anything else: a name, a bracket, another token, the end."""
        item = self.at(i)
        return item[1] if isinstance(item, tuple) and item[0] == "word" and not self.is_name[i] else ""

    def group(self, i: int):
        """The round bracket at i, or None."""
        item = self.at(i)
        return item if isinstance(item, _Bracket) and item.opened == "(" else None

    def is_operator(self, i: int) -> bool:
        """Whether FROM at i belongs to IS [NOT] DISTINCT FROM."""
        before = self.word(i - 3) if self.word(i - 2) == "not" else self.word(i - 2)
        return self.word(i - 1) == "distinct" and before == "is"

    def is_query(self) -> bool:
        """Whether the bracket holds a query and no expression or list of tables."""
        if self.word(0) in ("select", "with", "table") or (self.word(0) == "values" and self.group(1)):
            return True
        first = self.group(0)
        return first is not None and (any(self.word(i) in SET_WORDS for i in range(len(self.items)))
                                      or (len(self.items) == 1 and first.is_query()))


def _brackets(sql: str) -> _Bracket:
    """The tokens of one statement, with every pair of brackets as an item of its own."""
    # Two rules that origin.tokens does not have: for PostgreSQL a lone CR ends a comment, and a space beyond ASCII is a
    # letter of a name. A character behind them shows both, and two names stay equal only if they were equal before.
    tokens = origin.tokens(re.sub(r"\r|[^\S\x00-\x7f]", lambda m: m[0] + ("\n" if m[0] == "\r" else "\ufffd"), sql))
    if tokens and tokens[-1] == ("symbol", ";"):
        tokens.pop()
    open_brackets = [_Bracket()]
    for kind, value in tokens:
        if (kind, value) in (("symbol", "("), ("symbol", "[")):
            open_brackets.append(_Bracket(value))
            continue
        if kind == "symbol" and value in ")]":
            closed = open_brackets.pop()
            if closed.opened + value not in ("()", "[]"):
                raise _Unreadable
            open_brackets[-1].items.append(closed.finish())
            continue
        if kind == "symbol" and (value in "'\"$;" or not value.isascii()):   # an open quote, a second statement
            raise _Unreadable
        open_brackets[-1].items.append((kind, value))
    if len(open_brackets) != 1:
        raise _Unreadable
    return open_brackets[0].finish()


class _Reader:
    """Collects the relations that no WITH item covers, each as a tuple of its parts."""

    def __init__(self):
        self.found: list[tuple[str, ...]] = []

    def query(self, text: _Bracket, known: frozenset) -> None:
        start = 0
        if text.word(0) == "with":
            start, known = self.with_items(text, known)
        self.level(text, start, known, in_list=False)

    def with_items(self, text: _Bracket, known: frozenset) -> tuple[int, frozenset]:
        """The items after WITH: the index of the query behind them and the names that it knows."""
        recursive = text.word(1) == "recursive" and text.word(2) != "as" and text.group(2) is None
        i, items = 2 if recursive else 1, []
        while True:
            name = self.name(text, i)
            i += 2 if text.group(i + 1) else 1                       # the names of its columns
            if text.word(i) != "as":
                raise _Unreadable
            i += 1 + (text.at(i + 1) == ("word", "not"))
            i += text.at(i) == ("word", "materialized")
            body = text.group(i)
            if body is None:
                raise _Unreadable
            items.append((name, body))
            i += 1
            for clause, last in (("search", "set"), ("cycle", "using")):   # SEARCH ... SET name, CYCLE ... USING name
                if text.word(i) == clause:
                    while text.word(i) != last:
                        if text.at(i) is None or isinstance(text.at(i), _Bracket):
                            raise _Unreadable
                        i += 1
                    i += 2
            if text.at(i) != ("symbol", ","):
                break
            i += 1
        if recursive:
            known = known | {name for name, _ in items}
        for name, body in items:
            self.query(body, known)
            known = known | {name}
        return i, known

    def level(self, text: _Bracket, i: int, known: frozenset, *, in_list: bool) -> None:
        """The items from i on: a query, or with `in_list` a list of tables in brackets."""
        table_next, query_next = in_list, not in_list
        while i < len(text.items):
            word, group = text.word(i), text.group(i)
            if table_next:
                i, table_next = self.table(text, i, known), False
                continue
            if query_next:
                if group is not None:
                    self.query(group, known)
                elif word == "table":
                    in_list = table_next = True
                elif word not in ("select", "values"):
                    raise _Unreadable
                query_next = False
            elif isinstance(text.at(i), _Bracket):
                self.expression(text.at(i), known, text.word(i - 1))
            elif word in SET_WORDS:
                in_list, query_next = False, True
                i += text.word(i + 1) in ("all", "distinct")
            elif word == "from" and not text.is_operator(i):
                in_list = table_next = True
            elif in_list and (word == "join" or text.at(i) == ("symbol", ",")):
                table_next = True
            elif (word in LIST_ENDS or (word in ("group", "order") and text.word(i + 1) == "by")
                  or (word == "for" and text.word(i - 1) != "collation")):
                in_list = False
            i += 1
        if table_next or query_next:
            raise _Unreadable

    def table(self, text: _Bracket, i: int, known: frozenset) -> int:
        """The table, function or bracket at i in a list of tables: the index behind it."""
        i += text.word(i) in ("lateral", "only")
        if text.word(i) == "rows" and text.word(i + 1) == "from" and text.group(i + 2):
            i += 2
        group = text.group(i)
        if group is not None:
            if group.is_query():
                self.query(group, known)
            else:
                self.level(group, 0, known, in_list=True)
            return i + 1
        parts = [self.name(text, i)]
        while text.at(i + 1) == ("symbol", "."):
            i += 2
            parts.append(self.name(text, i))
        called, follower = text.group(i + 1), text.at(i + 1)
        if called is not None:                                       # a function
            self.expression(called, known, text.word(i))
            return i + 2
        if isinstance(follower, tuple) and follower[0] == "operator" and follower[1] != "*":   # as in U&"name"
            raise _Unreadable
        if len(parts) > 1 or parts[0] not in known:
            self.found.append(tuple(parts))
        return i + 1

    def expression(self, text: _Bracket, known: frozenset, before: str) -> None:
        """A bracket in an expression; `before` is the key word in front of it."""
        if text.opened == "(" and text.is_query():
            self.query(text, known)
            return
        for i, item in enumerate(text.items):
            word = text.word(i)
            if isinstance(item, _Bracket):
                self.expression(item, known, text.word(i - 1))
            elif (word == "from" and not text.is_operator(i) and before not in FROM_IN_ARGUMENTS
                  or word == "select" or word in SET_WORDS):
                raise _Unreadable

    @staticmethod
    def name(text: _Bracket, i: int) -> str:
        item = text.at(i)
        if not isinstance(item, tuple) or item[0] not in ("word", "quoted"):
            raise _Unreadable
        return item[1]


def relations(sql: str) -> list[tuple[str, ...]] | None:
    """The relations of a query that no WITH item of its own covers, in the order of the text and each as a tuple of its
    parts, folded as PostgreSQL folds names. None when the text is not one query that this module can read."""
    reader = _Reader()
    try:
        reader.query(_brackets(sql), frozenset())
    except (_Unreadable, RecursionError):
        return None
    return reader.found


def _parameter(sql: str) -> str:
    """The first parameter of the query, `:name` or `$1`, or "". The second colon of a cast (`x::date`) begins none."""
    tokens = origin.tokens(sql)
    return next((text for i, (kind, text) in enumerate(tokens)
                 if kind == "param" and (i == 0 or tokens[i - 1] != ("symbol", ":"))), "")


def refuse(option: str, path, sql: str, tables) -> None:
    """OutsideFixture (exit 2) unless the query reads nothing but `tables`, as far as its text shows, and has no
    parameter: the searches bind only the values of their own tables."""
    own, name, found = ", ".join(tables), Path(path).name, relations(sql)
    if found is None:
        raise OutsideFixture(option, path, "it cannot be told from the text which tables the query reads",
                             f"write one plain SELECT over {own} into {name}")
    outside = dict.fromkeys(relation for relation in found if len(relation) > 1 or relation[0] not in tables)
    if outside:
        shown = [".".join(relation) for relation in outside]
        shown = console.listed([text if _PRINTABLE.fullmatch(text) else "(a name with other characters)" for text in shown])
        only_schema = all(relation[-1] in tables for relation in outside)
        raise OutsideFixture(option, path, f"the query reads {shown}, but this search has only the tables that it generates ({own})",
                             f"remove the schema from the table names in {name} for this search" if only_schema else
                             f"use only these tables in {name}, without a schema")
    parameter = _parameter(sql)
    if parameter:
        raise OutsideFixture(option, path, f"the query has the parameter {parameter}, and this search sets none",
                             f"write a value in place of {parameter} in {name} for this search")
