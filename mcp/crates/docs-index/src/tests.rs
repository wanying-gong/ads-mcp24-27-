use super::*;

fn docs() -> Vec<FixtureDoc<'static>> {
    vec![
            FixtureDoc {
                kind: "member", name: "keysight.ads.de.Workspace", module: "keysight.ads.de",
                role: "class", category: "", signature: Some("class Workspace(path)"),
                summary: "An ADS Workspace for organizing your design work.",
                content: "Workspace\n\nAn ADS Workspace for organizing your design work.\n",
            },
            FixtureDoc {
                kind: "member", name: "keysight.ads.de.Workspace.writable_library_names",
                module: "keysight.ads.de", role: "property", category: "", signature: Some("property writable_library_names: set[str]"),
                summary: "Names of the libraries that are writable.",
                content: "writable_library_names\n\nNames of the libraries that are writable.\n",
            },
            FixtureDoc {
                kind: "member", name: "keysight.ads.de.db_uu.Design.add_instance",
                module: "keysight.ads.de.db_uu", role: "method", category: "",
                signature: Some("add_instance(cellview_ref, x, y) -> Instance"),
                summary: "Add an instance of a cellview into this design.",
                content: "Add an instance of a cellview into this design.\n",
            },
            // The module page: what makes get_docs("api/<module>") a Module payload.
            FixtureDoc {
                kind: "page", name: "keysight.ads.de", module: "keysight.ads.de", role: "page", category: "",
                signature: None, summary: "ADS provides a Python environment integrated with the Design Environment.",
                content: "# Design Environment\n\nADS provides a Python environment.\n",
            },
            // Guide and example pages: what the index lists under guides / examples.
            FixtureDoc {
                kind: "page", name: "pydocs/howto/open-a-workspace", module: "", role: "page",
                category: "pydocs/howto", signature: None, summary: "How to open a workspace and read its libraries.",
                content: "# Open a workspace\n\nUse de.open_workspace().\n",
            },
            FixtureDoc {
                kind: "page", name: "pypde/examples/design_creation/ex_create_schematic", module: "", role: "page",
                category: "pypde/examples/design_creation", signature: None, summary: "Create a schematic and add instances.",
                content: "# Create a schematic\n\nde = import keysight.ads.de as de\nwrk.create_schematic('top')\nkeysight.ads.de.db_uu.create_schematic\n",
            },
            // Authored guides (role='guide'): served with stock's `{title, kind:"guide",
            // content}` shape and advertised by the index.
            FixtureDoc {
                kind: "page", name: "getting-started/execution-modes", module: "", role: "guide",
                category: "getting-started", signature: None,
                summary: "The two ways code runs here, and what each needs.",
                content: "# Execution Modes\n\nAttached vs headless.\n",
            },
            FixtureDoc {
                kind: "page", name: "design/design-builder", module: "", role: "guide",
                category: "design", signature: None,
                summary: "Building designs by connectivity rather than coordinates.",
                content: "# DesignBuilder\n\nBuild by connectivity.\n",
            },
            // A guide page with no members under it → plain Page payload.
            FixtureDoc {
                kind: "page", name: "pypde/docs/reference/de/concepts/workspace", module: "", role: "page",
                category: "pydocs/concepts", signature: None, summary: "How workspaces, libraries and designs fit together.",
                content: "# Workspace concepts\n\nA workspace holds libraries.\n",
            },
        ]
}

fn fixture(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("docs-index-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    create_corpus(
        &dir,
        &docs(),
        &[
            ("ads_version", "999.test"),
            ("ads_product", "ADS Test"),
            ("n_members", "3"),
            ("n_pages", "2"),
        ],
    )
    .expect("fixture corpus");
    dir
}

#[test]
fn sha1_matches_hashlib_for_the_names_we_write() {
    // The builder names page files by sha1 of the text; a wrong digest here would
    // silently make every page "missing on disk".
    assert_eq!(sha1_hex(""), "da39a3ee5e6b4b0d3255bfef95601890afd80709");
    assert_eq!(
        sha1_hex("hello"),
        "aaf4c61ddcc5e8a2dabede0f3b482cd9aea9434d"
    );
    assert_eq!(
        sha1_hex("Add an instance of a"),
        "f45aec321aeb7c68d3c00841906d0bc4a2e82973"
    );
}

#[test]
fn fts_expression_requires_all_tokens_and_adds_prefixes() {
    assert_eq!(fts_expression(""), "");
    assert_eq!(fts_expression("  !! "), "");
    let e = fts_expression("workspace writable");
    assert!(e.contains("\"workspace\" AND \"writable\""), "{e}");
    assert!(e.contains("\"workspace\"*"), "{e}");
}

#[test]
fn doc_path_uses_the_stock_dialect() {
    // Search paths carry the `docs:` prefix (stock does; index paths don't), and
    // `get_docs` accepts both.
    assert_eq!(
        doc_path("member", "keysight.ads.de", "keysight.ads.de.Workspace"),
        "docs:api/keysight.ads.de/Workspace"
    );
    assert_eq!(
        doc_path(
            "member",
            "keysight.ads.de.db_uu",
            "keysight.ads.de.db_uu.Design.add_instance"
        ),
        "docs:api/keysight.ads.de.db_uu/Design.add_instance"
    );
    assert_eq!(
        doc_path(
            "page",
            "",
            "pypde/docs/reference/de/concepts/workspace.html"
        ),
        "docs:pypde/docs/reference/de/concepts/workspace"
    );
}

#[test]
fn a_guide_row_is_served_with_stocks_guide_shape() {
    // Measured against ads-mcp 0.7.0: `get_docs("docs:getting-started/execution-modes")`
    // returns exactly {title, kind:"guide", content}. Not "page" — the kind is how a
    // client knows it is prose rather than an API listing.
    let dir = fixture("guideshape");
    let index = DocsIndex::open(&dir).unwrap();
    let doc = index.get("docs:getting-started/execution-modes").unwrap();
    let Some(Doc::Guide { title, content }) = &doc else {
        panic!("expected a Guide payload, got {doc:?}");
    };
    // The fixture builder derives `title` from the row name; the real corpus takes it
    // from the page's `# ` heading (tools/build_docs_corpus.py). Asserting the content
    // and the shape is what this test is actually about.
    assert_eq!(title, "getting-started/execution-modes");
    assert!(content.contains("Attached vs headless"));
    let v = serde_json::to_value(&doc).unwrap();
    let mut keys: Vec<String> = v.as_object().unwrap().keys().cloned().collect();
    keys.sort();
    assert_eq!(keys, vec!["content", "kind", "title"]);
    assert_eq!(v["kind"], "guide");
}

#[test]
fn the_index_advertises_the_guides_we_ship() {
    // Stock's own top-level index has `guides: []` in 2027 *even though the guide pages
    // exist* (measured) — so a client that only follows the index can never find them.
    // Ours must list them; that is the difference between "reachable" and "only
    // reachable if you already know the exact path".
    let dir = fixture("guideindex");
    let index = DocsIndex::open(&dir).unwrap();
    let v = serde_json::to_value(index.get("").unwrap().unwrap()).unwrap();
    let paths: Vec<String> = v["guides"]
        .as_array()
        .unwrap()
        .iter()
        .map(|g| g["path"].as_str().unwrap_or_default().to_string())
        .collect();
    for want in ["getting-started/execution-modes", "design/design-builder"] {
        assert!(
            paths.contains(&want.to_string()),
            "index must list {want}: {paths:?}"
        );
    }
}

