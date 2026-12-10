mod analyze;
mod compare;
mod etw;
mod frames;
mod home;
mod jobs;
mod link;
mod pe;
mod record;
mod replay;
mod report;
mod setup;
mod show;
mod symbols;
mod window;

use serde_json::{Value, json};
use std::{error::Error, path::Path, process::ExitCode, thread, time::{Duration, Instant}};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

/// Records everything the PC does for a few seconds.
fn trace(file: &Path, seconds: u64) -> Result<()> {
    let before = etw::now();
    let session = etw::record::Session::start(file)?;
    let start = etw::now();
    thread::sleep(Duration::from_secs(seconds));
    let end = etw::now();
    session.stop()?;
    println!("{} MB, called {before}, traced {start} to {end}, saved {}", file.metadata()?.len() >> 20, etw::now());
    Ok(())
}

/// Prints the report for one trace file. Without PresentMon's frames, the costs are for the whole trace.
fn summary(file: &Path, exe: &str, frames: Option<&str>, json: bool) -> Result<()> {
    let trace = etw::read::read(file, exe)?;
    let mut symbols = symbols::Symbols::new(&trace, home::Home::find().dir.join("symbols"));
    let spans = match frames {
        Some(frames) => {
            let (first, last) = analyze::extent(&trace).ok_or("The trace is empty")?;
            report::spans(&frames::read(Path::new(frames))?.0, first, last, trace.frequency as f64)
        }
        None => Vec::new(),
    };
    let report = analyze::analyze(&trace, &mut symbols, &spans).ok_or("No CPU samples in this trace")?;
    eprintln!("PID {}, main thread {}, {:.1} s, lost events {}", trace.pid, report.main_tid, report.seconds, trace.events_lost);
    let mut data = report::findings(&[(report, spans)]);
    data["notes"] = symbols.notes.into();
    if json {
        println!("{data:#}");
        return Ok(());
    }
    print!("{}", report::page(&file.to_string_lossy(), &serde_json::Value::Null, &data));
    Ok(())
}

/// Exit code when the window isn't open.
const NOT_OPEN: u8 = 2;

/// Sends a request to the window. `Err` holds the exit code to end with.
fn ask(request: &Value) -> std::result::Result<Value, ExitCode> {
    let answer = link::ask(request).map_err(|error| {
        if error.kind() == std::io::ErrorKind::NotFound {
            eprintln!("The WoT Perf window isn't open. Ask the user to start wotperf.exe, then try again.");
            return ExitCode::from(NOT_OPEN);
        }
        eprintln!("Error: {error}");
        ExitCode::FAILURE
    })?;
    match answer["error"].as_str().filter(|_| request["command"] == "record") {
        Some(error) => {
            eprintln!("Error: {error}");
            Err(ExitCode::FAILURE)
        }
        None => Ok(answer),
    }
}

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or("")
}

/// Follows the recording until it ends. Stopping this command doesn't stop the recording.
/// With `job`, it must be that one: the window may have been closed and opened again meanwhile.
fn wait(json: bool, job: Option<&Value>) -> std::result::Result<ExitCode, ExitCode> {
    let mut last = String::new();
    loop {
        let status = ask(&json!({"command": "status"}))?;
        if job.is_some_and(|job| status["job"] != *job) {
            eprintln!("Error: The recording was lost, because the WoT Perf window was closed or another recording started.");
            return Err(ExitCode::FAILURE);
        }
        if status["state"] == "recording" {
            let step = format!("Run {} of {}: {}", status["run"], status["runs"], text(&status["step"]));
            if step != last {
                eprintln!("{:4} s  {step}", status["seconds"].as_u64().unwrap_or(0));
                last = step;
            }
            thread::sleep(Duration::from_millis(500));
            continue;
        }
        print_status(&status, json);
        return Ok(if matches!(text(&status["state"]), "done" | "idle") { ExitCode::SUCCESS } else { ExitCode::FAILURE });
    }
}

