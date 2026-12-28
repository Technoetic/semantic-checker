"""v0.67.0: a mistake in crosscheck.toml is named at the entry where it stands, and the console shows the whole message.

No database is needed. What only PostgreSQL can show is in test_v0670_messages_pg.py.
"""

import contextlib
import io
import tempfile
import unittest
from dataclasses import fields
from pathlib import Path

import pgfixture
import sxc
from semantic_crosscheck import config, console
from semantic_crosscheck.result import EXIT_CONFIG, Result

DEMO = pgfixture.DEMO_CONFIG.read_text(encoding="utf-8")


class ConsoleTest(unittest.TestCase):
    def stopped(self, stage: str, old: str, new: str) -> str:
        """The console of a stage that refuses the demo configuration with one change."""
        self.assertEqual(DEMO.count(old), 1, old)
        said = io.StringIO()
        with tempfile.TemporaryDirectory(prefix="sxc_t_messages_") as d:
            path = Path(d) / "crosscheck.toml"
            path.write_text(DEMO.replace(old, new), encoding="utf-8", newline="\n")
            with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                code = sxc.main([stage, "--config", str(path), "--out", str(Path(d) / "out")])
        self.assertEqual(code, EXIT_CONFIG, said.getvalue())
        return said.getvalue()

    def test_the_wrong_key_comes_first_and_the_list_of_allowed_keys_is_whole(self):
        """The console cut a message after 300 characters: for [verify] inside the list and before the wrong key."""
        allowed = ", ".join(f.name for f in fields(config.Verify))
        message = f"message=crosscheck.toml [verify]: unknown configuration key sweepk (allowed: {allowed})"
        self.assertGreater(len(message), sxc.BRIEF)
        for stage in ("build", "verify"):
            with self.subTest(stage):
                text = self.stopped(stage, "sweep_k = 40", "sweepk = 40")
                self.assertIn(message + "\n", text)
                self.assertIn(f"next: correct [verify] in crosscheck.toml, then rerun {stage}", text)

    def test_a_key_that_is_no_plain_name_is_not_repeated(self):
        text = self.stopped("build", "sweep_k = 40", '"p4ss=word" = 40')
        self.assertIn("crosscheck.toml [verify]: unknown configuration key (allowed: sweep_k, ", text)
        self.assertNotIn("p4ss", text)

    def test_only_the_message_of_a_stopped_stage_is_whole(self):
        long, res = "crosscheck.toml [verify]: " + "x" * 900, Result("build")
        res.add("stage", "error", "", message=long)
        res.add("shape:a", "error", "shapes[0] a", reason="y" * 900)
        stage, shape = (console.check_line("ERROR", c, sxc.BRIEF) for c in res.checks)
        self.assertTrue(stage.endswith("message=" + long), stage)
        self.assertEqual(len(shape.partition("reason=")[2]), sxc.BRIEF - len("reason="))


if __name__ == "__main__":
    unittest.main()
