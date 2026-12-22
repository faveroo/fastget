use crate::{
    resume::ResumeState,
    scheduler::{Adaptive, RateLimiter},
};
use futures_util::{stream, StreamExt};
use reqwest::{
    header::{self, HeaderValue},
    redirect, Client, Response, StatusCode, Url,
};
use sha2::{Digest, Sha256};
use std::{
    io::{self, Read, Seek, SeekFrom},
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant, SystemTime},
};
use tokio::{
    fs::File,
    io::{AsyncSeekExt, AsyncWriteExt, BufWriter},
};

pub struct DownloadOptions {
    pub url: String,
    pub output: PathBuf,
    pub workers: usize,
}

pub struct DownloadReport {
    pub bytes: u64,
    pub workers: usize,
    pub elapsed: Duration,
}

pub struct TransferOptions {
    pub url: String,
    pub output: PathBuf,
    pub workers: usize,
    pub resume: bool,
    pub expected_sha256: Option<String>,
    pub rate_limit: Option<u64>,
    pub adaptive: bool,
}

pub struct TransferReport {
    pub bytes: u64,
    pub workers: usize,
    pub elapsed: Duration,
    pub sha256: String,
    pub reused_bytes: u64,
    pub retries: u64,
}

type Error = Box<dyn std::error::Error + Send + Sync>;
type Result<T> = std::result::Result<T, Error>;

fn error(message: impl Into<String>) -> Error {
    io::Error::new(io::ErrorKind::InvalidData, message.into()).into()
}

fn length(reply: &Response) -> Result<Option<u64>> {
    reply
        .headers()
        .get(header::CONTENT_LENGTH)
        .map(|v| Ok(v.to_str()?.parse()?))
        .transpose()
}

fn identity(reply: &Response) -> Result<()> {
    if reply
        .headers()
        .get_all(header::CONTENT_ENCODING)
        .iter()
        .any(|value| !value.as_bytes().eq_ignore_ascii_case(b"identity"))
    {
        return Err(error("server returned a non-identity content encoding"));
    }
    Ok(())
}

fn strong_etag(reply: &Response) -> Option<HeaderValue> {
    let mut tags = reply.headers().get_all(header::ETAG).iter();
    let tag = tags.next()?;
    if tags.next().is_some() {
        return None;
    }
    let b = tag.as_bytes();
    (b.len() >= 2
        && b[0] == b'"'
        && b[b.len() - 1] == b'"'
        && b[1..b.len() - 1]
            .iter()
            .all(|x| *x == 0x21 || (0x23..=0x7e).contains(x) || *x >= 0x80))
    .then(|| tag.clone())
}

fn content_range(reply: &Response) -> Result<(u64, u64, u64)> {
    let mut values = reply.headers().get_all(header::CONTENT_RANGE).iter();
    let value = values
        .next()
        .ok_or_else(|| error("missing Content-Range"))?;
    if values.next().is_some() {
        return Err(error("duplicate Content-Range"));
    }
    let (unit, range) = value
        .to_str()?
        .split_once(' ')
        .ok_or_else(|| error("invalid Content-Range"))?;
    if !unit.eq_ignore_ascii_case("bytes") {
        return Err(error("unexpected Content-Range unit"));
    }
    let (span, total) = range
        .split_once('/')
        .ok_or_else(|| error("invalid Content-Range"))?;
    let (first, last) = span
        .split_once('-')
        .ok_or_else(|| error("invalid Content-Range span"))?;
    fn number(s: &str) -> Result<u64> {
        if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
            return Err(error("invalid Content-Range number"));
        }
        Ok(s.parse()?)
    }
    let parsed = (number(first)?, number(last)?, number(total)?);
    if parsed.0 > parsed.1 || parsed.1 >= parsed.2 {
        return Err(error("invalid Content-Range bounds"));
    }
    Ok(parsed)
}

const WRITE_BUFFER: usize = 256 * 1024;
const HASH_BUFFER: usize = 1024 * 1024;

