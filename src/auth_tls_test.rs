// This module exists exclusively under cfg(test).
use super::*;
use std::sync::Arc;
use tokio::{io::AsyncReadExt, net::TcpListener};
use tokio_rustls::{
    rustls::{self, pki_types::PrivatePkcs8KeyDer},
    TlsAcceptor,
};

const CA: &[u8] = include_bytes!("../tests/tls/localhost-ca.der");
const CERT: &[u8] = include_bytes!("../tests/tls/localhost-cert.der");
const KEY: &[u8] = include_bytes!("../tests/tls/localhost-test-only.key.der");

fn client_with_fixture_trust(redirect: bool, authenticated: bool) -> Result<Client> {
    Ok(http_client_builder(redirect, authenticated)
        .no_proxy()
        .add_root_certificate(reqwest::Certificate::from_der(CA)?)
        .build()?)
}

fn tls_acceptor() -> TlsAcceptor {
    // The test fixture uses the same ring provider selected by the client.
    #[allow(deprecated)]
    let provider = rustls::crypto::ring::default_provider();
    let config = rustls::ServerConfig::builder_with_provider(Arc::new(provider))
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_no_client_auth()
        .with_single_cert(
            vec![CERT.to_vec().into()],
            PrivatePkcs8KeyDer::from(KEY.to_vec()).into(),
        )
        .unwrap();
    TlsAcceptor::from(Arc::new(config))
}

async fn request(mut stream: impl tokio::io::AsyncRead + Unpin) -> String {
    let mut bytes = Vec::new();
    while !bytes.ends_with(b"\r\n\r\n") {
        assert!(bytes.len() < 8192);
        bytes.push(stream.read_u8().await.unwrap());
    }
    String::from_utf8(bytes).unwrap()
}

fn fixture_options(url: String, path: PathBuf) -> TransferOptions {
    TransferOptions {
        url,
        output: path,
        workers: 2,
        resume: true,
        expected_sha256: Some(format!("{:x}", Sha256::digest(b"fixture data"))),
        rate_limit: None,
        adaptive: false,
    }
}

#[tokio::test]
async fn bearer_survives_same_origin_https_redirect_and_range_requests() {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let acceptor = tls_acceptor();
    let server = tokio::spawn(async move {
        for (step, response) in [
            "HTTP/1.1 302 Found\r\nLocation: /object\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-0/12\r\nETag: \"fixture\"\r\nContent-Length: 1\r\nConnection: close\r\n\r\nf",
            "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-11/12\r\nETag: \"fixture\"\r\nContent-Length: 12\r\nConnection: close\r\n\r\nfixture data",
        ].into_iter().enumerate() {
            let (tcp, _) = listener.accept().await.unwrap();
            let mut tls = acceptor.accept(tcp).await.unwrap();
            let text = request(&mut tls).await;
            let text = text.to_ascii_lowercase();
            assert!(text.contains("\r\nauthorization: bearer fixture.token\r\n"));
            assert!(!text.contains("\r\nreferer:"));
            if step < 2 {
                assert!(text.contains("\r\nrange: bytes=0-0\r\n"));
            } else {
                assert!(text.contains("\r\nrange: bytes=0-11\r\n"));
                assert!(text.contains("\r\nif-match: \"fixture\"\r\n"));
            }
            tls.write_all(response.as_bytes()).await.unwrap();
            let _ = tls.shutdown().await;
        }
    });
    let folder = tempfile::tempdir().unwrap();
    let output = folder.path().join("file.bin");
    let report = transfer_inner(
        fixture_options(format!("https://localhost:{port}/start"), output.clone()),
        |_, _| {},
        Some(HeaderValue::from_static("Bearer fixture.token")),
        client_with_fixture_trust,
    )
    .await
    .unwrap();
    assert_eq!(report.bytes, 12);
    assert_eq!(std::fs::read(&output).unwrap(), b"fixture data");
    server.await.unwrap();
}

#[tokio::test]
async fn bearer_cross_origin_redirect_neither_connects_nor_publishes() {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let trap = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let trap_port = trap.local_addr().unwrap().port();
    let acceptor = tls_acceptor();
    let server = tokio::spawn(async move {
        let (tcp, _) = listener.accept().await.unwrap();
        let mut tls = acceptor.accept(tcp).await.unwrap();
        let text = request(&mut tls).await.to_ascii_lowercase();
        assert!(text.contains("\r\nauthorization: bearer fixture.token\r\n"));
        let response = format!("HTTP/1.1 302 Found\r\nLocation: https://localhost:{trap_port}/other?signature=secret\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
        tls.write_all(response.as_bytes()).await.unwrap();
        let _ = tls.shutdown().await;
    });
    let folder = tempfile::tempdir().unwrap();
    let output = folder.path().join("failed.bin");
    let result = transfer_inner(
        fixture_options(
            format!("https://localhost:{port}/start?signature=secret"),
            output.clone(),
        ),
        |_, _| {},
        Some(HeaderValue::from_static("Bearer fixture.token")),
        client_with_fixture_trust,
    )
    .await;
    let Err(err) = result else {
        panic!("cross-origin redirect unexpectedly succeeded");
    };
    assert!(!err.to_string().contains("secret"));
    assert!(!err.to_string().contains("fixture.token"));
    assert!(!output.exists());
    assert!(
        tokio::time::timeout(Duration::from_millis(100), trap.accept())
            .await
            .is_err()
    );
    server.await.unwrap();
}

#[tokio::test]
async fn sequential_staged_progress_resets_after_a_truncated_attempt() {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let server = tokio::spawn(async move {
        let (mut first, _) = listener.accept().await.unwrap();
        let _ = request(&mut first).await;
        first
            .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\n")
            .await
            .unwrap();
        tokio::time::sleep(Duration::from_millis(300)).await;
        first.write_all(b"wrong").await.unwrap();
        drop(first);
        let (mut second, _) = listener.accept().await.unwrap();
        let _ = request(&mut second).await;
        second
            .write_all(
                b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nfixture data",
            )
            .await
            .unwrap();
    });
    let folder = tempfile::tempdir().unwrap();
    let output = folder.path().join("sequence.bin");
    let mut options = fixture_options(format!("http://127.0.0.1:{port}/file"), output.clone());
    options.resume = false;
    options.workers = 1;
    let observations = std::sync::Mutex::new(Vec::new());
    let report = transfer_inner(
        options,
        |done, total| observations.lock().unwrap().push((done, total)),
        None,
        client_with_fixture_trust,
    )
    .await
    .unwrap();
    assert_eq!(report.retries, 1);
    assert_eq!(
        observations.into_inner().unwrap(),
        [(0, 12), (5, 12), (0, 12), (12, 12)]
    );
    assert_eq!(std::fs::read(&output).unwrap(), b"fixture data");
    server.await.unwrap();
}
