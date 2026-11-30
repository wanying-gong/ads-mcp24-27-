-- Corpus schema, byte-for-byte the same DDL tools/build_docs_corpus.py executes.
--
-- Why a copy: the Rust `docs-index` crate builds throwaway corpora in its tests with
-- this exact DDL. If the Python builder's schema drifts, the copy no longer matches
-- and tests/test_build_docs_corpus.py::SchemaContractTest fails — which is the point.
CREATE TABLE docs (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,          -- member | page
    name        TEXT NOT NULL,          -- dotted member name or relative html path
    title       TEXT NOT NULL,
    module      TEXT NOT NULL,
    category    TEXT NOT NULL,
    role        TEXT NOT NULL,          -- method/property/class/function/page…
    signature   TEXT,
    summary     TEXT NOT NULL,
    page_file   TEXT NOT NULL,          -- pages/<sha1>.txt
    detail_path TEXT NOT NULL,          -- html path relative to the doc root
    content     TEXT NOT NULL,          -- indexed, also on disk for exact reads
    members     TEXT                    -- category rows only: JSON list of qualified member names
                                        -- this section lists; the index needs it exactly, not by
                                        -- re-matching names out of the section's prose
);
CREATE VIRTUAL TABLE docs_fts USING fts5(
    name, title, module, summary, content,
    content='docs', content_rowid='id', tokenize="porter unicode61"
);
CREATE TRIGGER docs_ai AFTER INSERT ON docs BEGIN
    INSERT INTO docs_fts(rowid, name, title, module, summary, content)
    VALUES (new.id, new.name, new.title, new.module, new.summary, new.content);
END;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
