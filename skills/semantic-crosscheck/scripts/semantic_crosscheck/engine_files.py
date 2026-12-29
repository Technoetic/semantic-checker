"""Which files of this plugin can change the outcome of a stage, read from the code and not from a list.

provenance.engine_fingerprint hashes what files() returns. For the pipeline the search starts at sxc.py. It follows every
import of the package, also one inside a function and one whose name comes from a table (`PIPELINE[stage]`), and it adds
the files that a reached module names in quotes: worker scripts, adapters and data files. One import whose target cannot
be read from the code makes every file count, and so does an import of another file or folder beside these modules.

A single import is left out: sxc.py loads optional_stages.py only for a command line that does not start with a stage of
the pipeline. So a change in an optional stage, its options or its texts leaves the stored results of the pipeline valid,
unless a module of the pipeline imports the changed one. Some optional stages record the files of
their own; config.md names them ("What the engine fingerprint covers").
"""

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "semantic_crosscheck"
ENTRY = "sxc"                      # scripts/sxc.py: the command line and the pipeline
OTHERS = "optional_stages"         # the command line of all other stages
NODE_PINS = ("package.json", "package-lock.json")   # what Node.js loads for the files of an adapter
_IMPORTS = set("import_module __import__".split())   # one text each: a name of these in quotes counts as hidden (_hidden)
_BUILTIN = set("exec eval".split())
_RUNS = _BUILTIN | set("run_path run_module exec_module load_module spec_from_file_location spec_from_loader "
                       "SourceFileLoader SourcelessFileLoader".split())
_BY_NAME = re.compile(r"\b(?:" + "|".join(sorted(_IMPORTS | _RUNS)) + r")\b")
_FILE = re.compile(r"""["'/\\]([\w-]+(?:\.[\w-]+)+)["']""")
_DOTTED = re.compile(rf"\b{PACKAGE}\.(\w+)")
_CHANGES = {"update", "setdefault", "pop", "popitem", "clear"}   # methods that change a table


@dataclass(frozen=True)
class _Facts:
    """What one Python file names of this plugin."""
    imports: frozenset             # modules of the package, or names in its __init__.py
    at_start: frozenset            # those that are imported outside functions
    quoted: frozenset              # file names in quotes
    given: frozenset               # functions that import the module which their callers name
    taken: frozenset               # (module, name) of `from .module import name`
    outside: frozenset             # imports that belong neither to the package nor to sxc.py
    unknown: bool                  # an import whose target cannot be read


_CACHE: dict[bytes, _Facts] = {}


def _statements(body, at_start=True):
    """Every statement with everything that stands inside it, and whether it runs when the module is imported."""
    for node in body:
        yield node, at_start
        inner = at_start and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for block in ("body", "orelse", "finalbody", "handlers", "cases"):
            yield from _statements(getattr(node, block, ()), inner)


def _imported(node) -> tuple[set, set]:
    """({modules of the package}, {(module, name)}) of an import statement; "*" for what cannot be told."""
    if isinstance(node, ast.Import):
        parts = [alias.name.split(".") for alias in node.names]
        return {p[1] if len(p) > 1 else "__init__" for p in parts if p[0] == PACKAGE} | {ENTRY for p in parts if p == [ENTRY]}, set()
    module = node.module or ""
    if node.level == 0:
        if module == ENTRY:
            return {ENTRY}, {(ENTRY, alias.name) for alias in node.names}
        if module.split(".")[0] != PACKAGE:
            return set(), set()
        module = module[len(PACKAGE) + 1:]
    names = {alias.name for alias in node.names}
    if node.level > 1 or (not module and "*" in names):
        return {"*"}, set()
    return ({module.split(".")[0]}, {(module, name) for name in names}) if module else (names, set())


def _outside(node) -> set:
    """The first part of every other name that an import statement loads."""
    names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""] if node.level == 0 else []
    return {name.split(".")[0] for name in names} - {PACKAGE, ENTRY, ""}


