//! Thin binary: parse args, wire up logging, serve stdio.
//!
//! Hard rule: **stdout is the JSON-RPC channel**. Every log line, panic message
//! and stray print must go to stderr or the client sees garbage frames.

use std::process::ExitCode;
use std::sync::Arc;

use ads_mcp_classic::{cli, AdsMcpServer, Env, ServerState};

#[tokio::main(flavor = "multi_thread")]
async fn main() -> ExitCode {
    install_panic_hook();
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let (cfg, help, version) = match cli::parse(argv) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("ads-mcp-classic: {e}\n\n{}", cli::USAGE);
            return ExitCode::from(2);
        }
    };
    if help {
        print!("{}", cli::USAGE);
        return ExitCode::SUCCESS;
    }
    if version {
        println!("ads-mcp-classic {}", ads_protocol::SERVER_VERSION);
        return ExitCode::SUCCESS;
    }

    // Log level precedence: explicit --log-level, then our own env var, then stock's
    // `ADS_MCP_LOG` (the name the Keysight binary uses, so one env block can drive both),
    // then the built-in default.
    let level = [
        cfg.log_level_explicit.then(|| cfg.log_level.clone()),
        std::env::var("ADS_MCP_CLASSIC_LOG").ok(),
        std::env::var("ADS_MCP_LOG").ok(),
        Some(cfg.log_level.clone()),
    ]
    .into_iter()
    .flatten()
    .next()
    .unwrap_or_else(|| "info".into());
    init_tracing(&level);

    let mut env = match &cfg.home {
        Some(h) => Env::with_home(h),
        None => Env::detect(),
    };
    if let Some(root) = &cfg.ads_root {
        env.ads_root = Some(root.into());
    }

    tracing::info!(
        home = %env.home.display(),
        ads_root = ?env.ads_root.as_ref().map(|p| p.display().to_string()),
        ads_version = ?env.ads_version_stamp(),
        docs_html = ?env.docs_html_dir().map(|p| p.display().to_string()),
        worker = ?env.worker_script().map(|p| p.display().to_string()),
        surface = ?cfg.surface,
        timeout = ?cfg.timeout,
        "starting"
    );

    let updated_contract = env.updated_mcp_contract();
    let docs_enabled = cfg.docs_enabled && !Env::docs_disabled_from_env();
    let state = ServerState::new_with_hardening(env, cfg.surface, cfg.timeout, cfg.hardened)
        .with_docs_enabled(docs_enabled)
        .with_diagnostics(cfg.diagnostics)
        .with_tool_annotations(cfg.tool_annotations);
    // Held alongside the server so the signal path below can still reach the worker once the
    // server value has been moved into the service.
    let worker_pgid = Arc::clone(&state.worker_pgid);
    let server = AdsMcpServer::new(state);
    // Own the IO threads so EOF/signals can flush stdout and reap the worker.
    // Malformed-frame recovery and input budgets require an explicit opt-in.
    let (transport, stdio_shutdown) =
        ads_mcp_classic::stdio::RobustStdio::with_protocol(cfg.hardened, updated_contract);
    let code = match rmcp::service::serve_server(server, transport).await {
        Ok(running) => {
            tracing::info!("serving; waiting for the client to close");
            tokio::select! {
                reason = running.waiting() => match reason {
                    Ok(reason) => {
                        tracing::info!(?reason, "session closed");
                        ExitCode::SUCCESS
                    }
                    Err(e) => {
                        tracing::error!(error = %e, "service task failed");
                        ExitCode::from(1)
                    }
                },
                signal = wait_for_termination() => {
                    // Without this branch a SIGTERM/SIGHUP killed the process by default
                    // disposition, no destructor ran, `kill_on_drop` never fired, and the Python
                    // worker outlived its owner — still holding an rpyc connection into a live ADS
                    // session and, in local mode, a license seat.
                    tracing::info!(
                        signal,
                        "termination signal; tearing the worker down before exiting"
                    );
                    // Deliberately not via `state.worker.lock()`: the in-flight request that a
                    // terminating client leaves behind is usually a long `execute_python`, and that
                    // call is what holds the mutex. Measured, the lock-based version sat in `lock()`
                    // and the worker survived; signalling the group we created needs no lock at all.
                    worker_bridge::terminate_group(worker_pgid.swap(0, std::sync::atomic::Ordering::Relaxed))
                        .await;
                    ExitCode::SUCCESS
                }
            }
        }
        Err(e) => {
            tracing::error!(error = %e, "handshake with the MCP client failed");
            ExitCode::from(1)
        }
    };
    // Flush the outbound queue before leaving: dropping the runtime with a reply still buffered
    // would leave the host waiting for an answer we already produced.
    stdio_shutdown.close().await;
    code
}

/// Resolve with the name of the first termination signal we are asked to honour.
///
/// Installing the handler is the point: it is what lets `main` tear the worker down instead of
/// dying by default disposition and orphaning it.
async fn wait_for_termination() -> &'static str {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut sigterm =
            signal(SignalKind::terminate()).expect("cannot install a SIGTERM handler");
        let mut sighup = signal(SignalKind::hangup()).expect("cannot install a SIGHUP handler");
        let mut sigint = signal(SignalKind::interrupt()).expect("cannot install a SIGINT handler");
        tokio::select! {
            _ = sigterm.recv() => "SIGTERM",
            _ = sighup.recv() => "SIGHUP",
            _ = sigint.recv() => "SIGINT",
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
        "ctrl-c"
    }
}

/// stderr only — see the module comment.
fn init_tracing(level: &str) {
    use tracing_subscriber::layer::SubscriberExt;
    use tracing_subscriber::util::SubscriberInitExt;
    // The caller resolved the precedence (--log-level, ADS_MCP_CLASSIC_LOG, ADS_MCP_LOG);
    // reading an env var in here as well would silently override an explicit choice.
    let filter = tracing_subscriber::EnvFilter::try_new(level).unwrap_or_else(|err| {
        eprintln!("ads-mcp-classic: ignoring unusable log level {level:?} ({err}); using info");
        tracing_subscriber::EnvFilter::new("info")
    });
    let fmt = tracing_subscriber::fmt::layer()
        .with_writer(std::io::stderr)
        .with_target(false)
        .with_ansi(false);
    let _ = tracing_subscriber::registry()
        .with(filter)
        .with(fmt)
        .try_init();
}

/// A panic must not corrupt the protocol stream: report on stderr and exit.
/// Registered by `main` before serving.
fn install_panic_hook() {
    let default = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        default(info);
        eprintln!("ads-mcp-classic: panicking; stdout is left intact for the client");
    }));
}
