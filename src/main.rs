mod batch;
mod cache_cli;
use std::{
    io::{self, IsTerminal, Read},
    path::PathBuf,
    process::ExitCode,
    sync::Mutex,
    time::Instant,
};

use clap::{Args, Parser, Subcommand};
use fastget::{discard_state, inspect_state, transfer, transfer_with_auth, TransferOptions};
use reqwest::header::HeaderValue;
use serde::Serialize;

#[derive(Parser)]
#[command(
    version,
    about = "Download files over HTTP(S), using parallel ranges when supported.",
    args_conflicts_with_subcommands = true,
    subcommand_negates_reqs = true
)]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
    #[command(flatten)]
    download: Download,
}

#[derive(Subcommand)]
enum Command {
    /// Download verified files from a JSON manifest.
    Manifest(batch::Options),
    /// Inspect saved metadata for an interrupted download.
    Status(StateCommand),
    /// Discard saved partial data for exactly one output.
    Discard(DiscardCommand),
    /// Inspect or remove entries from a verified artifact cache.
    Cache(cache_cli::Cache),
}

#[derive(Args)]
struct Download {
    /// The HTTP or HTTPS URL of the file.
    #[arg(required_unless_present = "url_env", conflicts_with = "url_env")]
    url: Option<String>,
    /// Read the URL from an environment variable rather than command arguments.
    #[arg(long, value_name = "NAME")]
    url_env: Option<String>,
    /// Read a bearer token from an environment variable (HTTPS only).
    #[arg(long, value_name = "NAME", conflicts_with = "bearer_stdin")]
    bearer_env: Option<String>,
    /// Read one line containing a bearer token from standard input (HTTPS only).
    #[arg(long)]
    bearer_stdin: bool,
    /// Destination file (defaults to the original URL's safe final filename).
    #[arg(short, long, value_name = "PATH")]
    output: Option<PathBuf>,
    /// Maximum parallel requests; use 1 to download sequentially.
    #[arg(short, long, default_value_t = 4, value_parser = parse_workers)]
    workers: usize,
    /// Disable persistent partial downloads.
    #[arg(long)]
    no_resume: bool,
    /// Verify against an expected SHA-256 digest.
    #[arg(long, value_parser = parse_hash)]
    sha256: Option<String>,
    /// Maximum aggregate transfer rate in bytes per second.
    #[arg(long, value_parser = clap::value_parser!(u64).range(1..))]
    max_rate: Option<u64>,
    /// Adjust active concurrency during download.
    #[arg(long)]
    adaptive: bool,
    /// Emit structured JSON rather than a human-readable summary.
    #[arg(long)]
    json: bool,
}

#[derive(Args)]
struct StateCommand {
    /// Exact output path used when starting the download.
    #[arg(short, long, value_name = "PATH")]
    output: PathBuf,
    /// Emit structured JSON.
    #[arg(long)]
    json: bool,
}

#[derive(Args)]
struct DiscardCommand {
    #[command(flatten)]
    state: StateCommand,
    /// Confirm discarding partial data for this output.
    #[arg(long)]
    yes: bool,
}
fn invalid(message: &'static str) -> Error {
    io::Error::new(io::ErrorKind::InvalidInput, message).into()
}

// Decode percent escapes exactly once. URL paths do not use form-encoding,
// so '+' is a literal plus rather than a space.
fn decode_segment(segment: &str) -> Option<Vec<u8>> {
    let bytes = segment.as_bytes();
    let mut decoded = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' {
            let high = char::from(*bytes.get(index + 1)?).to_digit(16)?;
            let low = char::from(*bytes.get(index + 2)?).to_digit(16)?;
            decoded.push((high * 16 + low) as u8);
            index += 3;
        } else {
            decoded.push(bytes[index]);
            index += 1;
        }
    }
    Some(decoded)
}

fn safe_filename(name: &str) -> bool {
    // Leave room for the resumable state directory's leading dot and suffix
    // on filesystems with a 255-byte filename component limit.
    if name.is_empty()
        || name.len() > 240
        || name.trim() != name
        || name.ends_with('.')
        || name.chars().any(|ch| {
            ch.is_control()
                || matches!(ch, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*')
                || matches!(ch, '\u{061c}' | '\u{feff}')
                || ('\u{200b}'..='\u{200f}').contains(&ch)
                || ('\u{202a}'..='\u{202e}').contains(&ch)
                || ('\u{2060}'..='\u{206f}').contains(&ch)
        })
    {
        return false;
    }

    // Windows device names are reserved even with an extension. Reject them
    // on all platforms so the inferred destination is portable.
    let stem = name
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    if matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) {
        return false;
    }
    for prefix in ["COM", "LPT"] {
        if stem
            .strip_prefix(prefix)
            .is_some_and(|n| n.chars().count() == 1 && "123456789¹²³".contains(n))
        {
            return false;
        }
    }
    true
}