def _tables(tree) -> dict:
    """{name: texts} of the tables {key: text} that the module defines once and never changes."""
    found, spoiled = {}, set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.Dict):
            texts = [v.value if isinstance(v, ast.Constant) else None for v in node.value.values]
            if None not in node.value.keys and all(isinstance(text, str) for text in texts):
                found[node.targets[0].id] = frozenset(texts)
    written = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)]
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load) and isinstance(node.value, ast.Name):
            spoiled.add(node.value.id)
        elif isinstance(node, ast.Attribute) and node.attr in _CHANGES and isinstance(node.value, ast.Name):
            spoiled.add(node.value.id)
    return {name: texts for name, texts in found.items() if written.count(name) == 1 and name not in spoiled}


class _ByName:
    """The imports of one module whose target is a text: import_module("..."), a text from a table, or a parameter for
    which every caller in the same module gives a text."""

    def __init__(self, tree):
        self.tree, self.tables = tree, _tables(tree)
        self.parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        self.names, self.given, self.unknown = set(), set(), False
        for node in ast.walk(tree):
            if self._hidden(node):
                self.unknown = True
            elif (isinstance(node, ast.Attribute) and node.attr in _IMPORTS) or (isinstance(node, ast.Name) and node.id in _IMPORTS):
                self._add(self._target(node))

    @staticmethod
    def _hidden(node) -> bool:
        """Code that is run or loaded in another way, or one of these functions under another name."""
        if isinstance(node, ast.alias):
            return node.name in _IMPORTS | _RUNS and node.asname not in (None, node.name)
        if isinstance(node, ast.Name):
            return node.id in _RUNS
        if isinstance(node, ast.Attribute):
            builtin = isinstance(node.value, ast.Name) and node.value.id in ("builtins", "__builtins__")
            return node.attr in _RUNS and (builtin or node.attr not in _BUILTIN)   # `cursor.exec()` runs no Python
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in _IMPORTS | _RUNS

    def _add(self, texts):
        if texts is None:
            self.unknown = True
            return
        for text in texts:
            parts = text.split(".")
            if parts[0] == PACKAGE:
                self.names.add(parts[1] if len(parts) > 1 else "__init__")
            elif text == ENTRY:
                self.names.add(ENTRY)

    def _target(self, node):
        call = self.parents.get(node)
        if not isinstance(call, ast.Call) or call.func is not node or len(call.args) != 1 or call.keywords:
            return None
        texts = self._texts(call.args[0])
        return self._from_callers(call.args[0]) if texts is None and isinstance(call.args[0], ast.Name) else texts

    def _texts(self, node):
        """Every text that the expression can have, None when that cannot be told."""
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else None
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            return self.tables.get(node.value.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = [node.left, node.right]
        elif isinstance(node, ast.JoinedStr):
            parts = [p.value if isinstance(p, ast.FormattedValue) and p.conversion == -1 and p.format_spec is None else p
                     for p in node.values]
        else:
            return None
        found = {""}
        for part in parts:
            texts = self._texts(part)
            if texts is None:
                return None
            found = {head + text for head in found for text in texts}
        return found

    def _from_callers(self, name):
        """The texts that all calls of the enclosing function give for this parameter."""
        function = self.parents.get(name)
        while function is not None and not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            function = self.parents.get(function)
        if not isinstance(function, ast.FunctionDef) or self.parents[function] is not self.tree or function.decorator_list:
            return None
        parameters = [a.arg for a in (*function.args.posonlyargs, *function.args.args)]
        if name.id not in parameters or any(isinstance(n, ast.Name) and n.id == name.id and not isinstance(n.ctx, ast.Load)
                                            for n in ast.walk(function)):
            return None
        place, found = parameters.index(name.id), set()
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Name) or node.id != function.name:
                continue
            call = self.parents[node]
            if not isinstance(call, ast.Call) or call.func is not node \
                    or any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
                return None
            given = call.args[place] if place < len(call.args) else next((k.value for k in call.keywords if k.arg == name.id), None)
            texts = None if given is None else self._texts(given)
            if texts is None:
                return None
            found |= texts
        self.given.add(function.name)
        return found


