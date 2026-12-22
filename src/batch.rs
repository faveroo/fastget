use super::{parse_hash, parse_workers, run, sanitized, Error, Report};
use clap::Args;
use fastget::TransferOptions;
use futures_util::{stream, StreamExt};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    fs::{self, File},
    io::{self, Read, Write},
    path::{Component, Path, PathBuf},
    time::Instant,
};

const MAX_MANIFEST_BYTES: u64 = 1024 * 1024;
const MAX_JOBS: usize = 128;

#[derive(Args)]
pub struct Options {
    /// JSON manifest path.
    manifest: PathBuf,
    /// Root directory for all output paths.
    #[arg(long)]
    output_dir: PathBuf,
    /// Maximum concurrently running downloads (1–8).
    #[arg(long, default_value_t = 2, value_parser = clap::value_parser!(u8).range(1..=8))]
    jobs: u8,
    /// Optional private directory for the verified SHA-256 cache.
    #[arg(long)]
    cache_dir: Option<PathBuf>,
    /// Emit a machine-readable summary.
    #[arg(long)]
    pub json: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    jobs: Vec<Entry>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    url: String,
    output: String,
    sha256: String,
    workers: Option<usize>,
}

#[derive(Serialize)]
pub struct Outcome {
    pub job: usize,
    pub report: Option<Report>,
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cache_warning: Option<String>,
}

fn invalid(s: impl Into<String>) -> Error {
    io::Error::new(io::ErrorKind::InvalidInput, s.into()).into()
}

fn safe_output(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 512
        && s.split('/').all(|part| {
            let lower = part.to_ascii_lowercase();
            let stem = part.split('.').next().unwrap_or("").to_ascii_uppercase();
            !part.is_empty()
                && part != "."
                && part != ".."
                && !lower.starts_with(".fastget-")
                && !lower.ends_with(".fastget-state")
                && !part.ends_with(['.', ' '])
                && !part.chars().any(|c| {
                    c.is_control() || matches!(c, '\\' | ':' | '<' | '>' | '"' | '|' | '?' | '*')
                })
                && !matches!(
                    stem.as_str(),
                    "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
                )
                && !["COM", "LPT"].iter().any(|p| {
                    stem.strip_prefix(*p).is_some_and(|n| {
                        matches!(
                            n,
                            "0" | "1"
                                | "2"
                                | "3"
                                | "4"
                                | "5"
                                | "6"
                                | "7"
                                | "8"
                                | "9"
                                | "¹"
                                | "²"
                                | "³"
                        )
                    })
                })
        })
}

// Validate every existing path component; do not accept junctions on Windows.
fn link(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        meta.file_attributes() & 0x400 != 0
    }
    #[cfg(not(windows))]
    {
        meta.file_type().is_symlink()
    }
}
fn dir_without_links(path: &Path) -> Result<PathBuf, Error> {
    let absolute = if path.is_absolute() {
        path.to_owned()
    } else {
        std::env::current_dir()?.join(path)
    };
    let mut cursor = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::ParentDir => {
                return Err(invalid(
                    "parent components are not allowed in output or cache roots",
                ))
            }
            Component::CurDir => continue,
            Component::Prefix(_) => {
                cursor.push(component);
                continue;
            }
            _ => cursor.push(component),
        }
        match fs::symlink_metadata(&cursor) {
            Ok(meta) if !link(&meta) && meta.is_dir() => (),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                fs::create_dir(&cursor).or_else(|e| {
                    if e.kind() == io::ErrorKind::AlreadyExists {
                        Ok(())
                    } else {
                        Err(e)
                    }
                })?;
                let meta = fs::symlink_metadata(&cursor)?;
                if link(&meta) || !meta.is_dir() {
                    return Err(invalid("path includes a link or non-directory"));
                }
            }
            Ok(_) => return Err(invalid("path includes a link or non-directory")),
            Err(e) => return Err(e.into()),
        }
    }
    Ok(cursor)
}