fn infer_output(url: &str) -> Result<PathBuf, Error> {
    fn no_filename() -> Error {
        invalid("cannot infer a safe filename from the URL; pass --output PATH")
    }

    let parsed = reqwest::Url::parse(url).map_err(|_| no_filename())?;
    if !matches!(parsed.scheme(), "http" | "https")
        || parsed.host_str().is_none()
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || url.trim() != url
        || url.chars().any(char::is_control)
    {
        return Err(no_filename());
    }

    // The URL parser normalizes dot segments and backslashes for HTTP(S).
    // Check the original path first to avoid silently choosing a different
    // local name from an ambiguous input. Ignore the query and fragment.
    let (_, authority_and_path) = url.split_once("://").ok_or_else(no_filename)?;
    let authority_and_path = authority_and_path
        .split(['?', '#'])
        .next()
        .unwrap_or_default();
    if authority_and_path.contains('\\') {
        return Err(no_filename());
    }
    let (authority, path) = authority_and_path.split_once('/').ok_or_else(no_filename)?;
    if authority.is_empty() {
        return Err(no_filename());
    }
    let mut original_name = Vec::new();
    for segment in path.split('/') {
        original_name = decode_segment(segment).ok_or_else(no_filename)?;
        if original_name.as_slice() == b"." || original_name.as_slice() == b".." {
            return Err(no_filename());
        }
    }

    let last = parsed
        .path_segments()
        .and_then(|mut segments| segments.next_back())
        .and_then(decode_segment)
        .ok_or_else(no_filename)?;
    if last != original_name {
        return Err(no_filename());
    }
    let name = String::from_utf8(last).map_err(|_| no_filename())?;
    if !safe_filename(&name) {
        return Err(no_filename());
    }
    Ok(PathBuf::from(name))
}

fn env_secret(name: &str, max: usize) -> Result<String, Error> {
    let mut bytes = name.bytes();
    if !bytes
        .next()
        .is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
        || !bytes.all(|b| b.is_ascii_alphanumeric() || b == b'_')
        || name.len() > 128
    {
        return Err(invalid("invalid environment variable name"));
    }
    let value = std::env::var(name)
        .map_err(|_| invalid("required environment variable is unset or invalid Unicode"))?;
    if value.is_empty() || value.len() > max || value.chars().any(char::is_control) {
        return Err(invalid(
            "environment value is empty, too large, or contains control characters",
        ));
    }
    Ok(value)
}

fn bearer_header(token: &[u8]) -> Result<HeaderValue, Error> {
    let bare = token.split(|b| *b == b'=').next().unwrap_or_default();
    if token.len() > 4096
        || bare.is_empty()
        || !bare
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || b"-._~+/".contains(b))
        || !token[bare.len()..].iter().all(|b| *b == b'=')
    {
        return Err(invalid("invalid bearer token"));
    }
    let mut value = b"Bearer ".to_vec();
    value.extend_from_slice(token);
    let mut header =
        HeaderValue::from_bytes(&value).map_err(|_| invalid("invalid bearer token"))?;
    header.set_sensitive(true);
    Ok(header)
}

fn auth(args: &Download, url: &str) -> Result<Option<HeaderValue>, Error> {
    if args.bearer_env.is_none() && !args.bearer_stdin {
        return Ok(None);
    }
    if !reqwest::Url::parse(url).is_ok_and(|url| url.scheme() == "https") {
        return Err(invalid("bearer authentication requires HTTPS"));
    }
    if !args.no_resume && args.sha256.is_none() {
        return Err(invalid(
            "authenticated resume requires --sha256; use --no-resume to disable resume",
        ));
    }
    let token = if let Some(name) = &args.bearer_env {
        env_secret(name, 4096)?.into_bytes()
    } else {
        let stdin = io::stdin();
        if stdin.is_terminal() {
            return Err(invalid(
                "pipe a bearer token to stdin; interactive input is not accepted",
            ));
        }
        let mut line = Vec::new();
        stdin
            .lock()
            .take(4099)
            .read_to_end(&mut line)
            .map_err(|_| invalid("could not read bearer token from stdin"))?;
        if line.last() == Some(&b'\n') {
            line.pop();
            if line.last() == Some(&b'\r') {
                line.pop();
            }
        }
        line
    };
    bearer_header(&token).map(Some)
}

