//! The server shell: every HTTP request passes through here before plugin code runs.
//! It serves the generic record API, the WebSocket stream, the plugins' routes and the
//! page shell with the plugins' tab modules (docs/api.md; docs/architecture.md, "The page").

mod api;
mod ui;

use axum::extract::{DefaultBodyLimit, Request, State};
use axum::http::{header, HeaderValue, StatusCode};
use axum::middleware::{self, Next};
use axum::response::Response;
use axum::Router;
use fgds_core::{ApiError, Core, Error, Result};
use std::sync::Arc;
use tokio::net::TcpListener;

pub use fgds_core::API_VERSION;

/// How long a client may take to send the header of a request, also of the next request of a
/// connection it keeps open, in milliseconds; then the connection is closed. Changed by tests only.
pub static HEADER_READ_TIMEOUT_MS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(30_000);

/// Connections served at once; one more waits to be accepted. Changed by tests only.
pub static MAX_CONNECTIONS: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(256);

/// How long the connections open at shutdown have to end.
const STOP_CONNECTIONS: std::time::Duration = std::time::Duration::from_secs(2);

/// How long one message of the stream may take to be accepted by the client, in
/// milliseconds; then the connection is dropped. Changed by tests only.
pub static STREAM_SEND_TIMEOUT_MS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(10_000);

/// Only same-origin scripts and connections: nothing inline, nothing evaluated (UI-5).
const CONTENT_SECURITY_POLICY: &str = "default-src 'self'; connect-src 'self'; frame-ancestors 'none'";

/// The whole application: core routes, each plugin's routes under its prefix, the UI.
pub fn router(core: Arc<Core>) -> Router {
    let mut api = api::routes(core.clone());
    for (plugin, routes) in &core.registry.routes {
        let supervised = middleware::from_fn_with_state((core.clone(), plugin.clone()), contain);
        let plugin_routes = routes.router.clone().with_state(core.context(plugin)).layer(supervised);
        api = api.nest(&format!("/{}", routes.prefix), plugin_routes);
    }
    let not_found = || async { ApiError::new(StatusCode::NOT_FOUND, "not_found", "no such route") };
    let versions = || async { axum::Json(serde_json::json!({"versions": [fgds_core::API_VERSION]})) };
    let same_run = middleware::from_fn_with_state(core.clone(), same_run);
    let api = api.fallback(not_found).layer(same_run).layer(middleware::from_fn(json_errors));
    let served = Router::new().route("/api", axum::routing::get(versions)).nest(fgds_core::API_PATH, api);
    let served = if core.config.no_page { served } else { served.merge(ui::routes(core.clone())) };
    served
        .layer(DefaultBodyLimit::max(core.config.max_body_bytes))
        .layer(middleware::from_fn_with_state(core, this_server))
        .layer(middleware::from_fn(security_headers))
}

/// Bind the configured address. Separate from `serve` so that a taken port stops startup.
pub async fn bind(address: &str) -> Result<TcpListener> {
    TcpListener::bind(address).await.map_err(|e| Error::Config(format!("cannot listen on {address}: {e}")))
}

