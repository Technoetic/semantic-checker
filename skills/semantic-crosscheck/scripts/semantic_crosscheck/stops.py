"""What a stage says when it stops before its checks: the option, table, file argument or variable to look at.

The optional stages keep fixed reason codes, because an error text can quote what was typed (a password behind a mistyped
option) or what a local file holds. The words of the engine itself are no such values: the options of the stage, the
tables of crosscheck.toml, the environment variables, and an error text that stands literally in the code. This module
names the place with those words only. What was typed and what a file holds is not repeated, with three exceptions: the
entry of crosscheck.toml that a configuration error names, which every other stage prints too, the name and the keys of a
second configuration file (config.load_other), and the tables in a query of counterexample that its search does not have
(fixture_relations).
"""

import argparse
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import FunctionType

from . import db
from .config import TABLES
from .console import expand
from .result import EXIT_ENV, StageError

ROOT = Path(__file__).resolve().parents[4]
ENGINE = Path(__file__).resolve().parents[1]
FROM_CONFIG = ("--config", "--universe")   # the options that only a stage with a configuration can use
SHARED = (*FROM_CONFIG, "--out", "--quiet")
PATHS = {"FILE", "DIR", "PATH", "OLD_TOML", "SNAPSHOT.json"}   # the metavars of options that take a path
NOT_READ = {"--out", "--export", "--snapshot", "--write-lock", "--receipt", "--decisions-md", "--home",   # written to,
            "--to-sql", "--sarif"}                                             # or looked for beside crosscheck.toml
PAGES = {"cube-install": "commands/xc-install.md", "challenge": "docs/challenge-contract.md",   # the pages that are not
         "signature": "docs/challenge-contract.md", "report-audit": "docs/report-meta-audit.md",   # named like the stage
         "pairs": "docs/pair-source-binding.md"}
_OPTION = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")
_TABLE = re.compile(r"\[[a-z_]+(?:\.[a-z_]+)*\]")
_VARIABLE = re.compile(r"\bSXC_[A-Z0-9_]+")
_ENTRY = re.compile(r"crosscheck\.toml \[([a-z0-9_.\[\] -]{1,120}?)\]: ")


@dataclass(frozen=True)
class Stop:
    """The next step, the names for the detail of the check (option, table, variable) and the entry of crosscheck.toml."""
    next_step: str
    names: dict = field(default_factory=dict)
    ref: str = ""


def document(stage: str) -> str:
    """The page that describes the stage, relative to the plugin: its command, or its page below docs/."""
    names = (PAGES.get(stage, ""), f"commands/xc-{stage}.md", f"docs/{stage}.md", f"docs/stages/{stage}.md")
    return next((name for name in names if name and (ROOT / name).is_file()), "docs/reference/cli.md")


def command(cli, stage: str):
    """The parser of one stage of sxc.py: a refusal names options from it and from nowhere else."""
    return next(a for a in cli._actions if isinstance(a, argparse._SubParsersAction)).choices[stage]


def _join(names) -> str:
    return ", ".join(dict.fromkeys(names))


def _own(command) -> dict:
    """{option: argparse action} of the stage without --help, the options that all stages share last."""
    own = {name: action for action in command._actions for name in action.option_strings if name not in ("-h", "--help")}
    return dict(sorted(own.items(), key=lambda item: item[0] in SHARED))


def not_taken(stage: str, options: list[str], takes_config: bool) -> Stop:
    """--config or --universe for a stage that cannot use it."""
    names = _join(options)
    why = "does not take this option" if takes_config else "reads no crosscheck.toml"
    return Stop(f"{names}: {stage} {why}. Leave it out, then rerun {stage}", {"option": names})


def _wanted(action) -> str:
    """What an option or a positional argument takes, from the parser's own definition."""
    if action.choices:
        return "one of " + ", ".join(map(str, action.choices))
    if action.nargs == 0:
        return "no value"
    return {int: "a whole number", float: "a number"}.get(action.type, "one value")


