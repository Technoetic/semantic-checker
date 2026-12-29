"""The reason stage must not pass on an answer HermiT never gave, on rules that met no row, or with a check missing.

HermiT's input file: its address is percent-encoded, whatever the temporary folder is called, and every consistent
answer must hold two inferences only a reasoner that read the file can give (owl._Canary). The tests with a real HermiT
run in temporary folders whose names used to make HermiT end normally without reading anything.
The class values: SQL counts what the rows say about them (owl.ClassCounts), so a contradiction is counted and explained,
one that HermiT cannot see still fails, and a value without a row is listed as not proven.
The checks themselves: stage_reason.expected_checks and owl.missing_axioms read what a run must hold off the
configuration, so a check or a rule the code drops is an error and never a shorter pass.
The comparisons with SQL: the smallest difference on either side fails, also when both sides count the same.

Unit tests need no database; those marked with HAVE_OWL need owlready2 and Java (SXC_JAVA or java on PATH), the stage
runs on the demo rows SXC_TEST_ADMIN_DSN as well (pgfixture).
"""

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, db, owl, owl_explain, owl_witness, shacl_check, shapes, stage_build, stage_reason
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
            text = Path(urllib.parse.unquote(address.removeprefix("file:///"))).read_text(encoding="utf-8")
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
        self.assertIn("TMPDIR to an existing folder", step)       # Python ignores one that does not exist
        self.assertIn("temporary folder", step)
        self.assertLess(step.index("temporary folder"), step.index("Java"), "never Java alone")

    def test_a_java_failure_still_names_java(self):
        res, step = self.owl_part(owl.ReasonerError("FileNotFoundError"))
        self.assertEqual(get_check(res, "owl:consistency").detail, {"reason": "reasoner_error", "exception": "FileNotFoundError"})
        self.assertIn("doctor --require reason", step)
        self.assertNotIn("temporary folder", step)

    def test_synthetic_witnesses_carry_the_same_detail(self):
        cfg = demo_config()
        for error, words in ((owl.OntologyNotRead(), "temporary folder"),
                             (owl.ReasonerError("FileNotFoundError"), "doctor --require reason"),
                             (owl.AxiomMissing("ontology.no_children[0]"), "ontology.no_children[0]: left out of the generated ontology")):
            with self.subTest(error=type(error).__name__):
                res = Result("reason")
                with mock.patch.object(owl_witness.db, "read_only", side_effect=lambda *a, **kw: mock.MagicMock()), \
                        mock.patch.object(owl_witness.owl, "reason", side_effect=error):
                    owl_witness.run(mock.MagicMock(run=lambda *a, **kw: []), cfg, "java", res)
                self.assertEqual(len(res.checks), len(cfg.ontology.defined))
                for c in res.checks:
                    self.assertEqual((c.status, {**c.detail, **error.detail()}), ("error", c.detail))
                self.assertIn(words, stage_reason.next_action(cfg, res))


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
            with self.subTest(folder=ascii(name)):       # half of the closure is inferred, so HermiT read the file
                self.assertEqual(self.reason(name, EDGES).closure, CLOSURE)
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
        """--explain-inconsistency runs hermit() in a process of its own, in a folder below the same temporary folder."""
        folder = self.base / "John Smith"
        folder.mkdir()
        with mock.patch.object(tempfile, "tempdir", str(folder)):
            for graph, consistent in ((owl.Graph({"R": {"raw"}, "S": {"raw"}}, CONTRADICTION), False),
                                      (owl.Graph({"C": {"component"}, "R": {"raw"}}, EDGES[2:]), True)):
                every = {g.id for g in owl.axiom_groups(self.cfg, graph)}
                self.assertIs(owl_explain._check(self.cfg, graph, JAVA, every, time.monotonic() + 600), consistent)


# ---- what the rows say about the class values -------------------------------------------------------------------------
def class_counts(**changes):
    """The counts of NODES and EDGES, with changes."""
    counts = {"items": 5, "without_class": 0, "two_classes": 0, "no_children_in_hierarchy": 1, "no_children_with_children": 0,
              "by_class": {"product": 1, "assembly": 1, "component": 1, "raw": 2}}
    return owl.ClassCounts(**{**counts, **changes})


