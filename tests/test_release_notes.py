"""Links of the release notes: written with the tag before publishing, requested once afterwards."""

import collections
import contextlib
import http.server
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import release_notes as notes

ROOT = Path(__file__).resolve().parents[1]
TAG = "v1.2.3"
AT = f"{notes.REPO}/blob/{TAG}"
PATHS = {"README.md", "docs/references.md", "docs/reference/check ids.md", "docs/images/flow.PNG", f"docs/releases/{TAG}.md",
         "docs/releases/v1.2.2.md", "demo/gold/a.sql"}


class PageTextTest(unittest.TestCase):
    def test_links_into_the_repository_get_the_tag(self):
        for written, expected in {
            "[a](../references.md)": f"[a]({AT}/docs/references.md)",
            "[a](../references.md#part-2 'title')": f"[a]({AT}/docs/references.md#part-2 'title')",
            "[a](v1.2.2.md)": f"[a]({AT}/docs/releases/v1.2.2.md)",
            "[a](<../reference/check ids.md>)": f"[a](<{AT}/docs/reference/check%20ids.md>)",
            "[a](../reference/check%20ids.md)": f"[a]({AT}/docs/reference/check%20ids.md)",
            "[a](../../demo/gold/)": f"[a]({notes.REPO}/tree/{TAG}/demo/gold)",
            "[a](../../demo/gold)": f"[a]({notes.REPO}/tree/{TAG}/demo/gold)",
            "[a](../..)": f"[a]({notes.REPO}/tree/{TAG})",
            "[a](#limits)": f"[a]({AT}/docs/releases/{TAG}.md#limits)",
            "![a](../images/flow.PNG)": f"![a]({notes.REPO}/raw/{TAG}/docs/images/flow.PNG)",
            "[a]: ../references.md": f"[a]: {AT}/docs/references.md",
            '<a href="../references.md">a</a>': f'<a href="{AT}/docs/references.md">a</a>',
            "[![a](../images/flow.PNG)](../references.md)":
                f"[![a]({notes.REPO}/raw/{TAG}/docs/images/flow.PNG)]({AT}/docs/references.md)",
            "[b ![a](../images/flow.PNG) c ![d](../images/flow.PNG 't')](https://example.org/x) [e](v1.2.2.md)":
                f"[b ![a]({notes.REPO}/raw/{TAG}/docs/images/flow.PNG) c ![d]({notes.REPO}/raw/{TAG}/docs/images/flow.PNG 't')]"
                f"(https://example.org/x) [e]({AT}/docs/releases/v1.2.2.md)",
            "[a](\n../references.md)": f"[a](\n{AT}/docs/references.md)",
            "[a](  ../references.md )": f"[a](  {AT}/docs/references.md )",
            '<source media="x" srcset="../images/flow.PNG">':
                f'<source media="x" srcset="{notes.REPO}/raw/{TAG}/docs/images/flow.PNG">',
            "<img src='../images/flow.PNG' srcset='../images/flow.PNG 1x, ../images/flow.PNG 2x'>":
                f"<img src='{notes.REPO}/raw/{TAG}/docs/images/flow.PNG' srcset='{notes.REPO}/raw/{TAG}/docs/images/flow.PNG 1x, "
                f"{notes.REPO}/raw/{TAG}/docs/images/flow.PNG 2x'>",
        }.items():
            with self.subTest(written):
                self.assertEqual(notes.page_text(f"Text {TAG}.\n\n{written}\n", TAG, PATHS), f"Text {TAG}.\n\n{expected}\n")

    def test_everything_else_stays_as_it_is(self):
        text = ("# Notes\n\n[doi](https://doi.org/10.1000/x) [mail](mailto:a@example.org) <https://example.org/a>\n\n"
                "`[a](../missing.md)` and `<a href=\"missing\">`\n\n```md\n[a](../missing.md)\n[b]: ../missing.md\n```\n\n"
                "[`![a](../missing.png)` in code](https://example.org/b) `<source srcset=\"../missing.png\">`\n")
        self.assertEqual(notes.page_text(text, TAG, PATHS), text)

    def test_a_link_that_leads_nowhere_is_refused(self):
        for target in ("../missing.md", "../References.md", "references.md", "../../../other/README.md", "/docs/references.md",
                       "//example.org/a", "..\\references.md", "", "../references.md/", "../images/none.png"):
            for written in (f"[a]({target})", f'<img src="{target}">', f"[![a]({target})](https://example.org/x)",
                            f"[a](\n{target})", f'<source srcset="../images/flow.PNG 1x, {target} 2x">'):
                if not target and "<" in written:
                    continue
                with self.subTest(written), self.assertRaisesRegex(ValueError, "does not lead to a file of v1.2.3"):
                    notes.page_text(written, TAG, PATHS)

    def test_the_other_places_of_a_target(self):
        """A definition in a quote or a list item or with its target on the next line, a ">" inside an attribute, other tags."""
        lines = ("> [a]: @", "> > [a]: @", "- [a]: @", "1. [a]: @ 'title'", "- > [a]: @", "[a]:\n@", "> [a]:\n> @", "[a]: <@>",
                 "[a]:\t@ (title)", '[a]: @\n  "title"', '<img alt="a > b" src="@">', "<img alt='a > b'\n src='@'>", '<video src="@">',
                 '<audio controls src="@">', '<source type="video/mp4" src="@">', '<video src="https://example.org/a" poster="@">',
                 '<a title="src=x" href=" @ ">a</a>', '<IMG SRC=@>')
        for line in lines:
            with self.subTest(line):
                self.assertEqual(notes.page_text(line.replace("@", "../../README.md"), TAG, PATHS), line.replace("@", f"{AT}/README.md"))
                with self.assertRaisesRegex(ValueError, "the link ../missing.md does not lead to a file of v1.2.3"):
                    notes.page_text(line.replace("@", "../missing.md"), TAG, PATHS)
                block = "```\n" + line.replace("@", "../missing.md") + "\n```\n"
                self.assertEqual(notes.page_text(block, TAG, PATHS), block)
        for text in ("[Note]: this is text", "[1]:\nThis is text", '<img alt="src=../missing.md" src="https://example.org/a">',
                     "<abbr title=\"../missing.md\">a</abbr>", "<p src='../missing.md'>", "> [^1]: ../missing.md", '<a name="part">'):
            with self.subTest(text):
                self.assertEqual(notes.page_text(text, TAG, PATHS), text)
        with self.assertRaisesRegex(ValueError, "the link ../a b.md does not"):
            notes.page_text("[a]: <../a b.md>", TAG, PATHS)

    def test_a_footnote_and_an_indented_code_block_are_no_links(self):
        for text in ("Text[^1].\n\n[^1]: see the table\n", "Text[^a-b].\n\n[^a-b]: ../missing.md\n",
                     "Text\n\n    [a](../missing.md)\n", "Text\n\n\t<a href=\"missing\">a</a>\n",
                     "Text\n\n    [a](../missing.md)\n\n    ![b](../missing.png)\n", "    [a](../missing.md)\n\nText\n",
                     "- one\n\nText\n\n    [a](../missing.md)\n", "```\n- one\n```\n\n    [a](../missing.md)\n"):
            with self.subTest(text):
                self.assertEqual(notes.page_text(text, TAG, PATHS), text)
                self.assertEqual(notes.links(text.replace("../missing.md", "https://example.org/a")),
                                 ["https://example.org/a"] if text.startswith("Text[^a") else [])

    def test_a_link_beside_them_is_still_a_link(self):
        """In the text of a footnote, in a list item and in a paragraph that goes on indented."""
        for text in ("Text[^1].\n\n[^1]: see [a](@)\n", "Text[^1].\n\n[^1]: one\n\n    [a](@)\n", "[^1 a]: @\n", "[1^]: @\n",
                     "- one\n    - [a](@)\n", "- one\n\n    - [a](@)\n", "- one\n\n    [a](@)\n", "1. one\n\n  two\n\n    [a](@)\n",
                     "- one\n\n  ```\ntext\n  ```\n\n    [a](@)\n", "Text\n    [a](@)\n", "Text\n\n   [a](@)\n",
                     "Text\n\n    code\n\n[a](@)\n"):
            with self.subTest(text):
                self.assertEqual(notes.page_text(text.replace("@", "../references.md"), TAG, PATHS),
                                 text.replace("@", f"{AT}/docs/references.md"))
                with self.assertRaisesRegex(ValueError, "the link ../missing.md does not lead to a file of v1.2.3"):
                    notes.page_text(text.replace("@", "../missing.md"), TAG, PATHS)

    def test_the_notes_of_this_version_can_be_published(self):
        version = notes.archive._VERSION_RE.search(
            (ROOT / "skills/semantic-crosscheck/scripts/semantic_crosscheck/__init__.py").read_text(encoding="utf-8"))[1]
        paths = set()
        for folder, names, files in os.walk(ROOT):
            names[:] = [name for name in names if name not in (".git", "node_modules", "__pycache__")]
            paths.update((Path(folder) / name).relative_to(ROOT).as_posix() for name in files)
        text = notes.page_text((ROOT / f"docs/releases/v{version}.md").read_text(encoding="utf-8"), f"v{version}", paths)
        for start, end in notes.destinations(text):
            self.assertRegex(text[start:end], "^(https?|mailto):")

    def test_the_command_reads_the_notes_of_the_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            page = repo / f"docs/releases/{TAG}.md"
            page.parent.mkdir(parents=True)

            def git(*args):
                subprocess.check_call(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                       "-c", "core.autocrlf=false", "-c", "commit.gpgSign=false", *args], cwd=repo)

            def run(*extra, tag=TAG):
                out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = notes.main(["--tag", tag, "--repo", tmp, *extra])
                out.flush()
                return code, out.buffer.getvalue().decode("utf-8"), err.getvalue()

            git("init", "-q")
            page.write_bytes("[\uac00](../a.md)\n".encode())
            (repo / "docs/a.md").write_bytes(b"a\n")
            git("add", "docs")
            git("commit", "-qm", "notes")
            git("tag", TAG)
            page.write_bytes(b"changed later\n")
            self.assertEqual(run(), (0, f"[\uac00]({AT}/docs/a.md)\n", ""))
            self.assertEqual(run(tag="v9.9.9"), (
                1, "", "release_notes: cannot read the tag or the notes of v9.9.9 in this clone\n"))
            page.write_bytes(b"[a](../b.md)\n")
            git("commit", "-qam", "dead link")
            git("tag", "-f", TAG)
            code, out, err = run("--check-links")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("the link ../b.md does not lead to a file of v1.2.3", err)


