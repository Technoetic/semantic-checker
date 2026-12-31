"""Check a downloaded release against a trusted local tag and its recorded CI results.

The ZIP is built again from the tag. With the same zlib it must be the same file, byte for byte. Another zlib
(Python 3.14 for Windows uses zlib-ng) compresses the same contents to other bytes; then every member is
compared and the result says "same contents, different compression".
"""

import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import tempfile
import zipfile
import zlib

if __package__:
    from . import build_release_zip as archive
else:
    import build_release_zip as archive


REPO = f"https://github.com/Technoetic/{archive.SLUG}"
V2_SCHEMA = "semantic-crosscheck-release/v2"
IDENTICAL = "byte-identical"
RECOMPRESSED = "same contents, different compression"
INTEGRATION_JOB = "integration / PostgreSQL 17, HermiT, Cube, Jena, ELK, Ontop, shacl-engine, demo end to end"
EXPECTED_JOBS = ({
    f"unit / {os} / Python {python}"
    for os in ("ubuntu-latest", "windows-latest", "macos-15-intel", "macos-15")
    for python in ("3.11", "3.13")
} | {INTEGRATION_JOB, "whitespace and leak scan", "static quality checks"})


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _positive(value):
    return type(value) is int and value > 0


def evidence_repository(tag):
    # Only the trusted tag selects the source. A release cannot mix the two identities.
    return "https://github.com/Technoetic/" + archive.release_slug(tag.removeprefix("v"))


def check_v2(doc, tag, commit, tree, tag_object):
    repository = evidence_repository(tag)
    if (doc["tree"] != tree or doc["tag_object"] != tag_object
            or not _sha(tree) or not _sha(tag_object) or not _positive(doc["pr_number"])):
        raise ValueError("tag object or release tree mismatch")
    runs = doc["runs"]
    expected = {"pull_request": "pull_request", "main_push": "push", "tag_dispatch": "workflow_dispatch"}
    if set(runs) != set(expected):
        raise ValueError("unexpected release CI event set")
    ids = []
    for label, event in expected.items():
        run = runs[label]
        ids.append(run["id"])
        if (not _positive(run["id"]) or not _positive(run["run_attempt"])
                or run["event"] != event or run["workflow"] != ".github/workflows/tests.yml"
                or run["tree"] != tree or not _sha(run["head_sha"])
                or run["url"] != f"{repository}/actions/runs/{run['id']}"
                or run["conclusion"] != "success"):
            raise ValueError("invalid CI run identity")
        if label == "pull_request":
            if not isinstance(run["ref"], str) or not run["ref"]:
                raise ValueError("missing PR ref")
        elif run["head_sha"] != commit or run["ref"] != ("main" if label == "main_push" else tag):
            raise ValueError("release job source mismatch")
        jobs = run["jobs"]
        if (len(jobs) != len(EXPECTED_JOBS) or {j["name"] for j in jobs} != EXPECTED_JOBS
                or len({j["id"] for j in jobs}) != len(jobs)
                or any(not _positive(j["id"]) or not _positive(j["run_attempt"])
                       or j["run_attempt"] > run["run_attempt"] or j["conclusion"] != "success" for j in jobs)):
            raise ValueError("incomplete CI jobs")
        stats = run["integration"]
        if (not _positive(stats["run"]) or any(type(stats[k]) is not int or stats[k] != 0
                for k in ("failures", "errors", "skipped")) or stats["checkout_tree"] != tree
                or not _sha(stats["checkout_sha"])
                or (label != "pull_request" and stats["checkout_sha"] != commit)):
            raise ValueError("incomplete integration test results")
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate CI runs")


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate evidence field")
        result[key] = value
    return result


def check_evidence(doc, tag, commit, checksum, *, tree=None, tag_object=None):
    repository = evidence_repository(tag)
    if (doc["repository"] != repository or doc["release"] != tag
            or doc["commit"] != commit or doc["archive"]["sha256"] != checksum):
        raise ValueError("wrong repository, version, source or ZIP digest")
    if doc.get("schema") == V2_SCHEMA:
        check_v2(doc, tag, commit, tree, tag_object)
        return
    if "schema" in doc:
        raise ValueError("unsupported release evidence schema")
    for event in ("pull_request", "main_push", "tag_push"):
        run = doc["runs"][event]
        jobs = run["jobs"]
        if event != "pull_request" and run["head_sha"] != commit:
            raise ValueError("release job source mismatch")
        if run["conclusion"] != "success" or not jobs or any(j["conclusion"] != "success" for j in jobs):
            raise ValueError("incomplete CI results")
        if not run["url"].startswith(repository + "/actions/runs/"):
            raise ValueError("unexpected workflow repository")
        stats = run["integration"]
        if (type(stats["run"]) is not int or stats["run"] < 1
                or any(stats[k] != 0 for k in ("failures", "errors", "skipped"))):
            raise ValueError("incomplete integration test results")


def _inflated(packed, size):
    """The contents of one deflate stream of `size` bytes, or None when it is anything else."""
    stream = zlib.decompressobj(-zlib.MAX_WBITS)
    try:
        data = stream.decompress(packed, size + 1)
    except zlib.error:
        return None
    return data if stream.eof and not stream.unused_data and len(data) == size else None