class ClassCountsStageTest(unittest.TestCase):
    """stage_reason._owl and its next step with the database and HermiT replaced: only the counts and HermiT's answer vary."""

    def setUp(self):
        self.cfg = demo_config()

    def owl_part(self, counts, consistent=True, cfg=None):
        cfg, res = cfg or self.cfg, Result("reason")
        members = {d.name: {"P"} for d in cfg.ontology.defined} if consistent else {}
        r = owl.Reasoned(consistent, 5, 5, 0, 3, 7, closure=set(CLOSURE) if consistent else set(), members=members,
                         outside=dict.fromkeys(members, 0))
        with mock.patch.object(stage_reason, "_closure_reason", return_value=""), \
                mock.patch.object(owl, "read", return_value=(owl.Graph(NODES, EDGES, counts), set(CLOSURE), dict(members))), \
                mock.patch.object(owl, "reason", return_value=r):
            stage_reason._owl(None, cfg, {}, "java", res)
        res.next_safe_action = stage_reason.next_action(cfg, res)
        return get_check(res, "owl:consistency"), res

    def lines(self, res) -> list:
        return [n for n in res.not_proven if n.startswith("owl:consistency: ")]

    def test_consistent_rows_pass_and_the_counts_are_in_the_detail(self):
        c, res = self.owl_part(class_counts())
        self.assertEqual((c.status, res.status, self.lines(res)), ("pass", "pass", []))
        self.assertEqual({k: v for k, v in c.detail.items() if k != "hermit_ms"},
                         {"no_children_with_children": 0, "items_with_two_classes": 0, "no_children_in_hierarchy": 1,
                          "items_without_class": 0, "items_by_class": {"product": 1, "assembly": 1, "component": 1, "raw": 2},
                          "individuals": 5, "node_rows": 5, "outside_node_table": 0, "edges": 3})

    def test_when_nearly_every_leaf_item_has_a_child_the_hierarchy_entry_is_named(self):
        for with_children, inside in ((325, 325), (324, 325), (9, 10), (1, 1)):
            with self.subTest(with_children=with_children, inside=inside):
                c, res = self.owl_part(class_counts(no_children_with_children=with_children, no_children_in_hierarchy=inside),
                                       consistent=False)
                self.assertEqual((c.status, c.detail["no_children_with_children"], c.detail["items_with_two_classes"]),
                                 ("fail", with_children, 0))
                self.assertNotIn("reason", c.detail)
                step = res.next_safe_action
                self.assertTrue(step.startswith(f"hierarchies.has_component: {with_children} of the {inside} items "), step)
                self.assertIn("parent and child may be swapped", step)
                self.assertIn("or ontology.no_children names the wrong class", step)     # the counts cannot tell the two apart
                self.assertIn("sxc_demo.bom_line", step)
                self.assertIn("rerun build", step)

    def test_a_few_items_with_a_child_name_the_rows(self):
        for with_children, inside, text in ((1, 325, "1 of the 325 items of the ontology.no_children classes in the hierarchy has a child"),
                                            (8, 10, "8 of the 10 items of the ontology.no_children classes in the hierarchy have a child")):
            with self.subTest(with_children=with_children):
                _c, res = self.owl_part(class_counts(no_children_with_children=with_children, no_children_in_hierarchy=inside),
                                        consistent=False)
                step = res.next_safe_action
                self.assertTrue(step.startswith(f"ontology.no_children: {text}, "), step)
                self.assertIn("sxc_demo.bom_line or sxc_demo.part", step)
                self.assertNotIn("swapped", step)
                self.assertNotIn("two different classes", step)

    def test_one_table_for_items_and_lines_is_named_once(self):
        h = self.cfg.hierarchies["has_component"]
        self.cfg.entities[h.edge].table = self.cfg.entities[h.node].table
        for counts in (class_counts(no_children_with_children=1, no_children_in_hierarchy=9), None):
            with self.subTest(counts=counts is not None):
                _c, res = self.owl_part(counts, consistent=False)
                self.assertIn("fix the rows of sxc_demo.part, or the ", res.next_safe_action)

    def test_items_with_two_classes_name_the_class_column(self):
        _c, res = self.owl_part(class_counts(two_classes=2), consistent=False)
        self.assertTrue(res.next_safe_action.startswith("ontology.class_column: 2 items of sxc_demo.part have two different classes "
                                                        "in part_class"), res.next_safe_action)
        self.assertNotIn("a child", res.next_safe_action)
        _c, res = self.owl_part(class_counts(two_classes=1, no_children_with_children=1, no_children_in_hierarchy=9), consistent=False)
        self.assertIn("1 of the 9 items", res.next_safe_action)
        self.assertIn("1 item of sxc_demo.part has two different classes", res.next_safe_action)

    def test_a_contradiction_only_sql_finds_fails_too(self):
        """An axiom lost on the way to HermiT, or keys only PostgreSQL finds equal (char and varchar)."""
        for changes in ({"no_children_with_children": 1, "no_children_in_hierarchy": 9}, {"two_classes": 1}):
            with self.subTest(**changes):
                c, res = self.owl_part(class_counts(**changes))
                self.assertEqual((c.status, c.detail["reason"], c.detail["hermit_consistent"]), ("fail", "sql_disagrees", True))
                self.assertIn("HermiT did not find this contradiction", res.next_safe_action)
                self.assertIn("sxc_demo.part.part_id", res.next_safe_action)
                self.assertIn("the collation of sxc_demo.part.part_class", res.next_safe_action)
                self.assertEqual(get_check(res, "v5:closure:has_component").status, "pass", "HermiT answered, so V5 is compared")

    def test_a_contradiction_only_hermit_finds_is_called_a_defect(self):
        c, res = self.owl_part(class_counts(), consistent=False)
        self.assertEqual((c.status, c.detail["reason"], c.detail["hermit_consistent"]), ("fail", "sql_disagrees", False))
        self.assertIn("report a defect", res.next_safe_action)
        self.assertNotIn("fix the rows", res.next_safe_action)

    def test_without_counts_the_step_names_both_causes(self):
        c, res = self.owl_part(None, consistent=False)
        self.assertNotIn("no_children_with_children", c.detail)
        for part in ("ontology.no_children", "two disjoint classes", "sxc_demo.bom_line", "sxc_demo.part", "[ontology] entry"):
            self.assertIn(part, res.next_safe_action)

    def test_a_class_value_without_a_row_is_not_proven(self):
        by_class = {"product": 1, "assembly": 0, "component": 1, "raws": 0}
        self.cfg.ontology.classes = dict(zip(by_class, self.cfg.ontology.classes.values()))
        self.cfg.ontology.no_children = ["raws"]
        c, res = self.owl_part(class_counts(by_class=by_class, without_class=2, no_children_in_hierarchy=0))
        self.assertEqual((c.status, c.detail["items_by_class"], c.detail["items_without_class"]), ("pass", by_class, 2))
        first, second = self.lines(res)
        for part in ("sxc_demo.part", "'assembly', 'raws' (also in ontology.no_children)", "part_class", "met no row"):
            self.assertIn(part, first)
        self.assertNotIn("'product'", first)
        self.assertIn("2 of 5", second)
        self.assertIn("ontology.classes", second)
        self.assertIn("sxc.py cube", res.next_safe_action, "a disclosure, not a failure")

    def test_many_values_without_a_row_make_one_line(self):
        by_class = {f"v{j:02d}": 0 for j in range(stage_reason.MAX_LISTED + 3)}
        line, = self.lines(self.owl_part(class_counts(by_class=by_class))[1])
        self.assertIn("'v09', and 3 more", line)
        self.assertNotIn("'v10'", line)

    def test_a_table_without_items_makes_one_line(self):
        empty = class_counts(items=0, no_children_in_hierarchy=0, by_class=dict.fromkeys(self.cfg.ontology.classes, 0))
        c, res = self.owl_part(empty)
        self.assertEqual((c.status, self.lines(res)),
                         ("pass", ["owl:consistency: sxc_demo.part has no item, so no class rule was checked"]))


