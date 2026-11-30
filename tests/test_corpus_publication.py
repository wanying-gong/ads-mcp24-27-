"""A reader can finish across a rebuild; a failed writer cannot delete its index."""

import hashlib
from contextlib import closing
import sqlite3
from unittest.mock import patch

from test_build_docs_corpus import Fixture, bdc


class CorpusPublication(Fixture):
    def test_output_inside_an_ads_installation_is_rejected(self):
        destination = self.ads_root / "generated-corpus"
        with self.assertRaisesRegex(ValueError, "outside the ADS installation"):
            bdc.build(self.ads_root, self.html, destination, verbose=False)
        self.assertFalse(destination.exists())

    def test_an_empty_generation_cannot_replace_a_working_index(self):
        before = (self.corpus / "index.db").read_bytes()
        empty = self.tmp / "empty-html"
        empty.mkdir(exist_ok=True)
        with self.assertRaisesRegex(RuntimeError, "no usable documentation"):
            bdc.build(self.ads_root, empty, self.corpus, verbose=False)
        self.assertEqual((self.corpus / "index.db").read_bytes(), before)

    def test_failed_build_preserves_index_and_metadata(self):
        before = {name: (self.corpus / name).read_bytes() for name in ("index.db", "meta.json")}
        with patch.object(bdc.sqlite3, "connect", side_effect=OSError("injected failure")):
            with self.assertRaisesRegex(OSError, "injected failure"):
                bdc.build(self.ads_root, self.html, self.corpus, verbose=False)
        for name, content in before.items():
            self.assertEqual((self.corpus / name).read_bytes(), content)
        self.assertFalse(list(self.corpus.glob(".build-*/")))

    def test_failed_publication_keeps_the_old_database(self):
        before = hashlib.sha256((self.corpus / "index.db").read_bytes()).digest()
        replace = bdc.os.replace

        def fail_at_commit(source, destination):
            if destination == self.corpus / "index.db":
                raise OSError("injected publication failure")
            return replace(source, destination)

        with patch.object(bdc.os, "replace", side_effect=fail_at_commit):
            with self.assertRaisesRegex(OSError, "publication failure"):
                bdc.build(self.ads_root, self.html, self.corpus, verbose=False)
        self.assertEqual(hashlib.sha256((self.corpus / "index.db").read_bytes()).digest(), before)

    def test_existing_reader_and_pages_survive_a_new_generation(self):
        old = sqlite3.connect(self.corpus / "index.db")
        try:
            before = old.execute("SELECT count(*) FROM docs").fetchone()[0]
            pages = [row[0] for row in old.execute("SELECT page_file FROM docs")]
            guides = self.tmp / "replacement-guides"
            guides.mkdir(exist_ok=True)
            (guides / "new.md").write_text("# A new guide\nContent for a new generation.")
            bdc.build(self.ads_root, self.html, self.corpus, guides_root=guides, verbose=False)
            self.assertEqual(old.execute("SELECT count(*) FROM docs").fetchone()[0], before)
            for relative in pages:
                self.assertTrue((self.corpus / relative).is_file())
            with closing(sqlite3.connect(self.corpus / "index.db")) as current:
                self.assertEqual(current.execute("SELECT count(*) FROM docs").fetchone()[0], before + 1)
        finally:
            old.close()
