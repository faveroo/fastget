// Durable resume bookkeeping. The output parent must be controlled by the caller.
use serde::{Deserialize, Serialize};
use std::{
    ffi::OsString,
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
};

const MAX_STATE_BYTES: u64 = 4 * 1024 * 1024;
const MAX_PARTS: usize = 50_000;
// Reserved staging entry. Never trust or commit its contents after a crash.
const PENDING_MANIFEST: &str = "manifest.pending";

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    version: u8,
    identity: String,
    total: u64,
    completed: Vec<Option<String>>,
}

pub(crate) struct ResumeState {
    dir: PathBuf,
    _lock: File,
    data: File,
    manifest: Manifest,
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn hash_ok(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

#[cfg(windows)]
fn windows_file_id(f: &File) -> io::Result<(u32, u32, u32)> {
    use std::{mem::MaybeUninit, os::windows::io::AsRawHandle};
    use windows_sys::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
    };

    let mut info = MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
    // SAFETY: The borrowed File owns a live handle, and info is valid writable
    // storage for the queried type. The API initializes it on success.
    let info = unsafe {
        if GetFileInformationByHandle(f.as_raw_handle(), info.as_mut_ptr()) == 0 {
            return Err(io::Error::last_os_error());
        }
        info.assume_init()
    };
    if info.nNumberOfLinks != 1 {
        return Err(invalid("resume entry is hard linked"));
    }
    Ok((
        info.dwVolumeSerialNumber,
        info.nFileIndexHigh,
        info.nFileIndexLow,
    ))
}

fn open_regular(path: &Path, write: bool, create: bool) -> io::Result<File> {
    let mut o = OpenOptions::new();
    o.read(true).write(write).create_new(create);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x00200000;
        o.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    let f = o.open(path)?;
    let m = f.metadata()?;
    if !m.is_file() {
        return Err(invalid("resume entry is not a regular file"));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if m.nlink() != 1 || m.mode() & 0o077 != 0 {
            return Err(invalid("resume entry is not private or is hard linked"));
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if m.file_attributes() & 0x400 != 0 {
            return Err(invalid("resume entry is a reparse point"));
        }
        windows_file_id(&f)?;
    }
    Ok(f)
}

fn check_dir(path: &Path) -> io::Result<()> {
    let m = fs::symlink_metadata(path)?;
    if !m.is_dir() || m.file_type().is_symlink() {
        return Err(invalid("resume path is not a real directory"));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if m.mode() & 0o077 != 0 {
            return Err(invalid("resume directory is not private"));
        }
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if m.file_attributes() & 0x400 != 0 {
            return Err(invalid("resume directory is a reparse point"));
        }
    }
    Ok(())
}

fn sync_dir(path: &Path) -> io::Result<()> {
    #[cfg(unix)]
    File::open(path)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

/// Durable progress recorded for an output, without exposing remote identifiers.
/// Recorded parts are rehashed when a download resumes, not when inspected.
#[derive(Debug, PartialEq, Eq)]
pub struct StateStatus {
    pub total_bytes: u64,
    pub total_parts: usize,
    pub completed_parts: usize,
    pub state_version: u8,
}

fn state_dir(output: &Path) -> io::Result<PathBuf> {
    let mut name = OsString::from(".");
    name.push(
        output
            .file_name()
            .ok_or_else(|| invalid("invalid output filename"))?,
    );
    name.push(".fastget-state");
    Ok(output.with_file_name(name))
}

fn take_lock(dir: &Path, create: bool) -> io::Result<File> {
    check_dir(dir)?;
    let path = dir.join("lock");
    let f = if create {
        match open_regular(&path, true, true) {
            Ok(f) => f,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => open_regular(&path, true, false)?,
            Err(e) => return Err(e),
        }
    } else {
        open_regular(&path, true, false)?
    };
    f.try_lock().map_err(io::Error::from)?;
    // A successful publisher can have removed the lock since this handle
    // was opened. Never operate under an obsolete inode.
    let current = open_regular(&path, false, false)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let a = f.metadata()?;
        let b = current.metadata()?;
        if (a.dev(), a.ino()) != (b.dev(), b.ino()) {
            return Err(invalid("resume lock changed while acquiring it"));
        }
    }
    #[cfg(windows)]
    if windows_file_id(&f)? != windows_file_id(&current)? {
        return Err(invalid("resume lock changed while acquiring it"));
    }
    Ok(f)
}

fn read_manifest(f: File) -> io::Result<Manifest> {
    let mut bytes = Vec::new();
    f.take(MAX_STATE_BYTES + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_STATE_BYTES {
        return Err(invalid("resume manifest is too large"));
    }
    let m: Manifest = serde_json::from_slice(&bytes)?;
    if m.version != 1
        || !hash_ok(&m.identity)
        || m.total == 0
        || !(1..=MAX_PARTS).contains(&m.completed.len())
        || m.completed.len() as u64 > m.total
        || m.completed.iter().flatten().any(|s| !hash_ok(s))
    {
        return Err(invalid("invalid resume manifest"));
    }
    Ok(m)
}

/// Inspect local resume progress. The output's parent must be caller-controlled.
pub fn inspect_state(output: &Path) -> io::Result<StateStatus> {
    let dir = state_dir(output)?;
    let _lock = take_lock(&dir, false)?;
    let manifest = read_manifest(open_regular(&dir.join("manifest.json"), false, false)?)?;
    let done = manifest.completed.iter().flatten().count();
    match open_regular(&dir.join("data.part"), false, false) {
        Ok(f) => {
            let len = f.metadata()?.len();
            if len != manifest.total && !(len == 0 && done == 0) {
                return Err(invalid("resumed data length differs from expected length"));
            }
        }
        Err(e) if done == 0 && e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e),
    };
    Ok(StateStatus {
        total_bytes: manifest.total,
        total_parts: manifest.completed.len(),
        completed_parts: done,
        state_version: manifest.version,
    })
}

/// Discard only explicitly recognized local state. The output's parent
/// must be caller-controlled, and the caller must obtain authorization.
/// A corrupt manifest may be discarded but unexpected entries are refused.
pub fn discard_state(output: &Path) -> io::Result<()> {
    let dir = state_dir(output)?;
    let _lock = take_lock(&dir, false)?;
    let (mut manifest, mut data, mut pending) = (None, None, None);
    for item in fs::read_dir(&dir)? {
        let item = item?;
        let slot = match item.file_name().to_str() {
            Some("lock") => continue,
            Some("manifest.json") => &mut manifest,
            Some("data.part") => &mut data,
            Some(PENDING_MANIFEST) => &mut pending,
            _ => {
                return Err(invalid(
                    "unexpected entry in resume directory; no files removed",
                ))
            }
        };
        // Check both known paths before making any change.
        *slot = Some((open_regular(&item.path(), false, false)?, item.path()));
    }
    if manifest.is_none() && data.is_none() && pending.is_none() {
        return Err(io::Error::from(io::ErrorKind::NotFound));
    }
    // Remove data first; if interruption leaves only the old manifest, this
    // operation remains retryable and the downloader won't reuse missing bytes.
    for (handle, path) in [pending, data, manifest].into_iter().flatten() {
        fs::remove_file(&path)?;
        drop(handle);
    }
    // Retain the lock inode so concurrent start/discard cannot split the lock.
    sync_dir(&dir)
}

impl ResumeState {
    pub(crate) fn open(
        output: &Path,
        identity: &str,
        count: usize,
        total: u64,
    ) -> io::Result<Self> {
        if !hash_ok(identity) || !(1..=MAX_PARTS).contains(&count) || total == 0 {
            return Err(invalid("invalid resume dimensions or identity"));
        }
        if output.symlink_metadata().is_ok() {
            return Err(io::Error::from(io::ErrorKind::AlreadyExists));
        }
        let dir = state_dir(output)?;
        let builder = fs::DirBuilder::new();
        #[cfg(unix)]
        let builder = {
            use std::os::unix::fs::DirBuilderExt;
            let mut builder = builder;
            builder.mode(0o700);
            builder
        };
        match builder.create(&dir) {
            Ok(()) => sync_dir(
                dir.parent()
                    .filter(|p| !p.as_os_str().is_empty())
                    .unwrap_or(Path::new(".")),
            )?,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
        let lock = take_lock(&dir, true)?;
        // The lock excludes another publisher. Only the exact reserved staging
        // file may be unlinked; prior versions' random tmp names are unknown.
        let pending_path = dir.join(PENDING_MANIFEST);
        match open_regular(&pending_path, false, false) {
            Ok(handle) => {
                drop(handle);
                fs::remove_file(&pending_path)?;
                sync_dir(&dir)?;
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                // Do not confuse a dangling link with a genuinely absent entry.
                match fs::symlink_metadata(&pending_path) {
                    Err(e) if e.kind() == io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e),
                    Ok(_) => return Err(invalid("invalid pending manifest entry")),
                }
            }
            Err(e) => return Err(e),
        }
        let manifest_path = dir.join("manifest.json");
        let data_path = dir.join("data.part");
        let manifest = match open_regular(&manifest_path, false, false) {
            Ok(f) => {
                let m = read_manifest(f)?;
                if m.identity != identity || m.total != total || m.completed.len() != count {
                    return Err(invalid(
                        "resume state does not match the current resource; move it aside and retry",
                    ));
                }
                m
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                // Never attach arbitrary preexisting bytes to a newly created manifest.
                if data_path.symlink_metadata().is_ok() {
                    return Err(invalid("resume data exists without a manifest"));
                }
                let fresh = Manifest {
                    version: 1,
                    identity: identity.to_owned(),
                    total,
                    completed: vec![None; count],
                };
                Self::save(&dir, &fresh)?;
                fresh
            }
            Err(e) => return Err(e),
        };
        let fresh = manifest.completed.iter().all(Option::is_none);
        let data = match open_regular(&data_path, true, false) {
            Ok(f) => f,
            Err(e) if e.kind() == io::ErrorKind::NotFound && fresh => {
                open_regular(&data_path, true, true)?
            }
            Err(e) => return Err(e),
        };
        let len = data.metadata()?.len();
        if len == 0 && fresh {
            data.set_len(total)?;
        } else if len != total {
            return Err(invalid("resumed data length differs from expected length"));
        }
        Ok(Self {
            dir,
            _lock: lock,
            data,
            manifest,
        })
    }

    fn save(dir: &Path, manifest: &Manifest) -> io::Result<()> {
        let pending = dir.join(PENDING_MANIFEST);
        // An exclusive creation prevents overwriting any ambiguous existing file.
        // The lock stays held across write, file sync, rename and directory sync.
        let mut f = open_regular(&pending, true, true)?;
        serde_json::to_writer(&mut f, manifest)?;
        f.flush()?;
        f.sync_all()?;
        drop(f);
        fs::rename(pending, dir.join("manifest.json"))?;
        sync_dir(dir)
    }

    pub(crate) fn open_data(&self) -> io::Result<File> {
        let f = open_regular(&self.dir.join("data.part"), true, false)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let a = f.metadata()?;
            let b = self.data.metadata()?;
            if (a.dev(), a.ino()) != (b.dev(), b.ino()) {
                return Err(invalid("resume data file changed during download"));
            }
        }
        #[cfg(windows)]
        if windows_file_id(&f)? != windows_file_id(&self.data)? {
            return Err(invalid("resume data file changed during download"));
        }
        Ok(f)
    }

    pub(crate) fn completed(&self) -> &[Option<String>] {
        &self.manifest.completed
    }

    pub(crate) fn record(&mut self, ix: usize, hash: String) -> io::Result<()> {
        if !hash_ok(&hash) || ix >= self.manifest.completed.len() {
            return Err(invalid("invalid completed range"));
        }
        self.data.sync_all()?;
        self.manifest.completed[ix] = Some(hash);
        Self::save(&self.dir, &self.manifest)
    }

    pub(crate) fn clear(&mut self, ix: usize) -> io::Result<()> {
        *self
            .manifest
            .completed
            .get_mut(ix)
            .ok_or_else(|| invalid("invalid completed range"))? = None;
        Self::save(&self.dir, &self.manifest)
    }

    pub(crate) fn publish(self, output: &Path) -> io::Result<()> {
        if self.manifest.completed.iter().any(Option::is_none) {
            return Err(invalid("cannot publish incomplete download"));
        }
        self.open_data()?;
        self.data.sync_all()?;
        // A same-filesystem hard link is atomic and does not replace existing output.
        fs::hard_link(self.dir.join("data.part"), output)?;
        // If the filesystem cannot sync the destination entry, keep resume state.
        let parent = output
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        if sync_dir(parent).is_err() {
            return Ok(());
        }
        // Successful publication is independent of best-effort cleanup.
        let _ = fs::remove_file(self.dir.join("data.part"));
        let _ = fs::remove_file(self.dir.join("manifest.json"));
        let _ = fs::remove_file(self.dir.join("lock"));
        let _ = fs::remove_dir(&self.dir);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn records_survive_restart_and_publish_does_not_clobber() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let id = "a".repeat(64);
        let digest = "b".repeat(64);
        {
            let mut state = ResumeState::open(&output, &id, 2, 8).unwrap();
            assert!(ResumeState::open(&output, &id, 2, 8).is_err());
            state.open_data().unwrap().write_all(b"12345678").unwrap();
            state.record(0, digest.clone()).unwrap();
        }
        assert!(ResumeState::open(&output, &"c".repeat(64), 2, 8).is_err());
        let mut state = ResumeState::open(&output, &id, 2, 8).unwrap();
        assert_eq!(state.completed(), &[Some(digest.clone()), None]);
        state.clear(0).unwrap();
        state.record(0, digest.clone()).unwrap();
        state.record(1, digest).unwrap();
        fs::write(&output, b"old").unwrap();
        assert!(state.publish(&output).is_err());
        assert_eq!(fs::read(&output).unwrap(), b"old");
        fs::remove_file(&output).unwrap();
        ResumeState::open(&output, &id, 2, 8)
            .unwrap()
            .publish(&output)
            .unwrap();
        assert_eq!(fs::read(&output).unwrap(), b"12345678");
    }

    #[test]
    fn status_and_discard_validate_lock_and_leave_final_output_untouched() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let id = "a".repeat(64);
        let mut state = ResumeState::open(&output, &id, 2, 8).unwrap();
        assert_eq!(
            inspect_state(&output).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        assert_eq!(
            discard_state(&output).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        state.record(0, "b".repeat(64)).unwrap();
        drop(state);
        assert_eq!(
            inspect_state(&output).unwrap(),
            StateStatus {
                total_bytes: 8,
                total_parts: 2,
                completed_parts: 1,
                state_version: 1,
            }
        );
        fs::write(&output, b"final").unwrap();
        let extra = state_dir(&output).unwrap().join("other");
        fs::write(&extra, b"keep").unwrap();
        assert!(discard_state(&output).is_err());
        assert!(inspect_state(&output).is_ok());
        fs::remove_file(extra).unwrap();
        discard_state(&output).unwrap();
        assert_eq!(
            inspect_state(&output).unwrap_err().kind(),
            io::ErrorKind::NotFound
        );
        assert_eq!(fs::read(&output).unwrap(), b"final");
        assert!(state_dir(&output).unwrap().join("lock").is_file());
    }

    #[test]
    fn reserved_checkpoint_orphan_is_discarded_without_trusting_contents() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let id = "a".repeat(64);
        let dir = state_dir(&output).unwrap();
        let mut state = ResumeState::open(&output, &id, 2, 8).unwrap();
        state.record(0, "b".repeat(64)).unwrap();
        drop(state);

        let pending = dir.join(PENDING_MANIFEST);
        open_regular(&pending, true, true)
            .unwrap()
            .write_all(b"interrupted JSON")
            .unwrap();
        let state = ResumeState::open(&output, &id, 2, 8).unwrap();
        assert_eq!(state.completed(), &[Some("b".repeat(64)), None]);
        assert!(!pending.exists());
        drop(state);

        open_regular(&pending, true, true).unwrap();
        let unknown = dir.join(".tmpLegacyUnknown");
        fs::write(&unknown, b"keep").unwrap();
        assert!(discard_state(&output).is_err());
        assert!(pending.exists());
        assert!(dir.join("manifest.json").exists());
        assert!(dir.join("data.part").exists());
        assert_eq!(fs::read(&unknown).unwrap(), b"keep");
        fs::remove_file(unknown).unwrap();
        discard_state(&output).unwrap();
        assert!(!pending.exists());
        assert!(!dir.join("manifest.json").exists());
        assert!(!dir.join("data.part").exists());

        // Simulate interruption before the initial manifest was committed.
        open_regular(&pending, true, true).unwrap();
        discard_state(&output).unwrap();
        assert!(!pending.exists());
        ResumeState::open(&output, &id, 2, 8).unwrap();
    }

    #[test]
    fn reserved_checkpoint_hard_link_is_never_removed_or_reused() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let dir = state_dir(&output).unwrap();
        let id = "a".repeat(64);
        drop(ResumeState::open(&output, &id, 1, 8).unwrap());
        let outside = temp.path().join("outside");
        open_regular(&outside, true, true)
            .unwrap()
            .write_all(b"keep")
            .unwrap();
        let pending = dir.join(PENDING_MANIFEST);
        fs::hard_link(&outside, &pending).unwrap();
        assert!(ResumeState::open(&output, &id, 1, 8).is_err());
        assert!(discard_state(&output).is_err());
        assert_eq!(fs::read(&outside).unwrap(), b"keep");
        assert_eq!(fs::read(&pending).unwrap(), b"keep");
        assert!(dir.join("manifest.json").exists());
        assert!(dir.join("data.part").exists());
    }