def _facts(source: bytes) -> _Facts:
    key = hashlib.sha256(source).digest()
    if key not in _CACHE:
        text = source.decode("utf-8-sig")
        tree = ast.parse(text)
        imports, at_start, taken, outside = set(_DOTTED.findall(text)), set(), set(), set()
        for node, start in _statements(tree.body):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules, names = _imported(node)
                imports |= modules
                taken |= names
                outside |= _outside(node)
                if start:
                    at_start |= modules
        by_name = _ByName(tree) if _BY_NAME.search(text) else None
        _CACHE[key] = _Facts(frozenset(imports | (by_name.names if by_name else set())), frozenset(at_start),
                             frozenset(_FILE.findall(text)), frozenset(by_name.given if by_name else ()), frozenset(taken),
                             frozenset(outside), "*" in imports or bool(by_name and by_name.unknown))
    return _CACHE[key]


def _data(folder: Path) -> list[Path]:
    """The files below a folder that are no Python source."""
    return [path for path in sorted(folder.rglob("*")) if path.is_file() and path.suffix not in (".py", ".pyc")
            and not {"__pycache__", "node_modules"} & set(path.relative_to(folder).parts)]


def files(skill: Path, module: str | None = None) -> dict[str, Path]:
    """{label: file} of what can change the outcome of the pipeline, or of the optional stage that `module` runs."""
    scripts, adapters = skill / "scripts", skill / "adapters"
    package = scripts / PACKAGE
    code = {path.stem: path for path in package.glob("*.py")}
    code[ENTRY] = scripts / "sxc.py"
    beside = {path.stem for path in scripts.iterdir()} - {PACKAGE, ENTRY}
    whole, extra = False, set()
    if module is None:
        todo = [ENTRY]
    else:   # the command line counts as two files with what they import at their start, without all the other stages
        extra = {ENTRY, OTHERS}
        todo = [module, *(name for part in sorted(extra) for name in _facts(code[part].read_bytes()).at_start if name not in extra)]
    reached: dict[str, _Facts] = {}
    while todo:
        name = todo.pop()
        if name in reached:
            continue
        if name not in code:      # a name that __init__.py defines, for example VERSION, or a folder of modules
            whole = whole or (package / name).is_dir()
            continue
        facts = reached[name] = _facts(code[name].read_bytes())
        whole = whole or facts.unknown or bool(facts.outside & beside)
        todo += [other for other in facts.imports if (name, other) != (ENTRY, OTHERS)]
        todo += [file.removesuffix(".py") for file in facts.quoted if file.endswith(".py") and file != "sxc.py"]
    for name, facts in reached.items():
        for function in facts.given:      # another module could call it with a name that is not known here
            word = re.compile(rf"\.\s*{function}\b")
            whole = whole or any((name, function) in others.taken or word.search(code[other].read_text(encoding="utf-8"))
                                 for other, others in reached.items() if other != name)
    if whole:
        found = {("python/" + path.relative_to(package).as_posix() if package in path.parents
                  else "scripts/" + path.relative_to(scripts).as_posix()): path for path in scripts.rglob("*.py")}
    else:
        found = {("scripts/" if name == ENTRY else "python/") + code[name].name: code[name] for name in {"__init__", *reached, *extra}}
    quoted = frozenset().union(*(facts.quoted for facts in reached.values()))
    for path in _data(package):
        if whole or path.name in quoted:
            found[path.relative_to(package).as_posix()] = path
    for folder in sorted(path for path in adapters.iterdir() if path.is_dir()):
        own = [path for path in _data(folder) if whole or (path.name in quoted and path.name not in NODE_PINS)]
        for path in own + [folder / name for name in NODE_PINS if own and (folder / name).is_file()]:
            found[path.relative_to(adapters).as_posix()] = path
    return dict(sorted(found.items()))