fn verify_and_copy(
    source: &Path,
    destination: &Path,
    expected: &str,
) -> Result<Option<u64>, Error> {
    let meta = match fs::symlink_metadata(source) {
        Ok(meta) => meta,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    };
    if link(&meta) || !meta.is_file() {
        return Err(invalid("cache input is not a regular file"));
    }
    let mut input = super::cache_cli::open_for_copy(source)?;
    let mut tempfile = tempfile::Builder::new()
        .prefix(".fastget-cache-")
        .tempfile_in(
            destination
                .parent()
                .ok_or_else(|| invalid("invalid copy destination"))?,
        )?;
    let mut hash = Sha256::new();
    let mut bytes = 0u64;
    let mut buf = [0u8; 64 * 1024];
    loop {
        let read = input.read(&mut buf)?;
        if read == 0 {
            break;
        }
        tempfile.write_all(&buf[..read])?;
        hash.update(&buf[..read]);
        bytes = bytes
            .checked_add(read as u64)
            .ok_or_else(|| invalid("copy size overflow"))?;
    }
    if format!("{:x}", hash.finalize()) != expected {
        return Ok(None);
    }
    tempfile.as_file().sync_all()?;
    tempfile
        .persist_noclobber(destination)
        .map_err(|e| e.error)?;
    Ok(Some(bytes))
}

fn root_or_descendant(a: &Path, b: &Path) -> bool {
    a.starts_with(b) || b.starts_with(a)
}

pub async fn execute(options: Options) -> Result<Vec<Outcome>, Error> {
    let manifest = parse_manifest(&options.manifest)?;
    let output_dir = dir_without_links(&options.output_dir)?;
    let cache_dir = options
        .cache_dir
        .map(|p| dir_without_links(&p))
        .transpose()?;
    if cache_dir
        .as_ref()
        .is_some_and(|cache| root_or_descendant(cache, &output_dir))
    {
        return Err(invalid("output and cache directories must not overlap"));
    }
    let mut prepared = Vec::with_capacity(manifest.jobs.len());
    for (i, entry) in manifest.jobs.into_iter().enumerate() {
        let output = output_dir.join(&entry.output);
        dir_without_links(
            output
                .parent()
                .ok_or_else(|| invalid("missing output parent"))?,
        )?;
        match fs::symlink_metadata(&output) {
            Ok(_) => return Err(invalid(format!("job {} output already exists", i + 1))),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(e) => return Err(e.into()),
        }
        prepared.push((i + 1, entry, output));
    }
    let mut results: Vec<_> = stream::iter(prepared)
        .map(|(job, entry, output)| {
            let cache = cache_dir.as_ref().map(|dir| dir.join(&entry.sha256));
            async move {
                match execute_one(entry, output, cache).await {
                    Ok((report, cache_warning)) => Outcome {
                        job,
                        report: Some(report),
                        error: None,
                        cache_warning,
                    },
                    Err(error) => Outcome {
                        job,
                        report: None,
                        error: Some(sanitized(error)),
                        cache_warning: None,
                    },
                }
            }
        })
        .buffer_unordered(usize::from(options.jobs))
        .collect()
        .await;
    results.sort_by_key(|report| report.job);
    Ok(results)
}

