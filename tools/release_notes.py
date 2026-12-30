"""Turn docs/releases/<tag>.md into the text of the release page, and request the links of that text once.

A relative link works in the file but not on the release page: GitHub resolves it there without the tag and the
folder, and the reader gets a 404. So every link into the repository is written with the tag. A link that does
not lead to a file or folder of the tag is refused before anything is published.
"""

from __future__ import annotations

import argparse
import http.client
from pathlib import Path, PurePosixPath
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

if __package__:
    from . import build_antigravity_package as package
    from . import build_release_zip as archive
else:
    import build_antigravity_package as package
    import build_release_zip as archive

REPO = package.REPO_URL
IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")
# [label]: target "title", also in a quote or a list item and with the target on the next line. [^1]: is a footnote, and a
# line that goes on with other words is text.
DEFINITION_RE = re.compile(r"^(?:[ \t]*(?:>|(?:[-*+]|\d{1,9}[.)])(?=[ \t])))*[ \t]*\[(?!\^[^\s\]]+\])[^\]\n]+\]:"
                           r"(?:[ \t]*\n(?:[ \t]*>)*)?[ \t]*<?((?<=<)[^<>\n]+|(?<!<)[^\s<]\S*)>?(?=[ \t]*$|[ \t]+[\"'(])", re.M)
TAG_RE = re.compile(r"<(?:a|img|video|audio|source|track)(?=[\s/])(?:[^>\"']|\"[^\"]*\"|'[^']*')*", re.I)
ATTRIBUTE_RE = re.compile(r"\s(href|src|poster|srcset)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\"'\s>]+))|\"[^\"]*\"|'[^']*'", re.I)
CANDIDATE_RE = re.compile(r"(?:^|,)\s*([^\s,]+)")     # one picture of a srcset
WHOLE_RE = re.compile(r"\s*(\S(?:.*\S)?)\s*", re.S)
_PART = r"[^\s<>\"'\[\]()]"
BARE_RE = re.compile(rf"https?://(?:{_PART}|\((?:{_PART}|\({_PART}*\))*\))+(?<![.,;:!?*_~])")     # with balanced parentheses
CONTAINER_RE = re.compile(r" {0,3}(?:(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)|\[\^[^\s\]]+\]:)")     # a list item or a footnote


def _without_indented_code(text: str) -> str:
    """The text with indented code blanked out; positions stay the same. Such a block starts after an empty line, with four
    blanks or a tab. Below a list item or a footnote an indented line is part of its text and stays."""
    lines, fence, container, paragraph = text.split("\n"), None, False, False
    for index, line in enumerate(lines):
        if fence is not None:
            fence = None if package._closes_fence(line, fence) else fence
        elif not line.strip():
            paragraph = False
        elif re.match(r" {4}| {0,3}\t", line) and not container and not paragraph:
            lines[index] = " " * len(line)
        else:
            container = bool(CONTAINER_RE.match(line)) or container and (paragraph or line.startswith(("  ", "\t")))
            paragraph, fence = True, package._fence_marker(line)
    return "\n".join(lines)


def _prose(text: str) -> str:
    """The text with everything inside code blanked out; positions stay the same."""
    kept = list(re.sub(r"[^\n]", " ", text))
    for start, end in package._prose_blocks(text):
        kept[start:end] = text[start:end]
        for first, last in package._code_spans(text[start:end]):
            kept[start + first:start + last] = " " * (last - first)
    return "".join(kept)


def destinations(text: str) -> list[tuple[int, int]]:
    """Where the targets of links and images stand: inline, reference definitions and HTML, but not in code."""
    text = _without_indented_code(text)
    prose = _prose(text)
    found = set(package.link_destinations(text))
    found.update(match.span(1) for match in DEFINITION_RE.finditer(prose))
    for tag in TAG_RE.finditer(prose):
        for attribute in ATTRIBUTE_RE.finditer(tag[0]):
            if attribute[1]:             # not only a quoted value of another attribute
                value = attribute.lastindex or 0
                start = tag.start() + attribute.start(value)
                targets = CANDIDATE_RE if attribute[1].lower() == "srcset" else WHOLE_RE
                found.update((start + match.start(1), start + match.end(1)) for match in targets.finditer(attribute[value]))
    return sorted(found)


