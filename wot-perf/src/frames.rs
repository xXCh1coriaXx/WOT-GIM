//! Frame times from Intel PresentMon, which comes with RivaTuner.
use std::{env, fs, io, os::windows::process::CommandExt, path::{Path, PathBuf}, process::{Child, Command, Stdio}, thread, time::Duration};
use windows_sys::Win32::System::Threading::CREATE_NO_WINDOW;

const SESSION: &str = "WotPerfFrames";
/// PresentMon ends by itself after this, even if wotperf was killed.
const AT_MOST_SECONDS: &str = "2400";

#[derive(Debug, Clone, Copy)]
pub struct Frame {
    /// When the CPU started on this frame, on the trace clock.
    pub start: i64,
    pub ms: f64,
    pub gpu_ms: f64,
}

fn command(exe: &Path) -> Command {
    let mut command = Command::new(exe);
    command.creation_flags(CREATE_NO_WINDOW).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    command
}

/// RivaTuner's signed copy, the newest 2.x.
pub fn presentmon() -> io::Result<PathBuf> {
    let folder = PathBuf::from(env::var_os("ProgramFiles(x86)").unwrap_or_default())
        .join(r"RivaTuner Statistics Server\Plugins\Client\PresentMonDataProvider");
    let files = fs::read_dir(&folder).into_iter().flatten().flatten().map(|f| f.path());
    files.filter(|f| f.file_name().is_some_and(|n| {
        let n = n.to_string_lossy();
        n.starts_with("PresentMon-2") && n.ends_with("-x64.exe")
    })).max().ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, format!("WoT Perf measures frames with PresentMon 2, which comes with RivaTuner Statistics Server. \
        Install a recent version of that first. It was not found in {}", folder.display())))
}

/// A running PresentMon. Dropping it stops it.
pub struct Recording {
    exe: PathBuf,
    child: Child,
}

impl Recording {
    pub fn start(pid: u32, file: &Path) -> io::Result<Self> {
        let exe = presentmon()?;
        let mut child = command(&exe)
            .args(["--process_id", &pid.to_string(), "--output_file"]).arg(file)
            .args(["--qpc_time", "--v2_metrics", "--no_console_stats", "--session_name", SESSION, "--stop_existing_session",
                "--terminate_on_proc_exit", "--timed", AT_MOST_SECONDS, "--terminate_after_timed"])
            .spawn()?;
        thread::sleep(Duration::from_millis(700)); // if Windows refuses the trace, it ends at once
        if let Some(status) = child.try_wait()? {
            return Err(io::Error::other(format!("PresentMon stopped at once ({status})")));
        }
        Ok(Recording { exe, child })
    }

    /// Lets PresentMon write its last frames and waits for it. An error if it had stopped before.
    pub fn stop(mut self) -> io::Result<()> {
        if let Some(status) = self.child.try_wait()? {
            return Err(io::Error::other(format!("PresentMon stopped during the battle ({status})")));
        }
        self.end()
    }

    fn end(&mut self) -> io::Result<()> {
        command(&self.exe).args(["--terminate_existing_session", "--session_name", SESSION]).status()?;
        for _ in 0..100 {
            if self.child.try_wait()?.is_some() {
                return Ok(());
            }
            thread::sleep(Duration::from_millis(100));
        }
        self.child.kill()?;
        self.child.wait()?;
        Err(io::Error::other("PresentMon didn't stop, so its last frames may be missing"))
    }
}

impl Drop for Recording {
    fn drop(&mut self) {
        if matches!(self.child.try_wait(), Ok(None)) {
            let _ = self.end();
        }
    }
}

/// The frames of the game's main swap chain in time order, and how Windows showed them.
pub fn read(file: &Path) -> io::Result<(Vec<Frame>, String)> {
    let text = fs::read_to_string(file).map_err(|e| io::Error::new(e.kind(), format!("PresentMon recorded no frames ({e})")))?;
    let mut lines = text.trim_start_matches('\u{feff}').lines();
    let header: Vec<&str> = lines.next().unwrap_or("").split(',').collect();
    let column = |name: &str| header.iter().position(|h| *h == name)
        .ok_or_else(|| io::Error::other(format!("PresentMon's file has no column {name}")));
    let (chain, mode, start, ms, gpu) =
        (column("SwapChainAddress")?, column("PresentMode")?, column("CPUStartQPC")?, column("FrameTime")?, column("GPUBusy")?);
    let mut chains: std::collections::BTreeMap<&str, (Vec<Frame>, &str)> = Default::default();
    for line in lines {
        let cells: Vec<&str> = line.split(',').collect();
        let number = |i: usize| cells.get(i).and_then(|c| c.parse::<f64>().ok());
        let (Some(at), Some(time)) = (cells.get(start).and_then(|c| c.parse().ok()), number(ms)) else { continue };
        if time > 0.0 {
            let entry = chains.entry(cells[chain]).or_default();
            entry.0.push(Frame { start: at, ms: time, gpu_ms: number(gpu).unwrap_or(0.0) });
            entry.1 = cells[mode];
        }
    }
    let (mut frames, mode) = chains.into_values().max_by_key(|c| c.0.len()).ok_or_else(|| io::Error::other("PresentMon saw no frames"))?;
    frames.sort_by_key(|f| f.start);
    Ok((frames, mode.to_string()))
}
