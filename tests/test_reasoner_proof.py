"""The reason stage must not pass on an answer HermiT never gave, on rules that met no row, or with a check missing.

HermiT's input file: its address is percent-encoded, whatever the temporary folder is called, and every consistent
answer must hold two inferences only a reasoner that read the file can give (owl._Canary). The tests with a real HermiT
run in temporary folders whose names used to make HermiT end normally without reading anything.

Unit tests need no database; those marked with HAVE_OWL need owlready2 and Java (SXC_JAVA or java on PATH).
"""

import contextlib
import copy
import io
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, owl, owl_witness, stage_reason
from semantic_crosscheck.result import EXIT_CONFIG, Result, StageError

try:
    import owlready2
    import owlready2.reasoning as reasoning
except ImportError:
    owlready2 = reasoning = None

JAVA = owl.java_executable()
HAVE_OWL = bool(owlready2 and JAVA)
HANGUL_NAME = chr(0xD64D) + " " + chr(0xAE38) + chr(0xB3D9)        # a Korean first and family name with a space
HANGUL_WORD = chr(0xD488) + chr(0xBAA9)                              # "item" in Korean
FOLDERS = ("plain", "John Smith", HANGUL_NAME, "100%", "x[1]")
MORE_FOLDERS = ("a%20b", "a#b", "x{1}", "x^y", "x`y", "a+b&c;d=e,f", chr(0xE9) + chr(0x1F600))
NODES = {"P": {"product"}, "A": {"assembly"}, "C": {"component"}, "R": {"raw"}, "S": {"raw"}}
EDGES = [("P", "A"), ("A", "C"), ("C", "R")]
CONTRADICTION = [("S", "R")]                                       # an item of a no_children class with a child
CLOSURE = {("P", "A"), ("P", "C"), ("P", "R"), ("A", "C"), ("A", "R"), ("C", "R")}


def demo_config():
    return config.load(pgfixture.DEMO_CONFIG)


def get_check(res, check_id: str):
    found = [c for c in res.checks if c.id == check_id]
    if len(found) != 1:
        raise AssertionError(f"{check_id}: {len(found)} checks")
    return found[0]


def demo_folder(test) -> Path:
    """A private copy of demo/ (the configuration names its gold SQL files relative to itself)."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return Path(shutil.copytree(pgfixture.DEMO_CONFIG.parent, Path(tmp.name) / "demo"))


def cli(*argv) -> tuple[int, str]:
    """sxc.main with the console output captured."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = sxc.main(list(argv))
    return code, buf.getvalue()


def triples(world) -> set:
    names = dict(world.graph.execute("SELECT storid, iri FROM resources").fetchall())
    return {tuple(names.get(x, x) for x in row) for row in world.graph.execute("SELECT s, p, o FROM objs").fetchall()}


# ---- the address of the input file -------------------------------------------------------------------------------
class InputAddressTest(unittest.TestCase):
    """owl._InputAddress stands in for the subprocess module inside owlready2.reasoning during one HermiT run."""

    def folder(self, name: str) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name) / name
        d.mkdir()
        (d / "tmp1a_b").write_bytes(b"")
        return d

    def seen(self, directory: Path, command, function: str = "check_output"):
        calls = []
        module = types.SimpleNamespace(CalledProcessError=subprocess.CalledProcessError, STDOUT=-2)
        setattr(module, function, lambda *a, **kw: calls.append((a, kw)) or b"answer")
        self.assertEqual(getattr(owl._InputAddress(module, directory), function)(command, stderr=-2, timeout=3), b"answer")
        (args, kwargs), = calls
        self.assertEqual(kwargs, {"stderr": -2, "timeout": 3})
        return args[0]

    def test_the_address_names_the_same_file_in_plain_ascii(self):
        for name in FOLDERS + MORE_FOLDERS:
            with self.subTest(name=ascii(name)):
                d = self.folder(name)
                bare = "file:///" + str(d / "tmp1a_b").replace("\\", "/")          # what owlready2 0.51 writes
                command = ["java", "-I", bare, "-Y"]
                got = self.seen(d, command)
                self.assertEqual(got[:2] + got[3:], ["java", "-I", "-Y"])
                self.assertRegex(got[2], r"^file:///[A-Za-z0-9%._~/:-]+$")
                self.assertEqual(urllib.parse.unquote(got[2]), bare)
                self.assertEqual(command[2], bare, "the caller's list is left alone")

    def test_an_address_owlready2_already_encoded_is_not_encoded_twice(self):
        for name in FOLDERS + MORE_FOLDERS:
            with self.subTest(name=ascii(name)):
                d = self.folder(name)
                f = d / "tmp1a_b"
                forms = ("file:///" + str(f).replace("\\", "/"), f.as_uri(), "file:" + urllib.request.pathname2url(str(f)))
                self.assertEqual(len({self.seen(d, ["java", form])[1] for form in forms}), 1)

    def test_other_arguments_and_names_pass_through(self):
        d = self.folder("John Smith")
        for argument in ("-Xmx2000M", "a b%c", "file:///elsewhere/other file", "http://example.org/a b", 7):
            self.assertEqual(self.seen(d, ["java", argument]), ["java", argument])
        for function in ("run", "Popen"):
            self.assertNotIn(" ", self.seen(d, ["java", f"file:///{(d / 'tmp1a_b').as_posix()}"], function)[1])
        proxy = owl._InputAddress(subprocess, d)
        self.assertIs(proxy.CalledProcessError, subprocess.CalledProcessError)
        self.assertIs(proxy.STDOUT, subprocess.STDOUT)
        self.assertEqual(proxy.check_output([sys.executable, "-c", "print('a b')"]).split(), [b"a", b"b"])


