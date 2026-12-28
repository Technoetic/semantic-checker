"""What the fingerprint of the engine covers: the files that can change the outcome of the pipeline, and no others.

Why: every release changed the fingerprint, because it was taken over all modules, so an update for one optional stage
made every stored result stale. semantic_crosscheck/engine_files.py now reads from the code which files the eight stages
of the pipeline can load. That goes wrong in two ways. A file that is left out lets a changed verify pass as the old one
(a false pass), and a file too many throws good results away. Every test here has both sides.

The tests work on a copy of the skill. The last one runs report from that copy, with stored results, as a user does after
an update. tests/test_engine_files_pg.py compares the derived files with what real runs of the pipeline load. No
database or network is needed here.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pgfixture
import sxc
from semantic_crosscheck import config, engine_files, provenance
from semantic_crosscheck.result import Result, inputs_fingerprint

SKILL = Path(provenance.__file__).resolve().parents[2]
PACKAGE = "scripts/semantic_crosscheck/"
# a change here must leave the stored results of the pipeline valid
KEPT = [PACKAGE + name for name in ("robot.py", "stage_robot.py", "optional_stages.py", "stage_check_model.py", "disagreement.py",
                                    "_shacl_repair_worker.py", "resources/knowledge-evolution-v1.json")]
KEPT.append("adapters/cube/own-model.cjs")
# one more character here must make them stale; the modules in INSIDE are imported inside functions only,
# _owl_explain_worker.py is started as a program, and runner.mjs is named in a module that the pipeline imports
INSIDE = ("spanner_cg", "stage_data_rules")
STALE = [PACKAGE + name for name in ("compare.py", "shape_q.py", "closure.py", "result.py", "report.py", "stage_verify.py",
                                     "_owl_explain_worker.py", "engine_files.py", "__init__.py", *(f"{m}.py" for m in INSIDE))]
STALE += ["scripts/sxc.py", "adapters/cube/server.js", "adapters/cube/package.json", "adapters/cube/package-lock.json",
          "adapters/cube/native-sha256.json", "adapters/shacl-engine/runner.mjs"]


class CopyTest(unittest.TestCase):
    """A copy of the skill, whose files a test can change."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="sxc_engine_files_")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name).resolve()
        cls.skill = cls.root / "skills" / "semantic-crosscheck"
        for name in ("scripts", "adapters"):
            shutil.copytree(SKILL / name, cls.skill / name, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
        cls.package = cls.skill / PACKAGE
        patch = mock.patch.object(provenance, "__file__", str(cls.package / "provenance.py"))
        patch.start()
        cls.addClassCleanup(patch.stop)

    def write(self, name, text):
        """Replace a file of the copy until the end of the test."""
        path = self.skill / name
        before = path.read_bytes() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        self.addCleanup(lambda: path.unlink() if before is None else path.write_bytes(before))

    def append(self, name, text=" "):
        self.write(name, (self.skill / name).read_bytes() + text.encode("utf-8"))

    def found(self, module=None) -> set:
        return set(engine_files.files(self.skill, module))

    def everything(self) -> set:
        """The labels that count when nothing can be told."""
        code = {("scripts/" if path.name == "sxc.py" else "python/") + path.name
                for path in [self.skill / "scripts" / "sxc.py", *self.package.glob("*.py")]}
        data = {path.relative_to(self.package).as_posix() for path in (self.package / "resources").iterdir()}
        return code | data | {path.relative_to(self.skill / "adapters").as_posix() for path in (self.skill / "adapters").rglob("*.*")}


class FingerprintTest(CopyTest):
    def test_a_change_outside_the_pipeline_keeps_the_fingerprint(self):
        for name in KEPT:
            with self.subTest(file=name):
                before = provenance.engine_fingerprint()
                self.append(name)
                self.assertEqual(provenance.engine_fingerprint(), before)

    def test_one_character_in_the_pipeline_changes_it(self):
        for name in STALE:
            with self.subTest(file=name):
                before = provenance.engine_fingerprint()
                self.append(name)
                self.assertNotEqual(provenance.engine_fingerprint(), before)

    def test_the_number_of_a_version_does_not_count_and_the_rest_of_that_file_does(self):
        before, name = provenance.engine_fingerprint(), PACKAGE + "__init__.py"
        text = (self.skill / name).read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'(?m)^VERSION = "[^"]+"$', text)), 1)
        self.write(name, re.sub(r'(?m)^VERSION = "[^"]+"$', 'VERSION = "99.0.0"', text))
        self.assertEqual(provenance.engine_fingerprint(), before)
        self.write(name, text.replace("VERSION = ", "VERSION =  "))
        self.assertNotEqual(provenance.engine_fingerprint(), before)
        self.write(name, text + 'NAME = "x"\n')
        self.assertNotEqual(provenance.engine_fingerprint(), before)

    def test_the_modules_of_inside_are_imported_inside_functions_only(self):
        """Without this the list above could stop to show what it is there for."""
        reached = [self.skill / "scripts" / "sxc.py", *(self.package / label[7:] for label in self.found() if label.startswith("python/"))]
        at_start = set().union(*(engine_files._facts(path.read_bytes()).at_start for path in reached))
        for name in INSIDE:
            with self.subTest(module=name):
                self.assertNotIn(name, at_start)
                self.assertIn(f"python/{name}.py", self.found())

    def test_an_optional_stage_records_the_files_of_its_own(self):
        for module, own, other in (("stage_robot", "robot.py", "okf.py"), ("okf", "okf.py", "robot.py"),
                                   ("stage_check_model", "model_compare.py", "stage_verify.py")):
            with self.subTest(module=module):
                before = provenance.engine_fingerprint(module)
                self.assertNotEqual(before, provenance.engine_fingerprint())
                self.append(PACKAGE + other)
                self.assertEqual(provenance.engine_fingerprint(module), before)
                self.append(PACKAGE + own)
                self.assertNotEqual(provenance.engine_fingerprint(module), before)
        for module, name in (("stage_check_model", "adapters/cube/own-model.cjs"), ("okf", PACKAGE + "optional_stages.py"),
                             ("knowledge_evolution", PACKAGE + "resources/knowledge-evolution-v1.json"), ("okf", "scripts/sxc.py")):
            with self.subTest(module=module, file=name):
                before = provenance.engine_fingerprint(module)
                self.append(name)
                self.assertNotEqual(provenance.engine_fingerprint(module), before)

    def test_the_result_of_an_optional_stage_names_the_fingerprint_of_its_module(self):
        cfg = config.load(pgfixture.DEMO_CONFIG)
        self.assertEqual(inputs_fingerprint(cfg)["engine_sha256"], provenance.engine_fingerprint())
        self.assertEqual(inputs_fingerprint(cfg, module="expect")["engine_sha256"], provenance.engine_fingerprint("expect"))
        self.assertNotEqual(provenance.engine_fingerprint("expect"), provenance.engine_fingerprint())