def refused(stage: str, message: str, command, argv=(), *, takes_config: bool = True) -> Stop:
    """The stop for a command line that the stage's parser refuses. argparse's message quotes what was typed, so only
    names that the parser itself holds are taken from it; `message` is empty when the stage refused the call itself."""
    own, again = _own(command), f"then rerun {stage}"
    places = {a.dest: "|".join(map(str, a.choices or [a.dest])) for a in command._actions if not a.option_strings}
    known = {**{name: name for name in own}, **places}
    typed = [token.partition("=")[0] for token in argv if isinstance(token, str) and token.startswith("--")]
    foreign = [name for name in FROM_CONFIG if name in typed and not (takes_config and name in own)]
    if foreign:
        return not_taken(stage, foreign, takes_config)
    head, _, rest = message.partition(": ")
    if head == "the following arguments are required":
        names = _join(known[name] for name in rest.split(", ") if name in known)
        return Stop(f"{names}: {stage} cannot run without {'them' if ', ' in names else 'it'}. See {document(stage)}, "
                    f"{again}", {"option": names})
    if head.startswith("one of the arguments "):
        names = _join(name for name in head.split() if name in own)
        return Stop(f"{names}: {stage} needs one of them. See {document(stage)}, {again}", {"option": names})
    if head.startswith("argument "):
        name = head.removeprefix("argument ").split("/")[0]
        if name in known and rest.startswith("not allowed with argument "):
            names = _join([name, *(other for other in rest.split() if other in own)])
            return Stop(f"{names}: only one of them at a time. Leave the other out, {again}", {"option": names})
        if name in known:
            action = own.get(name) or next(a for a in command._actions if a.dest == name)
            return Stop(f"{known[name]}: takes {_wanted(action)}. Correct it, {again}", {"option": known[name]})
    twice = _join(name for name in own if typed.count(name) > 1)
    if twice and not message:
        return Stop(f"{twice}: given more than once. Give it once, {again}", {"option": twice})
    if message.startswith(("unrecognized arguments", "ambiguous option")):
        options = _join(name for name in own if takes_config or name not in FROM_CONFIG)
        return Stop(f"{stage} has these options: {options}. Correct the command line, {again}")
    return Stop(f"compare the command line with {document(stage)}, {again}")


def _inputs(args, command) -> list[tuple[str, list[str]]]:
    """The given options whose value is a file or directory that the stage reads, each with its paths."""
    found = []
    for name, action in _own(command).items():
        value = getattr(args, action.dest, None)
        if action.metavar in PATHS and name not in NOT_READ and value:
            found.append((name, [value] if isinstance(value, str) else [v for v in value if isinstance(v, str)]))
    return found


def _exists(path: str) -> bool:
    try:
        return Path(path).exists()
    except (OSError, ValueError):
        return False


def _absent(args, command) -> str:
    """The given input options whose file does not exist."""
    return _join(name for name, paths in _inputs(args, command) if not all(map(_exists, paths)))


def _no_file(stage: str, options: str) -> Stop:
    return Stop(f"{options}: there is no such file or directory. Check the path, then rerun {stage}", {"option": options})


def _own_words(cause) -> str:
    """The text of a StageError when it stands literally in the engine code that raised it, without the entry of
    crosscheck.toml or the stage's name in front. Such a text holds no value. A text that was put together at run time
    gives "", and so does a bare reason code."""
    if not isinstance(cause, StageError):
        return ""
    text = str(cause)
    entry = _ENTRY.match(text)
    text = text[entry.end():] if entry else text
    codes, last, frame = [], None, cause.__traceback__
    while frame is not None:
        if ENGINE in Path(frame.tb_frame.f_code.co_filename).resolve().parents:
            last = frame.tb_frame
            codes.append(last.f_code)
        frame = frame.tb_next
    if last is not None:   # the text can come from a helper that has returned already
        codes += [value.__code__ for value in list(last.f_globals.values()) if isinstance(value, FunctionType)]
    if not any(type(known) is str and known == text for code in codes for known in code.co_consts):
        return ""
    words = text if entry else re.sub(r"^[a-z][a-z0-9-]*(?: [a-z]+)?: ", "", text)
    return words if " " in words else ""


