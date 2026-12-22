mod batch;
use std::{io::IsTerminal, path::PathBuf, process::ExitCode, sync::Mutex};

use clap::{Args, Parser, Subcommand};
use fastget::{transfer, transfer_with_progress, TransferOptions};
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
}

#[derive(Args)]
struct Download {
    /// The HTTP or HTTPS URL of the file.
    #[arg(required = true)]
    url: Option<String>,
    /// Destination file (must not already exist).
    #[arg(short, long, value_name = "PATH", required = true)]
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

async fn run_with_terminal_progress(options: TransferOptions) -> Result<Report, Error> {
    let displayed = Mutex::new(None::<u64>);
    let result = transfer_with_progress(options, |done, total| {
        if total == 0 {
            return;
        }
        let mut previous = displayed.lock().unwrap_or_else(|e| e.into_inner());
        if previous.is_some_and(|last| done <= last) {
            return;
        }
        *previous = Some(done);
        let percentage = (u128::from(done) * 100 / u128::from(total)).min(100);
        eprint!("\rDownloaded {done}/{total} bytes ({percentage:3}%)");
    })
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
        None => {
            let args = args.download;
            let options = TransferOptions {
                url: args.url.expect("required URL"),
                output: args.output.expect("required output"),
                workers: args.workers,
                resume: !args.no_resume,
                expected_sha256: args.sha256,
                rate_limit: args.max_rate,
                adaptive: args.adaptive,
            };
            let result = if !args.json && std::io::stderr().is_terminal() {
                run_with_terminal_progress(options).await
            } else {
                run(options).await
            };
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
    fn parser_remains_backward_compatible() {
        let url = "https://example.com/test";
        assert!(Cli::try_parse_from(["fastget", url]).is_err());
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