class CheckLinksTest(unittest.TestCase):
    def setUp(self):
        asked = self.asked = collections.Counter()
        answers = {"/own/a": 200, "/own/busy": 503, "/own/gone": 404, "/x": 200, "/ownother": 403, "/missing": 404,
                   "/removed": 410, "/robots": 403, "/down": 500, "/4076(92)90104-Y": 200, "/a_(b_(c))": 200, "/it's_": 200,
                   "/gone(1)": 404}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked[self.path] += 1
                self.send_response(answers[self.path])
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def check(self, text):
        count, dead, unclear = notes.check_links(text.replace("@", self.base), own=self.base + "/own")
        return count, *([url.removeprefix(self.base) for url in urls] for urls in (dead, unclear))

    def test_each_link_is_requested_once(self):
        self.assertEqual(self.check("[a](@/own/a) [b](@/own/a#part) <@/x> and @/x.\n\n`@/missing`\n\n[c]: @/own/a\n"),
                         (2, [], []))
        self.assertEqual(self.asked, {"/own/a": 1, "/x": 1})

    def test_an_address_with_parentheses_is_requested_as_written(self):
        """Another address, such as the part before the parenthesis, gets no answer here and would be named as unclear."""
        for path in ("/4076(92)90104-Y", "/a_(b_(c))"):
            for text in ("[a](@)", "[a](<@>)", "<@>", "see @ for it", "(see @).", "[a](@) and [b](@#part)", "[a]: @", '<a href="@">a</a>'):
                with self.subTest(path=path, text=text):
                    self.asked.clear()
                    self.assertEqual(self.check(text.replace("@", "@" + path)), (1, [], []))
                    self.assertEqual(self.asked, {path: 1})
        self.asked.clear()
        self.assertEqual(self.check("[a](@/it's_) (see @/x) and [b](@/gone(1))"), (3, ["/gone(1)"], []))
        self.assertEqual(self.asked, {"/it's_": 1, "/x": 1, "/gone(1)": 1})

    def test_an_own_link_must_open_and_another_site_may_refuse(self):
        self.assertEqual(self.check("[a](@/own/a) [a](@/own/busy) [a](@/own/gone) [a](@/ownother) [a](@/missing) [a](@/removed) "
                                    "[a](@/robots) [a](@/down) [a](http://127.0.0.1:9/closed)"),
                         (9, ["/own/busy", "/own/gone", "/missing", "/removed"],
                          ["/ownother", "/robots", "/down", "http://127.0.0.1:9/closed"]))

    def test_a_dead_link_fails_and_an_unclear_one_is_named(self):
        for answer, fails in (((3, [], ["https://example.org/x"]), False), ((3, ["https://example.org/y"], []), True)):
            out = io.StringIO()
            with self.subTest(fails), patch.object(notes, "check_links", return_value=answer), contextlib.redirect_stdout(out):
                if fails:
                    with self.assertRaisesRegex(ValueError, "dead links on the release page: https://example.org/y"):
                        notes.report_links("")
                else:
                    notes.report_links("")
                    self.assertIn("open it yourself: https://example.org/x", out.getvalue())
            self.assertIn("Links of the release page: 3 requested", out.getvalue())


if __name__ == "__main__":
    unittest.main()