@unittest.skipUnless(pgfixture.available(), "needs SXC_TEST_ADMIN_DSN")
class ClassCountsSqlTest(unittest.TestCase):
    """owl.class_counts on small tables whose counts are done by hand."""

    ITEMS = [("P", "product"), ("A", "assembly"), ("R1", "raw"), ("R2", "raw"), ("R3", "raw"), ("R4", "raw"),
             ("T", "raw"), ("T", "product"),              # two classes
             ("S", "raw"), ("S", "raw"),                  # two rows, one class
             ("N", None), ("X", "other"),                 # no configured class
             ("N2", None), ("N2", "component"), ("X2", "other"), ("X2", "raw"),
             (None, "raw")]                               # no key, no item
    EDGES = [("P", "A"), ("A", "R1"), ("A", "R1"), ("R2", "N"), ("R2", "S"), ("T", "X"), ("Z", "R4"), (None, "R3"), ("R3", None)]

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_rproof_counts", "clean")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()

    def tables(self, items, edges, key="text", end="text"):
        """The demo configuration on two new tables: cc_item(item_id, kind) and cc_edge(up, down)."""
        conn = db.connect("SXC_PG_OWNER_DSN")
        try:
            with db.write_tx(conn):
                conn.run("DROP TABLE IF EXISTS sxc_demo.cc_item, sxc_demo.cc_edge")
                conn.run(f"CREATE TABLE sxc_demo.cc_item (item_id {key}, kind text)")
                conn.run(f"CREATE TABLE sxc_demo.cc_edge (up {end}, down {end})")
                for item, kind in items:
                    conn.run(f"INSERT INTO sxc_demo.cc_item VALUES (CAST(:i AS {key}), :k)", i=item, k=kind)
                for up, down in edges:
                    conn.run(f"INSERT INTO sxc_demo.cc_edge VALUES (CAST(:u AS {end}), CAST(:d AS {end}))", u=up, d=down)
        finally:
            conn.close()
        cfg = demo_config()
        cfg.entities["part"].table, cfg.entities["part"].key = "sxc_demo.cc_item", ["item_id"]
        cfg.entities["bom_line"].table = "sxc_demo.cc_edge"
        h = cfg.hierarchies["has_component"]
        h.parent, h.child = "up", "down"
        cfg.ontology.class_column = "kind"
        cfg.ontology.defined = []
        return cfg

    def read(self, cfg):
        conn = self.fx.check_conn()
        try:
            return owl.read(conn, cfg, closure_ready=False)[0]
        finally:
            conn.close()

    def test_counts(self):
        cfg = self.tables(self.ITEMS, self.EDGES)
        graph = self.read(cfg)
        self.assertEqual(graph.counts, owl.ClassCounts(
            items=12, without_class=2, two_classes=1, no_children_in_hierarchy=5, no_children_with_children=2,
            by_class={"product": 2, "assembly": 1, "component": 1, "raw": 7}))
        self.assertEqual(graph.counts.items, len(graph.nodes))
        self.assertTrue(graph.counts.contradicted())
        cfg.ontology.no_children = []
        self.assertEqual((self.read(cfg).counts.no_children_in_hierarchy, self.read(cfg).counts.no_children_with_children), (0, 0))
        cfg.ontology.classes = {}
        self.assertIsNone(self.read(cfg).counts, "no class value, so nothing to count")

    def test_integer_keys(self):
        cfg = self.tables([(1, "product"), (2, "raw"), (3, "raw")], [(1, 2), (2, 3)], "integer", "bigint")
        counts = self.read(cfg).counts
        self.assertEqual((counts.items, counts.no_children_in_hierarchy, counts.no_children_with_children), (3, 2, 1))

    @unittest.skipUnless(HAVE_OWL, "needs owlready2 and Java (SXC_JAVA or java on PATH)")
    def test_hermit_and_sql_agree_on_the_same_rows(self):
        items = [x for x in self.ITEMS if x != ("T", "product")]
        for name, rows, edges, contradicted in (
                ("child", items, self.EDGES, True),
                ("two classes", self.ITEMS, [e for e in self.EDGES if e[0] not in ("R2", "T")], True),
                ("none", items, [e for e in self.EDGES if e[0] not in ("R2", "T")], False)):
            with self.subTest(name):
                cfg = self.tables(rows, edges)
                graph = self.read(cfg)
                self.assertEqual((graph.counts.contradicted(), owl.reason(cfg, graph, JAVA).consistent), (contradicted, not contradicted))

    @unittest.skipUnless(HAVE_OWL, "needs owlready2 and Java (SXC_JAVA or java on PATH)")
    def test_keys_only_postgresql_finds_equal(self):
        """A char(4) node key is read with its blanks, so the ontology holds two individuals where SQL sees one item and
        HermiT finds nothing wrong with a raw item that has a child."""
        cfg = self.tables([("P", "product"), ("R", "raw"), ("S", "raw")], [("P", "R"), ("R", "S")], "char(4)", "varchar(4)")
        graph = self.read(cfg)
        self.assertEqual(graph.counts.no_children_with_children, 1)
        self.assertTrue(owl.reason(cfg, graph, JAVA).consistent)
        res = Result("reason")
        conn = self.fx.check_conn()
        try:
            stage_reason._owl(conn, cfg, {}, JAVA, res)
        finally:
            conn.close()
        c = get_check(res, "owl:consistency")
        self.assertEqual((c.status, c.detail["reason"]), ("fail", "sql_disagrees"))


