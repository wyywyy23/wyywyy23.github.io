import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sync_publications as sync


class Publications(unittest.TestCase):
    def test_stable_links(self):
        old = dict(doi="10.1234/A", id="anchor", pdf="files/1/old.pdf")
        new = dict(doi="10.1234/a", id="new", pdf="files/new.pdf", date="2025")
        rows = [(new, b"", [])]
        sync.merge(rows, [old])
        self.assertEqual((new["id"], new["pdf"]), ("anchor", "files/1/old.pdf"))
        for batch in [[], rows * 2]:
            with self.assertRaises(ValueError):
                sync.merge(batch, [old])

    def test_bad_attachments(self):
        article = dict(key="TEST", meta=dict(parsedDate="2026"),
                       data=dict(itemType="journalArticle", inPublications=True, title="Paper",
                                 creators=[dict(creatorType="author", name="Team")],
                                 publicationTitle="Journal"))
        pdf = dict(key="FILE", data=dict(itemType="attachment", contentType="application/pdf"))
        for children in [[], [pdf, pdf]]:
            with patch.object(sync, "get", side_effect=[json.dumps([article]), json.dumps(children)]):
                with self.assertRaisesRegex(ValueError, "Expected one PDF"):
                    sync.collect()

    def test_mismatched_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp, "paper.pdf")
            pdf.write_bytes(b"%PDF-test")
            article = dict(key="TEST", meta=dict(parsedDate="2026"),
                           data=dict(itemType="journalArticle", inPublications=True, title="Paper",
                                     creators=[dict(creatorType="author", name="Team")],
                                     publicationTitle="Journal"))
            child = dict(key="F", data=dict(itemType="attachment", contentType="application/pdf"))
            with patch.object(sync, "get", side_effect=[json.dumps([article]), json.dumps([child]), pdf.as_uri()]), \
                    patch.object(sync.subprocess, "check_output", return_value=b"Different work"):
                with self.assertRaisesRegex(ValueError, "title mismatch"):
                    sync.collect()


if __name__ == "__main__":
    unittest.main()