fn status(args: &StateCommand) -> Result<(), Error> {
    match inspect_state(&args.output) {
        Ok(s) => {
            if args.json {
                println!(
                    "{}",
                    serde_json::json!({"exists":true,"completed_parts":s.completed_parts,
                    "total_parts":s.total_parts,"total_bytes":s.total_bytes,"state_version":s.state_version})
                );
            } else {
                println!("{} of {} parts recorded ({} total bytes). Saved parts are verified when resuming.",
                    s.completed_parts, s.total_parts, s.total_bytes);
            }
            Ok(())
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            if args.json {
                println!("{}", serde_json::json!({"exists":false}));
            } else {
                println!("No saved download state.");
            }
            Ok(())
        }
        Err(e) if e.kind() == io::ErrorKind::WouldBlock => Err(invalid("download state is in use")),
        Err(e) => Err(e.into()),
    }
}

fn discard(args: &DiscardCommand) -> Result<(), Error> {
    if !args.yes {
        return Err(invalid("discard requires --yes for that exact output"));
    }
    discard_state(&args.state.output).map_err(|e| {
        if e.kind() == io::ErrorKind::WouldBlock {
            invalid("download state is in use")
        } else {
            e.into()
        }
    })?;
    if args.state.json {
        println!("{}", serde_json::json!({"discarded":true}));
    } else {
        println!("Saved partial data discarded. The final output was not changed.");
    }
    Ok(())
}

fn parse_workers(input: &str) -> Result<usize, &'static str> {
    match input.parse::<usize>() {
        Ok(n @ 1..=16) => Ok(n),
        _ => Err("workers must be an integer from 1 to 16"),
    }
}
fn parse_hash(input: &str) -> Result<String, &'static str> {
    if input.len() == 64 && input.bytes().all(|c| c.is_ascii_hexdigit()) {
        Ok(input.to_ascii_lowercase())
    } else {
        Err("SHA-256 must be 64 hexadecimal characters")
    }
}

#[derive(Serialize)]
struct Report {
    bytes: u64,
    workers: usize,
    elapsed_seconds: f64,
    sha256: String,
    reused_bytes: u64,
    retries: u64,
    cache_hit: bool,
}

type Error = Box<dyn std::error::Error + Send + Sync>;

async fn run(options: TransferOptions) -> Result<Report, Error> {
    report(transfer(options).await)
}

async fn run_with_auth(
    options: TransferOptions,
    authorization: Option<HeaderValue>,
    terminal: bool,
) -> Result<Report, Error> {
    let displayed = Mutex::new(None::<(u64, u64, Instant, Instant)>);
    let result = transfer_with_auth(
        options,
        |done, total| {
            if !terminal || total == 0 {
                return;
            }
            let mut history = displayed.lock().unwrap_or_else(|e| e.into_inner());
            let now = Instant::now();
            let (baseline, since) = match *history {
                Some((last, _, _, _)) if done == last && done != 0 => return,
                Some((last, _, _, _)) if done < last || done == 0 => (done, now),
                Some((_, _, _, rendered))
                    if done < total && now.duration_since(rendered).as_millis() < 150 =>
                {
                    return
                }
                Some((_, baseline, since, _)) => (baseline, since),
                None => (done, now),
            };
            *history = Some((done, baseline, since, now));
            let percentage = (u128::from(done) * 100 / u128::from(total)).min(100);
            let extra = if done >= total {
                "  Verifying/finalizing…".to_owned()
            } else if done > baseline && now.duration_since(since).as_millis() >= 200 {
                let rate = (done - baseline) as f64 / now.duration_since(since).as_secs_f64();
                let seconds = ((total - done) as f64 / rate).ceil() as u64;
                format!("  ETA ~{}:{:02}", seconds / 60, seconds % 60)
            } else {
                String::new()
            };
            eprint!("\rStaged {done}/{total} bytes ({percentage:3}%){extra: <30}");
        },
        authorization,
    )
    .await;
    if displayed.into_inner().unwrap_or_default().is_some() {
        eprintln!();
    }
    report(result)
}