@unittest.skipUnless(pgfixture.available() and HAVE_OWL, "needs SXC_TEST_ADMIN_DSN, owlready2 and Java")
class DemoRowsStageTest(unittest.TestCase):
    """build and reason on the demo rows, as they are and with one change to the configuration or the rows."""

    @classmethod
    def setUpClass(cls):
        cls.fx = pgfixture.PgFixture("sxc_t_rproof_demo", "clean")
        cls.addClassCleanup(cls.fx.teardown)
        cls.fx.setup()
        cls.classes = [p["part_class"] for p in cls.fx.data["parts"]]
        cls.part_class = {p["part_id"]: p["part_class"] for p in cls.fx.data["parts"]}
        cls.leaves = {c for _p, c, _ln, _q in cls.fx.data["edges"] if cls.part_class.get(c) == "raw"}

    def setUp(self):
        os.environ["SXC_PG_DSN"] = pgfixture.dsn_for(self.fx.check, self.fx.name)
        self.folder = demo_folder(self)

    def configured(self, *changes) -> str:
        path = self.folder / "crosscheck.toml"
        text = path.read_text(encoding="utf-8")
        for old, new in changes:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def reason(self, config_path: str, *options):
        """The result of reason (--only owl without options) after build, through the command line, and its console output."""
        out = self.folder / "out"
        stage_build.run(config.load(config_path), types.SimpleNamespace(hierarchy=""), out).write(out)
        _code, console = cli("reason", "--config", config_path, "--out", str(out), *(options or ("--only", "owl")))
        result = json.loads((out / "reason" / "result.json").read_text(encoding="utf-8"))
        return next(c for c in result["checks"] if c["id"] == "owl:consistency"), result, console

    def test_the_ordinary_demo_has_every_expected_check_and_the_counts_of_its_rows(self):
        path = self.configured()
        c, result, _console = self.reason(path, "--synthetic-witnesses")
        self.assertEqual({x["id"]: x["config_ref"] for x in result["checks"]},
                         stage_reason.expected_checks(config.load(path), ["shacl", "owl"], witnesses=True))
        self.assertEqual({x["status"] for x in result["checks"]}, {"pass"})
        self.assertEqual(c["detail"]["items_by_class"], {v: self.classes.count(v) for v in ("product", "assembly", "component", "raw")})
        self.assertEqual({k: c["detail"][k] for k in ("no_children_with_children", "items_with_two_classes", "items_without_class",
                                                      "no_children_in_hierarchy", "node_rows")},
                         {"no_children_with_children": 0, "items_with_two_classes": 0, "items_without_class": 0,
                          "no_children_in_hierarchy": len(self.leaves), "node_rows": len(self.classes)})
        self.assertFalse([n for n in result["not_proven"] if n.startswith("owl:consistency")])

    def test_swapped_parent_and_child_name_the_hierarchy_entry(self):
        c, result, console = self.reason(self.configured(('parent = "parent_id"\nchild = "child_id"',
                                                          'parent = "child_id"\nchild = "parent_id"')))
        n = len(self.leaves)
        self.assertGreater(n, 100)
        self.assertEqual((c["status"], c["detail"]["no_children_with_children"], c["detail"]["items_with_two_classes"]), ("fail", n, 0))
        self.assertTrue(result["next_safe_action"].startswith(f"hierarchies.has_component: {n} of the {n} items "))
        self.assertIn("parent and child may be swapped or ontology.no_children names the wrong class", console)
        self.assertIn(f"no_children_with_children={n} items_with_two_classes=0", console)

    def test_a_wrong_class_in_no_children_names_both_entries(self):
        """Assemblies have children, and the hierarchy and the rows are right: only the class of the rule is wrong."""
        c, result, console = self.reason(self.configured(('no_children = ["raw"]', 'no_children = ["assembly"]')))
        n = c["detail"]["no_children_with_children"]
        self.assertEqual((c["status"], n), ("fail", c["detail"]["no_children_in_hierarchy"]))
        self.assertGreater(n, 100)
        self.assertTrue(result["next_safe_action"].startswith(f"hierarchies.has_component: {n} of the {n} items "))
        self.assertIn("parent and child may be swapped or ontology.no_children names the wrong class", console)

    def test_one_raw_part_with_a_child_names_the_rows(self):
        parent = min(p for p, kind in self.part_class.items() if kind == "raw" and p not in self.leaves)
        child = min(p for p, kind in self.part_class.items() if kind == "component")
        config_path = self.configured()
        self.execute("INSERT INTO sxc_demo.bom_line (parent_id, child_id, line_no, qty_per) VALUES (:p, :c, 1, 1)", p=parent, c=child)
        self.addCleanup(self.execute, "DELETE FROM sxc_demo.bom_line WHERE parent_id = :p", p=parent)
        c, result, console = self.reason(config_path)
        self.assertEqual((c["status"], c["detail"]["no_children_with_children"]), ("fail", 1))
        self.assertIn(f"ontology.no_children: 1 of the {len(self.leaves) + 1} items", result["next_safe_action"])
        self.assertNotIn("swapped", console)
        self.assertNotIn(parent, console)

        # the same rows with a class value no part has: the rule finds nothing, and the run must say so
        c, result, console = self.reason(self.configured(('raw = "RawMaterial"', 'raws = "RawMaterial"'),
                                                         ('no_children = ["raw"]', 'no_children = ["raws"]'),
                                                         ('class = "raw"', 'class = "raws"')))
        self.assertEqual((c["status"], c["detail"]["items_by_class"]["raws"], c["detail"]["items_without_class"]),
                         ("pass", 0, self.classes.count("raw")))
        self.assertIn("NOT PROVEN  owl:consistency: no item of sxc_demo.part has these ontology.classes values: 'raws' (also in "
                      "ontology.no_children)", console)
        self.assertIn(f"without an ontology.classes value: {self.classes.count('raw')} of {len(self.classes)}", console)

    def execute(self, sql, **params):
        conn = db.connect("SXC_PG_OWNER_DSN")
        try:
            with db.write_tx(conn):
                conn.run(sql, **params)
        finally:
            conn.close()