fn parse_manifest(path: &Path) -> Result<Manifest, Error> {
    if !fs::metadata(path)?.is_file() {
        return Err(invalid("manifest is not a regular file"));
    }
    let mut body = Vec::new();
    File::open(path)?
        .take(MAX_MANIFEST_BYTES + 1)
        .read_to_end(&mut body)?;
    if body.len() as u64 > MAX_MANIFEST_BYTES {
        return Err(invalid("manifest exceeds 1 MiB"));
    }
    let mut manifest: Manifest = serde_json::from_slice(&body).map_err(|e| {
        invalid(format!(
            "invalid manifest near line {}, column {}",
            e.line(),
            e.column()
        ))
    })?;
    if manifest.jobs.is_empty() || manifest.jobs.len() > MAX_JOBS {
        return Err(invalid("manifest requires 1–128 jobs"));
    }
    let mut seen = BTreeSet::new();
    for (i, job) in manifest.jobs.iter_mut().enumerate() {
        let n = i + 1;
        if !safe_output(&job.output) {
            return Err(invalid(format!("job {n} has an invalid relative output")));
        }
        let name = job.output.to_lowercase();
        if !seen.insert(name) {
            return Err(invalid(format!("job {n} repeats an output")));
        }
        job.sha256 = parse_hash(&job.sha256).map_err(|e| invalid(format!("job {n}: {e}")))?;
        if let Some(workers) = job.workers {
            parse_workers(&workers.to_string()).map_err(|e| invalid(format!("job {n}: {e}")))?;
        }
        let valid_url = reqwest::Url::parse(&job.url).is_ok_and(|url| {
            matches!(url.scheme(), "https" | "http")
                && url.host().is_some()
                && url.username().is_empty()
                && url.password().is_none()
        });
        if !valid_url {
            return Err(invalid(format!(
                "job {n} requires an HTTP(S) URL without user info"
            )));
        }
    }
    if seen.iter().any(|name| {
        let prefix = format!("{name}/");
        seen.range(prefix.clone()..)
            .next()
            .is_some_and(|entry| entry.starts_with(&prefix))
    }) {
        return Err(invalid(
            "a manifest output cannot be the directory of another output",
        ));
    }
    Ok(manifest)
}

async fn execute_one(
    entry: Entry,
    output: PathBuf,
    cache: Option<PathBuf>,
) -> Result<(Report, Option<String>), Error> {
    let start = Instant::now();
    let mut cache_warning = None;
    if let Some(cache_path) = &cache {
        let (source, target, expected) = (cache_path.clone(), output.clone(), entry.sha256.clone());
        match tokio::task::spawn_blocking(move || verify_and_copy(&source, &target, &expected))
            .await?
        {
            Ok(Some(bytes)) => {
                return Ok((
                    Report {
                        bytes,
                        workers: 0,
                        elapsed_seconds: start.elapsed().as_secs_f64(),
                        sha256: entry.sha256,
                        reused_bytes: bytes,
                        retries: 0,
                        cache_hit: true,
                    },
                    None,
                ))
            }
            Ok(None) => (),
            Err(_) => cache_warning = Some("Cache read failed; trying the original URL.".into()),
        }
    }
    let report = run(TransferOptions {
        url: entry.url,
        output: output.clone(),
        workers: entry.workers.unwrap_or(4),
        resume: true,
        expected_sha256: Some(entry.sha256.clone()),
        rate_limit: None,
        adaptive: false,
    })
    .await?;
    if let Some(destination) = cache {
        let expected = entry.sha256;
        let result = tokio::task::spawn_blocking(move || {
            if fs::symlink_metadata(&destination).is_ok() {
                return Ok(Some(0));
            }
            verify_and_copy(&output, &destination, &expected)
        })
        .await;
        if !matches!(result, Ok(Ok(Some(_)))) {
            cache_warning = Some("Download verified; the cache could not be updated.".into());
        }
    }
    Ok((report, cache_warning))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reject_nonportable_paths() {
        for bad in [
            "",
            "/absolute",
            "..",
            "a/../b",
            "a//b",
            "a/./b",
            "C:\\drive",
            "a\\b",
            "a:stream",
            "NUL.txt",
            "aux",
            "a. ",
            "dir/COM¹.log",
            ".image.Fastget-State/data.part",
            "sub/.Fastget-partial",
        ] {
            assert!(!safe_output(bad), "{bad:?} unexpectedly allowed");
        }
        assert!(safe_output("folder/test.txt"));
    }
}