    #[cfg(unix)]
    #[test]
    fn reserved_checkpoint_symlink_is_refused_even_if_dangling() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let dir = state_dir(&output).unwrap();
        let id = "a".repeat(64);
        drop(ResumeState::open(&output, &id, 1, 8).unwrap());
        let outside = temp.path().join("absent");
        let pending = dir.join(PENDING_MANIFEST);
        std::os::unix::fs::symlink(&outside, &pending).unwrap();
        assert!(ResumeState::open(&output, &id, 1, 8).is_err());
        assert!(discard_state(&output).is_err());
        assert!(fs::symlink_metadata(pending)
            .unwrap()
            .file_type()
            .is_symlink());
        assert!(!outside.exists());
    }

    #[cfg(windows)]
    #[test]
    fn rejects_hard_linked_resume_data_without_touching_target() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let target = temp.path().join("other");
        let id = "a".repeat(64);
        drop(ResumeState::open(&output, &id, 1, 8).unwrap());
        let data = temp
            .path()
            .join(".file.bin.fastget-state")
            .join("data.part");
        fs::remove_file(&data).unwrap();
        File::create(&target).unwrap();
        fs::hard_link(&target, &data).unwrap();
        assert!(ResumeState::open(&output, &id, 1, 8).is_err());
        assert_eq!(fs::metadata(&target).unwrap().len(), 0);
    }

    #[cfg(unix)]
    #[test]
    fn rejects_linked_state_without_touching_target() {
        let temp = tempfile::tempdir().unwrap();
        let output = temp.path().join("file.bin");
        let target = temp.path().join("other");
        fs::create_dir(&target).unwrap();
        std::os::unix::fs::symlink(&target, temp.path().join(".file.bin.fastget-state")).unwrap();
        assert!(ResumeState::open(&output, &"a".repeat(64), 1, 8).is_err());
        assert!(fs::read_dir(&target).unwrap().next().is_none());
    }
}
