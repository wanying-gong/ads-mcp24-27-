//! Newline-delimited JSON framing for the front-end ⇄ worker channel.
//!
//! Deliberately generic over `AsyncBufRead`/`AsyncWrite` so the unit tests feed
//! malformed bytes through an in-memory duplex instead of spawning Python
//! (docs/DEVELOPMENT.md: half lines, oversized lines, non-UTF-8, EOF mid-line).

use ads_protocol::wire::{WorkerRequest, WorkerResponse};
use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

/// A worker that prints a 200 MB line (e.g. a runaway `print()` that escaped our
/// stdout isolation) must not be able to OOM the front-end.
pub const MAX_LINE_BYTES: usize = 64 * 1024 * 1024;

/// Errors specific to the wire layer.
#[derive(Debug, thiserror::Error)]
pub enum FramingError {
    #[error("worker closed the protocol stream")]
    Eof,
    #[error("worker sent a line longer than {limit} bytes")]
    LineTooLong { limit: usize },
    #[error("worker sent non-UTF-8 bytes on the protocol stream")]
    NotUtf8,
    #[error("worker sent a line that is not a JSON object: {0}")]
    BadJson(String),
    #[error("io: {0}")]
    Io(#[from] std::io::Error),
}

/// One request/response exchange over a pair of byte streams.
///
/// The worker is a single-threaded REPL loop, so exactly one request is in
/// flight at a time; we still match on `id` and skip anything else (e.g. the
/// startup hello) rather than assuming strict ordering.
pub struct Framed<R, W> {
    reader: BufReader<R>,
    writer: W,
    next_id: u64,
    max_line_bytes: Option<usize>,
}

impl<R: tokio::io::AsyncRead + Unpin, W: tokio::io::AsyncWrite + Unpin> Framed<R, W> {
    pub fn new(reader: R, writer: W) -> Self {
        Self {
            reader: BufReader::new(reader),
            writer,
            next_id: 0,
            max_line_bytes: Some(MAX_LINE_BYTES),
        }
    }

    /// Operators can opt out of the bridge's additional response budget.
    pub fn with_max_line_bytes(mut self, limit: Option<usize>) -> Self {
        self.max_line_bytes = limit;
        self
    }

    /// Read one protocol line with the size guard.
    ///
    /// Implemented with `fill_buf`/`consume` rather than `read_until` on purpose:
    /// `AsyncBufReadExt::read_until` buffers internally until it finds the
    /// delimiter, so a size check *after* it returns is worthless — a worker that
    /// streams 4 GB with no newline would already have been absorbed. Draining a
    /// chunk at a time lets us bail out the moment the line crosses the cap.
    async fn read_line(&mut self) -> Result<String, FramingError> {
        let mut out: Vec<u8> = Vec::with_capacity(8 * 1024);
        loop {
            let filled = self.reader.fill_buf().await?;
            if filled.is_empty() {
                if out.is_empty() {
                    return Err(FramingError::Eof);
                }
                // EOF without a trailing newline: still a complete message.
                break;
            }
            match filled.iter().position(|&b| b == b'\n') {
                Some(pos) => {
                    out.extend_from_slice(&filled[..=pos]);
                    self.reader.consume(pos + 1);
                    if self.max_line_bytes.is_some_and(|limit| out.len() > limit) {
                        return Err(FramingError::LineTooLong {
                            limit: self.max_line_bytes.unwrap(),
                        });
                    }
                    out.pop(); // the newline
                    if out.last() == Some(&b'\r') {
                        out.pop();
                    }
                    return String::from_utf8(out).map_err(|_| FramingError::NotUtf8);
                }
                None => {
                    let n = filled.len();
                    out.extend_from_slice(&filled[..n]);
                    self.reader.consume(n);
                    if self.max_line_bytes.is_some_and(|limit| out.len() > limit) {
                        return Err(FramingError::LineTooLong {
                            limit: self.max_line_bytes.unwrap(),
                        });
                    }
                }
            }
        }
        if self.max_line_bytes.is_some_and(|limit| out.len() > limit) {
            return Err(FramingError::LineTooLong {
                limit: self.max_line_bytes.unwrap(),
            });
        }
        if out.last() == Some(&b'\r') {
            out.pop();
        }
        String::from_utf8(out).map_err(|_| FramingError::NotUtf8)
    }