fn print_status(status: &Value, json: bool) {
    if json {
        println!("{status:#}");
        return;
    }
    println!("State: {}", text(&status["state"]));
    println!("Replay: {}", status["replay"].as_str().unwrap_or("none picked"));
    println!("Game: {}", text(&status["game_dir"]));
    println!("Runs: {}", text(&status["runs_dir"]));
    if status["state"] == "recording" {
        println!("\"{}\", run {} of {}: {} ({} s)", text(&status["label"]), status["run"], status["runs"], text(&status["step"]), status["seconds"]);
    }
    if let Some(error) = status["error"].as_str() {
        println!("Error: {error}");
    }
    for report in status["reports"].as_array().into_iter().flatten() {
        println!("Report: {}", text(report));
    }
    for run in status["unusable_runs"].as_array().into_iter().flatten() {
        println!("Can't be compared, so record one more with this label: {}", text(run));
    }
}

/// Asks the window to record the replay that is picked there, and waits for the reports.
fn record(args: &[&str]) -> Result<ExitCode> {
    let usage = "Usage: wotperf record --label NAME [--runs N] [--keep-trace] [--json]";
    let (mut label, mut runs, mut keep_trace, mut json) = (None, 1, false, false);
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        match *arg {
            "--label" => label = Some(*args.next().ok_or(usage)?),
            "--runs" => runs = args.next().and_then(|n| n.parse::<u64>().ok()).ok_or(usage)?,
            "--keep-trace" => keep_trace = true,
            "--json" => json = true,
            _ => return Err(usage.into()),
        }
    }
    let request = json!({"command": "record", "label": label.ok_or(usage)?, "runs": runs, "keep_trace": keep_trace});
    Ok(ask(&request).and_then(|answer| wait(json, Some(&answer["job"]))).unwrap_or_else(|code| code))
}

/// Exit codes: 0 better, 3 worse, 4 no clear answer, 1 for an error.
fn compare(args: &[&str]) -> Result<ExitCode> {
    let (before, after, json) = match args {
        [before, after] => (before, after, false),
        [before, after, "--json"] => (before, after, true),
        _ => return Err("Usage: wotperf compare <before> <after> [--json]".into()),
    };
    let (verdict, result) = compare::compare(&replay::Places::default().runs_dir, before, after)?;
    if json {
        println!("{result:#}");
    } else {
        print!("{}", compare::page(&result));
    }
    Ok(match verdict {
        compare::Verdict::Better => ExitCode::SUCCESS,
        compare::Verdict::Worse => ExitCode::from(3),
        compare::Verdict::Unclear => ExitCode::from(4),
    })
}

/// Plays a replay in the game, waits for the end and prints how long each part took.
fn replay(args: &[&str]) -> Result<()> {
    let usage = "Usage: wotperf replay <file.wotreplay> [--game-dir DIR]";
    let mut options = None;
    let mut game_dir = None;
    let mut args = args.iter();
    while let Some(arg) = args.next() {
        match *arg {
            "--game-dir" => game_dir = Some(args.next().ok_or(usage)?),
            file if options.is_none() && !file.starts_with("--") => options = Some(replay::Options::new(file.into())),
            _ => return Err(usage.into()),
        }
    }
    let mut options = options.ok_or(usage)?;
    if let Some(dir) = game_dir {
        options.places.game_dir = dir.into();
    }
    let cancel = replay::Cancel::default();
    replay::win::cancel_on_ctrl_c(&cancel);
    let start = Instant::now();
    let outcome = replay::run(&options, &cancel, &mut |event| {
        let at = start.elapsed().as_secs();
        match event {
            replay::Event::Loading { .. } => println!("{at:4} s  Game started, loading the replay (Ctrl+C cancels)"),
            replay::Event::Countdown => println!("{at:4} s  Countdown"),
            replay::Event::BattleStarted { replay_time, .. } => println!("{at:4} s  Battle started (replay clock {replay_time:.1} s)"),
            replay::Event::BattleEnded { .. } => println!("{at:4} s  Battle ended, closing the game"),
        }
        Ok(())
    })?;
    println!("Loading took {:.1} s. The battle took {:.1} s by the system clock and {:.1} s by the replay clock. Closing took {:.1} s.",
        outcome.to_battle.as_secs_f64(), outcome.battle.as_secs_f64(), outcome.replay_seconds, outcome.closing.as_secs_f64());
    if !outcome.finished {
        println!("The replay file ran out before the game's own end of battle.");
    }
    if outcome.mods_changed.is_empty() {
        println!("The mods folder is the same as before. Run folder: {}", outcome.run_dir.display());
    } else {
        println!("The mods folder is NOT the same as before:\n  {}", outcome.mods_changed.join("\n  "));
    }
    Ok(())
}