# ---- checks and rules a run must hold ---------------------------------------------------------------------------------
class ExpectedChecksTest(unittest.TestCase):
    """stage_reason.run() as a whole on synthetic answers of the database, pySHACL and HermiT, with one part of the
    code made to forget something."""

    DEMO = ["shacl:meta:generated", "shacl:child_exists", "shacl:qty_positive", "shacl:stock_nonnegative", "owl:consistency",
            "v5:closure:has_component", "v5:defined:Composite", "v5:defined:UsedAsPart", "v5:defined:ContainsRaw",
            "v5:defined:ProductUsedAsPart"]

    def setUp(self):
        self.cfg = demo_config()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        build = Result("build")
        for s in self.cfg.shapes:
            build.add(f"shape:{s.id}", "pass")
        build.add(f"closure:{self.cfg.ontology.hierarchy}", "pass")
        build.write(self.out)
        (self.out / "build" / "shapes.ttl").write_text(shapes.shapes_ttl(self.cfg)[0], encoding="utf-8")

    def reason(self, only=("shacl", "owl"), cfg=None, **options):
        cfg = cfg or self.cfg
        keys = {s.id: {"sql_keys": {("k",)}, "shacl_keys": {("k",)}, "rows": 1, "group": "main", "group_rows": 1} for s in cfg.shapes}
        members = {d.name: {"P"} for d in cfg.ontology.defined}
        answer = owl.Reasoned(True, 5, 5, 0, 3, 7, closure=set(CLOSURE), members=members, outside=dict.fromkeys(members, 0))
        with mock.patch.object(stage_reason, "components", return_value="java"), \
                mock.patch.object(shacl_check, "validate_generated_shapes", return_value=(True, 0)), \
                mock.patch.object(stage_reason, "check_owl_sources"), \
                mock.patch.object(stage_reason.db, "connect", return_value=types.SimpleNamespace(close=lambda: None)), \
                mock.patch.object(shacl_check, "run", return_value=keys), \
                mock.patch.object(owl, "closure_table_exists", return_value=True), \
                mock.patch.object(owl, "read", return_value=(owl.Graph(NODES, EDGES, class_counts()), set(CLOSURE), dict(members))), \
                mock.patch.object(owl, "reason", return_value=answer):
            return stage_reason.run(cfg, types.SimpleNamespace(only=list(only), **options), self.out)

    def missing(self, res) -> dict:
        return {c.id: c.config_ref for c in res.checks if c.detail.get("reason") == "expected_check_missing"}

    def test_a_complete_run_holds_exactly_the_expected_checks(self):
        res = self.reason()
        self.assertEqual([c.id for c in res.checks], self.DEMO)
        self.assertEqual((res.status, self.missing(res)), ("pass", {}))
        self.assertEqual(sorted(stage_reason.expected_checks(self.cfg, ["shacl", "owl"])), sorted(self.DEMO))

    def test_the_expectation_follows_the_configuration_and_the_options(self):
        cfg = copy.deepcopy(self.cfg)
        self.assertEqual(sorted(stage_reason.expected_checks(cfg, ["owl"])), sorted([*self.DEMO[4:], "scope:shacl"]))
        self.assertEqual(sorted(stage_reason.expected_checks(cfg, ["shacl"])), sorted([*self.DEMO[:4], "scope:owl"]))
        self.assertEqual(len(stage_reason.expected_checks(cfg, ["shacl", "owl"], witnesses=True)), len(self.DEMO) + 4)
        for only, want in ((["owl"], [*self.DEMO[4:], "scope:shacl"]), (["shacl"], [*self.DEMO[:4], "scope:owl"])):
            res = self.reason(only)
            self.assertEqual(([c.id for c in res.checks], res.status), (want, "not_run"))
        cfg.shapes = [s for s in cfg.shapes if s.sql_violation]
        cfg.ontology = config.Ontology()
        self.assertEqual(stage_reason.expected_checks(cfg, ["shacl", "owl"]), {}, "nothing to compare, nothing to expect")

    def test_a_group_of_checks_the_code_drops_is_an_error(self):
        plan, v5 = shacl_check.plan, stage_reason._v5_ids
        for name, fault, want in (
                ("one shape", mock.patch.object(shacl_check, "plan", side_effect=lambda cfg: (plan(cfg)[0][:2], plan(cfg)[1])),
                 {"shacl:stock_nonnegative": "shapes[2] stock_nonnegative"}),
                ("every shape", mock.patch.object(shacl_check, "plan", return_value=([], {})),
                 {"shacl:meta:generated": "shapes", "shacl:child_exists": "shapes[0] child_exists",
                  "shacl:qty_positive": "shapes[1] qty_positive", "shacl:stock_nonnegative": "shapes[2] stock_nonnegative"}),
                ("the defined classes", mock.patch.object(stage_reason, "_v5_ids", side_effect=lambda cfg: v5(cfg)[:1]),
                 {f"v5:defined:{d.name}": f"ontology.defined[{j}]" for j, d in enumerate(self.cfg.ontology.defined)}),
                ("the whole OWL part", mock.patch.object(stage_reason, "_owl"),
                 {"owl:consistency": "ontology", "v5:closure:has_component": "hierarchies.has_component",
                  **{f"v5:defined:{d.name}": f"ontology.defined[{j}]" for j, d in enumerate(self.cfg.ontology.defined)}})):
            with self.subTest(name), fault:
                res = self.reason()
                self.assertEqual((res.status, self.missing(res)), ("error", want))
                self.assertEqual({c.status for c in res.checks if c.id in want}, {"error"})
                first = next(iter(want))
                self.assertTrue(res.next_safe_action.startswith(f"{want[first]}: the run left out the check {first}. That is a "
                                                                "defect in semantic-crosscheck, not in your data"), res.next_safe_action)

    def test_a_dropped_scope_line_is_an_error(self):
        """Without it a narrowed run would pass."""
        add = Result.add

        def forgetful(res, cid, status, *args, **detail):
            if not (cid.startswith("scope:") and status == "not_run"):
                add(res, cid, status, *args, **detail)
        with mock.patch.object(Result, "add", autospec=True, side_effect=forgetful):
            res = self.reason(["owl"])
        self.assertEqual((res.status, self.missing(res)), ("error", {"scope:shacl": ""}))
        self.assertTrue(res.next_safe_action.startswith("--only: the run left out the check scope:shacl. "), res.next_safe_action)

    def test_dropped_witness_checks_are_an_error(self):
        with mock.patch.object(owl_witness, "run"):
            res = self.reason(synthetic_witnesses=True)
        self.assertEqual(self.missing(res), {f"v5:witness:{d.name}": f"ontology.defined[{j}]" for j, d in enumerate(self.cfg.ontology.defined)})