fn report(result: Result<fastget::TransferReport, Error>) -> Result<Report, Error> {
    let report = result?;
    Ok(Report {
        bytes: report.bytes,
        workers: report.workers,
        elapsed_seconds: report.elapsed.as_secs_f64(),
        sha256: report.sha256,
        reused_bytes: report.reused_bytes,
        retries: report.retries,
        cache_hit: false,
    })
}
fn sanitized(error: Error) -> String {
    let message = match error.downcast::<reqwest::Error>() {
        Ok(error) => error.without_url().to_string(),
        Err(other) => other.to_string(),
    };
    if message.contains("://") || message.chars().any(char::is_control) {
        "transfer failed (details omitted for safety)".into()
    } else {
        message
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    let args = Cli::parse();
    match args.command {
        Some(Command::Manifest(options)) => {
            let json = options.json;
            match batch::execute(options).await {
                Ok(results) => {
                    let failed = results.iter().filter(|r| r.error.is_some()).count();
                    if json {
                        println!("{}", serde_json::json!({"jobs": results, "failed": failed}));
                    } else {
                        for result in &results {
                            if let Some(warning) = &result.cache_warning {
                                eprintln!("Job {}: {warning}", result.job);
                            }
                            if let Some(error) = &result.error {
                                eprintln!("Job {}: {error}", result.job);
                            } else if let Some(report) = &result.report {
                                println!(
                                    "Job {}: {} bytes{}",
                                    result.job,
                                    report.bytes,
                                    if report.cache_hit { " (cache hit)" } else { "" }
                                );
                            }
                        }
                        println!(
                            "{} of {} jobs completed.",
                            results.len() - failed,
                            results.len()
                        );
                    }
                    if failed == 0 {
                        ExitCode::SUCCESS
                    } else {
                        ExitCode::FAILURE
                    }
                }
                Err(error) => fail(error, json),
            }
        }
        Some(Command::Status(args)) => {
            status(&args).map_or_else(|e| fail(e, args.json), |()| ExitCode::SUCCESS)
        }
        Some(Command::Discard(args)) => {
            discard(&args).map_or_else(|e| fail(e, args.state.json), |()| ExitCode::SUCCESS)
        }
        Some(Command::Cache(args)) => {
            let json = args.command.json();
            args.command
                .run()
                .map_or_else(|e| fail(e, json), |()| ExitCode::SUCCESS)
        }
        None => {
            let args = args.download;
            let url = match (&args.url_env, &args.url) {
                (Some(name), _) => match env_secret(name, 16 * 1024) {
                    Ok(url) => url,
                    Err(e) => return fail(e, args.json),
                },
                (_, Some(url)) => url.clone(),
                _ => return fail(invalid("pass a URL or --url-env"), args.json),
            };
            let output = match &args.output {
                Some(path) => path.clone(),
                None => match infer_output(&url) {
                    Ok(path) => path,
                    Err(e) => return fail(e, args.json),
                },
            };
            let display_inferred = args.output.is_none() && args.url_env.is_none() && !args.json;
            let inferred_name = display_inferred.then(|| output.clone());
            let authorization = match auth(&args, &url) {
                Ok(value) => value,
                Err(e) => return fail(e, args.json),
            };
            let options = TransferOptions {
                url,
                output,
                workers: args.workers,
                resume: !args.no_resume,
                expected_sha256: args.sha256,
                rate_limit: args.max_rate,
                adaptive: args.adaptive,
            };
            let result = run_with_auth(
                options,
                authorization,
                !args.json && io::stderr().is_terminal(),
            )
            .await;
            match result {
                Ok(report) => {
                    if args.json {
                        println!("{}", serde_json::json!(report));
                    } else {
                        println!(
                            "Downloaded {} bytes in {:.3} s ({} worker(s), {} reused bytes, {} retries).",
                            report.bytes, report.elapsed_seconds, report.workers, report.reused_bytes, report.retries
                        );
                        println!("SHA-256: {}", report.sha256);
                        if let Some(name) = inferred_name {
                            println!("Saved as: {}", name.display());
                        }
                    }
                    ExitCode::SUCCESS
                }
                Err(error) => fail(error, args.json),
            }
        }
    }
}
fn fail(error: Error, json: bool) -> ExitCode {
    let error = sanitized(error);
    if json {
        println!("{}", serde_json::json!({"error": error}));
    } else {
        eprintln!("fastget: {error}");
    }
    ExitCode::FAILURE
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alternate_url_and_secret_inputs_are_exclusive() {
        assert!(Cli::try_parse_from(["fastget", "--url-env", "URL", "-o", "file"]).is_ok());
        assert!(Cli::try_parse_from([
            "fastget",
            "https://example.com",
            "--url-env",
            "URL",
            "-o",
            "file"
        ])
        .is_err());
        assert!(Cli::try_parse_from([
            "fastget",
            "--url-env",
            "URL",
            "-o",
            "file",
            "--bearer-stdin",
            "--bearer-env",
            "TOKEN"
        ])
        .is_err());
        assert!(bearer_header(b"abc-._~+/==").unwrap().is_sensitive());
        for invalid in [b"".as_slice(), b"a=bc", b"a\nb", b"a b", b"=abc"] {
            assert!(bearer_header(invalid).is_err());
        }
    }

    #[test]
    fn original_url_filename_inference() {
        for (url, expected) in [
            ("https://host.example/download/archive.zip", "archive.zip"),
            ("HTTPS://host.example/a%20b.zip?sig=ignored#more", "a b.zip"),
            ("https://host.example/%E2%82%AC.txt", "€.txt"),
            ("https://host.example/a+b%25.txt", "a+b%.txt"),
            ("https://host.example/%252F.zip", "%2F.zip"),
            (
                "https://host.example/file.bin?next=/another.bin",
                "file.bin",
            ),
        ] {
            assert_eq!(infer_output(url).unwrap(), PathBuf::from(expected));
        }
        let max = "a".repeat(240);
        assert_eq!(
            infer_output(&format!("https://host.example/{max}")).unwrap(),
            PathBuf::from(max)
        );
        assert!(infer_output(&format!("https://host.example/{}", "a".repeat(241))).is_err());
    }

    #[test]
    fn unsafe_or_ambiguous_inference_requires_explicit_output() {
        for url in [
            "https://host.example",
            "https://host.example/",
            "https://host.example/dir/?file=archive.zip",
            "https://host.example/a/.",
            "https://host.example/a/%2e",
            "https://host.example/a/..",
            "https://host.example/a/%2E%2e/b.zip",
            "https://host.example/a/../b.zip",
            "https://host.example/a\\b.zip",
            "https://host.example/a%2fb.zip",
            "https://host.example/a%5cb.zip",
            "https://host.example/%2e%2e%2fsecret",
            "https://host.example/a%3ab.txt",
            "https://host.example/a%3fb.txt",
            "https://host.example/a%00.txt",
            "https://host.example/a%1b.txt",
            "https://host.example/a%7F.txt",
            "https://host.example/a%E2%80%AE.txt",
            "https://host.example/%FF.txt",
            "https://host.example/a%",
            "https://host.example/a%GG",
            "https://host.example/file.",
            "https://host.example/file%20",
            "https://host.example/%20file",
            "https://host.example/nul.zip",
            "https://host.example/CoM1.txt",
            "https://host.example/LPT%C2%B9",
            "https://host.example/PRN%20.txt",
            "https://host.example/AUX",
            "https://host.example/CONOUT$",
            "https://user:secret@host.example/file",
            "ftp://host.example/file",
            "https:host.example/file",
        ] {
            let error = infer_output(url).unwrap_err();
            assert_eq!(
                error.to_string(),
                "cannot infer a safe filename from the URL; pass --output PATH"
            );
        }
    }

    #[test]
    fn parser_remains_backward_compatible() {
        let url = "https://example.com/test";
        let inferred = Cli::try_parse_from(["fastget", url]).unwrap();
        assert!(inferred.download.output.is_none());
        assert!(Cli::try_parse_from(["fastget", "--url-env", "URL"]).is_ok());
        assert!(Cli::try_parse_from(["fastget", "status"]).is_err());
        assert!(Cli::try_parse_from(["fastget", "discard", "--yes"]).is_err());
        for bad in ["0", "-1", "17", "abc"] {
            assert!(Cli::try_parse_from(["fastget", url, "-o", "test", "-w", bad]).is_err());
        }
        let default = Cli::try_parse_from(["fastget", url, "-o", "test"]).unwrap();
        assert_eq!(default.download.workers, 4);
        assert!(
            Cli::try_parse_from(["fastget", "manifest", "file.json", "--output-dir", "out"])
                .is_ok()
        );
        assert!(
            Cli::try_parse_from(["fastget", url, "-o", "test", "--sha256", "invalid"]).is_err()
        );
    }
}