def page_text(text: str, tag: str, paths: set[str]) -> str:
    """The notes with absolute links; `paths` are the files of the tag."""
    source = f"docs/releases/{tag}.md"
    folders = {parent.as_posix() for path in paths for parent in PurePosixPath(path).parents}
    pieces, last = [], 0
    for start, end in destinations(text):
        target = text[start:end]
        if package.SCHEME_RE.match(target):
            continue
        try:
            parsed = (source, target, False) if target.startswith("#") else package._resolve_link(source, target)
        except package.BuildError:
            parsed = None
        path, fragment, folder = parsed or ("", "", False)
        if path in paths and not folder:
            kind = "raw" if path.lower().endswith(IMAGES) else "blob"
        elif path in folders:
            kind = "tree"
        else:
            raise ValueError(f"{source}: the link {target} does not lead to a file of {tag}. "
                             "Correct it before publishing")
        where = "" if path == "." else "/" + quote(path, safe=package.SAFE_URL_CHARS)
        pieces.extend((text[last:start], f"{REPO}/{kind}/{tag}{where}{fragment}"))
        last = end
    pieces.append(text[last:])
    return "".join(pieces)


def read(repo: Path, tag: str, commit: str) -> str:
    """The text of the release page for the notes of this commit."""
    listed = archive._git(repo, "ls-tree", "-r", "-z", "--name-only", commit)
    paths = {name for name in listed.decode("utf-8").split("\0") if name}
    text = archive._git(repo, "show", f"{commit}:docs/releases/{tag}.md").decode("utf-8")
    return page_text(text, tag, paths)


def links(text: str) -> list[str]:
    """Every http(s) address the page links to, without its #fragment, once and in order."""
    spans, prose = destinations(text), _prose(_without_indented_code(text))
    for start, end in spans:     # found already: not a second time without its last letters
        prose = prose[:start] + " " * (end - start) + prose[end:]
    spans += [match.span() for match in BARE_RE.finditer(prose)]
    urls = [text[start:end].partition("#")[0] for start, end in sorted(spans)]
    return list(dict.fromkeys(url for url in urls if url.startswith(("https://", "http://"))))


def check_links(text: str, opener=None, own: str = REPO) -> tuple[int, list[str], list[str]]:
    """Request every link once: how many there are, the dead ones and those without a clear answer.

    An address of this repository must open. Another site may refuse a program or be down for a moment, so only
    404 and 410 count as dead there.
    """
    opener = opener or urllib.request.build_opener()
    urls, dead, unclear = links(text), [], []
    for url in urls:
        request = urllib.request.Request(quote(url, safe="%/:=&?~#+!$,;'@()*[]"),
                                         headers={"User-Agent": "semantic-crosscheck-release"})
        code = None
        try:
            with opener.open(request, timeout=30):
                continue
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
        except (OSError, ValueError, http.client.HTTPException):
            pass
        ours = url == own or url.startswith(own + "/")
        (dead if ours or code in (404, 410) else unclear).append(url)
    return len(urls), dead, unclear


def report_links(text: str) -> None:
    """Print the result of check_links; raise when a link is dead."""
    count, dead, unclear = check_links(text)
    print(f"Links of the release page: {count} requested, {len(dead)} dead, {len(unclear)} without a clear answer")
    for url in unclear:
        print(f"  open it yourself: {url}")
    if dead:
        raise ValueError(f"dead links on the release page: {' '.join(dead)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", required=True, help="release tag, for example v1.2.3")
    parser.add_argument("--repo", type=Path, default=archive.ROOT, help="clone that has the tag")
    parser.add_argument("--check-links", action="store_true", help="request each link once instead of printing the text")
    args = parser.parse_args(argv)
    try:
        text = read(args.repo, args.tag, archive.resolve_commit(args.repo, f"refs/tags/{args.tag}"))
        if args.check_links:
            report_links(text)
        else:
            sys.stdout.buffer.write(text.encode("utf-8"))
    except ValueError as exc:
        print(f"release_notes: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError):  # their texts may name a local path
        print(f"release_notes: cannot read the tag or the notes of {args.tag} in this clone", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