@unittest.skipUnless(owlready2, "owlready2 is not installed")
class MissingAxiomTest(unittest.TestCase):
    """An ontology without a no_children rule is consistent with every row, so it must never reach HermiT."""

    def setUp(self):
        self.cfg = demo_config()
        self.graph = owl.Graph(NODES, EDGES + CONTRADICTION)

    def forgetful(self, *lost):
        """owl.build without the no_children axioms of the values in lost."""
        real = owl.build

        def build(cfg, graph, **kwargs):
            other = copy.deepcopy(cfg)
            other.ontology.no_children = [v for v in cfg.ontology.no_children if v not in lost]
            return real(other, graph, **kwargs)
        return mock.patch.object(owl, "build", side_effect=build)

    def test_the_generated_ontology_lacks_nothing(self):
        for iri in ("https://example.org/sxc-demo#", "", "http://example.org/x/"):
            for no_children in (["raw"], ["raw", "component", "product"], []):
                with self.subTest(iri=iri, no_children=no_children):
                    self.cfg.ontology.iri, self.cfg.ontology.no_children = iri, no_children
                    model = owl.build(self.cfg, self.graph)
                    self.addCleanup(model.world.close)
                    before = triples(model.world)
                    self.assertEqual(owl.missing_axioms(self.cfg, model.world), [])
                    self.assertEqual(triples(model.world), before, "looking does not add to the ontology")

    def test_a_lost_rule_stops_the_run_before_hermit(self):
        self.cfg.ontology.no_children = ["raw", "product", "component"]
        for lost, refs in ((("raw",), "ontology.no_children[0]"), (("product", "component"), "ontology.no_children[1], ontology.no_children[2]")):
            with self.subTest(lost=lost), self.forgetful(*lost), mock.patch.object(owl, "hermit") as hermit:
                with self.assertRaises(owl.AxiomMissing) as e:
                    owl.reason(self.cfg, self.graph, "java")
                hermit.assert_not_called()
                self.assertEqual(e.exception.detail(), {"reason": "expected_check_missing", "missing": refs})

    def test_another_property_or_class_does_not_count(self):
        """The rule must be about the class and the edge property the configuration names."""
        for change in ("hierarchy", "class"):
            with self.subTest(change):
                other = copy.deepcopy(self.cfg)
                if change == "hierarchy":
                    other.ontology.hierarchy = "other"
                    other.hierarchies["other"] = copy.deepcopy(other.hierarchies["has_component"])
                    other.hierarchies["other"].name = "other"
                else:
                    other.ontology.classes["raw"] = "Purchased"
                model = owl.build(self.cfg, self.graph)
                self.addCleanup(model.world.close)
                self.assertEqual(owl.missing_axioms(other, model.world), ["ontology.no_children[0]"])

    def test_the_stage_reports_an_error_that_names_the_rule(self):
        res = Result("reason")
        with self.forgetful("raw"), mock.patch.object(stage_reason, "_closure_reason", return_value=""), \
                mock.patch.object(owl, "read", return_value=(self.graph, set(CLOSURE), {})):
            stage_reason._owl(None, self.cfg, {}, "java", res)
        c = get_check(res, "owl:consistency")
        self.assertEqual((c.status, c.detail), ("error", {"reason": "expected_check_missing", "missing": "ontology.no_children[0]"}))
        step = stage_reason.next_action(self.cfg, res)
        self.assertTrue(step.startswith("ontology.no_children[0]: left out of the generated ontology. That is a defect in "
                                        "semantic-crosscheck, not in your data"), step)

    @unittest.skipUnless(HAVE_OWL, "needs owlready2 and Java (SXC_JAVA or java on PATH)")
    def test_why_it_matters(self):
        """Without the lookup HermiT finds the contradictory rows consistent."""
        with self.forgetful("raw"), mock.patch.object(owl, "missing_axioms", return_value=[]):
            self.assertTrue(owl.reason(self.cfg, self.graph, JAVA).consistent)


