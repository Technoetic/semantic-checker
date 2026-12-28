"""Missing, stale and internally inconsistent draft artifacts must block publication."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import verify_release_bundle as bundle

MODULE = "semantic-crosscheck-1.2.3/skills/semantic-crosscheck/scripts/semantic_crosscheck/__init__.py"


def rewrite(path, level=1, change=None, comment=b"", method=zipfile.ZIP_DEFLATED):
    """Write the members of a ZIP again as another zlib would; `change` may edit the list of (ZipInfo, bytes)."""
    with zipfile.ZipFile(path) as source:
        members = []
        for info in source.infolist():
            copy = zipfile.ZipInfo(info.filename, info.date_time)
            copy.create_system, copy.external_attr = info.create_system, info.external_attr
            members.append((copy, source.read(info)))
    if change:
        members = change(members)
    with zipfile.ZipFile(path, "w") as target:
        for info, data in members:
            target.writestr(info, data, method, level)
        target.comment = comment


def deflate(data, level):
    packer = zlib.compressobj(level, zlib.DEFLATED, -zlib.MAX_WBITS)
    return packer.compress(data) + packer.flush()


def with_stream(data, stream):
    """The ZIP with other compressed bytes for its first file. Sizes and offsets follow, CRC and length stay, so that
    only a look at the contents can tell the difference."""
    begin = 30 + sum(int.from_bytes(data[k:k + 2], "little") for k in (26, 28))
    before = int.from_bytes(data[18:22], "little")
    moved, size = len(stream) - before, len(stream).to_bytes(4, "little")
    listing = bytearray(data[int.from_bytes(data[-6:-2], "little"):])
    listing[20:24] = size
    second = 46 + sum(int.from_bytes(listing[k:k + 2], "little") for k in (28, 30, 32))
    for place in (second + 42, len(listing) - 6):    # where the second file and where the file list start
        listing[place:place + 4] = (int.from_bytes(listing[place:place + 4], "little") + moved).to_bytes(4, "little")
    files = data[begin + before:int.from_bytes(data[-6:-2], "little")]
    return data[:18] + size + data[22:begin] + stream + files + bytes(listing)


class ReleaseBundleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.dir = self.repo / "assets"
        self.dir.mkdir()
        self.tag = "v1.2.3"
        self.zip = self.dir / "semantic-crosscheck-1.2.3.zip"
        self.proof = self.dir / "verification.json"
        self.sums = self.dir / "SHA256SUMS"
        code = self.repo / "skills/semantic-crosscheck/scripts/semantic_crosscheck/__init__.py"
        code.parent.mkdir(parents=True)
        code.write_bytes(b'VERSION = "1.2.3"\n')
        (code.parent / "sample.txt").write_bytes(b"".join(b"row %d of %d\n" % (n, n * n) for n in range(900)))

        def git(*args):
            subprocess.check_call(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                   "-c", "core.autocrlf=false",
                                   "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args], cwd=self.repo)

        git("init", "-q")
        git("add", "skills")
        git("commit", "-qm", "sample")
        git("tag", self.tag)
        build = bundle.archive.build_release_zip(self.repo, self.tag, self.zip)
        self.doc = {
            "repository": bundle.REPO, "release": self.tag, "commit": build["commit"],
            "archive": {"sha256": build["sha256"]},
            "runs": {key: {"head_sha": build["commit"], "conclusion": "success",
                           "url": bundle.REPO + "/actions/runs/1", "jobs": [{"conclusion": "success"}],
                           "integration": {"run": 1, "errors": 0, "failures": 0, "skipped": 0}}
                     for key in ("pull_request", "main_push", "tag_push")},
        }
        self.write_bundle()

    def write_bundle(self):
        self.proof.write_bytes(json.dumps(self.doc).encode())
        self.sums.write_bytes("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                                      for p in (self.zip, self.proof)).encode())

    def check(self):
        return bundle.verify(self.dir, self.tag, self.repo)

    def test_three_assets_required_and_rebuild_matches(self):
        self.assertEqual((self.check()["files"], self.check()["archive"]), (2, "byte-identical"))
        for path in (self.zip, self.proof, self.sums):
            data = path.read_bytes()
            path.unlink()
            with self.assertRaises(ValueError):
                self.check()
            path.write_bytes(data + b" ")
            with self.assertRaises(ValueError):
                self.check()
            path.write_bytes(data)
        self.zip.write_bytes(b"unrelated archive")
        self.doc["archive"]["sha256"] = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.write_bundle()
        with self.assertRaisesRegex(ValueError, "local tag"):
            self.check()

    def approve(self):
        """Checksums and evidence that fit the ZIP, so that only the comparison with the tag can refuse it."""
        self.doc["archive"]["sha256"] = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.write_bundle()

    def test_the_same_contents_from_another_compression_pass_and_the_result_says_so(self):
        original = self.zip.read_bytes()
        for level in (0, 1, 6):
            self.zip.write_bytes(original)
            rewrite(self.zip, level)
            with self.subTest(level=level):
                self.assertNotEqual(self.zip.read_bytes(), original)
                self.approve()
                result = self.check()
                self.assertEqual(result["archive"], "same contents, different compression")
                self.assertEqual(result["sha256"], hashlib.sha256(self.zip.read_bytes()).hexdigest())

    def test_any_other_difference_is_refused_with_its_place(self):
        def info(**fields):
            def change(members):
                for name, value in fields.items():
                    setattr(members[0][0], name, value)
                return members
            return change

        late = zipfile.ZipInfo("semantic-crosscheck-1.2.3/zz.py", (2026, 1, 1, 0, 0, 0))
        cases = {
            "contents": (dict(change=lambda m: [(m[0][0], b'VERSION = "1.2.4"\n'), m[1]]),
                         f"{MODULE} has other contents"),
            "contents, longer": (dict(change=lambda m: [(m[0][0], m[0][1] + b"#"), m[1]]),
                                 f"{MODULE} has other contents"),
            "name": (dict(change=info(filename="semantic-crosscheck-1.2.3/other.py")), f"{MODULE} is missing"),
            "date": (dict(change=info(date_time=(2001, 1, 1, 0, 0, 0))), f"{MODULE} has another date or ZIP attribute"),
            "mode": (dict(change=info(external_attr=0o100755 << 16)), f"{MODULE} has another mode"),
            "system": (dict(change=info(create_system=0)), f"{MODULE} has another mode"),
            "extra field": (dict(change=info(extra=b"\x99\x99\x01\x00x")), f"{MODULE} is missing"),
            "stored, not deflated": (dict(method=zipfile.ZIP_STORED), f"{MODULE} has another date or ZIP attribute"),
            "missing file": (dict(change=lambda m: m[1:]), f"{MODULE} is missing"),
            "missing last file": (dict(change=lambda m: m[:1]), "sample.txt is missing"),
            "other order": (dict(change=lambda m: m[::-1]), f"{MODULE} is missing"),
            "one file more": (dict(change=lambda m: [*m, (late, b"import os\n")]), "does not follow the last file"),
            "comment": (dict(comment=b"hello"), "the bytes after the file list differ"),
        }
        original = self.zip.read_bytes()
        for label, (how, reason) in cases.items():
            self.zip.write_bytes(original)
            rewrite(self.zip, **how)
            self.approve()
            with self.subTest(label), self.assertRaises(ValueError) as caught:
                self.check()
            self.assertIn("archive does not match the local tag: ", str(caught.exception))
            self.assertIn(reason, str(caught.exception))

    def test_bytes_outside_the_members_are_refused(self):
        rewrite(self.zip)
        data = self.zip.read_bytes()
        first = 30 + len(MODULE)
        packed = int.from_bytes(data[18:22], "little")
        longer = (packed + 3).to_bytes(4, "little")
        for label, raw in {
            "before the first file": b"MZ" + data,
            "behind the end": data + b"\0",
            "behind a stream": data[:18] + longer + data[22:first + packed] + b"abc" + data[first + packed:],
            "cut": data[:-30],
            "empty": b"",
        }.items():
            self.zip.write_bytes(raw)
            self.approve()
            with self.subTest(label), self.assertRaisesRegex(ValueError, "does not match the local tag"):
                self.check()

    def test_other_bytes_under_the_same_checksum_and_length_are_refused(self):
        original = self.zip.read_bytes()
        with zipfile.ZipFile(self.zip) as source:
            text = source.read(MODULE)
        self.zip.write_bytes(with_stream(original, deflate(text, 0)))
        self.approve()
        self.assertEqual(self.check()["archive"], "same contents, different compression")
        for label, stream in {
            "other contents": deflate(text.replace(b"1.2.3", b"9.9.9"), 9),
            "bytes behind the end of the stream": deflate(text, 9) + b"import os",
            "a second stream": deflate(text, 9) + deflate(b"import os", 9),
            "a stream without its end": deflate(text, 9)[:-1],
        }.items():
            self.zip.write_bytes(with_stream(original, stream))
            self.approve()
            with self.subTest(label), self.assertRaisesRegex(ValueError, f"{MODULE} has other contents"):
                self.check()

    def test_the_command_prints_the_reason_of_a_failure_and_no_local_path(self):
        def run(tag=self.tag):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, "argv", ["verify_release_bundle.py", "--tag", tag, str(self.dir)]), \
                    patch.object(bundle, "verify", lambda folder, name: original(folder, name, self.repo)), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    bundle.main()
                    code = 0
                except SystemExit as exc:
                    code = exc.code
            for part in (str(self.repo), self.repo.name):
                self.assertNotIn(part, out.getvalue() + err.getvalue())
            return code, out.getvalue(), err.getvalue()

        original = bundle.verify
        code, out, err = run()
        self.assertEqual((code, json.loads(out)["archive"], err), (0, "byte-identical", ""))
        self.assertEqual(run("v9.9.9")[::2], (
            1, "Release verification failed: tag v9.9.9 is not in this clone. "
               "Run `git fetch --tags` in it and try again.\n"))

        def missing():
            self.sums.unlink()

        def stale():
            self.sums.write_bytes(b"0" * 64 + b"  verification.json\n")

        def broken():
            self.proof.write_bytes(b"{")
            self.sums.write_bytes("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                                          for p in (self.zip, self.proof)).encode())

        def no_runs():
            self.doc.pop("runs")
            self.write_bundle()

        def wrong_type():
            self.doc["runs"] = []
            self.write_bundle()

        for change, reason in (
            (missing, "SHA256SUMS is missing or not a regular file"),
            (stale, "SHA256SUMS does not hold the checksums of semantic-crosscheck-1.2.3.zip and verification.json"),
            (broken, "verification.json is not valid JSON"),
            (no_runs, "verification.json: field 'runs' is missing"),
            (wrong_type, "verification.json: a field has an unexpected type"),
        ):
            change()
            with self.subTest(reason):
                code, out, err = run()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(f"Release verification failed: {reason}", err)

    def test_missing_run_stale_commit_and_skipped_tests(self):
        run = self.doc["runs"]["tag_push"]
        for key, value in (("head_sha", "b" * 40), ("jobs", []), ("conclusion", "cancelled")):
            old = run[key]
            run[key] = value
            self.write_bundle()
            with self.assertRaises(ValueError):
                self.check()
            run[key] = old
        run["integration"]["skipped"] = 1
        self.write_bundle()
        with self.assertRaises(ValueError):
            self.check()