def _names(text: str) -> dict:
    """The options, tables and variables in one of the engine's own texts, as the detail of a check."""
    found = {"option": _join(_OPTION.findall(text)), "table": _join(_TABLE.findall(text)),
             "variable": _join(_VARIABLE.findall(text))}
    return {kind: names for kind, names in found.items() if names}


def shown_variable(name: str) -> str:
    """What is printed for the name after --dsn-env: the name itself if it has the form of the engine's own variables
    (SXC_...). Anything else can be a piece of a connection string and is not repeated."""
    return name if _VARIABLE.fullmatch(name) else "the variable of --dsn-env"


def _database(stage: str, args, command, cfg, *, only_unset: bool = False) -> Stop | None:
    """The stop for a stage without its database. A variable that stands in crosscheck.toml is called by its name."""
    option = _own(command).get("--dsn-env")
    if option is None and cfg is None:
        return None
    variable = cfg.source.dsn_env if option is None else args.dsn_env
    name = variable if option is None else shown_variable(variable)
    names = {"variable": variable} if name == variable else {"option": "--dsn-env"}
    if not os.environ.get(variable):
        return Stop(f"{name} is not set. Set it to the connection string of the database for {stage}, then rerun {stage}",
                    names)
    if only_unset:
        return None
    return Stop(f"{name}: its database could not be used. Check that the server runs, that it is PostgreSQL 17 or later and "
                f"that the role may log in, then rerun {stage}", names)


def run(stage: str, args, work, *given):
    """work(*given), the work of a stage. When a connection to its database ended meanwhile, that is the stop, also where the
    stage caught the error and went on: what it says without its database proves nothing."""
    db.LOST.clear()
    result, variable = None, ""
    try:
        result = work(*given)
    except Exception as e:
        variable = getattr(e, "connection_of", "")
        if not (db.LOST or variable):
            raise
    variable = db.LOST[0] if db.LOST else variable
    if not variable:
        return result
    name = shown_variable(variable) if hasattr(args, "dsn_env") else variable
    lost = StageError(f"The connection to the database of {name} was lost while the stage ran", EXIT_ENV)
    lost.detail = {"reason": "connection_lost"}
    lost.names = {"variable": name} if name == variable else {"option": "--dsn-env"}
    lost.next_action = f"check the server, then rerun {stage}"
    if any(c.detail.get("reason") == "owned_schema_cleanup_failed" for c in getattr(result, "checks", ())):   # cube-replay
        lost.next_action += "; the schemas sxc_replay_... of this run can still be in that database"
    raise lost


def _no_universe(stage: str, args, cfg) -> Stop | None:
    """The stop for an id after --universe that the loaded configuration does not have."""
    if cfg is None or not getattr(args, "universe", None) or args.universe in cfg.universes:
        return None
    return Stop(f"--universe: crosscheck.toml has no [universes.<id>] table for this id. Correct the id, then rerun {stage}",
                {"option": "--universe"})


