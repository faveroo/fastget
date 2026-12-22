use std::{path::PathBuf, process::ExitCode};

use clap::Parser;
use fastget::{download, DownloadOptions};

#[derive(Parser)]
#[command(
    version,
    about = "Download a file over HTTP(S), using parallel ranges when supported."
)]
struct Args {
    /// The HTTP or HTTPS URL of the file.
    url: String,

    /// Destination file (must not already exist).
    #[arg(short, long, value_name = "PATH")]
    output: PathBuf,

    /// Maximum parallel requests; use 1 for a sequential download.
    #[arg(short, long, default_value_t = 4, value_parser = parse_workers)]
    workers: usize,
}

fn parse_workers(input: &str) -> Result<usize, &'static str> {
    match input.parse::<usize>() {
        Ok(n @ 1..=16) => Ok(n),
        _ => Err("workers must be an integer from 1 to 16"),
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    let Args {
        url,
        output,
        workers,
    } = Args::parse();
    match download(DownloadOptions {
        url,
        output,
        workers,
    })
    .await
    {
        Ok(report) => {
            let seconds = report.elapsed.as_secs_f64();
            let rate = report.bytes as f64 / (1024.0 * 1024.0) / seconds;
            if seconds > 0.0 {
                println!(
                    "Downloaded {} bytes in {:.3} s ({:.2} MiB/s, {} worker(s)).",
                    report.bytes, seconds, rate, report.workers
                );
            } else {
                println!(
                    "Downloaded {} bytes ({} worker(s)).",
                    report.bytes, report.workers
                );
            }
            ExitCode::SUCCESS
        }
        Err(error) => {
            let message = match error.downcast::<reqwest::Error>() {
                Ok(error) => error.without_url().to_string(),
                Err(other) => other.to_string(),
            };
            // Do not echo remote URLs or signed query strings in diagnostics.
            if message.contains("://") || message.chars().any(char::is_control) {
                eprintln!("fastget: download failed (details omitted for safety)");
            } else {
                eprintln!("fastget: {message}");
            }
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requires_output_and_limits_worker_count() {
        let url = "https://example.com/test";
        assert!(Args::try_parse_from(["fastget", url]).is_err());
        for bad in ["0", "-1", "17", "abc"] {
            assert!(Args::try_parse_from(["fastget", url, "-o", "test", "-w", bad]).is_err());
        }
        let default = Args::try_parse_from(["fastget", url, "-o", "test"]).unwrap();
        assert_eq!(default.workers, 4);
        let sequential = Args::try_parse_from(["fastget", url, "-o", "test", "-w", "1"]).unwrap();
        assert_eq!(sequential.workers, 1);
    }
}