async fn write_body(
    mut reply: Response,
    file: &mut File,
    expected: Option<u64>,
    limiter: &RateLimiter,
    needs_digest: bool,
) -> Result<(u64, Option<String>)> {
    identity(&reply)?;
    let mut count = 0u64;
    let mut digest = needs_digest.then(Sha256::new);
    // Reqwest may deliver many small frames; coalesce them into bounded disk
    // writes. Each attempt owns its buffer, so a retry never flushes stale bytes.
    let capacity = expected
        .map(|size| size.min(WRITE_BUFFER as u64) as usize)
        .unwrap_or(WRITE_BUFFER);
    let mut writer = BufWriter::with_capacity(capacity, file);
    while let Some(chunk) = reply.chunk().await.map_err(|e| e.without_url())? {
        count = count
            .checked_add(chunk.len() as u64)
            .ok_or_else(|| error("byte count overflow"))?;
        if expected.is_some_and(|n| count > n) {
            return Err(error("response body exceeds requested size"));
        }
        limiter.acquire(chunk.len()).await;
        writer.write_all(&chunk).await?;
        if let Some(digest) = &mut digest {
            digest.update(&chunk);
        }
    }
    if expected.is_some_and(|n| n != count) {
        return Err(error("response body shorter than expected"));
    }
    writer.flush().await?;
    Ok((
        count,
        digest.map(|digest| format!("{:x}", digest.finalize())),
    ))
}

async fn hash_file(mut file: std::fs::File, offset: u64, mut remaining: u64) -> io::Result<String> {
    // One blocking task for the whole scan instead of one async filesystem
    // dispatch per buffer. In every case read exactly the validated byte range.
    tokio::task::spawn_blocking(move || {
        file.seek(SeekFrom::Start(offset))?;
        let mut buffer = vec![0; remaining.min(HASH_BUFFER as u64) as usize];
        let mut digest = Sha256::new();
        while remaining > 0 {
            let count = remaining.min(buffer.len() as u64) as usize;
            file.read_exact(&mut buffer[..count])?;
            digest.update(&buffer[..count]);
            remaining -= count as u64;
        }
        Ok(format!("{:x}", digest.finalize()))
    })
    .await
    .map_err(io::Error::other)?
}

fn split(total: u64, workers: usize) -> Vec<(u64, u64)> {
    let workers = (workers as u64).min(total);
    if workers == 0 {
        return vec![];
    }
    let (each, extra) = (total / workers, total % workers);
    let mut start = 0;
    (0..workers)
        .map(|i| {
            let end = start + each + u64::from(i < extra);
            let span = (start, end - 1);
            start = end;
            span
        })
        .collect()
}

pub async fn download(options: DownloadOptions) -> Result<DownloadReport> {
    let report = transfer(TransferOptions {
        url: options.url,
        output: options.output,
        workers: options.workers,
        resume: false,
        expected_sha256: None,
        rate_limit: None,
        adaptive: false,
    })
    .await?;
    Ok(DownloadReport {
        bytes: report.bytes,
        workers: report.workers,
        elapsed: report.elapsed,
    })
}

const RETRY_MAX: u64 = 3;
const MAX_RETRY_AFTER: Duration = Duration::from_secs(30);

#[derive(Debug)]
struct RetryStatus {
    status: StatusCode,
    delay: Option<Duration>,
}

impl std::fmt::Display for RetryStatus {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "server returned HTTP {}", self.status)
    }
}

impl std::error::Error for RetryStatus {}

fn check_status(reply: &Response) -> Result<()> {
    let status = reply.status();
    if matches!(status.as_u16(), 408 | 429 | 500 | 502 | 503 | 504) {
        let delay = reply.headers().get(header::RETRY_AFTER).and_then(|v| {
            let s = v.to_str().ok()?;
            s.parse::<u64>().ok().map(Duration::from_secs).or_else(|| {
                httpdate::parse_http_date(s)
                    .ok()
                    .map(|time| time.duration_since(SystemTime::now()).unwrap_or_default())
            })
        });
        return Err(Box::new(RetryStatus { status, delay }));
    }
    Ok(())
}

