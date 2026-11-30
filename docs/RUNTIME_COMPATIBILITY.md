# Runtime and compatibility

This document describes interpreter, transport and process boundaries. Use the
[installation guide](INSTALLATION.md) for setup, the [version matrix](VERSION_MATRIX.md)
for tested builds, and the [compatibility contract](COMPATIBILITY_CONTRACT.md) for
MCP fields, errors and optional limits. Measured results live in [validation](VALIDATION.md).

## Component boundaries

| Component | Execution environment | Requirement |
|---|---|---|
| MCP front-end | Outside ADS | Linux; no dependency on the official MCP executable |
| Python worker | Matching ADS Python by default | Actual SDK for local mode; compatible RPyC transport for remote mode |
| GUI bridge/provider | Inside the selected ADS GUI | That release's addon API and Python ABI |
| Documentation builder | External setup driver | Python with SQLite FTS5; selected build's installed HTML |

Users do not need to create a Python environment for normal SDK operation. ADS 2024/2025
bundle SQLite without FTS5, so use a suitable system Python for setup while retaining the
selected ADS Python as the worker. The worker must not silently switch to another release.

Linux SDK imports need a usable DISPLAY. Setup saves the selected display in the generated
profile; rerun setup when it changes. ADS 2024 uses xcb because offscreen crashes its native
extension on the tested host. Its GUI also retains the GIL while idle: the addon installs a
GUI-owned 100 ms timer that yields for 1 ms, and releases it on shutdown or startup failure.
ADS operations still use the main-thread dispatcher. Other tested kernels do not install it.

## External worker configuration

An explicit external interpreter must already contain SDK packages compatible with the
selected installation. Setup validates real imports and build identity; copying private
modules or compiled extensions into an arbitrary interpreter is not an installation method.

```bash
HPEESOF_DIR=/path/to/target-ADS \
ADS_MCP_PYTHON=/path/to/external-python/bin/python3 \
_ADS_MCP_WORKER_SCRIPT=/path/to/bridge/ads_mcp_repl/worker.py \
./bin/ads-mcp-classic --home /path/to/selected-home
```

The worker and GUI must use the same selected HOME for session discovery. An assembled
external runtime may instead use `ADS_MCP_RUNTIME` with this layout:

```text
runtime/
  python/bin/python3
  ads_mcp_repl/
  corpus/<build>/index.db
```

The Python directory must be a complete working environment. The corpus is optional and
locally generated. Explicit `ADS_MCP_PYTHON` and `_ADS_MCP_WORKER_SCRIPT` override runtime
defaults. A configured missing runtime fails visibly.

## GUI dependencies and authentication

The standalone bundle supplies pinned public RPyC/Plumbum packages outside ADS. For a
source installation, a prepared pure-Python dependency directory can be passed to setup;
its location is recorded for both the worker and GUI bridge. Explicit GUI launch settings are:

```bash
ADS_MCP_BRIDGE_DEPENDENCIES=/path/to/pure-python-site-packages
ADS_MCP_TRANSPORT=auto
```

`auto` uses TLS-PSK when the interpreter exposes the required SSL APIs; otherwise it uses
`unix_token`. Capability probes decide this, rather than assumptions about a Python version.
The bridge defers to the installed native provider on 2027 unless explicitly forced.

TLS-PSK follows the ADS 2027 registry/key layout. Unix mode advertises `transport="unix_token"`
and `rpyc_port=0` in its private schema-version-1 record; it opens no plaintext TCP service.
A fresh random challenge and HMAC-SHA256 proof authenticate a 32-byte private credential.
Captured proofs cannot authenticate a new challenge. Credentials grant full interpreter access.

Unix credentials remain in the selected HOME. Short socket paths are beside the PID-keyed
credential; long paths use an owner-only `adsmcp-<uid>` directory under `/tmp`.
Both peers check ownership and permissions. The public default MCP response does not expose
these extra transport fields; diagnostics are an explicit option.

## Execution and document identity

The provider records its own installation build and PID. The worker verifies that PID before
seeding the remote namespace. Failed attachment clears active state; actual transport loss
invalidates the connection. Necessary SDK imports must succeed, while optional import failures
remain visible in diagnostics. Object presence does not prove complete workflow support.

A native record containing only a kernel number is resolved through the local process's
executable to its full installation build. Kernel numbers alone never choose a patch release.
Documentation uses that active GUI build, or the configured installation in local mode.
An explicit `ADS_MCP_CORPUS` must match; missing or conflicting sources return an error.
`ADS_MCP_TARGET_VERSION` is an operator assertion for an independently verified build.

Default `auto`/`index` documentation uses the matching installed HTML and this project's
ranking. Explicit `native` mode invokes the matching local official program without copying
it; failures are reported without silently changing backends. See [search](SEARCH.md) for
fingerprints, version isolation and atomic updates. Private implementation paths in an older
manual may resolve through known public modules in the same package; another version's
manual is never used as a fallback.

## Deadlines, cancellation and cleanup

A dispatched GUI operation can continue after cancellation or a remote request expires.
On build 651 and later, the MCP server omits a pending reply when the client cancels its
request. Build 650 and earlier still send the final reply. The reply policy preserves the
worker and GUI interpreter so a follow-up call can check whether the operation completed.

Measured RPyC expiry was about 30 seconds for a 35-second script; the namespace remained
available after completion. The front-end `--timeout` changes its own wait, not RPyC's
independent deadline. Check actual workspace state before retrying a mutating operation.

Local worker helpers belong to an owned process group and are reaped when the front-end
ends. GUI disconnect does not close the user's application. The test GUI launcher uses PID
start-time witnesses and verifies ownership before signalling its own process group or Xvfb.
It never chooses a process by name alone. Default limits and `--hardened` are specified in the
[compatibility contract](COMPATIBILITY_CONTRACT.md).

The front-end adds no licence preflight. ADS APIs and simulators retain their own checks;
explicit native documentation inherits the official program's licence requirements.
Source, dependency and contractual boundaries are documented in [distribution](DISTRIBUTION.md).
Build, package and isolated verification commands are maintained in [development](DEVELOPMENT.md).

## Windows platform implementation

Windows uses DLL directories, process handles and an owned kill-on-close Job Object.
When TLS-PSK APIs are absent, the bridge uses mutually authenticated local named pipes.
Private credentials require a protected owner/SYSTEM DACL; unsupported ACL/pipe checks fail closed.
Installation discovery and native test commands are in [Windows](WINDOWS.md).
Windows ADS/GUI workflows and MSVC builds await user verification; Linux results do not cover them.