# ---- the comparisons with SQL -------------------------------------------------------------------------------------------
class SetComparisonTest(unittest.TestCase):
    """Each comparison of the stage with one pair, one member or one key of difference; every other check stays pass."""

    MEMBERS = {"P", "A"}

    def v5(self, closure=(), sql_pairs=(), members=(), sql_members=()):
        """The V5 checks when OWL and SQL answer the same except for the pairs and the members of Composite given."""
        cfg, res = demo_config(), Result("reason")
        same = {d.name: set(self.MEMBERS) for d in cfg.ontology.defined}
        r = owl.Reasoned(True, 5, 5, 0, 3, 7, closure=set(closure or CLOSURE), outside=dict.fromkeys(same, 0),
                         members={**same, "Composite": set(members or self.MEMBERS)})
        sql = {**same, "Composite": set(sql_members or self.MEMBERS)}
        with mock.patch.object(stage_reason, "_closure_reason", return_value=""), \
                mock.patch.object(owl, "read", return_value=(owl.Graph(NODES, EDGES, class_counts()), set(sql_pairs or CLOSURE), sql)), \
                mock.patch.object(owl, "reason", return_value=r):
            stage_reason._owl(None, cfg, {}, "java", res)
        return {c.id: c for c in res.checks}

    def assert_only(self, checks, check_id, owl_only, sql_only):
        self.assertEqual({cid for cid, c in checks.items() if c.status != "pass"}, {check_id})
        c = checks[check_id]
        self.assertEqual((c.status, c.detail["owl_only"], c.detail["sql_only"]), ("fail", owl_only, sql_only))

    def test_equal_sets_pass(self):
        checks = self.v5()
        self.assertEqual({c.status for c in checks.values()}, {"pass"})
        self.assertEqual(len(checks), 6)

    def test_one_closure_pair_of_difference_fails(self):
        cid = "v5:closure:has_component"
        turned = CLOSURE - {("P", "R")} | {("R", "P")}
        self.assertEqual(len(turned), len(CLOSURE))
        for name, sides, owl_only, sql_only in (
                ("one pair turned around in OWL", {"closure": turned}, 1, 1), ("in SQL", {"sql_pairs": turned}, 1, 1),
                ("one pair only in OWL", {"closure": CLOSURE | {("S", "R")}}, 1, 0), ("only in SQL", {"sql_pairs": CLOSURE | {("S", "R")}}, 0, 1)):
            with self.subTest(name):
                self.assert_only(self.v5(**sides), cid, owl_only, sql_only)

    def test_one_class_member_of_difference_fails(self):
        cid = "v5:defined:Composite"
        for name, sides, owl_only, sql_only in (
                ("one member only in OWL", {"members": {"P", "A", "C"}}, 1, 0), ("only in SQL", {"sql_members": {"P", "A", "C"}}, 0, 1),
                ("another member, the same count", {"members": {"P", "C"}}, 1, 1)):
            with self.subTest(name):
                self.assert_only(self.v5(**sides), cid, owl_only, sql_only)

    def test_one_key_of_difference_fails_the_shape(self):
        """shacl:<id> and shacl:pair:<id>, with the keys of pySHACL and of the view given."""
        cfg = demo_config()
        planned, pairs = shacl_check.plan(cfg)[0], shacl_check.pair_plan(cfg)
        self.assertTrue(planned and pairs)
        build = {"checks": [{"id": f"shape:{s.id}", "status": "pass"} for s in cfg.shapes]}
        views = "\n".join(stage_reason._view_statement(cfg, s) for s in pairs)
        for name, flagged, viewed in (("another key, the same count", {("a",)}, {("b",)}), ("only in pySHACL", {("a",), ("b",)}, {("b",)}),
                                      ("only in SQL", {("a",)}, {("a",), ("b",)}), ("equal", {("a",), ("b",)}, {("a",), ("b",)})):
            with self.subTest(name):
                keys = {"shacl_keys": flagged, "sql_keys": viewed, "rows": 9, "group": "main", "group_rows": 9, "column_types": ["integer"] * 2}
                res = Result("reason")
                with mock.patch.object(shacl_check, "run", return_value={s.id: keys for s in planned}), \
                        mock.patch.object(shacl_check, "run_pairs", return_value={s.id: keys for s in pairs}), \
                        mock.patch.object(stage_reason, "_build_sql", return_value=views):
                    stage_reason._shacl(None, cfg, build, planned, "", res)
                    stage_reason._shacl_pairs(None, cfg, build, Path(), pairs, "", 9, res)
                self.assertEqual({c.id for c in res.checks}, {f"shacl:{s.id}" for s in planned} | {f"shacl:pair:{s.id}" for s in pairs})
                want = ("pass" if name == "equal" else "fail", len(flagged - viewed), len(viewed - flagged))
                self.assertEqual({(c.status, c.detail["shacl_only"], c.detail["sql_only"]) for c in res.checks}, {want})