async fn retry<T, F, Fut>(counter: &AtomicU64, mut call: F) -> Result<T>
where
    F: FnMut() -> Fut,
    Fut: std::future::Future<Output = Result<T>>,
{
    for attempt in 0..=RETRY_MAX {
        match call().await {
            Ok(value) => return Ok(value),
            Err(err) => {
                let fallback = Duration::from_millis(250 << attempt);
                let delay = if let Some(status) = err.downcast_ref::<RetryStatus>() {
                    status.delay.unwrap_or(fallback).max(fallback)
                } else if err.downcast_ref::<reqwest::Error>().is_some_and(|e| {
                    !e.is_redirect()
                        && (e.is_timeout()
                            || e.is_connect()
                            || e.is_body()
                            || e.is_decode()
                            || e.is_request())
                }) {
                    fallback
                } else {
                    return Err(err);
                };
                if attempt == RETRY_MAX || delay > MAX_RETRY_AFTER {
                    return Err(err);
                }
                counter.fetch_add(1, Ordering::Relaxed);
                tokio::time::sleep(delay).await;
            }
        }
    }
    unreachable!()
}

fn valid_http_url(url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https")
        && url.username().is_empty()
        && url.password().is_none()
}

fn http_client(follow_redirects: bool) -> Result<Client> {
    let policy = if follow_redirects {
        redirect::Policy::custom(|attempt| {
            if !valid_http_url(attempt.url())
                || attempt.previous().len() > 5
                || attempt.previous().last().is_some_and(|prev| {
                    prev.scheme() == "https" && attempt.url().scheme() != "https"
                })
            {
                return attempt.error("unsafe redirect or too many redirects");
            }
            attempt.follow()
        })
    } else {
        redirect::Policy::none()
    };
    Ok(Client::builder()
        .redirect(policy)
        .referer(false)
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(30))
        .no_gzip()
        .no_brotli()
        .no_deflate()
        .no_zstd()
        .build()?)
}

fn get(client: &Client, url: &Url) -> reqwest::RequestBuilder {
    client
        .get(url.clone())
        .header(header::ACCEPT_ENCODING, "identity")
}

async fn send(request: reqwest::RequestBuilder) -> Result<Response> {
    let reply = request.send().await.map_err(|e| e.without_url())?;
    check_status(&reply)?;
    Ok(reply)
}

struct FileIdentity {
    url: Url,
    size: u64,
    etag: HeaderValue,
}

enum Storage {
    Temporary(tempfile::NamedTempFile),
    Resume(ResumeState),
}

impl Storage {
    fn open(&self) -> io::Result<std::fs::File> {
        match self {
            Self::Temporary(stage) => stage.reopen(),
            Self::Resume(state) => state.open_data(),
        }
    }
    fn publish(self, output: &std::path::Path) -> io::Result<()> {
        match self {
            Self::Temporary(stage) => stage
                .persist_noclobber(output)
                .map(|_| ())
                .map_err(|err| err.error),
            Self::Resume(state) => state.publish(output),
        }
    }
}

fn make_stage(output: &std::path::Path) -> Result<Storage> {
    let parent = output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| std::path::Path::new("."));
    Ok(Storage::Temporary(
        tempfile::Builder::new()
            .prefix(".fastget-")
            .tempfile_in(parent)?,
    ))
}

fn persistent_ranges(size: u64) -> Vec<(u64, u64)> {
    // Bound the number of manifest records even with extremely large objects.
    let step = (8 * 1024 * 1024).max(size.div_ceil(16384));
    split(size, size.div_ceil(step) as usize)
}

fn identity_key(initial: &Url, target: &FileIdentity, ranges: &[(u64, u64)]) -> String {
    let mut digest = Sha256::new();
    for field in [
        initial.as_str().as_bytes(),
        target.url.as_str().as_bytes(),
        target.etag.as_bytes(),
    ] {
        digest.update((field.len() as u64).to_be_bytes());
        digest.update(field);
    }
    digest.update(target.size.to_be_bytes());
    for (start, end) in ranges {
        digest.update(start.to_be_bytes());
        digest.update(end.to_be_bytes());
    }
    format!("{:x}", digest.finalize())
}