def stopped(stage: str, args, cause: BaseException, command, *, takes_config: bool = True, cfg=None) -> Stop:
    """The stop for an exception that ended a stage whose error texts are not printed."""
    typed = [name for name in FROM_CONFIG if getattr(args, name[2:], None)]
    if typed and not takes_config:
        return not_taken(stage, typed, takes_config)
    while isinstance(cause.__context__, StageError) and not _own_words(cause):   # a reason code stands in its place
        cause = cause.__context__
    again, own = f"then rerun {stage}", _own(command)
    text = str(cause) if isinstance(cause, StageError) else ""
    unknown = _no_universe(stage, args, cfg)
    if unknown is not None:
        return unknown
    told = getattr(cause, "next_action", "")
    if told:   # a refusal that names place and next step itself
        return Stop(f"{text}. {told[0].upper()}{told[1:]}", getattr(cause, "names", {}))
    entry, words = _ENTRY.match(text), _own_words(cause)
    if entry:   # cfg is None: the file did not load, so doctor stops at the same error, and it prints the text
        why = words or ("doctor with the same --config prints why" if cfg is None else f"see {document(stage)}")
        return Stop(f"[{entry[1]}] in crosscheck.toml is refused: {why}. Correct it, {again}", ref=entry[1])
    if takes_config and cfg is None and text.startswith("crosscheck.toml: "):
        return Stop(f"--config: crosscheck.toml cannot be read; doctor with the same --config prints why. Correct it, "
                    f"{again}", {"option": "--config"})
    if takes_config and text.startswith("no crosscheck.toml "):
        return Stop(f"--config: there is no crosscheck.toml in this directory. Pass --config PATH, {again}",
                    {"option": "--config"})
    absent = _absent(args, command)
    if getattr(args, "config", None) and not _exists(args.config):
        absent = _join(["--config", *([absent] if absent else [])])
    if absent:
        return _no_file(stage, absent)
    names, given = _names(words), _join(name for name, _ in _inputs(args, command))
    environment = getattr(cause, "exit_code", None) == EXIT_ENV
    database = _database(stage, args, command, cfg) if environment and not words else None
    if database is not None:
        return database
    if words:
        what, _, command_line = words.partition(": <python> ")
        if command_line:   # at the end of the line, so that it can be copied
            return Stop(f"{what}. Run this command, {again}: <python> {command_line}", names)
        place = "" if names or environment or not given else f"{given}: "
        return Stop(f"{place}{words}. See {document(stage)}, {again}", names or ({"option": given} if place else {}))
    options = _join(name for name in _OPTION.findall(text) if name in own)
    tables = _join(name for name in _TABLE.findall(text) if name.strip("[]").split(".")[0] in TABLES)
    if options or tables or given:
        kind = "option" if options or not tables else "table"
        named = options or tables or given
        return Stop(f"{named}: refused. Compare it with {document(stage)}, {again}", {kind: named})
    return Stop(f"compare the call with {document(stage)}, {again}")


def console(stage: str, reason: str, stop: Stop, *, quiet: bool = False) -> str:
    """The console text of the stages that stop without a result: the summary line, then the next step."""
    names = "".join(f" {kind}={named}" for kind, named in stop.names.items())
    line = f"[sxc {stage.replace('-', '_')}] ERROR {reason}{names}" + (f"  [{stop.ref}]" if stop.ref else "")
    return f"{line}\n" if quiet else f"{line}\n  next: {expand(stop.next_step)}\n"


def after_run(stage: str, args, res, command, cfg=None) -> Stop | None:
    """The stop behind a result without a verdict: the exception that the stage turned into a reason code
    (`res._stopped_by`), a variable that is not set, or an input file that does not exist. None when none is known."""
    if res.status not in ("not_run", "error"):
        return None
    cause = getattr(res, "_stopped_by", None)
    if cause is not None:
        return stopped(stage, args, cause, command, cfg=cfg)
    reasons = {str(c.detail.get("reason", "")) for c in res.checks}
    if "runtime_dependency_or_connection_failed" in reasons:   # cube-replay: only the unset variable is certain
        return _database(stage, args, command, cfg, only_unset=True)
    if any(reason.startswith("no_") for reason in reasons):    # no_cases, no_claims, no_universes: nothing was asked for
        return None
    absent = _absent(args, command)
    return _no_file(stage, absent) if absent else None


def next_step(stage: str, args, message: str, command, *, takes_config: bool = True, cfg=None) -> str:
    """The next step under an error text that the stage prints itself."""
    typed = [name for name in FROM_CONFIG if getattr(args, name[2:], None)]
    if typed and not takes_config:
        return not_taken(stage, typed, takes_config).next_step
    unknown = _no_universe(stage, args, cfg)
    if unknown is not None:
        return unknown.next_step
    absent = _absent(args, command)
    if absent:
        return _no_file(stage, absent).next_step
    database = _database(stage, args, command, cfg, only_unset=True)
    if database is not None and database.next_step.partition(". ")[0] in message:   # "<variable> is not set"
        return database.next_step
    entry = _ENTRY.match(message)
    place = f"[{entry[1]}] in crosscheck.toml" if entry else "what the message names"
    return f"correct {place}, then rerun {stage}"
