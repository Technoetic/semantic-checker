#!/usr/bin/env python3
"""Write and check the lock files requirements/*.lock.txt.

requirements/<name>.txt names the direct packages with exact versions. Its lock file requirements/<name>.lock.txt adds
every package these bring in, with the SHA-256 of each published file, for all platforms and for Python 3.11 and
later. CI installs from the lock files with `pip install --require-hashes`; the plain files stay for users.

    python tools/lock_requirements.py check               standard library only, no network
    python tools/lock_requirements.py update              after a change in requirements/<name>.txt
    python tools/lock_requirements.py update --upgrade    also moves the indirect packages to their newest versions

`check` compares the direct packages, the versions, the form and the `# via` lines: a package that such a line names must be
there, and every other one must come from a direct package. A package that stands in several lock files has the same hashes in
all of them. A wrong hash in all of them, and a missing package that no line names, stop `pip install --require-hashes`, not
this check.

`update` needs uv in the version below (`python -m pip install uv==<version>`), because another version may write the
files differently. Exit codes: 0 the files agree, 1 they do not, 2 a file cannot be read, or uv is missing or failed.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UV_VERSION = "0.14.0"
PYTHON_VERSION = "3.11"             # the oldest supported version; markers cover the later ones
INDEX = "https://pypi.org/simple"
SUFFIX = ".lock.txt"
UPDATE = "python tools/lock_requirements.py update"
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)\s*(?:;\s*(.+))?")
_HASH = re.compile(r" {4}--hash=sha256:([0-9a-f]{64})")
_VIA = re.compile(r" {4}# (?:via(?: (.+))?|  (.+))")
_PARENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")    # in a `# via` line, before extras and markers


class LockError(Exception):
    """A requirement file or a lock file that cannot be read; the message names the file and the line."""


@dataclass
class Locked:
    version: str
    marker: str
    hashes: set[str] = field(default_factory=set)
    via: list[str] = field(default_factory=list)

    @property
    def direct(self) -> bool:
        return any(source.startswith("-r ") for source in self.via)

    @property
    def parents(self) -> set[str]:
        """The packages that bring this one in."""
        return {_name(match[0]) for match in map(_PARENT.match, self.via) if match}


def _name(raw: str) -> str:
    return re.sub(r"[-_.]+", "-", raw).lower()


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:     # its text can name the local folder
        raise LockError(f"requirements/{path.name}: cannot be read ({type(exc).__name__}).") from None


def read_plain(path: Path) -> dict[str, str]:
    """Package -> version of a requirements/<name>.txt, with the files it includes."""
    found: dict[str, str] = {}
    for number, raw in enumerate(_lines(path), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-r "):
            included = path.parent / line[3:].strip()
            if not included.is_file():
                raise LockError(f"requirements/{path.name}: line {number} includes {included.name}, and there is no such file.")
            found.update(read_plain(included))
            continue
        pin = _PIN.fullmatch(line)
        if pin is None:
            raise LockError(f"requirements/{path.name}: line {number} is not an exact version such as name==1.2.3.")
        found[_name(pin[1])] = pin[2]
    return found


def read_lock(path: Path) -> dict[str, Locked]:
    """Package -> entry of a lock file; every other kind of line (an index, an address, an option) is refused."""
    found: dict[str, Locked] = {}
    entry: Locked | None = None
    for number, raw in enumerate(_lines(path), 1):
        line = raw.removesuffix("\\").rstrip()
        if not line or (line.startswith("#") and entry is None):
            continue
        pin, digest, via = _PIN.fullmatch(line), _HASH.fullmatch(line), _VIA.fullmatch(line)
        if pin is not None:
            name = _name(pin[1])
            if name in found:
                raise LockError(f"requirements/{path.name}: line {number} names {name} a second time.")
            entry = found[name] = Locked(pin[2], pin[3] or "")
        elif digest is not None and entry is not None:
            entry.hashes.add(digest[1])
        elif via is not None and entry is not None:
            entry.via += [source for source in via.groups() if source]
        else:
            raise LockError(f"requirements/{path.name}: line {number} is not a pinned package, a hash or a comment. "
                            f"Run `{UPDATE}`.")
    return found


def _compare(plain: Path, lock: Path) -> tuple[list[str], dict[str, Locked]]:
    wanted, locked = read_plain(plain), read_lock(lock)
    where, source = f"requirements/{lock.name}", f"requirements/{plain.name}"
    lines = []
    for name, version in sorted(wanted.items()):
        if name not in locked:
            lines.append(f"{where}: {name} {version} from {source} is missing.")
        elif locked[name].version != version:
            lines.append(f"{where}: {name} is {locked[name].version}, but {source} says {version}.")
    for name, entry in sorted(locked.items()):
        if entry.direct and name not in wanted:
            lines.append(f"{where}: {name} is there as a direct package, but {source} does not name it.")
        if not entry.hashes:
            lines.append(f"{where}: {name} has no SHA-256.")
    needed = {parent for entry in locked.values() for parent in entry.parents} - set(locked)     # they are missing
    for parent in sorted(needed - set(wanted)):
        children = ", ".join(sorted(name for name, entry in locked.items() if parent in entry.parents))
        lines.append(f"{where}: {parent} is missing, although `# via` names it for {children}.")
    needed |= {name for name, entry in locked.items() if entry.direct}
    while more := {name for name, entry in locked.items() if name not in needed and entry.parents & needed}:
        needed |= more
    lines += [f"{where}: {name} is there, but no direct package brings it in (`# via`)." for name in sorted(set(locked) - needed)]
    return lines, locked


def check(root: Path) -> list[str]:
    """One line per difference between the plain files, the lock files and the lock files among each other."""
    folder = root / "requirements"
    plain = sorted(path for path in folder.glob("*.txt") if not path.name.endswith(SUFFIX))
    if not plain:
        raise LockError("requirements/: there is no requirement file.")
    lines: list[str] = []
    versions: dict[str, dict[tuple[str, str], str]] = {}
    hashes: dict[tuple[str, str], dict[frozenset[str], str]] = {}
    for path in plain:
        lock = folder / (path.stem + SUFFIX)
        if not lock.is_file():
            lines.append(f"requirements/{path.name}: there is no lock file {lock.name}.")
            continue
        found, locked = _compare(path, lock)
        lines += found
        for name, entry in locked.items():
            versions.setdefault(name, {}).setdefault((entry.version, entry.marker), lock.name)
            hashes.setdefault((name, entry.version), {}).setdefault(frozenset(entry.hashes), lock.name)
    for name, seen in sorted(versions.items()):
        if len(seen) > 1:
            lines.append(f"requirements/: {name} differs between the lock files: " + ", ".join(
                f"{version}{' ; ' + marker if marker else ''} in {file}" for (version, marker), file in sorted(seen.items())) + ".")
    for (name, version), seen in sorted(hashes.items()):
        if len(seen) > 1:
            lines.append(f"requirements/: {name} {version} has other hashes in {' than in '.join(sorted(seen.values()))}.")
    for lock in sorted(folder.glob("*" + SUFFIX)):
        if not (folder / (lock.name.removesuffix(SUFFIX) + ".txt")).is_file():
            lines.append(f"requirements/{lock.name}: there is no requirement file for it. Delete the lock file.")
    return lines


def update(root: Path, uv: str, upgrade: bool) -> None:
    """Rewrite every lock file with uv; without `upgrade` the locked indirect versions stay where they still fit."""
    folder = root / "requirements"
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("UV_")}
    version = subprocess.run([uv, "--version"], capture_output=True, text=True, env=env, check=True).stdout.split()
    if version[1:2] != [UV_VERSION]:
        raise LockError(f"uv {' '.join(version[1:2])} is installed, but the lock files are written with uv {UV_VERSION}. "
                        f"Run `python -m pip install uv=={UV_VERSION}`.")
    for path in sorted(folder.glob("*.txt")):
        if path.name.endswith(SUFFIX):
            continue
        lock = path.stem + SUFFIX
        subprocess.run([uv, "pip", "compile", "--quiet", "--no-config", "--universal", "--generate-hashes",
                        "--python-version", PYTHON_VERSION, "--default-index", INDEX,
                        "--custom-compile-command", UPDATE, *(["--upgrade"] if upgrade else []),
                        path.name, "--output-file", lock], cwd=folder, env=env, check=True)
        data = (folder / lock).read_bytes()
        (folder / lock).write_bytes(data.replace(b"\r\n", b"\n"))
        print(f"requirements/{lock}: written")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("action", choices=("check", "update"))
    parser.add_argument("--upgrade", action="store_true", help="with update: newest versions of the indirect packages")
    parser.add_argument("--uv", default="uv", help="with update: the uv program (default: uv on PATH)")
    parser.add_argument("--repo", type=Path, default=ROOT, help="repository root (default: this checkout)")
    args = parser.parse_args(argv)
    root = args.repo.resolve()
    if args.upgrade and args.action != "update":
        parser.error("--upgrade needs update")
    try:
        if args.action == "update":
            uv = shutil.which(str(args.uv))
            if uv is None:
                print(f"lock files: uv is not on PATH. Run `python -m pip install uv=={UV_VERSION}`.", file=sys.stderr)
                return 2
            update(root, uv, args.upgrade)
        lines = check(root)
    except LockError as exc:
        print(f"lock files: {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"lock files: uv ended with exit code {exc.returncode}. Its message stands above.", file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    print(f"lock files: {len(lines)} difference(s). Run `{UPDATE}`. For a package that only the lock files name, add "
          "`--upgrade`." if lines
          else "lock files: direct packages, versions, form and `# via` lines agree (pip compares the hashes with the files)")
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