async fn range_part(
    client: &Client,
    target: &FileIdentity,
    (start, end): (u64, u64),
    file: &mut File,
    limiter: &RateLimiter,
    needs_digest: bool,
) -> Result<(u64, Option<String>)> {
    let reply = send(
        get(client, &target.url)
            .header(header::RANGE, format!("bytes={start}-{end}"))
            .header(header::IF_MATCH, target.etag.clone()),
    )
    .await?;
    if reply.status() != StatusCode::PARTIAL_CONTENT
        || content_range(&reply)? != (start, end, target.size)
        || strong_etag(&reply).as_ref() != Some(&target.etag)
    {
        return Err(error("invalid range response or representation changed"));
    }
    let expected = end - start + 1;
    if length(&reply)?.is_some_and(|n| n != expected) {
        return Err(error("range Content-Length does not match"));
    }
    file.seek(SeekFrom::Start(start)).await?;
    write_body(reply, file, Some(expected), limiter, needs_digest).await
}

async fn full_body(
    reply: Response,
    stage: &Storage,
    limiter: &RateLimiter,
) -> Result<(u64, String)> {
    if reply.status() != StatusCode::OK {
        return Err(error(format!("download returned HTTP {}", reply.status())));
    }
    if reply.headers().contains_key(header::CONTENT_RANGE) {
        return Err(error("full response unexpectedly contains Content-Range"));
    }
    let expected = length(&reply)?;
    let mut file = File::from_std(stage.open()?);
    file.set_len(0).await?;
    let (bytes, digest) = write_body(reply, &mut file, expected, limiter, true).await?;
    Ok((
        bytes,
        digest.ok_or_else(|| error("missing full response digest"))?,
    ))
}

pub async fn transfer(options: TransferOptions) -> Result<TransferReport> {
    transfer_with_progress(options, |_, _| {}).await
}