const COMMANDS: &str = "\
wotperf                                        open the window
wotperf record --label NAME [--runs N]         record the replay picked in the window, and wait for the reports
wotperf status [--wait]                        what the window is doing. --wait: until the recording ends
wotperf cancel                                 stop the recording and close the game
wotperf compare <before> <after>               did it help? Takes labels
wotperf show <label or run> --function NAME    callers, callees and stacks of one function

record, status, compare and show also take --json.
Exit codes: 0 success or better, 1 error, 2 the window isn't open, 3 worse, 4 no clear answer.

For developers:
wotperf replay <file> [--game-dir DIR]         play a replay without recording
wotperf trace <file.etl> <seconds>             make one deep trace
wotperf summary <file.etl> <exe> [frames.csv [--json]]";

fn run(args: &[&str]) -> Result<ExitCode> {
    let places = replay::Places::default();
    match args {
        [] => window::open(places, args)?,
        // For another installation, or a test.
        ["--game-dir", dir] => window::open(replay::Places { game_dir: dir.into(), ..places }, args)?,
        ["record", rest @ ..] => return record(rest),
        ["status", rest @ ..] if rest.iter().all(|a| ["--wait", "--json"].contains(a)) => {
            let json = rest.contains(&"--json");
            if rest.contains(&"--wait") {
                return Ok(wait(json, None).unwrap_or_else(|code| code));
            }
            match ask(&json!({"command": "status"})) {
                Ok(status) => print_status(&status, json),
                Err(code) => return Ok(code),
            }
        }
        ["cancel"] => match ask(&json!({"command": "cancel"})) {
            Ok(answer) if answer["cancelled"] == true => {
                println!("Cancelling. The game closes first.");
                return Ok(wait(false, None).map_or_else(|code| code, |_| ExitCode::SUCCESS));
            }
            Ok(_) => println!("Nothing is being recorded."),
            Err(code) => return Ok(code),
        },
        ["compare", rest @ ..] => return compare(rest),
        ["show", run, "--function", name] => print!("{}", show::page(&show::show(&places.runs_dir, run, name)?)),
        ["show", run, "--function", name, "--json"] => println!("{:#}", show::show(&places.runs_dir, run, name)?),
        ["replay", rest @ ..] => replay(rest)?,
        ["trace", file, seconds] => trace(Path::new(file), seconds.parse()?)?,
        ["summary", file, exe] => summary(Path::new(file), exe, None, false)?,
        ["summary", file, exe, frames] => summary(Path::new(file), exe, Some(frames), false)?,
        ["summary", file, exe, frames, "--json"] => summary(Path::new(file), exe, Some(frames), true)?,
        ["help" | "--help"] => println!("{COMMANDS}"),
        _ => return Err(format!("That command isn't right.\n\n{COMMANDS}").into()),
    }
    Ok(ExitCode::SUCCESS)
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    run(&args.iter().map(String::as_str).collect::<Vec<_>>()).unwrap_or_else(|error| {
        eprintln!("Error: {error}");
        ExitCode::FAILURE
    })
}