/// Serve until `shutdown` completes. A connection that does not send a request header in
/// `HEADER_READ_TIMEOUT_MS` is closed, and at most `MAX_CONNECTIONS` are served at once.
pub async fn serve(
    core: Arc<Core>,
    listener: TcpListener,
    shutdown: impl std::future::Future<Output = ()> + Send + 'static,
) -> Result<()> {
    use hyper_util::rt::{TokioExecutor, TokioIo, TokioTimer};
    use std::sync::atomic::Ordering;
    let app = router(core);
    let header_read = std::time::Duration::from_millis(HEADER_READ_TIMEOUT_MS.load(Ordering::Relaxed));
    let mut server = hyper_util::server::conn::auto::Builder::new(TokioExecutor::new());
    server.http1().timer(TokioTimer::new()).header_read_timeout(header_read);
    let connections = Arc::new(tokio::sync::Semaphore::new(MAX_CONNECTIONS.load(Ordering::Relaxed)));
    let open = hyper_util::server::graceful::GracefulShutdown::new();
    let mut shutdown = std::pin::pin!(shutdown);
    loop {
        let accepted = async {
            // Taken before the connection is: the one over the limit waits in the queue of the listener.
            let permit = connections.clone().acquire_owned().await;
            (listener.accept().await, permit)
        };
        let (stream, permit) = tokio::select! {
            _ = &mut shutdown => break,
            (accepted, permit) = accepted => match accepted {
                Ok((stream, _)) => (stream, permit),
                Err(e) => {
                    // Out of descriptors, or the peer is gone already: the next one may be accepted.
                    tracing::warn!(error = %e, "a connection was not accepted");
                    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
                    continue;
                }
            },
        };
        let service = hyper_util::service::TowerToHyperService::new(app.clone());
        // The permit goes with the stream: a WebSocket outlives the HTTP connection it began as.
        let stream = TokioIo::new(Counted(stream, permit));
        tokio::spawn(open.watch(server.serve_connection_with_upgrades(stream, service).into_owned()));
    }
    if tokio::time::timeout(STOP_CONNECTIONS, open.shutdown()).await.is_err() {
        tracing::warn!("connections still open after {} s are closed", STOP_CONNECTIONS.as_secs());
    }
    Ok(())
}

/// A connection that counts toward `MAX_CONNECTIONS` until it is closed.
struct Counted<P>(tokio::net::TcpStream, P);

impl<P: Unpin> tokio::io::AsyncRead for Counted<P> {
    fn poll_read(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
        buffer: &mut tokio::io::ReadBuf<'_>,
    ) -> std::task::Poll<std::io::Result<()>> {
        std::pin::Pin::new(&mut self.0).poll_read(cx, buffer)
    }
}