    /// The worker announces itself first with `{"id":0,"ok":true, ...}`; waiting
    /// for it turns "worker failed to import" into a fast, explicit failure
    /// instead of a timeout on the first real request.
    pub async fn read_hello(&mut self) -> Result<Value, FramingError> {
        loop {
            let line = self.read_line().await?;
            if line.trim().is_empty() {
                continue;
            }
            let v: Value =
                serde_json::from_str(&line).map_err(|e| FramingError::BadJson(e.to_string()))?;
            if v.get("id").and_then(Value::as_u64) == Some(0) {
                return Ok(v);
            }
            // Anything else is a stray response; keep waiting for the hello.
            tracing::warn!(line = %trunc(&line), "ignoring pre-hello protocol line");
        }
    }

    /// Send one request and wait for the matching response.
    pub async fn request(&mut self, req: &WorkerRequest) -> Result<WorkerResponse, FramingError> {
        self.next_id += 1;
        let id = self.next_id;
        let mut payload = serde_json::to_value(req)
            .map_err(|e| FramingError::BadJson(format!("cannot serialise request: {e}")))?;
        let obj = payload
            .as_object_mut()
            .ok_or_else(|| FramingError::BadJson("request is not a JSON object".into()))?;
        obj.insert("id".into(), Value::from(id));

        let mut bytes = serde_json::to_vec(&payload)
            .map_err(|e| FramingError::BadJson(format!("cannot serialise request: {e}")))?;
        bytes.push(b'\n');
        // Handle short writes: a full pipe means the worker stopped reading.
        let mut off = 0;
        while off < bytes.len() {
            let n = self.writer.write(&bytes[off..]).await?;
            if n == 0 {
                return Err(FramingError::Eof);
            }
            off += n;
        }
        self.writer.flush().await?;

        loop {
            let line = self.read_line().await?;
            if line.trim().is_empty() {
                continue;
            }
            let resp: WorkerResponse = serde_json::from_str(&line)
                .map_err(|e| FramingError::BadJson(format!("{e}: {}", trunc(&line))))?;
            match resp.id {
                Some(got) if got == id => return Ok(resp),
                other => {
                    tracing::warn!(expected = id, got = ?other, "ignoring out-of-order worker response")
                }
            }
        }
    }

