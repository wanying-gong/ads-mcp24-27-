# Third-party components

The project license applies only to contributions their authors can license. ADS and its documentation are not included and remain subject to their own terms. Names identify compatibility targets, not endorsement.

## Runtime packages

| Component | Version | Declared license | Source |
|---|---|---|---|
| RPyC | 6.0.2 | MIT | https://github.com/tomerfiliba-org/rpyc |
| Plumbum | 1.9.0 | MIT | https://github.com/tomerfiliba/plumbum |

The standalone package copies these public Python packages with their distribution metadata and license texts. It never copies an ADS site-packages tree.

## Rust dependencies

`mcp/Cargo.lock` selects the dependency versions. The source candidate contains no vendored Rust crates; Cargo obtains them under their own licenses. Key dependencies include rmcp, Tokio, serde, serde_json, schemars, rusqlite, tracing and libc.

`tools/package_release.py` reads the resolved Cargo metadata and copies each dependency's available licence/notice files, matched without filename case sensitivity, or its declared license file into `licenses/`. It generates `THIRD_PARTY_NOTICES.txt` for the binary package and includes RPyC/Plumbum notices. License metadata is an inventory, not a substitute for reviewing the actual terms and build configuration.

Review notice completeness whenever dependencies change. Do not remove attribution or treat this project’s MIT license as relicensing dependency code.

## Reviewed licence overrides

Some published crates omit their upstream licence file. `distribution/license-overrides.json`
records the exact package/version, upstream VCS commit URL, local full-text file and SHA256 for
rmcp, rmcp-macros and valuable. The full rust-sdk licence is retained, including its MIT/Apache
transition notice; Cargo's Apache-2.0 metadata alone does not replace that upstream statement.
Overrides are version-specific and verified offline. Missing or changed texts stop packaging.
The Cargo inventory includes platform-specific dependencies and is not a claim that all are linked
into every binary. Applicable copyright notices remain with the included licence texts.

## ADS compatibility observations

Reference captures and vendor implementation files are not included. A few short public response
strings, initial SDK bindings, exception classifications and the TLS identity follow observed ADS
behaviour for interoperability. Their presence does not grant rights to vendor code, examples or
manuals. Historical compat-layer provenance and unresolved authority are described in docs/DISTRIBUTION.md.
