"""The next step names what is missing or wrong instead of leaving it to a code or a general sentence: the member of a hierarchy
that no gold query compares (surviving V4 mutants), and the meaning of the common SQLSTATE codes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pg8000.exceptions import DatabaseError

import pgfixture  # noqa: F401 - puts the package on sys.path
from semantic_crosscheck import db, model_draft, stage_verify
from semantic_crosscheck.result import EXIT_ENV, Result, StageError

SECRET = "SECRET-VALUE-4711"
H = "hierarchies.contains"
GENERAL = "; add a gold query, a mapped column or a stratum that would, then rerun verify (do not drop the operator)"


class SurvivorTest(unittest.TestCase):
    """A first gold query of an own hierarchy without depth, path count and a column of the descendant: three mutants
    survived, and the step said only that some column was missing."""

    def step(self, *checks) -> str:
        res = Result("verify")
        for cid, ref, detail in checks:
            res.add(cid, detail.pop("status", "fail"), ref, witness=4, **{"killed_by": "", **detail})
        return stage_verify._next_action(res)

    def test_every_member_that_no_gold_query_compares_is_named_at_once(self):
        def survivor(operator, facet, **more):
            return f"v4:{operator}:contains", H, {"facet": facet, "gold_comparing": [], **more}

        depth = survivor("closure_depth_shift", "contains_closure.min_depth")
        self.assertEqual(self.step(depth), (
            "v4:closure_depth_shift:contains survived: no replayed suite item detects this kind of error in hierarchies.contains, and "
            "no authored gold query compares contains_closure.min_depth. Return what is named here in a gold query and add it to "
            "cube_query and map of that query, then rerun build, cube and verify (do not drop the operator)"))
        self.assertIn("compares contains_closure.min_depth, contains_closure.path_count, contains_descendant (any column). ", self.step(
            survivor("closure_depth_shift", "contains_closure.min_depth"), survivor("closure_path_count_one", "contains_closure.path_count"),
            survivor("closure_end_swap", "contains_descendant.*")))
        # detected, compared by a gold query, or of a measure: not among the missing ones
        self.assertIn("compares contains_closure.min_depth. ", self.step(
            survivor("closure_depth_shift", "contains_closure.min_depth"),
            survivor("closure_path_count_one", "contains_closure.path_count", status="pass", killed_by="v1:a"),
            survivor("closure_qty_single_path", "contains_closure.qty", killed_by="v3:total:m_x.value"),
            survivor("closure_end_swap", "contains_descendant.*", gold_comparing=["a"]),
            ("v4:dated_shift_one_day:late", "measures.late", {"facet": "m_late.ts", "gold_comparing": []})))

    def test_a_member_that_a_gold_query_compares_is_not_asked_for_again(self):
        said = self.step(("v4:closure_path_count_one:contains", H, {"facet": "contains_closure.path_count", "gold_comparing": ["a"]}))
        self.assertEqual(said, "v4:closure_path_count_one:contains survived: no replayed suite item detects this kind of error in "
                               "hierarchies.contains (gold queries that compare contains_closure.path_count: a)" + GENERAL)

    def test_other_survivors_keep_the_general_step(self):
        for cid, ref, detail in (("v4:closure_depth_shift:contains", H, {}), ("v4:closure_depth_shift:contains", H, {"facet": ""}),
                                 ("v4:dated_shift_one_day:late", "measures.late", {"facet": "m_late.ts", "gold_comparing": []}),
                                 ("v4:measure_agg_to_max:x", "measures.x", {"facet": "m_x.value", "gold_comparing": ["a"]})):
            with self.subTest(cid, **detail):
                self.assertEqual(self.step((cid, ref, dict(detail))),
                                 f"{cid} survived: no replayed suite item detects this kind of error in {ref}{GENERAL}")


class CodeTest(unittest.TestCase):
    """3D000, 28000 or 42804 alone told nothing to a reader who does not know the codes."""

    def connecting(self, error: Exception) -> str:
        dsn = f"postgresql://u:{SECRET}@h/db"
        with mock.patch.dict(os.environ, {"SXC_PG_DSN": dsn}), mock.patch("pg8000.native.Connection", side_effect=error):
            with self.assertRaises(StageError) as caught:
                db.connect("SXC_PG_DSN")
        self.assertEqual(caught.exception.exit_code, EXIT_ENV)
        self.assertNotIn(SECRET, str(caught.exception))
        return str(caught.exception).removeprefix("cannot connect to postgresql://u@h/db (SXC_PG_DSN): ")

    def test_a_refused_connection_says_why(self):
        for code, words in (("3D000", "the database does not exist"), ("28000", "the role does not exist or may not connect this way"),
                            ("28P01", "the role or its password was refused"), ("42501", "the role lacks a right")):
            with self.subTest(code):
                self.assertEqual(self.connecting(DatabaseError({"C": code, "M": SECRET})), f"DatabaseError, SQLSTATE {code}: {words}")

    def test_an_unknown_code_and_an_error_without_one_stay_as_they_are(self):
        self.assertEqual(self.connecting(DatabaseError({"C": "53300", "M": SECRET})), "DatabaseError, SQLSTATE 53300")
        self.assertEqual(self.connecting(OSError(SECRET)), "OSError")

    def verify_step(self, **detail) -> str:
        res = Result("verify")
        res.add("v1:a", "error", "gold[0] a", side="gold", error="DatabaseError", **detail)
        return stage_verify._next_action(res)

    def test_verify_says_what_the_code_means(self):
        for code in ("42P01", "42703", "42804", "42501"):
            with self.subTest(code):
                self.assertTrue(self.verify_step(sqlstate=code).startswith(
                    f"v1:a could not run ({code}: {db.SQLSTATE_WORDS[code]}): fix the gold SQL, the crosscheck.toml entry gold[0] a or"))
        self.assertTrue(self.verify_step(sqlstate="22012").startswith("v1:a could not run (22012): fix the gold SQL"))
        self.assertTrue(self.verify_step().startswith("v1:a could not run (DatabaseError): fix the gold SQL"))
        self.assertIn("raise it in crosscheck.toml", self.verify_step(sqlstate="57014"))

    def test_the_draft_repeats_the_message_only_when_it_holds_names(self):
        for error, words in ((DatabaseError({"C": "42P01", "M": 'relation "shop.ordrs" does not exist'}),
                              '(42P01): relation \\"shop.ordrs\\" does not exist"'),
                             (DatabaseError({"C": "22P02", "M": SECRET}), '(22P02)"'), (OSError(SECRET), '(no SQLSTATE)"')):
            with self.subTest(words), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "a.sql"
                path.write_text("SELECT 1 AS x", encoding="utf-8")
                conn = mock.Mock()
                conn.prepare_statement.side_effect = error
                lines, ready = model_draft._entry("a", path, conn, mock.Mock())
                self.assertEqual((lines, ready), (["[gold.a]", f'skip = "PostgreSQL refuses this statement {words}'], False))


if __name__ == "__main__":
    unittest.main()
