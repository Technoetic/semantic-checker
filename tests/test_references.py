"""Papers whose authors or volume were wrong in the documents, with what Crossref returned for their DOI on 2026-12-27."""

import re
import unittest

import pgfixture

ROOT = pgfixture.ROOT
PAPERS = {
    "10.1186/s12859-019-3002-3": ("Jackson, R. C.", "*BMC Bioinformatics* 20, 407, 2019"),
    "10.1007/978-3-030-49461-2_29": ("Cimmino, A.", "ESWC 2020, 497\u2013513"),
    "10.14778/3734839.3734861": ("Song et al.", "PVLDB 18(7):2281\u20132294, 2025"),
}


class ReferenceTest(unittest.TestCase):
    def test_each_paper_stands_with_its_authors_and_its_place(self):
        text = (ROOT / "docs" / "references.md").read_text(encoding="utf-8")
        entries = [" ".join(entry.split()) for entry in re.split(r"(?m)^(?=- )", text)]
        for doi, facts in PAPERS.items():
            with self.subTest(doi):
                entry, = [entry for entry in entries if f"https://doi.org/{doi}" in entry]
                for fact in facts:
                    self.assertIn(fact, entry)

    def test_the_wrong_credits_are_gone_everywhere(self):
        modules = ROOT / "skills" / "semantic-crosscheck" / "scripts" / "semantic_crosscheck"
        for path in [*sorted((ROOT / "docs").glob("*.md")), *sorted(modules.glob("*.py"))]:
            text = path.read_text(encoding="utf-8")
            for wrong in ("Casanova", "Matentzoglu", "18(8):2281"):
                self.assertNotIn(wrong, text, path.name)


if __name__ == "__main__":
    unittest.main()