# ---- proof that the file was read ----------------------------------------------------------------------------------
@unittest.skipUnless(owlready2, "owlready2 is not installed")
class CanaryTest(unittest.TestCase):
    """No Java here: the program HermiT is started with is replaced, everything else is the real code."""

    def setUp(self):
        self.cfg = demo_config()
        self.graph = owl.Graph(NODES, EDGES)
        self.state = owlready2.JAVA_EXE, tempfile.tempdir, reasoning.subprocess, dict(reasoning._subprocess_kargs)

    def assert_restored(self):
        self.assertEqual((owlready2.JAVA_EXE, tempfile.tempdir, reasoning.subprocess, dict(reasoning._subprocess_kargs)), self.state)

    def answer(self, output):
        """hermit() on the demo ontology with a program that prints output (a function gets the text of the input file)."""
        model = owl.build(self.cfg, self.graph)
        self.addCleanup(model.world.close)
        before, own = triples(model.world), []

        def program(command, **_kwargs):
            address = next(a for a in command if a.startswith("file:"))
            text = Path(urllib.request.url2pathname(urllib.parse.urlparse(address).path)).read_text(encoding="utf-8")
            own.append(self.names(text)["a"].rsplit("#", 1)[0])
            return (output(text) if callable(output) else output).encode("utf-8")
        with mock.patch.object(subprocess, "check_output", side_effect=program):
            try:
                return owl.hermit(model.world, "java")
            finally:
                self.assert_restored()
                self.assertEqual(len(own), 1)
                self.assertEqual({t for t in triples(model.world) if own[0] in str(t)}, set())
                self.assertEqual(before - triples(model.world), set())

    @staticmethod
    def names(text: str) -> dict:
        """The canary names of an N-Triples input file: {last part: IRI}."""
        iris = {w[1:-1] for line in text.splitlines() for w in line.split() if w.startswith("<") and "canary" in w}
        return {iri.rsplit("#", 1)[-1]: iri for iri in iris if "#" in iri and not iri.endswith("#")}

    def inferences(self, text: str, relation=True, member=True) -> str:
        n = self.names(text)
        out = ""
        if relation:
            out += f"<{n['sxc_canary_reach']}> (known instances: (<{n['a']}>, <{n['c']}>) | possible instances: ) \n"
        if member:
            out += f"Type( <{n['a']}> <{n['SxcCanaryReader']}> )\n"
        return out

    def test_a_program_that_reads_nothing_is_no_answer(self):
        for output in ("", "WARNING: file:/C:/John Smith/tmp is not a valid ontology name.\n",
                       "Type( <http://example.org/x> <http://example.org/y> )\n"):
            with self.subTest(output=output[:20]):
                with self.assertRaises(owl.OntologyNotRead) as e:
                    self.answer(output)
                self.assertEqual((e.exception.reason, str(e.exception)), ("ontology_not_read", ""))

    def test_both_kinds_of_inference_are_needed(self):
        self.assertTrue(self.answer(self.inferences)[0])
        for kwargs in ({"relation": False}, {"member": False}):
            with self.subTest(**kwargs), self.assertRaises(owl.OntologyNotRead):
                self.answer(lambda text, kw=kwargs: self.inferences(text, **kw))

    def test_an_answer_kept_from_another_run_does_not_count(self):
        kept = []
        self.assertTrue(self.answer(lambda text: kept.append(self.inferences(text)) or kept[0])[0])
        with self.assertRaises(owl.OntologyNotRead):
            self.answer(kept[0])

    def test_the_file_does_not_state_what_must_be_inferred(self):
        texts = []
        self.answer(lambda text: texts.append(text) or self.inferences(text))
        n = self.names(texts[0])
        stated = [line.split()[:3] for line in texts[0].splitlines() if "canary" in line]
        self.assertTrue(stated)
        self.assertNotIn([f"<{n['a']}>", f"<{n['sxc_canary_reach']}>", f"<{n['c']}>"], stated)
        self.assertFalse([t for t in stated if t[0] == f"<{n['a']}>" and t[2] == f"<{n['SxcCanaryReader']}>"])
        for s, _p, o in stated:      # nothing of the canary refers to the ontology's own names, and the reverse
            self.assertFalse([x for x in (s, o) if x.startswith("<https://example.org/sxc-demo")])

    def test_an_inconsistent_answer_needs_no_canary(self):
        """An empty ontology is never inconsistent, so the answer itself shows that HermiT read the rows."""
        error = subprocess.CalledProcessError(1, ["java"], output=b"Exception: Inconsistent ontology")
        model = owl.build(self.cfg, self.graph)
        self.addCleanup(model.world.close)
        with mock.patch.object(subprocess, "check_output", side_effect=error):
            self.assertFalse(owl.hermit(model.world, "java")[0])
        self.assert_restored()
        self.assertEqual({t for t in triples(model.world) if "canary" in str(t)}, set())

    def test_java_failures_keep_their_own_reason(self):
        model = owl.build(self.cfg, self.graph)
        self.addCleanup(model.world.close)
        for error, name in ((FileNotFoundError("C:/private"), "FileNotFoundError"),
                            (subprocess.TimeoutExpired("java", 60), "TimeoutExpired"),
                            (subprocess.CalledProcessError(1, ["java"], output=b"C:/private"), "OwlReadyJavaError")):
            with self.subTest(error=name), mock.patch.object(subprocess, "check_output", side_effect=error):
                with self.assertRaises(owl.ReasonerError) as e:
                    owl.hermit(model.world, "java")
                self.assertEqual((e.exception.reason, str(e.exception)), ("reasoner_error", name))
                self.assertNotIsInstance(e.exception, owl.OntologyNotRead)
                self.assert_restored()

    def test_exports_and_counts_hold_no_canary(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = owl.save_ontology(self.cfg, self.graph, Path(tmp) / "ontology.owl").read_text(encoding="utf-8")
        self.assertNotIn("canary", text.lower())


# ---- the stage -------------------------------------------------------------------------------------------------------
class NotReadStageTest(unittest.TestCase):
    def owl_part(self, error):
        cfg, res = demo_config(), Result("reason")
        with mock.patch.object(stage_reason, "_closure_reason", return_value=""), \
                mock.patch.object(owl, "read", return_value=(owl.Graph(NODES, EDGES), set(CLOSURE), {})), \
                mock.patch.object(owl, "reason", side_effect=error):
            stage_reason._owl(None, cfg, {}, "java", res)
        return res, stage_reason.next_action(cfg, res)

    def test_an_unread_file_is_an_error_that_names_the_temporary_folder(self):
        res, step = self.owl_part(owl.OntologyNotRead())
        c = get_check(res, "owl:consistency")
        self.assertEqual((c.status, c.detail), ("error", {"reason": "ontology_not_read"}))
        self.assertEqual({x.status for x in res.checks if x.id.startswith("v5:")}, {"not_run"})
        self.assertEqual(res.status, "error")
        self.assertTrue(step.startswith("owl:consistency: "), step)
        self.assertIn("TMPDIR", step)
        self.assertIn("temporary folder", step)
        self.assertLess(step.index("temporary folder"), step.index("Java"), "never Java alone")

    def test_a_java_failure_still_names_java(self):
        res, step = self.owl_part(owl.ReasonerError("FileNotFoundError"))
        self.assertEqual(get_check(res, "owl:consistency").detail, {"reason": "reasoner_error", "exception": "FileNotFoundError"})
        self.assertIn("doctor --require reason", step)
        self.assertNotIn("temporary folder", step)

    def test_synthetic_witnesses_carry_the_same_reason(self):
        cfg, res = demo_config(), Result("reason")
        with mock.patch.object(owl_witness.db, "read_only", side_effect=lambda *a, **kw: mock.MagicMock()), \
                mock.patch.object(owl_witness.owl, "reason", side_effect=owl.OntologyNotRead()):
            owl_witness.run(mock.MagicMock(run=lambda *a, **kw: []), cfg, "java", res)
        self.assertEqual({(c.status, c.detail["reason"]) for c in res.checks}, {("error", "ontology_not_read")})
        self.assertIn("temporary folder", stage_reason.next_action(cfg, res))


@unittest.skipUnless(HAVE_OWL, "needs owlready2 and Java (SXC_JAVA or java on PATH)")
class HermitFolderTest(unittest.TestCase):
    """A real HermiT run in temporary folders with a space, a percent sign, brackets or letters outside ASCII."""

    def setUp(self):
        self.cfg = demo_config()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def reason(self, name: str, edges, cfg=None):
        folder = self.base / name
        folder.mkdir(exist_ok=True)
        with mock.patch.object(tempfile, "tempdir", str(folder)):
            r = owl.reason(cfg or self.cfg, owl.Graph(NODES, edges), JAVA)
        self.assertEqual([x for x in os.listdir(folder) if x.startswith("sxc_")], [], "nothing is left behind")
        return r

    def test_consistent_rows_give_every_answer(self):
        for name in FOLDERS:
            with self.subTest(folder=ascii(name)):
                r = self.reason(name, EDGES)
                self.assertTrue(r.consistent)
                self.assertEqual((r.individuals, r.node_rows, r.outside_node_table, r.edges), (5, 5, 0, 3))
                self.assertEqual(r.closure, CLOSURE)
                self.assertEqual(r.members, {"Composite": set("PAC"), "UsedAsPart": set("ACR"), "ContainsRaw": set("PAC"),
                                             "ProductUsedAsPart": set()})
                self.assertEqual(set(r.outside.values()), {0}, "no canary among the members")

    def test_contradictory_rows_are_found(self):
        for name in FOLDERS:
            with self.subTest(folder=ascii(name)):
                self.assertFalse(self.reason(name, EDGES + CONTRADICTION).consistent)

    def test_contradictory_rows_without_defined_classes_are_found(self):
        """The whole stage used to pass here: one level, so the asserted edges are already the whole closure."""
        flat = copy.deepcopy(self.cfg)
        flat.ontology.defined = []
        self.assertTrue(self.reason("John Smith", EDGES[2:], flat).consistent)
        self.assertFalse(self.reason("John Smith", EDGES[2:] + CONTRADICTION, flat).consistent)

    def test_further_names(self):
        made = []
        for name in MORE_FOLDERS:
            try:
                (self.base / name).mkdir()
            except (OSError, UnicodeError):       # a file system that cannot hold the name
                continue
            made.append(name)
            with self.subTest(folder=ascii(name)):
                self.assertEqual(self.reason(name, EDGES).closure, CLOSURE)
                self.assertFalse(self.reason(name, EDGES + CONTRADICTION).consistent)
        self.assertTrue(made)

    def test_the_bare_address_is_caught_by_the_canary(self):
        """Without the encoding HermiT still ends normally in such a folder; the run is then no answer."""
        folder = self.base / "John Smith"
        folder.mkdir()
        with mock.patch.object(owl, "_InputAddress", lambda module, _directory: module), \
                mock.patch.object(tempfile, "tempdir", str(folder)):
            for edges in (EDGES, EDGES + CONTRADICTION):
                with self.assertRaises(owl.OntologyNotRead):
                    owl.reason(self.cfg, owl.Graph(NODES, edges), JAVA)
        self.assertEqual([x for x in os.listdir(folder) if x.startswith("sxc_")], [])

    def test_the_explanation_worker_reads_its_file_too(self):
        """_owl_explain_worker runs hermit() in a folder below the same temporary folder."""
        from semantic_crosscheck import owl_explain
        folder = self.base / "John Smith"
        folder.mkdir()
        graph = owl.Graph({"S": {"raw"}, "R": {"raw"}}, CONTRADICTION)
        with mock.patch.object(tempfile, "tempdir", str(folder)):
            got = owl_explain.explain(self.cfg, graph, JAVA, max_axioms=64, max_checks=64, timeout_ms=120000)
        self.assertEqual((got["status"], got["reason"], got["minimality"]), ("pass", "completed", "subset_minimal"))
        self.assertIn("ontology.no_children[0]", [x["config_ref"] for x in got["core"]])


# ---- the address of the ontology ---------------------------------------------------------------------------------------
class OntologyIriTest(unittest.TestCase):
    """HermiT's answers do not keep a letter outside ASCII in an address (it comes back as "?"), so correct rows failed
    V5 with no word about ontology.iri. config.load refuses such an address and says what to write instead."""

    OLD = 'iri = "https://example.org/sxc-demo#"'

    def setUp(self):
        self.path = demo_folder(self) / "crosscheck.toml"
        self.text = self.path.read_text(encoding="utf-8")
        self.assertEqual(self.text.count(self.OLD), 1)

    def load(self, value: str):
        """config.load of the demo with the TOML value of ontology.iri replaced."""
        self.path.write_text(self.text.replace(self.OLD, f"iri = {value}"), encoding="utf-8")
        return config.load(self.path)

    def refused(self, value: str) -> str:
        with self.assertRaises(StageError) as e:
            self.load(value)
        self.assertEqual(e.exception.exit_code, EXIT_CONFIG)
        self.assertTrue(str(e.exception).startswith("crosscheck.toml [ontology.iri]: "), str(e.exception))
        return str(e.exception)

    def test_letters_outside_ascii_are_refused_with_a_replacement_that_loads(self):
        for iri, encoded in ((f"https://example.org/{HANGUL_WORD}#", "https://example.org/%ED%92%88%EB%AA%A9#"),
                             ("http://example.org/a%20b/" + chr(0xE9) + "/", "http://example.org/a%20b/%C3%A9/"),
                             ("https://example.org/a(b)?c=d&e;f@g:1/{x}/" + chr(0x1F600) + "#",
                              "https://example.org/a(b)?c=d&e;f@g:1/%7Bx%7D/%F0%9F%98%80#")):
            with self.subTest(iri=ascii(iri)):
                message = self.refused(f'"{iri}"')
                self.assertIn("https://example.org/parts#", message)
                self.assertIn(encoded, message)
                self.assertEqual(self.load(f'"{encoded}"').ontology.iri, encoded)

    def test_a_host_outside_ascii_gets_the_general_advice_only(self):
        message = self.refused(f'"https://{HANGUL_WORD}.example/parts#"')
        self.assertIn("https://example.org/parts#", message)
        self.assertNotIn("%ED", message, "a percent-encoded host is no host")

    def test_other_addresses(self):
        for value in ("5", "true", '["https://example.org/a#"]', "{ a = 1 }"):
            with self.subTest(value=value):
                self.assertIn("in quotes", self.refused(value))
        for iri in ("", "https://example.org/parts", "ftp://example.org/parts#", "https://example.org/a b#",
                    "https://example.org/parts#\\n", "https://example.org/a\\u0001b#", "https://example.org/a{b}#"):
            with self.subTest(iri=iri):
                self.assertIn("ending with # or /", self.refused(f'"{iri}"'))
        for iri in ("https://example.org/sxc-demo#", "http://example.org/x/", "https://xn--9i1bk5t.example/parts#",
                    "https://example.org/a-b_c~d.e/f(g)'h'!$&*+,;=:@%41[1]?q=1#"):
            with self.subTest(iri=iri):
                self.assertEqual(self.load(f'"{iri}"').ontology.iri, iri)

    def test_the_command_ends_with_exit_2_and_writes_no_ontology_check(self):
        self.path.write_text(self.text.replace(self.OLD, f'iri = "https://example.org/{HANGUL_WORD}#"'), encoding="utf-8")
        out = self.path.parent / "out"
        for stage in ("build", "reason", "report"):
            with self.subTest(stage=stage):
                code, text = cli(stage, "--config", str(self.path), "--out", str(out))
                self.assertEqual(code, EXIT_CONFIG, text)
                self.assertIn("ontology.iri", text)
        self.assertEqual(list(out.rglob("shapes.ttl")), [])

    @unittest.skipUnless(HAVE_OWL, "needs owlready2 and Java (SXC_JAVA or java on PATH)")
    def test_a_real_run_keeps_the_recommended_forms(self):
        for iri in ("https://example.org/parts#", "https://example.org/%ED%92%88%EB%AA%A9#", "https://xn--9i1bk5t.example/a%20b/"):
            with self.subTest(iri=iri):
                r = owl.reason(self.load(f'"{iri}"'), owl.Graph(NODES, EDGES), JAVA)
                self.assertEqual((r.consistent, r.closure, r.members["Composite"]), (True, CLOSURE, set("PAC")))

    @unittest.skipUnless(HAVE_OWL, "needs owlready2 and Java (SXC_JAVA or java on PATH)")
    def test_a_real_run_loses_a_refused_address(self):
        """Why the loader refuses it: HermiT read the file (the canary answers) and the rows are right, but the
        inferred names come back changed."""
        cfg = demo_config()
        cfg.ontology.iri = f"https://example.org/{HANGUL_WORD}#"
        r = owl.reason(cfg, owl.Graph(NODES, EDGES), JAVA)
        self.assertTrue(r.consistent)
        self.assertNotEqual(r.closure, CLOSURE)


if __name__ == "__main__":
    unittest.main()