class DerivationTest(CopyTest):
    """The files are read from the code. An import that cannot be read makes every file count."""

    def test_neither_the_pipeline_nor_an_optional_stage_needs_every_file(self):
        everything = self.everything()
        pipeline = self.found()
        self.assertLess(pipeline, everything)
        self.assertLess(len(pipeline), len(everything) * 3 // 4)
        for module in sorted(set(sxc.OPTIONAL.values()) | {"bounded_diagnostics"}):
            with self.subTest(module=module):
                found = self.found(module)
                self.assertLess(found, everything)
                self.assertLessEqual({f"python/{module}.py", "scripts/sxc.py", "python/optional_stages.py", "python/__init__.py"}, found)

    def test_a_new_import_is_followed_wherever_it_stands(self):
        for text in ("from . import robot\n", "def later():\n    from . import robot\n", "import semantic_crosscheck.robot\n",
                     "def later():\n    try:\n        pass\n    except ValueError:\n        from .robot import run\n",
                     "class Late:\n    def f(self):\n        if self:\n            from semantic_crosscheck.robot import run\n",
                     "import importlib\nrobot = importlib.import_module('semantic_crosscheck.robot')\n",
                     "WORKER = __file__ + '/robot.py'\n", "MODULE = ['-m', 'semantic_crosscheck.robot']\n",
                     "match 1:\n    case 1:\n        from . import robot\n"):
            with self.subTest(text=text):
                self.assertNotIn("python/robot.py", self.found())
                self.append(PACKAGE + "compare.py", "\n" + text)
                self.assertIn("python/robot.py", self.found())
                self.assertLess(self.found(), self.everything())
                self.doCleanups()

    def test_a_new_stage_of_the_pipeline_is_followed_through_the_table(self):
        text = (self.skill / "scripts" / "sxc.py").read_text(encoding="utf-8")
        entry = '    "cube-install": "cube_install",\n'
        self.assertEqual(text.count(entry), 1)
        self.write("scripts/sxc.py", text.replace(entry, entry + '    "robot": "stage_robot",\n'))
        self.assertIn("python/stage_robot.py", self.found())
        self.assertIn("python/robot.py", self.found())

    def test_an_import_whose_target_cannot_be_read_makes_every_file_count(self):
        head = "\nimport importlib\nimport runpy\nTABLE = {'a': 'semantic_crosscheck.compare'}\n"
        for text in ("def f(name):\n    return importlib.import_module(name)\n\n\ndef g(x):\n    return f(x)\n",
                     "@print\ndef f(name):\n    return importlib.import_module(name)\n",
                     "def f(name):\n    return importlib.import_module(name)\n\n\ng = f\nf('json')\n",   # handed on
                     "def f(name):\n    name = name + 'x'\n    return importlib.import_module(name)\n\n\nf('json')\n",
                     "def f(*names):\n    return importlib.import_module(names[0])\n\n\nf('json')\n",
                     "def f(name):\n    return lambda name: importlib.import_module(name)\n\n\nf('json')\n",
                     "def f(name='json'):\n    return importlib.import_module(name)\n\n\nf()\n",
                     "importlib.import_module('.robot', 'semantic_crosscheck')\n",
                     "importlib.import_module(TABLE.get('a'))\n",
                     "TABLE['b'] = 'x'\nimportlib.import_module(TABLE['a'])\n",
                     "TABLE.update(b='x')\nimportlib.import_module(TABLE['a'])\n",
                     "TABLE = {'a': 'x'}\nimportlib.import_module(TABLE['a'])\n",
                     "load = importlib.import_module\n", "from importlib import import_module as load\n",
                     "load = getattr(importlib, 'import_module')\n", "__import__('semantic_crosscheck.robot', {}, {}, ['x'])\n",
                     "exec('from semantic_crosscheck ' + 'import robot')\n", "eval('1')\n", "runpy.run_path('x')\n",
                     "import builtins\nbuiltins.exec('1')\n", "from . import *\n",
                     "from importlib.util import spec_from_file_location\nspec_from_file_location('x', 'y')\n"):
            with self.subTest(text=text):
                self.append(PACKAGE + "compare.py", head + text)
                self.assertEqual(self.found(), self.everything())
                self.doCleanups()

    def test_a_target_that_can_be_read_does_not(self):
        head = "\nimport importlib\nTABLE = {'a': 'robot', 'b': 'okf'}\n"
        third = {"python/robot.py"}
        for text, names in (("importlib.import_module('json')\n", set()),
                            ("def f(name):\n    return importlib.import_module(name)\n", set()),    # nobody calls it
                            ("def f(cursor):\n    cursor.exec('x')\n    cursor.eval('x')\n", set()),
                            ("def f(name, other=1):\n    return importlib.import_module(name)\n\n\nf('json')\nf(name='shlex')\n", set()),
                            ("def f(name):\n    return importlib.import_module(name)\n\n\nprint(lambda: f('semantic_crosscheck.robot'))\n", third),
                            ("importlib.import_module('semantic_crosscheck.' + TABLE['a'])\n", third | {"python/okf.py"}),
                            ("importlib.import_module(f\"semantic_crosscheck.{TABLE['a']}\")\n", third | {"python/okf.py"}),
                            ("BOTH = {'a': 'semantic_crosscheck.robot'}\nimportlib.import_module(BOTH['a'])\n", third)):
            with self.subTest(text=text):
                self.append(PACKAGE + "compare.py", head + text)
                self.assertLess(self.found(), self.everything())
                self.assertEqual(names & self.found(), names)
                self.assertEqual("python/robot.py" in self.found(), "python/robot.py" in names)
                self.doCleanups()

    def test_a_function_that_imports_for_its_callers_is_closed_to_other_modules(self):
        """doctor and stage_reason hold such functions for owlready2, pyshacl and rdflib."""
        self.assertEqual(engine_files._facts((self.package / "doctor.py").read_bytes()).given, {"probe_module"})
        for text in ("def f(doctor, name):\n    return doctor.probe_module(name)\n", "from .doctor import probe_module\n"):
            with self.subTest(text=text):
                self.append(PACKAGE + "compare.py", "\n" + text)
                self.assertEqual(self.found(), self.everything())
                self.doCleanups()

    def test_a_file_or_a_folder_beside_the_modules_makes_every_file_count(self):
        everything = self.everything()
        for name, text, label in ((PACKAGE + "later/part.py", "\nfrom .later import part\n", "python/later/part.py"),
                                  ("scripts/helper.py", "\ndef f():\n    import helper\n", "scripts/helper.py"),
                                  ("scripts/tools/part.py", "\nfrom tools.part import x\n", "scripts/tools/part.py")):
            with self.subTest(file=name):
                self.addCleanup(shutil.rmtree, self.skill / "scripts" / "tools", True)
                self.addCleanup(shutil.rmtree, self.package / "later", True)
                self.write(name, "x = 1\n")
                self.assertLess(self.found(), everything)       # it is there, and nothing of the pipeline imports it
                self.append(PACKAGE + "compare.py", text)
                self.assertEqual(self.found(), everything | {label})
                self.doCleanups()

    def test_only_the_command_line_may_load_the_optional_stages_without_counting_them(self):
        self.assertNotIn("python/optional_stages.py", self.found())
        self.append(PACKAGE + "compare.py", "\nfrom . import optional_stages\n")
        self.assertIn("python/optional_stages.py", self.found())
        self.assertIn("python/stage_robot.py", self.found())

    def test_a_file_of_an_adapter_brings_the_packages_that_node_loads_for_it(self):
        pins = {"cube/package.json", "cube/package-lock.json"}
        self.assertLessEqual(pins | {"cube/server.js", "cube/native-sha256.json"}, self.found())
        self.assertNotIn("cube/own-model.cjs", self.found())
        self.assertLessEqual(pins | {"cube/own-model.cjs"}, self.found("stage_check_model"))
        self.assertFalse(any(label.startswith("shacl-engine/") for label in self.found("okf")))


class DocumentTest(CopyTest):
    """The section for users in references/config.md says what the code does."""

    def test_the_section_names_the_stages_the_packages_and_files_of_both_kinds(self):
        text = (SKILL / "references" / "config.md").read_text(encoding="utf-8")
        section = text.split("### What the engine fingerprint covers\n", 1)[1].split("\n### ", 1)[0]
        stages = re.search(r"outcome of the pipeline\s+\(([^)]+)\)", section)[1]
        self.assertEqual(set(re.findall(r"`([^`]+)`", stages)), set(sxc.PIPELINE))
        rows = [[re.findall(r"`([^`]+)`", cell) for cell in line.strip("|").split("|")]
                for line in section.split("\n") if line.startswith("|")][2:]
        self.assertEqual(len(rows), 3)
        self.assertEqual(set(rows[2][0]), set(provenance._dependency_versions()))
        counted = {path.name for path in engine_files.files(self.skill).values()}
        there = {path.name for path in self.skill.rglob("*") if path.is_file()}
        for side, inside in ((0, True), (1, False)):
            names = [Path(name).name for row in rows for name in row[side] if re.search(r"\.\w+$", name)]
            self.assertGreaterEqual(len(names), 3)
            for name in names:
                with self.subTest(file=name):
                    self.assertIn(name, there)
                    self.assertEqual(name in counted, inside)


class StoredResultsTest(CopyTest):
    """report after an update, from the copy and as its own process."""

    def report(self, cfg, out):
        command = [sys.executable, str(self.skill / "scripts" / "sxc.py"), "report", "--config", str(cfg), "--out", str(out)]
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=pgfixture.limit(120), check=False)
        return done.returncode, done.stdout + done.stderr

    def test_an_update_of_an_optional_stage_keeps_verify_and_one_of_compare_does_not(self):
        cfg, out = self.root / "crosscheck.toml", self.root / "out"
        cfg.write_text('version = 1\n[source]\nschemas = ["src"]\n[entities.item]\ntable = "src.item"\nkey = ["id"]\n',
                       encoding="utf-8")
        for stage in ("build", "cube", "verify"):
            result = Result(stage, inputs=inputs_fingerprint(config.load(cfg)))
            result.add(f"{stage}:ok", "pass")
            result.write(out)
        code, text = self.report(cfg, out)
        self.assertEqual(code, 0, text)
        init = (self.package / "__init__.py").read_text(encoding="utf-8")
        self.write(PACKAGE + "__init__.py", re.sub(r'(?m)^VERSION = "[^"]+"$', 'VERSION = "99.0.0"', init))
        for name in KEPT:
            self.append(name)
        code, text = self.report(cfg, out)
        self.assertEqual(code, 0, text)
        self.append(PACKAGE + "compare.py")
        code, text = self.report(cfg, out)
        self.assertEqual(code, 1, text)
        stale = {item.pop("stage"): item for item in json.loads((out / "report.json").read_text(encoding="utf-8"))["stale"]}
        self.assertEqual(stale["verify"], {"after": "verification engine", "why": "inputs_changed"})


if __name__ == "__main__":
    unittest.main()