impl<P: Unpin> tokio::io::AsyncWrite for Counted<P> {
    fn poll_write(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
        buffer: &[u8],
    ) -> std::task::Poll<std::io::Result<usize>> {
        std::pin::Pin::new(&mut self.0).poll_write(cx, buffer)
    }
    fn poll_flush(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<std::io::Result<()>> {
        std::pin::Pin::new(&mut self.0).poll_flush(cx)
    }
    fn poll_shutdown(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<std::io::Result<()>> {
        std::pin::Pin::new(&mut self.0).poll_shutdown(cx)
    }
}

/// The name or address of a `Host` header or of the host of an origin, without the port.
fn host_name(host: &str) -> &str {
    match host.strip_prefix('[').and_then(|rest| rest.split_once(']')) {
        Some((address, _)) => address,
        None => host.rsplit_once(':').map_or(host, |(name, _)| name),
    }
}

/// Whether `host`, the `Host` of a request, is this server: `localhost`, a loopback address, the
/// address of `--bind` (any address when that is every interface) or a name of `--allow-host`.
/// A name that only resolves to this machine is not: that is how a page of another site reaches
/// a server of the local network through the browser of an operator (DNS rebinding).
fn is_this_server(host: &str, config: &fgds_core::Config) -> bool {
    let name = host_name(host);
    let bound = host_name(&config.bind);
    if name.eq_ignore_ascii_case("localhost")
        || name.eq_ignore_ascii_case(bound)
        || config.allowed_hosts.iter().any(|allowed| allowed.eq_ignore_ascii_case(name))
    {
        return true;
    }
    let every_interface = bound.parse().is_ok_and(|bound: std::net::IpAddr| bound.is_unspecified());
    name.parse().is_ok_and(|address: std::net::IpAddr| address.is_loopback() || every_interface)
}

/// Why a request is not served: it reached this server under a name that is not its own, or a page
/// of another site sent it. A browser names the page in `Origin`; a program that is no browser sends none.
fn refusal(request: &Request, config: &fgds_core::Config) -> Option<String> {
    let header = |name| request.headers().get(name).and_then(|value| value.to_str().ok());
    let Some(host) = header(header::HOST).or(request.uri().authority().map(|authority| authority.as_str())) else {
        return Some("the request names no host".into());
    };
    if !is_this_server(host, config) {
        let (host, name) = (fgds_core::visible(host), fgds_core::visible(host_name(host)));
        return Some(format!("\"{host}\" is not a name of this server: start it with --allow-host {name}"));
    }
    let origin = header(header::ORIGIN)?;
    let page = origin.split_once("://").map_or(origin, |(_, page)| page);
    (!page.eq_ignore_ascii_case(host)).then(|| format!("the page at {} is not this server", fgds_core::visible(origin)))
}

async fn this_server(State(core): State<Arc<Core>>, request: Request, next: Next) -> Response {
    match refusal(&request, &core.config) {
        Some(message) => {
            axum::response::IntoResponse::into_response(ApiError::new(StatusCode::FORBIDDEN, "forbidden", message))
        }
        None => next.run(request).await,
    }
}

/// Run a plugin's route in its own task, so that a panic there becomes a 500 answer,
/// a `gds.plugin_fault` record and a fault in the status; the server keeps running (MNT-7).
async fn contain(State((core, plugin)): State<(Arc<Core>, String)>, request: Request, next: Next) -> Response {
    match tokio::spawn(next.run(request)).await {
        Ok(response) => response,
        Err(e) => {
            let message = match e.try_into_panic() {
                Ok(panic) => panic
                    .downcast_ref::<&str>()
                    .map(|s| s.to_string())
                    .or_else(|| panic.downcast_ref::<String>().cloned())
                    .unwrap_or_else(|| "panic without a message".into()),
                Err(_) => "route cancelled".into(),
            };
            fgds_core::report_fault(&core.records, &core.status, &plugin, &message).await;
            let message = format!("plugin {plugin} failed: {message}");
            axum::response::IntoResponse::into_response(ApiError::new(
                StatusCode::INTERNAL_SERVER_ERROR,
                "plugin_fault",
                message,
            ))
        }
    }
}

/// A client that names the run it takes for the live one (`x-fgds-run`) is refused once the GDS writes
/// another: a page left open across a restart sends no command while it still shows the run before.
async fn same_run(State(core): State<Arc<Core>>, request: Request, next: Next) -> Response {
    match request.headers().get("x-fgds-run").and_then(|v| v.to_str().ok()) {
        Some(run) if run != core.run.run.to_string() => {
            let message = format!("the live run is {}, not {run}", core.run.run);
            axum::response::IntoResponse::into_response(ApiError::new(StatusCode::CONFLICT, "run_changed", message))
        }
        _ => next.run(request).await,
    }
}

/// Every error of the API is `{"error": {"code", "message"}}` (API-8), also those the
/// framework answers itself: a body that is not JSON, a wrong method, a body too large.
async fn json_errors(request: Request, next: Next) -> Response {
    let response = next.run(request).await;
    let status = response.status();
    let is_json = response
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.starts_with("application/json"));
    if !(status.is_client_error() || status.is_server_error()) || is_json {
        return response;
    }
    let code = match status {
        StatusCode::BAD_REQUEST => "bad_request",
        StatusCode::NOT_FOUND => "not_found",
        StatusCode::METHOD_NOT_ALLOWED => "method_not_allowed",
        StatusCode::PAYLOAD_TOO_LARGE => "payload_too_large",
        StatusCode::UNSUPPORTED_MEDIA_TYPE => "unsupported_media_type",
        StatusCode::UNPROCESSABLE_ENTITY => "invalid",
        _ if status.is_client_error() => "bad_request",
        _ => "internal",
    };
    // The framework's text says what was wrong; it is short.
    let text = axum::body::to_bytes(response.into_body(), 4096).await.unwrap_or_default();
    let text = String::from_utf8_lossy(&text).trim().to_string();
    let message = match text.is_empty() {
        true => status.canonical_reason().unwrap_or("error").to_string(),
        false => text,
    };
    axum::response::IntoResponse::into_response(ApiError::new(status, code, message))
}

async fn security_headers(request: Request, next: Next) -> Response {
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    headers.insert(header::CONTENT_SECURITY_POLICY, HeaderValue::from_static(CONTENT_SECURITY_POLICY));
    headers.insert(header::X_CONTENT_TYPE_OPTIONS, HeaderValue::from_static("nosniff"));
    headers.insert(header::X_FRAME_OPTIONS, HeaderValue::from_static("DENY"));
    response
}