/// Receives validated staged bytes and total byte count. This is not a
/// publication notification: the final SHA-256 check may still fail.
pub async fn transfer_with_progress(
    options: TransferOptions,
    progress: impl Fn(u64, u64) + Send + Sync,
) -> Result<TransferReport> {
    let started = Instant::now();
    if !(1..=16).contains(&options.workers) {
        return Err(error("worker count must be between 1 and 16"));
    }
    if options.rate_limit == Some(0) {
        return Err(error("rate limit must be greater than zero"));
    }
    if options
        .expected_sha256
        .as_deref()
        .is_some_and(|s| s.len() != 64 || !s.bytes().all(|x| x.is_ascii_hexdigit()))
    {
        return Err(error("expected SHA-256 must have 64 hexadecimal digits"));
    }
    let url = Url::parse(&options.url).map_err(|_| error("invalid download URL"))?;
    if !valid_http_url(&url) {
        return Err(error("use an HTTP(S) URL without credentials"));
    }
    match options.output.symlink_metadata() {
        Ok(_) => return Err(error("output path already exists")),
        Err(err) if err.kind() == io::ErrorKind::NotFound => (),
        Err(err) => return Err(err.into()),
    }
    let client = http_client(true)?;
    let limiter = RateLimiter::new(options.rate_limit);
    let retries = AtomicU64::new(0);
    let mut reused_bytes = 0;
    let mut fallback = None;
    let mut target = None;

    if options.workers > 1 || options.resume {
        let probe = retry(&retries, || {
            send(get(&client, &url).header(header::RANGE, "bytes=0-0"))
        })
        .await?;
        match probe.status() {
            StatusCode::OK => fallback = Some(probe),
            StatusCode::PARTIAL_CONTENT => {
                identity(&probe)?;
                let (first, last, size) = content_range(&probe)?;
                if (first, last) != (0, 0) {
                    return Err(error("server did not honor 0-0 probe"));
                }
                if let Some(etag) = strong_etag(&probe).filter(|_| size > 1 || options.resume) {
                    target = Some(FileIdentity {
                        url: probe.url().clone(),
                        size,
                        etag,
                    });
                }
            }
            StatusCode::RANGE_NOT_SATISFIABLE => (),
            status => return Err(error(format!("range probe returned HTTP {status}"))),
        }
    }

    let (stage, bytes, workers, sha256) = if let Some(target) = target {
        let ranges = if options.resume || options.adaptive {
            persistent_ranges(target.size)
        } else {
            split(target.size, options.workers)
        };
        let mut stage = if options.resume {
            Storage::Resume(ResumeState::open(
                &options.output,
                &identity_key(&url, &target, &ranges),
                ranges.len(),
                target.size,
            )?)
        } else {
            let stage = make_stage(&options.output)?;
            stage.open()?.set_len(target.size)?;
            stage
        };
        let mut pending = Vec::new();
        let mut verified = 0;
        progress(0, target.size);
        for (ix, &(first, last)) in ranges.iter().enumerate() {
            if let Storage::Resume(state) = &mut stage {
                if let Some(saved) = state.completed()[ix].as_deref() {
                    let len = last - first + 1;
                    match hash_file(state.open_data()?, first, len).await {
                        Ok(actual) if actual == saved => {
                            reused_bytes += len;
                            verified += len;
                            progress(verified, target.size);
                            continue;
                        }
                        Ok(_) => (),
                        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => (),
                        Err(e) => return Err(e.into()),
                    }
                    state.clear(ix)?;
                }
            }
            pending.push(ix);
        }
        let direct = http_client(false)?;
        let adaptive = &mut Adaptive::new(
            options.workers,
            options.adaptive && options.rate_limit.is_none(),
        );
        let mut peak = 0;
        let mut offset = 0;
        let needs_digest = matches!(stage, Storage::Resume(_));
        while offset < pending.len() {
            let end = (offset + adaptive.workers()).min(pending.len());
            // Open all handles before polling futures so manifest can be updated independently;
            // each handle has its own file cursor.
            let mut jobs = Vec::new();
            for &ix in &pending[offset..end] {
                jobs.push((ix, stage.open()?));
            }
            let wave_started = Instant::now();
            let before = retries.load(Ordering::Relaxed);
            let cap = jobs.len();
            peak = peak.max(cap);
            let mut wave_bytes = 0;
            let direct = &direct;
            let target = &target;
            let limiter = &limiter;
            let retries = &retries;
            let ranges = &ranges;
            let mut active = stream::iter(jobs.into_iter().map(|(ix, file)| async move {
                let file = tokio::sync::Mutex::new(File::from_std(file));
                let span = ranges[ix];
                let (count, digest) = retry(retries, || async {
                    let mut handle = file.lock().await;
                    range_part(direct, target, span, &mut handle, limiter, needs_digest).await
                })
                .await?;
                Ok::<_, Error>((ix, count, digest))
            }))
            .buffer_unordered(cap);
            while let Some(result) = active.next().await {
                let (ix, count, digest) = result?;
                wave_bytes += count;
                if let Storage::Resume(state) = &mut stage {
                    state.record(
                        ix,
                        digest.ok_or_else(|| error("missing resume part digest"))?,
                    )?;
                }
                verified += count;
                progress(verified, target.size);
            }
            adaptive.observe(
                wave_bytes,
                wave_started.elapsed(),
                retries.load(Ordering::Relaxed) != before,
            );
            offset = end;
        }
        let digest = hash_file(stage.open()?, 0, target.size).await?;
        (stage, target.size, peak, digest)
    } else {
        let stage = make_stage(&options.output)?;
        // A successful 200 probe is already the first sequential attempt.
        let fallback = tokio::sync::Mutex::new(fallback);
        let (bytes, digest) = retry(&retries, || async {
            let initial = fallback.lock().await.take();
            let reply = match initial {
                Some(reply) => reply,
                None => send(get(&client, &url)).await?,
            };
            full_body(reply, &stage, &limiter).await
        })
        .await?;
        progress(bytes, bytes);
        (stage, bytes, 1, digest)
    };
    if options
        .expected_sha256
        .as_ref()
        .is_some_and(|expected| !sha256.eq_ignore_ascii_case(expected))
    {
        return Err(error("download SHA-256 mismatch; output not published"));
    }
    stage.open()?.sync_all()?;
    stage.publish(&options.output)?;
    Ok(TransferReport {
        bytes,
        workers,
        elapsed: started.elapsed(),
        sha256,
        reused_bytes,
        retries: retries.load(Ordering::Relaxed),
    })
}

#[cfg(test)]
mod tests {
    use super::split;
    #[test]
    fn inclusive_ranges_are_balanced() {
        assert_eq!(split(10, 3), [(0, 3), (4, 6), (7, 9)]);
        assert_eq!(split(2, 4), [(0, 0), (1, 1)]);
        assert_eq!(split(0, 3), []);
        let ranges = split(u64::MAX, 32);
        assert_eq!(ranges.last().unwrap().1, u64::MAX - 1);
    }
}