#[test]
fn guide_categories_match_case_sensitively() {
    // `category LIKE 'design%'` is case-insensitive in SQLite, so the prefix for our
    // authored `design` guides also swallowed `DesignCloud/...` (measured: 27 wrong rows
    // per corpus). A sibling like `designer` must not leak in through the `…/` arm either.
    let dir = rank_fixture(
        "guidecase",
        &[
            FixtureDoc {
                kind: "page",
                name: "design/workspace",
                module: "",
                role: "guide",
                category: "design",
                signature: None,
                summary: "Workspaces and libraries.",
                content: "Workspaces and libraries.",
            },
            FixtureDoc {
                kind: "page",
                name: "DesignCloud/howto/job.html",
                module: "",
                role: "page",
                category: "DesignCloud/howto",
                signature: None,
                summary: "Manage Design Cloud jobs.",
                content: "Manage Design Cloud jobs.",
            },
            FixtureDoc {
                kind: "page",
                name: "designer/overview.html",
                module: "",
                role: "page",
                category: "designer",
                signature: None,
                summary: "The designer tool.",
                content: "The designer tool.",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let v = serde_json::to_value(index.get("").unwrap().unwrap()).unwrap();
    let paths: Vec<String> = v["guides"]
        .as_array()
        .unwrap()
        .iter()
        .map(|g| g["path"].as_str().unwrap_or_default().to_string())
        .collect();
    assert_eq!(
        paths,
        vec!["design/workspace".to_string()],
        "only our `design` category may be advertised as a guide"
    );
}

#[test]
fn prose_kinds_follow_the_official_vocabulary() {
    // Measured against the official corpus: 25 `guide`, 3 `skill`, 41 `example` pages.
    // `kind` is part of the shape a client sees, so answering `page` for all three is a
    // divergence the coverage gate counts as a failure.
    let dir = rank_fixture(
        "prose-kinds",
        &[
            FixtureDoc {
                kind: "page",
                name: "examples/workspace/ex_workspace",
                module: "",
                role: "page", // sphinx-sourced: the kind must come from the path
                category: "examples/workspace",
                signature: None,
                summary: "Workspace walkthrough.",
                content: "Walkthrough.",
            },
            FixtureDoc {
                kind: "page",
                name: "skills/open-workspace",
                module: "",
                role: "skill",
                category: "skills",
                signature: None,
                summary: "Open a workspace.",
                content: "Steps.",
            },
            FixtureDoc {
                kind: "page",
                name: "technology/layers",
                module: "",
                role: "page",
                category: "technology",
                signature: None,
                summary: "Layers and layer tables.",
                content: "Layers.",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    for (path, want) in [
        ("examples/workspace/ex_workspace", "example"),
        ("skills/open-workspace", "skill"),
        ("technology/layers", "guide"),
    ] {
        let v = serde_json::to_value(index.get(path).unwrap().unwrap()).unwrap();
        assert_eq!(v["kind"], want, "{path} must report the official kind");
        assert!(
            v.get("content").is_some(),
            "{path}: prose kinds always carry content"
        );
    }
}

#[test]
fn a_category_root_lists_its_own_pages_instead_of_404ing() {
    // The official corpus cannot be crawled to its categories (their bodies contain no
    // links). We make the opposite choice: a root we advertise must list what we
    // actually serve under it.
    let dir = rank_fixture(
        "category-page",
        &[
            FixtureDoc {
                kind: "page",
                name: "troubleshooting/workspace-errors",
                module: "",
                role: "guide",
                category: "troubleshooting",
                signature: None,
                summary: "Workspace problems and fixes.",
                content: "Fixes.",
            },
            FixtureDoc {
                kind: "page",
                name: "DesignCloud/howto/job",
                module: "",
                role: "page",
                category: "DesignCloud/howto",
                signature: None,
                summary: "Design Cloud jobs.",
                content: "Jobs.",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let v = serde_json::to_value(index.get("troubleshooting").unwrap().unwrap()).unwrap();
    assert_eq!(v["kind"], "category");
    let content = v["content"].as_str().unwrap();
    assert!(
        content.contains("docs:troubleshooting/workspace-errors"),
        "the category page must list the page it owns: {content}"
    );
    assert!(
        !content.contains("DesignCloud"),
        "category matching is case-sensitive and must not swallow DesignCloud"
    );
}

#[test]
fn a_category_root_never_resolves_to_an_unrelated_member() {
    // The suffix fallback resolves a bare word to *some* member whose tail matches. For a
    // path that is a category in the official vocabulary that is worse than a 404: it
    // answers with unrelated API text and reports success. `design` used to come back as
    // a member page for exactly this reason.
    let dir = rank_fixture(
        "category-vs-member",
        &[FixtureDoc {
            kind: "member",
            name: "keysight.ads.de.Design",
            module: "keysight.ads.de",
            role: "class",
            category: "pypde/de",
            signature: Some("class Design"),
            summary: "A design.",
            content: "A design.",
        }],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let v = serde_json::to_value(index.get("design").unwrap().unwrap()).unwrap();
    assert_eq!(
        v["kind"], "category",
        "a category root must not be answered by an unrelated member"
    );
}

#[test]
fn index_is_an_alias_of_the_top_level() {
    let dir = rank_fixture(
        "index-alias",
        &[FixtureDoc {
            kind: "member",
            name: "keysight.ads.de.Workspace",
            module: "keysight.ads.de",
            role: "class",
            category: "pypde/de",
            signature: Some("class Workspace"),
            summary: "A workspace.",
            content: "A workspace.",
        }],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let top = serde_json::to_value(index.get("").unwrap().unwrap()).unwrap();
    let alias = serde_json::to_value(index.get("index").unwrap().unwrap()).unwrap();
    assert_eq!(
        top, alias,
        "stock answers get_docs('index') like get_docs('')"
    );
}

#[test]
fn an_official_path_reaches_a_row_stored_under_its_sphinx_tree_prefix() {
    // Measured against the official corpus: `examples/rfpro/ex_create_rfpro_view` and
    // `design/connectivity` are pages there, while our builder keeps the sphinx tree in the
    // row name (`emtools/examples/….html`, `pydocs/concepts/connectivity.html`). A build
    // artefact must not decide whether a page is reachable — 99 official paths were 404ing
    // for no other reason.
    let dir = rank_fixture(
        "tree-alias",
        &[
            FixtureDoc {
                kind: "page",
                name: "emtools/examples/rfpro/ex_create_rfpro_view",
                module: "",
                role: "page",
                category: "emtools/examples/rfpro",
                signature: None,
                summary: "Create an RFPro view.",
                content: "Step by step.",
            },
            FixtureDoc {
                kind: "page",
                name: "pydocs/concepts/connectivity",
                module: "",
                role: "page",
                category: "pydocs/concepts",
                signature: None,
                summary: "Connectivity concepts.",
                content: "Nets and nodes.",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let example = serde_json::to_value(
        index
            .get("examples/rfpro/ex_create_rfpro_view")
            .unwrap()
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        example["kind"], "example",
        "official examples/** is kind:example"
    );
    assert_eq!(example["content"], "Step by step.");
    // `design/connectivity` needs the leaf rule: the official page lives in `concepts/`, not
    // in a `design/` directory, so no suffix of the official path reaches it.
    let guide = serde_json::to_value(index.get("design/connectivity").unwrap().unwrap()).unwrap();
    assert_eq!(
        guide["kind"], "guide",
        "official prose roots are kind:guide"
    );
    assert_eq!(guide["content"], "Nets and nodes.");
}

#[test]
fn the_tree_alias_only_matches_whole_directories() {
    // The alias is `*/<path>`, so the wildcard has to land on a directory boundary: letting
    // `les/rfpro/x` reach `emtools/examples/rfpro/x.html` would answer a typo with somebody
    // else's page. GLOB metacharacters are refused outright — a pattern we did not write is a
    // match we cannot reason about.
    let dir = rank_fixture(
        "tree-boundary",
        &[FixtureDoc {
            kind: "page",
            name: "emtools/examples/rfpro/ex_create_rfpro_view",
            module: "",
            role: "page",
            category: "emtools/examples/rfpro",
            signature: None,
            summary: "Create an RFPro view.",
            content: "Step by step.",
        }],
    );
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index
        .get("examples/rfpro/ex_create_rfpro_view")
        .unwrap()
        .is_some());
    assert!(index
        .get("les/rfpro/ex_create_rfpro_view")
        .unwrap()
        .is_none());
    assert!(index
        .get("examples/rfpro/ex_create_rfpro_")
        .unwrap()
        .is_none());
    assert!(index
        .get("examples/*/ex_create_rfpro_view")
        .unwrap()
        .is_none());
}

#[test]
fn an_ambiguous_leaf_is_a_404_and_not_a_guess() {
    // The leaf rule exists because Keysight regrouped the prose trees. It is only safe while
    // the leaf is unique: two candidate pages means we cannot know which one was meant.
    let prose = |name: &'static str| FixtureDoc {
        kind: "page",
        name,
        module: "",
        role: "page",
        category: "pydocs/concepts",
        signature: None,
        summary: "Prose.",
        content: "Prose.",
    };
    let dir = rank_fixture(
        "ambiguous-leaf",
        &[prose("pydocs/concepts/geometry"), prose("emtools/geometry")],
    );
    let index = DocsIndex::open(&dir).unwrap();
    assert!(
        index.get("design/geometry").unwrap().is_none(),
        "two pages share the leaf: answering either one would be inventing a mapping"
    );
}

#[test]
fn a_category_root_outranks_every_fuzzy_match() {
    // The fuzzy stages must not eat a root: a page named `…/design` would otherwise answer
    // `get_docs("design")` as a guide, where the official corpus serves a category listing
    // (the coverage test compares `kind`).
    let dir = rank_fixture(
        "root-first",
        &[FixtureDoc {
            kind: "page",
            name: "pydocs/design",
            module: "",
            role: "page",
            category: "pydocs",
            signature: None,
            summary: "A page that happens to be called design.",
            content: "Prose.",
        }],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let got = serde_json::to_value(index.get("design").unwrap().unwrap()).unwrap();
    assert_eq!(
        got["kind"], "category",
        "a root is a listing, not some page called design"
    );
}

#[test]
fn a_prose_path_is_never_answered_with_an_api_member() {
    // Measured: `design/instances` is a guide officially, and our suffix fallback was handing
    // back the member `….db.instances` — an API listing wearing a guide's hat, which the
    // coverage gate caught as kind=None.
    let dir = rank_fixture(
        "prose-not-member",
        &[FixtureDoc {
            kind: "member",
            name: "keysight.ads.de.db.instances",
            module: "keysight.ads.de.db",
            role: "method",
            category: "pypde/de",
            signature: Some("instances()"),
            summary: "The instances of a design.",
            content: "instances()",
        }],
    );
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index.get("design/instances").unwrap().is_none());
    // The member itself is still reachable through the API root, of course.
    assert!(index
        .get("api/keysight.ads.de.db/instances")
        .unwrap()
        .is_some());
}

fn row(
    kind: &'static str,
    name: &'static str,
    module: &'static str,
    role: &'static str,
    content: &'static str,
) -> FixtureDoc<'static> {
    FixtureDoc {
        kind,
        name,
        module,
        role,
        category: "pypde/de",
        signature: None,
        summary: "A measured summary.",
        content,
    }
}

/// The builder records which qualified members a section lists; fixtures set it the same way,
/// because the catch-all pages are only honest if that claim is exact rather than re-derived.
fn set_members(dir: &Path, section: &str, members: &[&str]) {
    let conn = rusqlite::Connection::open(dir.join("index.db"))
        .unwrap_or_else(|e| panic!("open fixture {section}: {e}"));
    // The title is corrected here too: `create_corpus` derives it mechanically from the row's
    // name (`api/demo.api/Classes` → "api/Classes"), and a section page's title is exactly what
    // the catch-all's "Sections of this module" line turns into a link — so an uncorrected
    // fixture would fail the dead-link check for a reason the real builder does not have.
    let title = section.rsplit('/').next().unwrap_or(section).to_string();
    conn.execute(
        "UPDATE docs SET members = ?1, title = ?2 WHERE name = ?3",
        rusqlite::params![serde_json::to_string(members).unwrap(), title, section],
    )
    .unwrap_or_else(|e| panic!("set members on {section}: {e}"));
}

/// Every `docs:` path a generated page advertises must resolve — a listing that links to pages
/// it cannot serve is invalid, even when the page is generated.
fn assert_no_dead_links(index: &DocsIndex, body: &str) {
    let mut checked = 0usize;
    for (start, _) in body.match_indices("`docs:").map(|(i, t)| (i + t.len(), t)) {
        let rest = &body[start..];
        let Some(end) = rest.find('`') else { continue };
        let path = &rest[..end];
        assert!(
            index.get(path).unwrap().is_some(),
            "generated page advertises a path it cannot serve: {path}"
        );
        checked += 1;
    }
    assert!(
        checked > 0,
        "the page advertised no docs: links at all — the check tested nothing"
    );
}

fn catch_all(index: &DocsIndex, path: &str) -> String {
    match index.get(path).unwrap() {
        Some(Doc::CategoryPage { content, .. }) => content,
        other => panic!("{path} should be a category page, got {other:?}"),
    }
}

fn demo_docs() -> Vec<FixtureDoc<'static>> {
    vec![
        row(
            "category",
            "api/demo.api/Classes",
            "demo.api",
            "category",
            "# Classes\n\n- Widget",
        ),
        row(
            "member",
            "demo.api.Widget",
            "demo.api",
            "class",
            "class Widget",
        ),
        row(
            "member",
            "demo.api.Widget.rename",
            "demo.api",
            "method",
            "rename()",
        ),
        row(
            "member",
            "demo.api.Widget.color",
            "demo.api",
            "property",
            "color",
        ),
        row(
            "member",
            "demo.api.make_widget",
            "demo.api",
            "function",
            "make_widget()",
        ),
        row(
            "member",
            "demo.api.Orphan",
            "demo.api",
            "class",
            "class Orphan",
        ),
        row(
            "member",
            "demo.api.Orphan.size",
            "demo.api",
            "attribute",
            "size",
        ),
    ]
}

#[test]
fn the_api_catch_all_lists_what_the_module_itself_defines() {
    let dir = rank_fixture("catchall-api", &demo_docs());
    set_members(
        &dir,
        "api/demo.api/Classes",
        &["demo.api.Widget", "demo.api.Widget.rename"],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let body = catch_all(&index, "api/demo.api/API");
    // The module's own names, whether or not a section also lists them.
    assert!(body.contains("`docs:api/demo.api/Widget`"), "{body}");
    assert!(body.contains("`docs:api/demo.api/make_widget`"), "{body}");
    assert!(body.contains("`docs:api/demo.api/Orphan`"), "{body}");
    // …and not the members that live inside a class: those belong to the Other page.
    assert!(!body.contains("rename"), "{body}");
    assert_no_dead_links(&index, &body);
}

#[test]
fn the_other_catch_all_skips_what_a_section_already_claims() {
    let dir = rank_fixture("catchall-other", &demo_docs());
    set_members(
        &dir,
        "api/demo.api/Classes",
        &[
            "demo.api.Widget",
            "demo.api.Widget.rename",
            "demo.api.Orphan",
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let body = catch_all(&index, "api/demo.api/Other");
    // `rename` is listed by the Classes section, so it must not reappear here; `color` and
    // `size` are claimed by nobody and have to show up.
    assert!(!body.contains("`rename`"), "{body}");
    assert!(body.contains("`color`"), "{body}");
    assert!(body.contains("`size`"), "{body}");
    // Owners are linked; nested members are shown as code, because a nested constant has no page
    // of its own and linking one would advertise a dead path.
    assert!(body.contains("### `docs:api/demo.api/Widget`"), "{body}");
    assert!(!body.contains("`docs:api/demo.api/Widget.color`"), "{body}");
    assert_no_dead_links(&index, &body);
}

#[test]
fn a_catch_all_with_nothing_to_list_is_an_honest_404() {
    // Every nested member claimed, so `Other` has nothing left to say: an empty page would be a
    // page that promises nothing, which is exactly the shape the section rule refuses to publish.
    let dir = rank_fixture(
        "catchall-empty",
        &[
            row(
                "category",
                "api/demo.api/Classes",
                "demo.api",
                "category",
                "# Classes",
            ),
            row(
                "member",
                "demo.api.Widget",
                "demo.api",
                "class",
                "class Widget",
            ),
            row(
                "member",
                "demo.api.Widget.rename",
                "demo.api",
                "method",
                "rename()",
            ),
        ],
    );
    set_members(&dir, "api/demo.api/Classes", &["demo.api.Widget.rename"]);
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index.get("api/demo.api/Other").unwrap().is_none());
    // A module with no members at all gets no catch-all either.
    assert!(index.get("api/demo.nope/API").unwrap().is_none());
    // While the module's own names are still fine.
    assert!(index.get("api/demo.api/API").unwrap().is_some());
}

#[test]
fn a_catch_all_names_where_its_group_names_came_from() {
    // Policy: body text is ours; a source may be cited when it came from ordinary reading. The
    // two group names were observed through the official `get_docs` interface, so the page says
    // so — and says the listing itself is computed, not transcribed.
    let dir = rank_fixture("catchall-prov", &demo_docs());
    set_members(&dir, "api/demo.api/Classes", &["demo.api.Widget"]);
    let index = DocsIndex::open(&dir).unwrap();
    for path in ["api/demo.api/API", "api/demo.api/Other"] {
        let body = catch_all(&index, path);
        assert!(body.contains("get_docs"), "{path}: {body}");
        assert!(body.contains("our own corpus rows"), "{path}: {body}");
    }
}

#[test]
fn a_section_page_reads_as_a_category_page() {
    // The builder synthesises `api/<module>/<Section>` listings from sphinx headings; they must
    // arrive in the official vocabulary, not as a guide or a module.
    let dir = rank_fixture(
        "section-kind",
        &[row(
            "category",
            "api/keysight.ads.de.db/Teardrops",
            "keysight.ads.de.db",
            "category",
            "# Teardrops\n\n- `docs:api/keysight.ads.de.db/add_teardrop`",
        )],
    );
    let index = DocsIndex::open(&dir).unwrap();
    match index
        .get("api/keysight.ads.de.db/Teardrops")
        .unwrap()
        .unwrap()
    {
        Doc::CategoryPage { content, .. } => {
            assert!(content.contains("add_teardrop"), "{content}");
        }
        other => panic!("a section page must read as kind=category, got {other:?}"),
    }
}

#[test]
fn a_module_with_only_sections_still_has_a_module_page() {
    // Measured: the official corpus publishes `api/keysight.ads.de.experimental.lpp` while its
    // members are documented under the private `…experimental._lpp`. No member carries the
    // public module name, so the page has to be assembled from our section rows.
    let dir = rank_fixture(
        "section-module",
        &[
            row(
                "category",
                "api/keysight.ads.de.experimental.lpp/Layer/Purpose Pairs",
                "keysight.ads.de.experimental.lpp",
                "category",
                "- LppDb",
            ),
            row(
                "category",
                "api/keysight.ads.de.experimental.lpp/Classes",
                "keysight.ads.de.experimental.lpp",
                "category",
                "- LppDb",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    match index
        .get("api/keysight.ads.de.experimental.lpp")
        .unwrap()
        .unwrap()
    {
        Doc::Module {
            module, content, ..
        } => {
            assert_eq!(module, "keysight.ads.de.experimental.lpp");
            assert!(content.contains("Layer/Purpose Pairs"), "{content}");
        }
        other => {
            panic!("a module known only through its sections must still be a module, got {other:?}")
        }
    }
}

#[test]
fn a_member_under_a_private_submodule_answers_its_public_module_path() {
    // Measured: stock answers `api/keysight.ads.de/NS`, and our row for it is
    // `keysight.ads.de._pde.NS`. The generic suffix stage cannot do this — its 3-character
    // floor rejects `NS`, and that floor exists for a good reason.
    let dir = rank_fixture(
        "private-leaf",
        &[row(
            "member",
            "keysight.ads.de._pde.NS",
            "keysight.ads.de._pde",
            "class",
            "class NS\n\nLayer/purpose pair namespace.",
        )],
    );
    let index = DocsIndex::open(&dir).unwrap();
    match index.get("api/keysight.ads.de/NS").unwrap().unwrap() {
        Doc::Member { title, .. } => assert_eq!(title, "keysight.ads.de._pde.NS"),
        other => {
            panic!("a short private leaf must still resolve inside its module, got {other:?}")
        }
    }
}

#[test]
fn an_ambiguous_private_leaf_is_an_honest_404() {
    // Two submodules each documenting a member of that name: we do not know which one the
    // client meant, so the answer is the 404 rather than the alphabetically first guess.
    let dir = rank_fixture(
        "private-leaf-ambiguous",
        &[
            row(
                "member",
                "keysight.ads.de._a.NS",
                "keysight.ads.de._a",
                "class",
                "class NS",
            ),
            row(
                "member",
                "keysight.ads.de._b.NS",
                "keysight.ads.de._b",
                "class",
                "class NS",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index.get("api/keysight.ads.de/NS").unwrap().is_none());
}

#[test]
fn a_module_page_never_answers_for_a_member_it_does_not_have() {
    // The negative control for a resolution rule that was removed. `name_candidates()` used to
    // append the module itself as a candidate for `api/<module>/<member>`, so 11 official
    // section paths were counted as "served" while the module page answered them — a wrong
    // answer that the coverage gate could not see, because the official kind for those pages is
    // absent and shape checks only run where stock publishes a kind.
    let dir = rank_fixture(
        "no-module-shadowing",
        &[
            // The old builder also inserted a row *named after the module* (its sphinx page). Without
            // it the deleted candidate has nothing to hit, and this test passes for the wrong reason
            // — which is exactly how the 11 false "served" pages stayed invisible for so long.
            row(
                "page",
                "keysight.ads.dds.app",
                "",
                "page",
                "Data Display GUI scripting.",
            ),
            row(
                "member",
                "keysight.ads.dds.app.Application",
                "keysight.ads.dds.app",
                "class",
                "class Application",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index
        .get("api/keysight.ads.dds.app/Classes")
        .unwrap()
        .is_none());
    assert!(index
        .get("api/keysight.ads.dds.app/NoSuchThing")
        .unwrap()
        .is_none());
    // The real member of the module is unaffected.
    assert!(index
        .get("api/keysight.ads.dds.app/Application")
        .unwrap()
        .is_some());
}

#[test]
fn the_official_root_decides_the_prose_kind() {
    // Measured vocabulary of the official corpus: `examples/**` is `kind:"example"`,
    // `skills/**` is `kind:"skill"`, and every other prose root is `kind:"guide"`. Our builder
    // records all of them as plain `page` rows, so the requested root — not the row — carries
    // the official shape back.
    let prose = |name: &'static str| FixtureDoc {
        kind: "page",
        name,
        module: "",
        role: "page",
        category: "pypde/docs",
        signature: None,
        summary: "Prose.",
        content: "Prose.",
    };
    let docs = [
        prose("pypde/docs/skills/open-workspace"),
        prose("pypde/docs/design/create-design"),
        prose("pypde/docs/getting-started/first-script"),
        prose("pypde/docs/technology/layers"),
        prose("pypde/docs/simulation/run"),
        prose("pypde/docs/troubleshooting/import-errors"),
    ];
    let dir = rank_fixture("prose-kind", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for (path, kind) in [
        ("skills/open-workspace", "skill"),
        ("design/create-design", "guide"),
        ("getting-started/first-script", "guide"),
        ("technology/layers", "guide"),
        ("simulation/run", "guide"),
        ("troubleshooting/import-errors", "guide"),
    ] {
        let got = serde_json::to_value(index.get(path).unwrap().unwrap()).unwrap();
        assert_eq!(got["kind"], kind, "{path} must carry the official kind");
    }
}

#[test]
fn the_index_never_advertises_a_page_it_cannot_serve() {
    // The index is a promise. Sphinx page rows keep the `.html` suffix in `name` while
    // the index advertised the clean path, so 27 advertised guides 404ed on our own
    // server — a dead link we published ourselves.
    let dir = rank_fixture(
        "deadlinks",
        &[
            FixtureDoc {
                kind: "page",
                name: "pydocs/howto/plot.html",
                module: "",
                role: "page",
                category: "pydocs/howto",
                signature: None,
                summary: "Plotting dataset traces.",
                content: "Plotting dataset traces.",
            },
            FixtureDoc {
                kind: "page",
                name: "pypde/examples/design_creation/ex_create_schematic.html",
                module: "",
                role: "page",
                category: "pypde/examples/design_creation",
                signature: None,
                summary: "Create a schematic.",
                content: "Create a schematic.",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let v = serde_json::to_value(index.get("").unwrap().unwrap()).unwrap();
    let mut broken = Vec::new();
    for field in ["guides", "examples"] {
        for e in v[field].as_array().unwrap() {
            let path = e["path"].as_str().unwrap_or_default();
            if index.get(path).unwrap().is_none() {
                broken.push(format!("{field} -> {path}"));
            }
        }
    }
    assert!(
        broken.is_empty(),
        "advertised paths must resolve: {broken:?}"
    );
    assert!(
        !v["guides"].as_array().unwrap().is_empty()
            && !v["examples"].as_array().unwrap().is_empty(),
        "the fixture must actually populate both lists"
    );
}

#[test]
fn index_carries_the_stock_key_set_including_guides_examples_version() {
    let dir = fixture("indexkeys");
    let index = DocsIndex::open(&dir).unwrap();
    let doc = index.get("").unwrap().unwrap();
    let v = serde_json::to_value(&doc).unwrap();
    let mut keys: Vec<String> = v.as_object().unwrap().keys().cloned().collect();
    keys.sort();
    assert_eq!(
        keys,
        vec![
            "description",
            "examples",
            "guides",
            "kind",
            "modules",
            "project",
            "title",
            "version"
        ],
        "stock's get_docs(\"\") has exactly these eight keys"
    );
    assert_eq!(
        v["version"], "999.test",
        "our version stamp is honest, not stock's 0.0.0"
    );
    // Look the entry up by path: asserting on `[0]` broke the moment a second guide
    // category was added, and "which one sorts first" is not behaviour anyone depends on.
    let guide = v["guides"]
        .as_array()
        .unwrap()
        .iter()
        .find(|g| g["path"] == "pydocs/howto/open-a-workspace")
        .expect("the howto page must be listed under guides");
    assert_eq!(guide["type"], "guide");
    let ex = &v["examples"][0];
    assert_eq!(ex["type"], "example");
    assert_eq!(ex["category"], "pypde/examples/design_creation");
    assert!(
        ex["modules"]
            .as_array()
            .unwrap()
            .iter()
            .any(|m| m == "keysight.ads.de.db_uu"),
        "an example must name the modules its code touches: {ex}"
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn a_bogus_path_resolves_to_nothing_not_to_a_lookalike_member() {
    // Regression: `no/such/page` used to match keysight.ads.dds.Page through a bare
    // LIKE '%page' and was served as if it had been found.
    let dir = std::env::temp_dir().join(format!("docs-index-bogus-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    create_corpus(
        &dir,
        &[
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.dds.Page",
                module: "keysight.ads.dds",
                role: "class",
                category: "",
                signature: None,
                summary: "a dds page",
                content: "class Page\n",
            },
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.dds.Widget.page",
                module: "keysight.ads.dds",
                role: "attribute",
                category: "",
                signature: None,
                summary: "a page property",
                content: "property page: str\n",
            },
        ],
        &[("ads_version", "999.test")],
    )
    .unwrap();
    let index = DocsIndex::open(&dir).unwrap();
    assert!(
        index.get("no/such/page").unwrap().is_none(),
        "must not invent an answer"
    );
    assert!(index.get("docs:no/such/page").unwrap().is_none());
    assert!(index.get("api/other.module/page").unwrap().is_none());
    assert!(
        index.get("api/keysight.ads.dds/Page").unwrap().is_some(),
        "segment-boundary match still works"
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn index_lists_public_modules_only_but_still_resolves_private_ones() {
    // Stock's index advertises public modules only. We follow that, while keeping
    // `get_docs("api/_private")` working — a path a search result handed us must
    // never 404.
    let dir = std::env::temp_dir().join(format!("docs-index-private-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    create_corpus(
        &dir,
        &[
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.de.Public",
                module: "keysight.ads.de",
                role: "class",
                category: "",
                signature: None,
                summary: "public thing",
                content: "public thing\n",
            },
            FixtureDoc {
                kind: "member",
                name: "_pde_app.CommandClickType",
                module: "_pde_app",
                role: "class",
                category: "",
                signature: None,
                summary: "private thing",
                content: "private thing\n",
            },
        ],
        &[("ads_version", "999.test")],
    )
    .unwrap();
    let index = DocsIndex::open(&dir).unwrap();
    let Doc::Category { modules, .. } = index.get("").unwrap().unwrap() else {
        panic!("expected Category")
    };
    assert_eq!(
        modules.iter().map(|m| m.name.as_str()).collect::<Vec<_>>(),
        vec!["keysight.ads.de"]
    );
    let private = index.get("api/_pde_app").unwrap();
    assert!(
        matches!(private, Some(Doc::Module { .. })),
        "private module must still resolve: {private:?}"
    );
    assert!(
        index
            .search("CommandClickType", None, None, 5)
            .unwrap()
            .iter()
            .any(|h| h.name == "_pde_app.CommandClickType"),
        "private members must stay searchable"
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn extract_modules_finds_dotted_names_and_dedupes() {
    let text = "use keysight.ads.de and keysight.ads.de.db_uu.create_schematic, plus keysight.ads.de again; not keysight.";
    let found = extract_modules(
        text,
        &std::collections::BTreeSet::from([
            "keysight.ads.de".to_string(),
            "keysight.ads.de.db_uu".to_string(),
        ]),
    );
    assert_eq!(
        found,
        vec![
            "keysight.ads.de".to_string(),
            "keysight.ads.de.db_uu".to_string()
        ],
        "must keep real modules and drop the trailing member name: {found:?}"
    );
    assert!(extract_modules("nothing here", &std::collections::BTreeSet::new()).is_empty());
    // Unknown dotted names are dropped rather than guessed at.
    assert!(extract_modules(
        "keysight.ads.notreal",
        &std::collections::BTreeSet::from(["keysight.ads.de".to_string()])
    )
    .is_empty());
}

#[test]
fn every_module_the_index_advertises_can_be_fetched() {
    // The index is generated by grouping members, so a module can be listed without
    // having a page row of its own. Publishing a path that 404s is a bug a model
    // cannot work around, so this is the invariant that catches it.
    let dir = fixture("deadlinks");
    let index = DocsIndex::open(&dir).unwrap();
    let Doc::Category { modules, .. } = index.get("").unwrap().unwrap() else {
        panic!("expected Category")
    };
    assert!(!modules.is_empty(), "fixture should list modules");
    for entry in &modules {
        let doc = index.get(&entry.path).unwrap();
        assert!(
            doc.is_some(),
            "index advertises {} but get_docs cannot resolve it",
            entry.path
        );
        // Both spellings, because search results add the docs: prefix.
        assert!(
            index
                .get(&format!("docs:{}", entry.path))
                .unwrap()
                .is_some(),
            "docs:-prefixed {} failed",
            entry.path
        );
    }
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn search_puts_the_exact_member_name_first() {
    let dir = fixture("rank");
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("add_instance", None, None, 5).unwrap();
    assert!(!hits.is_empty(), "expected a hit for add_instance");
    assert_eq!(hits[0].name, "keysight.ads.de.db_uu.Design.add_instance");
    assert!(
        hits[0].score > 0,
        "score is higher-is-better like stock: {}",
        hits[0].score
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn search_hits_carry_the_stock_fields_and_round_trip_through_get() {
    let dir = fixture("roundtrip");
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("workspace", None, None, 10).unwrap();
    assert!(!hits.is_empty());
    for hit in &hits {
        for key in [
            "kind", "module", "category", "name", "summary", "path", "score",
        ] {
            let v = serde_json::to_value(hit).unwrap();
            assert!(v.get(key).is_some(), "hit is missing the stock field {key}");
        }
        assert!(
            hit.summary.chars().count() <= 201,
            "summary must be clipped to one line"
        );
        assert!(
            index.get(&hit.path).unwrap().is_some(),
            "path {} does not round trip",
            hit.path
        );
    }
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn kind_and_module_filters_narrow_the_result() {
    let dir = fixture("filters");
    let index = DocsIndex::open(&dir).unwrap();
    let members = index.search("workspace", Some("member"), None, 10).unwrap();
    assert!(members.iter().all(|h| h.kind == "member"));
    let pages = index.search("workspace", Some("page"), None, 10).unwrap();
    assert!(
        pages.iter().all(|h| h.kind == "page"),
        "{:?}",
        pages.iter().map(|h| &h.kind).collect::<Vec<_>>()
    );
    let db_uu = index.search("instance", None, Some("db_uu"), 10).unwrap();
    assert!(
        db_uu.iter().all(|h| h.module.contains("db_uu")),
        "{:?}",
        db_uu.iter().map(|h| &h.module).collect::<Vec<_>>()
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn get_empty_path_is_the_module_index() {
    let dir = fixture("index");
    let index = DocsIndex::open(&dir).unwrap();
    let doc = index.get("").unwrap().expect("the index always exists");
    let Doc::Category {
        title,
        project,
        modules,
        ..
    } = doc
    else {
        panic!("expected a Category payload, got {doc:?}");
    };
    assert_eq!(title, "ADS Python API Documentation");
    assert_eq!(project, "ads");
    let de = modules
        .iter()
        .find(|m| m.name == "keysight.ads.de")
        .expect("keysight.ads.de listed");
    assert_eq!(de.member_count, 2, "two members are under keysight.ads.de");
    assert_eq!(de.path, "api/keysight.ads.de");
    assert!(
        !modules.iter().any(|m| m.name.is_empty()),
        "modules with no name must not be listed"
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn get_member_is_plain_text_and_get_module_is_a_json_object() {
    let dir = fixture("shapes");
    let index = DocsIndex::open(&dir).unwrap();
    let member = index.get("api/keysight.ads.de/Workspace").unwrap().unwrap();
    let Doc::Member { title, content } = &member else {
        panic!("expected Member, got {member:?}")
    };
    assert_eq!(title, "keysight.ads.de.Workspace");
    assert!(
        content.starts_with("Workspace\n"),
        "member text is passed through as-is: {content:?}"
    );

    let module = index.get("api/keysight.ads.de").unwrap().unwrap();
    let Doc::Module {
        module: name,
        content,
        description,
        ..
    } = &module
    else {
        panic!("expected Module, got {module:?}")
    };
    assert_eq!(name, "keysight.ads.de");
    assert!(content.contains("Python environment"), "{content}");
    assert!(description.contains("Python environment"), "{description}");

    let page = index
        .get("pypde/docs/reference/de/concepts/workspace")
        .unwrap()
        .unwrap();
    assert!(
        matches!(page, Doc::Page { .. }),
        "a guide page with no members is a Page: {page:?}"
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn unknown_path_is_none_so_the_caller_can_use_the_stock_message() {
    let dir = fixture("miss");
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index.get("does/not/exist").unwrap().is_none());
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn a_missing_corpus_names_the_command_that_fixes_it() {
    let err = DocsIndex::open("/nonexistent/ads-corpus")
        .unwrap_err()
        .to_string();
    assert!(
        err.contains("build_docs_corpus.py"),
        "unhelpful error: {err}"
    );
}

#[test]
fn a_truncated_corpus_is_reported_as_corrupt_not_empty() {
    let dir = std::env::temp_dir().join(format!("docs-index-corrupt-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("index.db"), b"not a database").unwrap();
    let err = DocsIndex::open(&dir).unwrap_err().to_string();
    assert!(
        err.contains("corpus") || err.contains("sqlite"),
        "unhelpful error: {err}"
    );
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn meta_survives_the_round_trip() {
    let dir = fixture("meta");
    let index = DocsIndex::open(&dir).unwrap();
    assert_eq!(index.meta.ads_version, "999.test");
    assert_eq!(index.meta.n_members, 3);
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

// --- ranking (P2.7) ---------------------------------------------------------------
//
// These are the behaviours `tools/verify_search_ranking.py` measures against the real
// corpus, pinned down so a future refactor cannot quietly undo them.

#[test]
fn displayed_scores_preserve_public_api_priority_over_private_name_matches() {
    let dir = rank_fixture(
        "priority-score",
        &[
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.de.Workspace.open",
                module: "keysight.ads.de",
                role: "method",
                category: "",
                signature: None,
                summary: "Open the workspace",
                content: "Open the workspace",
            },
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.de.Workspace.is_open",
                module: "keysight.ads.de",
                role: "property",
                category: "",
                signature: None,
                summary: "Whether the workspace is open.",
                content: "Whether the workspace is open.",
            },
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.de._private.open_workspace",
                module: "keysight.ads.de._private",
                role: "function",
                category: "",
                signature: None,
                summary: "Internal workspace opener",
                content: "Internal workspace opener",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("open workspace", None, None, 25).unwrap();
    assert_eq!(hits.len(), 2);
    assert!(hits.iter().all(|hit| !is_private(&hit.name)));
    let internal = index
        .search("keysight.ads.de._private.open_workspace", None, None, 25)
        .unwrap();
    assert_eq!(internal[0].name, "keysight.ads.de._private.open_workspace");
    assert_eq!(hits[0].name, "keysight.ads.de.Workspace.open");
    assert!(
        hits[0].score >= hits[1].score,
        "scores contradict API priority: {hits:?}"
    );
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

fn rank_fixture(tag: &str, docs: &[FixtureDoc<'_>]) -> PathBuf {
    // Unique per call: the suite runs tests in parallel and `create_corpus` clears its
    // target directory, so two fixtures sharing a name would delete each other.
    let unique = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos())
        .unwrap_or(0);
    let dir =
        std::env::temp_dir().join(format!("docs-index-{tag}-{}-{unique}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    create_corpus(&dir, docs, &[("ads_version", "999.test")])
        .unwrap_or_else(|e| panic!("rank fixture {tag}: {e}"));
    dir
}

#[test]
fn a_private_twin_cannot_crowd_out_the_public_class() {
    // Real corpus shape: every public class also has a row under a `_private` module.
    // Measured before the fix: the private one won "mesh".
    let dir = rank_fixture(
        "private",
        &[
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.de.db_uu.MomentumMesh",
                module: "keysight.ads.de.db_uu",
                role: "class",
                category: "",
                signature: Some("class MomentumMesh"),
                summary: "The mesh of a Momentum simulation.",
                content: "The mesh of a Momentum simulation. Mesh control for EM.",
            },
            FixtureDoc {
                kind: "member",
                name: "keysight.ads.de.db_uu._db_x.MomentumMesh",
                module: "keysight.ads.de.db_uu",
                role: "class",
                category: "",
                signature: Some("class MomentumMesh"),
                summary: "The mesh of a Momentum simulation.",
                content: "The mesh of a Momentum simulation. Mesh control for EM.",
            },
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("mesh", None, None, 5).unwrap();
    assert_eq!(
        hits.first().map(|h| h.name.as_str()),
        Some("keysight.ads.de.db_uu.MomentumMesh"),
        "the public class must beat its private twin: {:?}",
        hits.iter().map(|h| &h.name).collect::<Vec<_>>()
    );
    // …but asking for the private name by name still finds it: we rank honestly, not
    // by hiding rows.
    let exact = index
        .search("keysight.ads.de.db_uu._db_x.MomentumMesh", None, None, 3)
        .unwrap();
    assert_eq!(
        exact.first().map(|h| h.name.as_str()),
        Some("keysight.ads.de.db_uu._db_x.MomentumMesh"),
        "an exact query must not be suppressed by the private penalty"
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn hits_are_diversified_by_leaf_name() {
    // Ten hits should cover ten distinct things, not one property on ten classes
    // (measured: three `*.platform.*.workspace` rows pushed the DE Workspace family out
    // of the top five for "workspace").
    let mut docs = Vec::new();
    for class in [
        "Platform",
        "AsyncPlatform",
        "PlatformConfig",
        "Orchestrator",
    ] {
        docs.push(FixtureDoc {
            kind: "member",
            name: Box::leak(
                format!("keysight.edatoolbox.ipc.core.platform.{class}.workspace").into_boxed_str(),
            ),
            module: "keysight.edatoolbox.ipc.core.platform",
            role: "property",
            category: "",
            signature: None,
            summary: "The workspace this platform binds.",
            content: "The workspace this platform binds.",
        });
    }
    docs.push(FixtureDoc {
        kind: "member",
        name: "keysight.ads.de.Workspace",
        module: "keysight.ads.de",
        role: "class",
        category: "",
        signature: Some("class Workspace(path)"),
        summary: "An ADS Workspace for organizing your design work.",
        content: "An ADS Workspace for organizing your design work, libraries and designs.",
    });
    let dir = rank_fixture("diversify", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("workspace", None, None, 10).unwrap();
    let same_leaf = hits
        .iter()
        .filter(|h| h.name.ends_with(".workspace"))
        .count();
    assert!(
        same_leaf <= MAX_LEAF_REPEATS,
        "at most {MAX_LEAF_REPEATS} hits may share the leaf `workspace`, got {same_leaf}: {:?}",
        hits.iter().map(|h| &h.name).collect::<Vec<_>>()
    );
    assert!(
        hits.iter().any(|h| h.name == "keysight.ads.de.Workspace"),
        "the class must survive the crowding: {:?}",
        hits.iter().map(|h| &h.name).collect::<Vec<_>>()
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn the_rare_word_beats_the_common_one() {
    // "file" is everywhere and lives in the name column (weight 10); "technology" is the
    // word that actually identifies the answer. Without the IDF key, `Picture.file` won.
    //
    // The filler rows matter: IDF only separates the two when the corpus really says
    // "file is common". In a two-row fixture both words have df = 1 and no weighting can
    // tell them apart — that is the mechanism, not an implementation detail.
    let mut docs = vec![
        FixtureDoc {
            kind: "member",
            name: "keysight.ads.de.tech.Tech",
            module: "keysight.ads.de.tech",
            role: "class",
            category: "",
            signature: Some("class Tech"),
            summary: "Technology database for a library.",
            content: "Technology database for a library.",
        },
        FixtureDoc {
            kind: "member",
            name: "keysight.ads.dds.Picture.file",
            module: "keysight.ads.dds",
            role: "property",
            category: "",
            signature: None,
            summary: "The file backing this picture.",
            content: "The file backing this picture.",
        },
    ];
    for n in 0..12 {
        docs.push(FixtureDoc {
            kind: "member",
            name: Box::leak(format!("keysight.ads.dds.DdsThing{n}.export_file").into_boxed_str()),
            module: "keysight.ads.dds",
            role: "method",
            category: "",
            signature: None,
            summary: "Export this object to a file.",
            content: "Export this object to a file on disk.",
        });
    }
    let dir = rank_fixture("idf", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("Technology file", None, None, 5).unwrap();
    assert_eq!(
        hits.first().map(|h| h.name.as_str()),
        Some("keysight.ads.de.tech.Tech"),
        "the rare token must decide: {:?}",
        hits.iter().map(|h| &h.name).collect::<Vec<_>>()
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn an_exact_name_query_finds_its_row_even_when_bm25_loses_it() {
    // The defect this exists for: BM25 ranks a fat class page below its thin members, the
    // class never enters the fetch window, and an exact-name lookup answers "something
    // else". Measured with `keysight.ads.de.Workspace` in the real corpus.
    let mut docs = vec![FixtureDoc {
            kind: "member", name: "keysight.ads.de.Workspace", module: "keysight.ads.de",
            role: "class", category: "", signature: Some("class Workspace(path)"),
            summary: "An ADS Workspace for organizing your design work.",
            content: "An ADS Workspace for organizing your design work. A workspace holds libraries, and each library holds cellviews: designs, layouts, and simulation setups. The workspace also owns the writable library list used when a design is saved.",
        }];
    for member in [
        "open",
        "close",
        "path",
        "is_open",
        "add_library",
        "layout_preferences",
    ] {
        docs.push(FixtureDoc {
            kind: "member",
            name: Box::leak(format!("keysight.ads.de.Workspace.{member}").into_boxed_str()),
            module: "keysight.ads.de",
            role: "method",
            category: "",
            signature: None,
            summary: "Workspace operation.",
            content: "Workspace operation on the workspace.",
        });
    }
    let dir = rank_fixture("exactname", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index
        .search("keysight.ads.de.Workspace", None, None, 5)
        .unwrap();
    assert_eq!(
        hits.first().map(|h| h.name.as_str()),
        Some("keysight.ads.de.Workspace"),
        "the class itself must come first: {:?}",
        hits.iter().map(|h| &h.name).collect::<Vec<_>>()
    );
    drop(index);
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn public_reexports_require_a_known_module_and_keep_the_complete_member_name() {
    let docs = [
        FixtureDoc {
            kind: "member",
            name: "keysight.ads.de.db_uu.Design",
            module: "keysight.ads.de.db_uu",
            role: "class",
            category: "",
            signature: None,
            summary: "Design",
            content: "Design",
        },
        FixtureDoc {
            kind: "member",
            name: "keysight.ads.de._pde.db.Orientation",
            module: "keysight.ads.de._pde.db",
            role: "class",
            category: "",
            signature: None,
            summary: "Orientation",
            content: "Orientation",
        },
        FixtureDoc {
            kind: "member",
            name: "keysight.ads.dds.Polyline",
            module: "keysight.ads.dds",
            role: "class",
            category: "",
            signature: None,
            summary: "A display polyline",
            content: "DDS polyline",
        },
    ];
    let dir = rank_fixture("reexports", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index
        .get("api/keysight.ads.de.db_uu/Orientation")
        .unwrap()
        .is_some());
    assert!(index
        .get("api/keysight.ads.de.unknown/Orientation")
        .unwrap()
        .is_none());
    assert!(index.get("no/such/Orientation").unwrap().is_none());
    assert!(index
        .get("api/keysight.ads.de.db_uu/Polyline")
        .unwrap()
        .is_none());
    assert!(index
        .get("api/keysight.ads.dds/Polyline")
        .unwrap()
        .is_some());
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn user_unit_twins_win_generic_queries_but_explicit_database_units_still_work() {
    let docs: Vec<_> = [
        (
            "keysight.ads.de.experimental_dbu.db.Design.save_design",
            "keysight.ads.de.experimental_dbu.db",
        ),
        (
            "keysight.ads.de.experimental_uu.db.Design.save_design",
            "keysight.ads.de.experimental_uu.db",
        ),
    ]
    .into_iter()
    .map(|(name, module)| FixtureDoc {
        kind: "member",
        name,
        module,
        role: "method",
        category: "",
        signature: None,
        summary: "Save design",
        content: "Save the design.",
    })
    .collect();
    let dir = rank_fixture("unit-twins", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    let generic = index.search("save design", None, None, 5).unwrap();
    assert_eq!(generic[0].name, docs[1].name);
    let explicit = index.search(docs[0].name, None, None, 5).unwrap();
    assert_eq!(explicit[0].name, docs[0].name);
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn initialisms_stems_and_compounds_resolve() {
    // ADS documentation is written in initialisms: hb for harmonic balance, pcell for
    // parameterized cell. A purely lexical index loses those without this.
    let hb: Vec<String> = ["harmonic", "balance"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    assert!(initialism("hb", &hb), "hb should read as harmonic balance");
    assert!(!initialism("qb", &hb), "an unrelated bigram must not match");
    assert!(
        !initialism("hb", &["balance".to_string()]),
        "needs a token per letter"
    );

    let cell: Vec<String> = ["parameterized", "cell"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let (hits, _, _) = coverage(
        &cell,
        "Information about a pcell",
        "keysight.ads.de.db_uu.pcellinfo",
        &[],
    );
    assert!(hits >= 1, "`pcell` must cover the token `cell`: {hits}");

    let tech: Vec<String> = ["technology", "file"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let (hits, _, _) = coverage(&tech, "Tech", "keysight.ads.de.tech.tech", &[]);
    assert_eq!(hits, 1, "`tech` is a stem of `technology`: {hits}");
}

#[test]
fn multilingual_and_camelcase_queries_find_the_action_not_a_predicate() {
    let dir = fixture("query-intent");
    // Identifiers and prose are authored for this fixture.
    std::fs::remove_dir_all(&dir).unwrap();
    let rows = [
        ("keysight.ads.de.open_workspace", "Open a workspace."),
        (
            "keysight.ads.de.workspace_is_open",
            "Check whether a workspace is open.",
        ),
        ("keysight.ads.de.Workspace.open_library", "Open a library."),
        (
            "keysight.ads.de.get_open_library",
            "Get an already open library.",
        ),
        (
            "keysight.datatools.TouchstoneReadOptions",
            "Read Touchstone files.",
        ),
        (
            "keysight.datatools.TouchstoneWriteOptions",
            "Write Touchstone files.",
        ),
    ];
    let docs: Vec<_> = rows
        .iter()
        .map(|(name, content)| FixtureDoc {
            kind: "member",
            name,
            module: "keysight.ads.de",
            role: "method",
            category: "",
            signature: None,
            summary: content,
            content,
        })
        .collect();
    create_corpus(&dir, &docs, &[("ads_version", "999.test")]).unwrap();
    let index = DocsIndex::open(&dir).unwrap();
    for (query, expected) in [
        ("openWorkspace", "keysight.ads.de.open_workspace"),
        ("打开工作区", "keysight.ads.de.open_workspace"),
        ("open library", "keysight.ads.de.Workspace.open_library"),
        (
            "import touchstone",
            "keysight.datatools.TouchstoneReadOptions",
        ),
    ] {
        let hits = index.search(query, None, None, 5).unwrap();
        assert_eq!(
            hits.first().map(|hit| hit.name.as_str()),
            Some(expected),
            "{query}: {hits:?}"
        );
        assert_eq!(
            hits,
            index.search(query, None, None, 5).unwrap(),
            "stable ties"
        );
    }
    for query in ["完全不存在的术语龘龘", "!!!", ""] {
        assert!(
            index.search(query, None, None, 5).unwrap().is_empty(),
            "{query}"
        );
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn an_initialism_does_not_cover_words_outside_its_own_span() {
    let tokens = ["harmonic", "balance", "simulation"].map(str::to_owned);
    let (hits, _, _) = coverage(&tokens, "HB", "example.hb", &[]);
    assert_eq!(hits, 2, "HB is no evidence for the extra word simulation");
    assert_eq!(query::words("Deprecated APIs"), ["deprecated", "api"]);
    let tokens = ["parameterized", "cell"].map(str::to_owned);
    let (hits, _, _) = coverage(&tokens, "cell parameters", "example.cell_parameters", &[]);
    assert_eq!(hits, 1, "parameterized is not the same word as parameters");
}

#[test]
fn filler_words_do_not_outrank_the_design_operation_in_legacy_modules() {
    let rows = [
        (
            "keysight.ads.de.db.add_variable_to_var_instance",
            "Add a variable.",
        ),
        (
            "keysight.ads.de.experimental_uu.db.Design.add_instance",
            "Place an instance.",
        ),
        ("keysight.ads.de.library_is_open", "Test library state."),
        ("keysight.ads.de.Library.open", "Open a library."),
        (
            "keysight.ads.de.experimental_uu.db.Design.add_var_instance",
            "Create a variable instance.",
        ),
    ];
    let docs: Vec<_> = rows
        .iter()
        .map(|(name, content)| FixtureDoc {
            kind: "member",
            name,
            module: "keysight.ads.de",
            role: "method",
            category: "",
            signature: None,
            summary: content,
            content,
        })
        .collect();
    let dir = rank_fixture("legacy-filler", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for (query, expected) in [
        ("add an instance to a design", rows[1].0),
        ("is the library open", rows[2].0),
    ] {
        let hits = index.search(query, None, None, 5).unwrap();
        assert_eq!(hits[0].name, expected, "{query}: {hits:?}");
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn unqualified_topics_prefer_entry_points_but_exact_properties_still_resolve() {
    let rows = [
        (
            "keysight.ads.subst.Substrate",
            "class",
            "A substrate definition.",
        ),
        (
            "keysight.ads.de.LineItem.substrate",
            "property",
            "substrate",
        ),
        (
            "keysight.ads.de.generate_netlist",
            "function",
            "Generate a netlist for a design.",
        ),
        (
            "keysight.ads.de.db.Param.netlist_value",
            "property",
            "netlist value",
        ),
    ];
    let docs: Vec<_> = rows
        .iter()
        .map(|(name, role, content)| FixtureDoc {
            kind: "member",
            name,
            module: "keysight.ads.de",
            role,
            category: "",
            signature: None,
            summary: content,
            content,
        })
        .collect();
    let dir = rank_fixture("legacy-entry-points", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for (query, expected) in [
        ("substrate", rows[0].0),
        ("netlist", rows[2].0),
        (rows[1].0, rows[1].0),
        (rows[3].0, rows[3].0),
    ] {
        let hits = index.search(query, None, None, 5).unwrap();
        assert_eq!(hits[0].name, expected, "{query}: {hits:?}");
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn conceptual_queries_recall_legacy_abbreviations_without_body_matches() {
    let rows = [
        (
            "keysight.ads.de.experimental_uu.db.Design.make_pcell",
            "Create a PCell.",
        ),
        ("keysight.ads.de.Cell.name", "Name of a cell."),
        ("examples/run_hb", "HB example."),
    ];
    let docs: Vec<_> = rows
        .iter()
        .map(|(name, content)| FixtureDoc {
            kind: "member",
            name,
            module: "keysight.ads.de",
            role: "method",
            category: "",
            signature: None,
            summary: content,
            content,
        })
        .collect();
    let dir = rank_fixture("legacy-abbreviations", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for (query, expected) in [
        ("parameterized cell", rows[0].0),
        ("harmonic balance", rows[2].0),
    ] {
        let hits = index.search(query, None, None, 5).unwrap();
        assert_eq!(hits[0].name, expected, "{query}: {hits:?}");
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn format_qualifiers_keep_legacy_report_preferences_below_format_documentation() {
    let rows = [
        (
            "keysight.ads.de.preferences.RESULTS_REPORT",
            "Results report settings.",
        ),
        ("pwdatatools/howto/csv", "Work with CSV data."),
    ];
    let docs: Vec<_> = rows
        .iter()
        .map(|(name, content)| FixtureDoc {
            kind: "page",
            name,
            module: "",
            role: "page",
            category: "",
            signature: None,
            summary: content,
            content,
        })
        .collect();
    let dir = rank_fixture("legacy-formats", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index
        .search("report results to csv", None, None, 5)
        .unwrap();
    assert_eq!(hits[0].name, rows[1].0, "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn two_segment_data_packages_resolve_own_reexports_without_cross_package_matches() {
    let docs = [
        FixtureDoc {
            kind: "page",
            name: "keysight.pwdatatools",
            module: "keysight.pwdatatools",
            role: "page",
            category: "",
            signature: None,
            summary: "Data tools.",
            content: "Data tools.",
        },
        FixtureDoc {
            kind: "member",
            name: "keysight.pwdatatools._api.funcs.read_file",
            module: "keysight.pwdatatools._api.funcs",
            role: "function",
            category: "",
            signature: None,
            summary: "Read data.",
            content: "Read data.",
        },
        FixtureDoc {
            kind: "member",
            name: "keysight.datatools.write_file",
            module: "keysight.datatools",
            role: "function",
            category: "",
            signature: None,
            summary: "Other package.",
            content: "Other package.",
        },
    ];
    let dir = rank_fixture("legacy-data-reexports", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    assert!(index
        .get("api/keysight.pwdatatools/read_file")
        .unwrap()
        .is_some());
    assert!(index
        .get("api/keysight.pwdatatools/write_file")
        .unwrap()
        .is_none());
    assert!(index
        .get("api/keysight.missing/read_file")
        .unwrap()
        .is_none());
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn inherited_aliases_do_not_hide_the_base_operation() {
    let mut rows = vec![];
    for (name, content) in [
        ("example.api.Base", "class Base"),
        ("example.api.Special", "class Special\nBases: Base"),
        ("example.api.Other", "class Other\nBases: Special"),
    ] {
        rows.push(FixtureDoc {
            kind: "member",
            name,
            module: "example.api",
            role: "class",
            category: "",
            signature: None,
            summary: "A documented class",
            content,
        });
    }
    for name in [
        "example.api.Base.invoke_parameter_changed_callback",
        "example.api.Special.invoke_parameter_changed_callback",
        "example.api.Other.invoke_parameter_changed_callback",
    ] {
        rows.push(FixtureDoc {
            kind: "member",
            name,
            module: "example.api",
            role: "method",
            category: "",
            signature: None,
            summary: "Invoke a parameter changed callback",
            content: "Invoke a parameter changed callback",
        });
    }
    rows.push(FixtureDoc {
        kind: "member",
        name: "example.api.Base.orient",
        module: "example.api",
        role: "property",
        category: "",
        signature: None,
        summary: "Object orientation",
        content: "Object orientation",
    });
    let dir = rank_fixture("inherited", &rows);
    let index = DocsIndex::open(&dir).unwrap();
    let inherited_property = index.search("Special orientation", None, None, 10).unwrap();
    assert_eq!(inherited_property[0].name, "example.api.Base.orient");
    let generic = index
        .search("parameter changed callback", None, None, 10)
        .unwrap();
    assert_eq!(
        generic[0].name,
        "example.api.Base.invoke_parameter_changed_callback"
    );
    let specific = index
        .search("Special parameter changed callback", None, None, 10)
        .unwrap();
    assert_eq!(
        specific[0].name,
        "example.api.Special.invoke_parameter_changed_callback"
    );
    let exact = index
        .search(
            "example.api.Other.invoke_parameter_changed_callback",
            None,
            None,
            10,
        )
        .unwrap();
    assert_eq!(
        exact[0].name,
        "example.api.Other.invoke_parameter_changed_callback"
    );
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn requested_file_formats_do_not_return_unrelated_files_when_undocumented() {
    let docs = [
        FixtureDoc {
            kind: "member",
            name: "example.Picture.file",
            module: "example",
            role: "property",
            category: "",
            signature: None,
            summary: "The image file.",
            content: "Read an image file.",
        },
        FixtureDoc {
            kind: "member",
            name: "example.RESULTS_REPORT",
            module: "example",
            role: "property",
            category: "",
            signature: None,
            summary: "Report results.",
            content: "Report result settings for export.",
        },
    ];
    let dir = rank_fixture("unsupported-formats", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for query in [
        "read Touchstone file",
        "report results to csv",
        "读取CSV文件",
    ] {
        let hits = index.search(query, None, None, 25).unwrap();
        assert!(
            hits.is_empty(),
            "{query} returned unrelated matches: {hits:?}"
        );
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn format_evidence_in_document_body_is_kept_without_generic_report_noise() {
    let docs = [
        FixtureDoc {
            kind: "page",
            name: "examples/file_formats",
            module: "examples",
            role: "page",
            category: "",
            signature: None,
            summary: "Supported data formats.",
            content: "Read file data as CSV or Touchstone.",
        },
        FixtureDoc {
            kind: "member",
            name: "example.RESULTS_REPORT",
            module: "example",
            role: "property",
            category: "",
            signature: None,
            summary: "Report results.",
            content: "Report result settings for export.",
        },
    ];
    let dir = rank_fixture("body-format-evidence", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for query in [
        "read Touchstone file",
        "report results to csv",
        "读取CSV文件",
    ] {
        let hits = index.search(query, None, None, 25).unwrap();
        assert_eq!(
            hits.iter().map(|h| h.name.as_str()).collect::<Vec<_>>(),
            ["examples/file_formats"],
            "{query}: {hits:?}"
        );
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn exact_api_names_and_camel_case_format_evidence_are_preserved() {
    let docs = [FixtureDoc {
        kind: "member",
        name: "example.ReportCSV",
        module: "example",
        role: "class",
        category: "",
        signature: None,
        summary: "Report data.",
        content: "Report data.",
    }];
    let dir = rank_fixture("format-api-identity", &docs);
    let index = DocsIndex::open(&dir).unwrap();
    for query in ["example.ReportCSV", "ReportCSV", "csv"] {
        let hits = index.search(query, None, None, 25).unwrap();
        assert_eq!(
            hits.first().map(|h| h.name.as_str()),
            Some("example.ReportCSV"),
            "{query}: {hits:?}"
        );
    }
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

fn intent_fixture(tag: &str, rows: &[(&str, &str, &str)]) -> PathBuf {
    let docs: Vec<_> = rows
        .iter()
        .map(|(name, role, text)| FixtureDoc {
            kind: if *role == "page" { "page" } else { "member" },
            name,
            module: "example",
            role,
            category: "",
            signature: None,
            summary: text,
            content: text,
        })
        .collect();
    rank_fixture(tag, &docs)
}

#[test]
fn intent_exact_module_title_is_recalled_before_descendant_members() {
    let dir = rank_fixture(
        "module-title-recall",
        &[
            FixtureDoc {
                kind: "page",
                name: "reference/example/index.html",
                module: "example",
                role: "page",
                category: "",
                signature: None,
                summary: "Module reference.",
                content: "Module reference.",
            },
            FixtureDoc {
                kind: "member",
                name: "example.member",
                module: "example",
                role: "class",
                category: "",
                signature: None,
                summary: "An example class.",
                content: "An example class.",
            },
        ],
    );
    // The module page's public title differs from its storage path.
    let db = rusqlite::Connection::open(dir.join("index.db")).unwrap();
    db.execute(
        "UPDATE docs SET title='example' WHERE name='reference/example/index.html'",
        [],
    )
    .unwrap();
    // The name/title recall channel must work even when the FTS window omits it.
    drop(db);
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("example", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "reference/example/index.html", "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_run_simulation_credits_the_simulator_owner() {
    let dir = intent_fixture(
        "simulation-owner",
        &[
            (
                "example.CircuitSimulator.run",
                "method",
                "Run a circuit simulation.",
            ),
            (
                "example.specific.Analysis.run_simulation",
                "method",
                "Run a specialized simulation.",
            ),
            (
                "example.LineItem.simulation_model",
                "property",
                "The simulation model.",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("run a simulation", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.CircuitSimulator.run", "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_conceptual_pcell_query_is_not_a_predicate_question() {
    let dir = intent_fixture(
        "pcell-concept",
        &[
            (
                "example.ModelParam.is_ignored_by_pcell",
                "property",
                "Ignored by a PCell.",
            ),
            ("example.Design.make_pcell", "method", "Create a PCell."),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("parameterized cell", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.Design.make_pcell", "{hits:?}");
    let exact = index
        .search("example.ModelParam.is_ignored_by_pcell", None, None, 25)
        .unwrap();
    assert_eq!(exact[0].name, "example.ModelParam.is_ignored_by_pcell");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_instance_properties_start_at_the_named_class() {
    let dir = intent_fixture(
        "class-facet",
        &[
            ("example.ItemInfo.instance", "property", "An instance."),
            (
                "example.Instance",
                "class",
                "Component instances and their properties.",
            ),
            (
                "example.Instance.props",
                "property",
                "Custom property entries.",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("instance properties", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.Instance", "{hits:?}");
    let exact = index
        .search("example.Instance.props", None, None, 25)
        .unwrap();
    assert_eq!(exact[0].name, "example.Instance.props");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_file_operations_do_not_mean_reading_an_option_property() {
    let dir = intent_fixture(
        "callable-io",
        &[
            (
                "example.Config.write_file",
                "property",
                "The write file option.",
            ),
            ("example.write_file", "function", "Write file data."),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("write file", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.write_file", "{hits:?}");
    let exact = index
        .search("example.Config.write_file", None, None, 25)
        .unwrap();
    assert_eq!(exact[0].name, "example.Config.write_file");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_application_state_is_not_job_state() {
    let dir = intent_fixture(
        "application-state",
        &[
            (
                "example.Job.is_running",
                "method",
                "Whether a job is running.",
            ),
            (
                "example.is_pde_app",
                "function",
                "Whether the application is running.",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index
        .search("is the application running", None, None, 25)
        .unwrap();
    assert_eq!(hits[0].name, "example.is_pde_app", "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_technology_recall_keeps_legacy_tech_spelling() {
    let dir = intent_fixture(
        "legacy-tech-spelling",
        &[
            (
                "example.is_nested_tech_enabled",
                "property",
                "Nested technology.",
            ),
            ("example.Library.tech", "property", "Tech"),
            ("example.Picture.file", "property", "A file."),
            // As in the installed corpus, file is generic; the rare topic is tech.
            ("example.open_file", "function", "Open a file."),
            ("example.FileOptions.path", "property", "A file path."),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("Technology file", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.Library.tech", "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_literal_matrix_reader_beats_an_equivalent_file_format() {
    let dir = intent_fixture(
        "matrix-reader-evidence",
        &[
            (
                "example.TouchstoneReadOptions",
                "class",
                "Read S-parameter data.",
            ),
            (
                "example.SMatrixIOReadOptions",
                "class",
                "Read S-parameter data.",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("read s parameters", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.SMatrixIOReadOptions", "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_options_methods_do_not_inherit_a_file_write_action() {
    let dir = intent_fixture(
        "options-write-action",
        &[
            (
                "example.CSVWriteOptions",
                "class",
                "CSV file output options.",
            ),
            (
                "example.CSVWriteOptions.replace",
                "method",
                "Copy and replace CSV options.",
            ),
            (
                "example.CSVWriteOptions.mapping",
                "method",
                "Map CSV option values.",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index
        .search("report results to csv", None, None, 25)
        .unwrap();
    assert_eq!(hits[0].name, "example.CSVWriteOptions", "{hits:?}");
    let exact = index
        .search("example.CSVWriteOptions.replace", None, None, 25)
        .unwrap();
    assert_eq!(exact[0].name, "example.CSVWriteOptions.replace");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_module_cross_references_do_not_outrank_a_topic_operation() {
    let dir = intent_fixture(
        "module-topic-reference",
        &[
            (
                "reference/substrate/index",
                "page",
                "Substrate members: used_for_em_simulation. See also RFPro.",
            ),
            (
                "example.create_pro_view",
                "function",
                "Create an RFPro view for EM simulation.",
            ),
        ],
    );
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("em simulation", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.create_pro_view", "{hits:?}");
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn intent_topic_class_survives_a_dense_member_recall_window() {
    let mut rows = vec![("example.Tech".to_owned(), "class", "Database settings.")];
    for index in 0..250 {
        rows.push((
            format!("example.TechnologyFileSetting{index}"),
            "property",
            "Technology file settings.",
        ));
    }
    rows.push((
        "examples/technology".to_owned(),
        "page",
        "Technology examples.",
    ));
    let borrowed: Vec<_> = rows
        .iter()
        .map(|(name, role, text)| (name.as_str(), *role, *text))
        .collect();
    let dir = intent_fixture("dense-topic-recall", &borrowed);
    let index = DocsIndex::open(&dir).unwrap();
    let hits = index.search("Technology file", None, None, 25).unwrap();
    assert_eq!(hits[0].name, "example.Tech", "{hits:?}");
    assert!(index
        .search("Technology file", Some("page"), None, 25)
        .unwrap()
        .iter()
        .all(|hit| hit.kind == "page"));
    assert!(index
        .search("Technology file", None, Some("other"), 25)
        .unwrap()
        .is_empty());
    drop(index);
    std::fs::remove_dir_all(dir).unwrap();
}