def compare_archives(given, built):
    """Say how a downloaded ZIP agrees with the one built from the tag; raise at the first difference.

    Only the deflate streams may differ. Every other byte must be the one our builder writes for the tag, apart
    from the compressed sizes and offsets that follow from the streams. So names, order, dates, modes and
    contents are those of the tag, and nothing stands before, between or behind the members.
    """
    if given == built:
        return IDENTICAL

    def refuse(what):
        raise ValueError(f"archive does not match the local tag: {what}")

    position, listing = 0, []
    entry = int.from_bytes(built[-6:-2], "little")  # where the file list starts; our ZIP has no comment
    with zipfile.ZipFile(io.BytesIO(built)) as source:
        for info in source.infolist():
            size = 30 + sum(struct.unpack_from("<2H", built, info.header_offset + 26))
            header = built[info.header_offset:info.header_offset + size]
            found = given[position:position + size]
            packed = found[18:22]
            data = given[position + size:position + size + int.from_bytes(packed, "little")]
            for same, what in (
                (found[26:] == header[26:], "is missing, or something else stands in its place"),
                (found[14:18] + found[22:26] == header[14:18] + header[22:26], "has other contents"),
                (found[:14] == header[:14], "has another date or ZIP attribute"),
                (_inflated(data, info.file_size) == source.read(info), "has other contents"),
            ):
                if not same:
                    refuse(f"{info.filename} {what}")
            record = built[entry:entry + 46 + sum(struct.unpack_from("<3H", built, entry + 28))]
            entry += len(record)
            listing.append((info.filename, record[:20] + packed + record[24:42]
                            + position.to_bytes(4, "little") + record[46:]))
            position += size + len(data)
    start = position
    if given[start:start + 4] != b"PK\x01\x02":
        refuse("the file list does not follow the last file of the tag")
    for name, record in listing:
        if given[position:position + len(record)] != record:
            refuse(f"{name} has another mode or attribute in the file list")
        position += len(record)
    end = built[entry:]
    if given[position:] != (end[:12] + (position - start).to_bytes(4, "little")
                            + start.to_bytes(4, "little") + end[20:]):
        refuse("the bytes after the file list differ")
    return RECOMPRESSED


@contextlib.contextmanager
def _evidence_errors():
    """Every refusal that concerns verification.json names the file and says what is wrong with it."""
    try:
        yield
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("verification.json is not valid JSON") from None
    except KeyError as exc:
        raise ValueError(f"verification.json: field {exc} is missing") from None
    except (AttributeError, TypeError):
        raise ValueError("verification.json: a field has an unexpected type") from None
    except ValueError as exc:
        raise ValueError(f"verification.json: {exc}") from None


def verify(folder, tag, repo=archive.ROOT):
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ValueError("expected a stable release tag such as v1.2.3")
    try:
        commit = archive.resolve_commit(repo, "refs/tags/" + tag)
    except RuntimeError:
        raise ValueError(f"tag {tag} is not in this clone. Run `git fetch --tags` in it and try again") from None
    version = archive.resolve_version(repo, commit)
    if version != tag[1:]:
        raise ValueError("tag and plugin versions differ")
    name = archive.zip_name(version)
    files = [folder / n for n in (name, "verification.json", "SHA256SUMS")]
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{path.name} is missing or not a regular file. "
                             "Put the three release files into the directory")
    zip_file, evidence, sums = files
    given = zip_file.read_bytes()
    sha = hashlib.sha256(given).hexdigest()
    raw = evidence.read_bytes()
    expected = f"{sha}  {name}\n{hashlib.sha256(raw).hexdigest()}  verification.json\n"
    if sums.read_bytes() != expected.encode("ascii"):
        raise ValueError(f"SHA256SUMS does not hold the checksums of {name} and verification.json. "
                         "Download the three files again")
    with _evidence_errors():
        doc = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(doc, dict):
            raise ValueError("release evidence must be an object")
    tree = None
    tag_object = None
    if doc.get("schema") == V2_SCHEMA:
        ref = "refs/tags/" + tag
        if archive._git(repo, "cat-file", "-t", ref).strip() != b"tag":
            raise ValueError("v2 release tag must be annotated")
        tag_object = archive._git(repo, "rev-parse", ref).decode("ascii").strip()
        tag_header = archive._git(repo, "cat-file", "-p", tag_object).split(b"\n\n", 1)[0].splitlines()
        if (f"object {commit}".encode() not in tag_header or b"type commit" not in tag_header
                or f"tag {tag}".encode() not in tag_header):
            raise ValueError("annotated tag must directly name the release commit")
        tree = archive._git(repo, "rev-parse", commit + "^{tree}").decode("ascii").strip()
    with _evidence_errors():
        check_evidence(doc, tag, commit, sha, tree=tree, tag_object=tag_object)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / name
        built = archive.build_release_zip(repo, commit, target,
                                          source_date_epoch=archive.commit_epoch(repo, commit))
        agreement = compare_archives(given, target.read_bytes())
    facts = {"files": built["files"], "bytes": len(given), "source_date_epoch": built["source_date_epoch"]}
    with _evidence_errors():
        if doc.get("schema") == V2_SCHEMA and any(
            type(doc["archive"][key]) is not int or doc["archive"][key] != value for key, value in facts.items()
        ):
            raise ValueError("archive metadata does not match the local tag")
    return {"tag": tag, "commit": commit, "sha256": sha, "files": built["files"], "archive": agreement}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        result = verify(args.directory, args.tag)
    except ValueError as exc:
        parser.exit(1, f"Release verification failed: {exc}.\n")
    except OSError as exc:  # its text would name a local path
        parser.exit(1, f"Release verification failed: git or a file cannot be read ({exc.strerror or 'unknown error'}).\n")
    except RuntimeError:  # git's own message may name a local path
        parser.exit(1, "Release verification failed: git cannot read the tag in this clone.\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
