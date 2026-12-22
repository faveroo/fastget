use futures_util::future::try_join_all;
use reqwest::{
    header::{self, HeaderValue},
    redirect, Client, Response, StatusCode, Url,
};
use std::{
    io::{self, SeekFrom},
    path::PathBuf,
    time::{Duration, Instant},
};
use tokio::{
    fs::File,
    io::{AsyncSeekExt, AsyncWriteExt},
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

async fn write_body(mut reply: Response, file: &mut File, expected: Option<u64>) -> Result<u64> {
    identity(&reply)?;
    let mut count = 0u64;
    while let Some(chunk) = reply.chunk().await.map_err(|e| e.without_url())? {
        count = count
            .checked_add(chunk.len() as u64)
            .ok_or_else(|| error("byte count overflow"))?;
        if expected.is_some_and(|n| count > n) {
            return Err(error("response body exceeds requested size"));
        }
        file.write_all(&chunk).await?;
    }
    file.flush().await?;
    if expected.is_some_and(|n| n != count) {
        return Err(error("response body shorter than expected"));
    }
    Ok(count)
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
    let started = Instant::now();
    if !(1..=16).contains(&options.workers) {
        return Err(error("worker count must be between 1 and 16"));
    }
    let url = Url::parse(&options.url).map_err(|_| error("invalid download URL"))?;
    if !matches!(url.scheme(), "http" | "https")
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return Err(error("use an HTTP(S) URL without credentials"));
    }
    if options.output.symlink_metadata().is_ok() {
        return Err(error("output path already exists"));
    }
    let parent = options
        .output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| std::path::Path::new("."));
    let stage = tempfile::Builder::new()
        .prefix(".fastget-")
        .tempfile_in(parent)?;
    let client = Client::builder()
        .redirect(redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(30))
        .no_gzip()
        .no_brotli()
        .no_deflate()
        .no_zstd()
        .build()?;
    let get = || {
        client
            .get(url.clone())
            .header(header::ACCEPT_ENCODING, "identity")
    };
    let send = |request: reqwest::RequestBuilder| async move {
        request.send().await.map_err(|e| e.without_url())
    };
    let mut sequential = None;
    let mut parallel = None;

    if options.workers > 1 {
        let probe = send(get().header(header::RANGE, "bytes=0-0")).await?;
        match probe.status() {
            StatusCode::OK => sequential = Some(probe),
            StatusCode::PARTIAL_CONTENT => {
                identity(&probe)?;
                let (first, last, total) = content_range(&probe)?;
                if (first, last) != (0, 0) {
                    return Err(error("server did not honor 0-0 probe"));
                }
                if let Some(etag) = strong_etag(&probe).filter(|_| total > 1) {
                    parallel = Some((total, etag));
                }
            }
            StatusCode::RANGE_NOT_SATISFIABLE => (),
            status => return Err(error(format!("range probe returned HTTP {status}"))),
        }
    }

    let (bytes, workers) = if let Some((total, etag)) = parallel {
        let ranges = split(total, options.workers);
        stage.as_file().set_len(total)?;
        let jobs = ranges.iter().map(|&(start, end)| {
            let request = get()
                .header(header::RANGE, format!("bytes={start}-{end}"))
                .header(header::IF_MATCH, etag.clone());
            let file = stage.reopen();
            let etag = &etag;
            async move {
                let reply = send(request).await?;
                if reply.status() != StatusCode::PARTIAL_CONTENT
                    || content_range(&reply)? != (start, end, total)
                    || strong_etag(&reply).as_ref() != Some(etag)
                {
                    return Err(error("invalid range response or representation changed"));
                }
                let expected = end - start + 1;
                if length(&reply)?.is_some_and(|n| n != expected) {
                    return Err(error("range Content-Length does not match"));
                }
                let mut file = File::from_std(file?);
                file.seek(SeekFrom::Start(start)).await?;
                write_body(reply, &mut file, Some(expected)).await
            }
        });
        try_join_all(jobs).await?;
        (total, ranges.len())
    } else {
        let reply = match sequential {
            Some(reply) => reply,
            None => send(get()).await?,
        };
        if reply.status() != StatusCode::OK {
            return Err(error(format!("download returned HTTP {}", reply.status())));
        }
        if reply.headers().contains_key(header::CONTENT_RANGE) {
            return Err(error("full response unexpectedly contains Content-Range"));
        }
        let expected = length(&reply)?;
        let mut file = File::from_std(stage.reopen()?);
        let bytes = write_body(reply, &mut file, expected).await?;
        (bytes, 1)
    };
    stage.as_file().sync_all()?;
    stage
        .persist_noclobber(&options.output)
        .map_err(|err| err.error)?;
    Ok(DownloadReport {
        bytes,
        workers,
        elapsed: started.elapsed(),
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
