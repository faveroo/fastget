use super::{parse_hash, Error};
use clap::{Args, Subcommand};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read},
    path::{Component, Path, PathBuf},
};

const MAX_SCAN: usize = 1_024;
const MAX_VERIFY_BYTES: u64 = 512 * 1024 * 1024;

#[derive(Args)]
pub(crate) struct Cache {
    #[command(subcommand)]
    pub command: CacheCommand,
}

#[derive(Subcommand)]
pub(crate) enum CacheCommand {
    /// List and verify cache entries, within scan limits.
    List {
        #[arg(long)]
        cache_dir: PathBuf,
        #[arg(long)]
        json: bool,
    },
    /// Remove exactly one cache entry, even if its contents are corrupt.
    Clean {
        #[arg(long)]
        cache_dir: PathBuf,
        #[arg(long, value_parser = parse_hash)]
        sha256: String,
        #[arg(long)]
        yes: bool,
        #[arg(long)]
        json: bool,
    },
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

fn directory(path: &Path) -> io::Result<PathBuf> {
    let path = if path.is_absolute() {
        path.to_owned()
    } else {
        std::env::current_dir()?.join(path)
    };
    let mut walked = PathBuf::new();
    for c in path.components() {
        match c {
            Component::ParentDir => return Err(invalid("no parent components in cache path")),
            Component::CurDir => continue,
            Component::Prefix(_) => {
                walked.push(c);
                continue;
            }
            _ => walked.push(c),
        }
        let m = fs::symlink_metadata(&walked)?;
        if !m.is_dir() || m.file_type().is_symlink() {
            return Err(invalid("cache path is not a real directory"));
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            if m.file_attributes() & 0x400 != 0 {
                return Err(invalid("cache path includes a reparse point"));
            }
        }
    }
    Ok(walked)
}

#[cfg(unix)]
type FileId = (u64, u64);
#[cfg(windows)]
type FileId = (u32, u32, u32);
#[cfg(not(any(unix, windows)))]
type FileId = ();

fn open_entry(path: &Path) -> io::Result<(File, u64, FileId)> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.custom_flags(0x00200000); // FILE_FLAG_OPEN_REPARSE_POINT.
    }
    let file = options.open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() {
        return Err(invalid("cache entry is not a regular file"));
    }
    #[cfg(unix)]
    let id = {
        use std::os::unix::fs::MetadataExt;
        if meta.nlink() != 1 {
            return Err(invalid("cache entry is hard linked"));
        }
        (meta.dev(), meta.ino())
    };
    #[cfg(windows)]
    let id = {
        use std::{
            mem::MaybeUninit,
            os::windows::{fs::MetadataExt, io::AsRawHandle},
        };
        use windows_sys::Win32::Storage::FileSystem::{
            GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
        };
        if meta.file_attributes() & 0x400 != 0 {
            return Err(invalid("cache entry is a reparse point"));
        }
        let mut info = MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
        // SAFETY: file owns a live handle, and info is writable for the requested type.
        let info = unsafe {
            if GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) == 0 {
                return Err(io::Error::last_os_error());
            }
            info.assume_init()
        };
        if info.nNumberOfLinks != 1 {
            return Err(invalid("cache entry is hard linked"));
        }
        (
            info.dwVolumeSerialNumber,
            info.nFileIndexHigh,
            info.nFileIndexLow,
        )
    };
    #[cfg(not(any(unix, windows)))]
    let id = return Err(io::Error::new(
        io::ErrorKind::Unsupported,
        "safe cache inspection is unavailable on this platform",
    ));
    Ok((file, meta.len(), id))
}

pub(crate) fn open_for_copy(path: &Path) -> io::Result<File> {
    open_entry(path).map(|(file, _, _)| file)
}

fn verify(file: &File, bytes: u64, expected: &str) -> io::Result<bool> {
    let mut file = file.take(bytes);
    let mut hash = Sha256::new();
    let mut chunk = [0u8; 64 * 1024];
    while file.limit() > 0 {
        let read = file.read(&mut chunk)?;
        if read == 0 {
            return Ok(false);
        }
        hash.update(&chunk[..read]);
    }
    let mut handle = file.into_inner();
    if handle.read(&mut chunk[..1])? != 0 {
        return Ok(false);
    }
    Ok(format!("{:x}", hash.finalize()) == expected)
}

#[derive(Serialize)]
struct Entry {
    sha256: String,
    bytes: u64,
    verified: Option<bool>,
}

fn list(cache_dir: PathBuf, json: bool) -> Result<(), Error> {
    let dir = directory(&cache_dir)?;
    let mut entries = Vec::new();
    let mut remaining = MAX_VERIFY_BYTES;
    let mut skipped = 0;
    let mut listing = fs::read_dir(dir)?;
    for item in listing.by_ref().take(MAX_SCAN) {
        let item = item?;
        let name = item.file_name();
        let Some(name) = name
            .to_str()
            .filter(|n| parse_hash(n).is_ok_and(|v| v == *n))
        else {
            skipped += 1;
            continue;
        };
        match open_entry(&item.path()) {
            Ok((file, bytes, _)) => {
                let budget = bytes.saturating_add(1);
                let verified = if budget <= remaining {
                    remaining -= budget;
                    Some(verify(&file, bytes, name)?)
                } else {
                    None
                };
                entries.push(Entry {
                    sha256: name.to_owned(),
                    bytes,
                    verified,
                });
            }
            _ => skipped += 1,
        }
    }
    let truncated = listing.next().is_some();
    entries.sort_unstable_by(|a, b| a.sha256.cmp(&b.sha256));
    if json {
        println!(
            "{}",
            serde_json::json!({"entries":entries,"skipped":skipped,"truncated":truncated})
        );
    } else {
        for e in &entries {
            println!(
                "{}  {} B  {}",
                e.sha256,
                e.bytes,
                match e.verified {
                    Some(true) => "verified",
                    Some(false) => "corrupt",
                    None => "not verified (budget)",
                }
            );
        }
        println!(
            "{} inspected; {skipped} skipped{}.",
            entries.len(),
            if truncated {
                "; scan limit reached"
            } else {
                ""
            }
        );
    }
    Ok(())
}

fn clean(cache_dir: PathBuf, sha256: String, json: bool) -> Result<(), Error> {
    let path = directory(&cache_dir)?.join(&sha256);
    let (file, bytes, id) = open_entry(&path)?;
    let verified = verify(&file, bytes, &sha256)?;
    // Re-check identity before unlink; trusted non-concurrently-mutated directories required.
    let (current, current_bytes, current_id) = open_entry(&path)?;
    if id != current_id || bytes != current_bytes {
        return Err(invalid("cache entry changed during inspection").into());
    }
    drop(current);
    drop(file);
    fs::remove_file(path)?;
    if json {
        println!(
            "{}",
            serde_json::json!({"removed":true,"sha256":sha256,"verified":verified})
        );
    } else {
        println!(
            "Removed {} cache entry {sha256}.",
            if verified { "verified" } else { "corrupt" }
        );
    }
    Ok(())
}

impl CacheCommand {
    pub(crate) fn json(&self) -> bool {
        match self {
            Self::List { json, .. } | Self::Clean { json, .. } => *json,
        }
    }

    pub(crate) fn run(self) -> Result<(), Error> {
        match self {
            Self::List { cache_dir, json } => list(cache_dir, json),
            Self::Clean {
                cache_dir,
                sha256,
                yes,
                json,
            } => {
                if !yes {
                    return Err(invalid("cache clean requires --yes for that exact digest").into());
                }
                clean(cache_dir, sha256, json)
            }
        }
    }
}