# ---- the address of the ontology ---------------------------------------------------------------------------------------
class OntologyIriTest(unittest.TestCase):
    """Java writes HermiT's answer in the character set of the system. Where that is not UTF-8 a letter outside ASCII in
    the address is lost, and correct rows failed V5 with no word about ontology.iri. config.load refuses such an address
    on every system and says what to write instead."""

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

    def test_the_brackets_at_which_the_answer_of_the_reasoner_is_split(self):
        """owlready2 splits HermiT's answer at ')('. An address that holds it ended reason with a bare ValueError."""
        self.assertIn("without spaces, quotes, )( or any of", self.refused('"https://example.org/a)(b#"'))
        message = self.refused(f'"https://example.org/{HANGUL_WORD})(b#"')
        self.assertIn("https://example.org/parts#", message)
        self.assertNotIn("%ED", message, "the encoded form would be refused as well")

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
    def test_a_refused_address_depends_on_the_character_set_of_java(self):
        """Why the loader refuses it: HermiT read the file (the canary answers) and the rows are right, but the inferred
        names are usable only where Java writes UTF-8."""
        cfg = demo_config()
        cfg.ontology.iri = f"https://example.org/{HANGUL_WORD}#"
        for charset, usable in (("US-ASCII", False), ("UTF-8", True)):
            options = " ".join(f"-D{name}={charset}" for name in ("file.encoding", "stdout.encoding", "sun.stdout.encoding"))
            with self.subTest(charset=charset), mock.patch.dict(os.environ, {"JAVA_TOOL_OPTIONS": options}):
                r = owl.reason(cfg, owl.Graph(NODES, EDGES), JAVA)
                self.assertEqual((r.consistent, r.closure == CLOSURE), (True, usable))


if __name__ == "__main__":
    unittest.main()