    /// Close our side of the stream (the worker exits on stdin EOF too).
    pub async fn close(&mut self) -> std::io::Result<()> {
        self.writer.flush().await?;
        self.writer.shutdown().await
    }
}

fn trunc(s: &str) -> String {
    let mut out: String = s.chars().take(200).collect();
    if out.len() < s.len() {
        out.push('…');
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{duplex, split, AsyncBufReadExt, AsyncWriteExt, BufReader, DuplexStream};

    type Peer = Framed<tokio::io::ReadHalf<DuplexStream>, tokio::io::WriteHalf<DuplexStream>>;

    /// A `Framed` whose far end we drive by hand.
    fn framed() -> (Peer, DuplexStream) {
        let (a, peer) = duplex(1024 * 1024);
        let (r, w) = split(a);
        (Framed::new(r, w), peer)
    }

    async fn push(peer: &mut DuplexStream, s: &[u8]) {
        peer.write_all(s).await.unwrap();
        peer.flush().await.unwrap();
    }

    /// Read one line the front-end wrote to the worker.
    async fn pull(peer: &mut DuplexStream) -> String {
        let mut buf = Vec::new();
        // DuplexStream is AsyncRead but not AsyncBufRead, so buffer it here.
        BufReader::new(&mut *peer)
            .read_until(b'\n', &mut buf)
            .await
            .unwrap();
        String::from_utf8(buf).unwrap()
    }

    #[tokio::test]
    async fn hello_is_read() {
        let (mut f, mut peer) = framed();
        push(&mut peer, b"{\"id\":0,\"ok\":true}\n").await;
        assert_eq!(f.read_hello().await.unwrap()["ok"], true);
    }

    #[tokio::test]
    async fn unparseable_hello_is_a_protocol_error() {
        let (mut f, mut peer) = framed();
        push(&mut peer, b"not json at all\n").await;
        assert!(matches!(
            f.read_hello().await,
            Err(FramingError::BadJson(_))
        ));
    }

    #[tokio::test]
    async fn request_writes_id_and_method_and_matches_response() {
        let (mut f, mut peer) = framed();
        let t = tokio::spawn(async move {
            f.request(&WorkerRequest::Execute {
                code: "print(1)".into(),
            })
            .await
        });
        let sent: Value = serde_json::from_str(&pull(&mut peer).await).unwrap();
        assert_eq!(sent["method"], "execute");
        assert_eq!(sent["code"], "print(1)");
        let id = sent["id"].as_u64().unwrap();
        assert!(
            id >= 1,
            "ids start at 1 so they never collide with the hello's id 0"
        );

        // A response for a different id is skipped; ours is returned.
        push(
            &mut peer,
            format!("{{\"id\":{},\"ok\":true,\"stdout\":\"stale\"}}\n", id + 99).as_bytes(),
        )
        .await;
        push(
            &mut peer,
            format!("{{\"id\":{id},\"ok\":true,\"success\":true,\"stdout\":\"1\\n\"}}\n")
                .as_bytes(),
        )
        .await;
        let resp = t.await.unwrap().unwrap();
        assert!(resp.success);
        assert_eq!(resp.stdout, "1\n");
    }

    #[tokio::test]
    async fn half_line_is_buffered_not_misparsed() {
        let (mut f, mut peer) = framed();
        let t = tokio::spawn(async move { f.read_hello().await });
        tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        assert!(!t.is_finished(), "a partial line must not produce a result");
        push(&mut peer, b"{\"id\":0,\"o").await;
        tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        assert!(!t.is_finished(), "still partial");
        push(&mut peer, b"k\":true}\n").await;
        assert_eq!(t.await.unwrap().unwrap()["ok"], true);
    }

    #[tokio::test]
    async fn eof_is_reported_not_hung() {
        let (mut f, peer) = framed();
        drop(peer);
        assert!(matches!(f.read_hello().await, Err(FramingError::Eof)));
    }

    #[tokio::test]
    async fn non_utf8_is_reported() {
        let (mut f, mut peer) = framed();
        push(&mut peer, &[0xff, 0xfe, b'\n']).await;
        assert!(matches!(f.read_hello().await, Err(FramingError::NotUtf8)));
    }

    #[tokio::test]
    async fn oversized_line_is_rejected() {
        let (mut f, mut peer) = framed();
        let mut t = tokio::spawn(async move { f.read_hello().await });
        let chunk = vec![b'a'; 64 * 1024];
        let mut sent = 0;
        while sent <= MAX_LINE_BYTES + chunk.len() {
            if peer.write_all(&chunk).await.is_err() {
                break; // reader gave up, as it should
            }
            let _ = peer.flush().await;
            sent += chunk.len();
        }
        let err = tokio::time::timeout(std::time::Duration::from_secs(30), &mut t)
            .await
            .expect("size guard must fire without waiting for EOF")
            .unwrap()
            .unwrap_err();
        assert!(matches!(err, FramingError::LineTooLong { .. }), "{err:?}");
    }

    #[tokio::test]
    async fn crlf_is_tolerated() {
        let (mut f, mut peer) = framed();
        push(&mut peer, b"{\"id\":0,\"ok\":true}\r\n").await;
        assert_eq!(f.read_hello().await.unwrap()["ok"], true);
    }

    #[tokio::test]
    async fn blank_lines_are_skipped() {
        let (mut f, mut peer) = framed();
        push(&mut peer, b"\n\n{\"id\":0,\"ok\":true}\n").await;
        assert_eq!(f.read_hello().await.unwrap()["ok"], true);
    }

    #[tokio::test]
    async fn message_without_trailing_newline_is_still_a_message() {
        // A worker killed right after writing its last line may not get the \n out.
        let (mut f, mut peer) = framed();
        peer.write_all(b"{\"id\":0,\"ok\":true}").await.unwrap();
        peer.flush().await.unwrap();
        drop(peer);
        assert_eq!(f.read_hello().await.unwrap()["ok"], true);
    }
}
