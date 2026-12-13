import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import core


def article(title="Test article", doi="10.1000/demo", year="2026"):
    return dict(title=title, electronic_resource_number=doi, year=year)


class ImportChecks(unittest.TestCase):
    def test_url(self):
        self.assertEqual(core.normalize_doi("https://doi.org/10.1000/Demo?source=a#b"), "10.1000/demo")
        self.assertEqual(core.normalize_doi("https://doi.org/10.1000/a%23b"), "10.1000/a#b")
        self.assertEqual(core.normalize_doi("10.1000/a?b"), "10.1000/a?b")

    def test_ris(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "sample.ris"
            f.write_text("TY  - JOUR  \nTI  -  Test article \nPY  - 2026 \nER  - ", encoding="utf8")
            self.assertEqual(core.parse_ris(f)[0]["title"], "Test article")

    def test_batch(self):
        rows = core.plan_import([], [article(), article(doi="", year="2026 "), article("Different")])
        self.assertEqual(rows["counts"], dict(insert=1, duplicate=1, conflict=1))
        self.assertEqual(rows["rows"][1]["same_as_row"], 1)
        self.assertFalse(rows["can_import"])

    def test_existing(self):
        old = dict(article(year="2026 "), id=42)
        report = core.plan_import([old], [article(doi=""), article(doi="10.1000/other"), article("Other")])
        self.assertEqual(report["rows"][0]["id"], 42)
        self.assertEqual(report["counts"]["conflict"], 2)

    def test_ambiguous(self):
        self.assertFalse(core.plan_import([dict(article(), id=i) for i in (1, 2)], [article()])["can_import"])

    def test_pages(self):
        doi = "10.1000/demo"
        def check(s):
            return core.pdf_identity("Test article\n" + s, "Test article", doi)
        self.assertTrue(check("https://doi.org/10.1000/DEMO."))
        for prefix in ("[PDF page 3]\n", "References\n", "REFERENCES AND NOTES\n"):
            self.assertFalse(check(prefix + doi))
        for suffix in ("2", ".1", "-a", "/b"):
            self.assertFalse(check(doi + suffix))

    def test_pagination(self):
        from unittest.mock import patch
        with patch.object(core, "bridge", side_effect=[[{"rows": [[1,"x","2026",""]]*500}], [{"rows":[[501,"y","2026",""]]}]]) as bridge:
            self.assertEqual(list(core._identities(Path(".")))[-1]["id"], 501)
            self.assertIn("LIMIT 500,500", bridge.call_args.args[1][0])
