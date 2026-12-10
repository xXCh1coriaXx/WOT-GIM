//! Turns the recorded frames and deep traces of one run into files an agent can work with.
use crate::{Result, analyze::{self, Cause, Report, Span}, frames::Frame, symbols::Owner};
use serde_json::{Value, json};
use std::{collections::{BTreeMap, BTreeSet, HashMap}, fmt::Write, fs, path::Path};

/// "Slow frames" are this share of the frames in the deep traces.
const SLOW_SHARE: f64 = 0.05;
/// Findings below this many ms per frame are noise.
const MIN_MS: f64 = 0.005;

/// The frames inside a trace, with the slowest ones marked.
pub fn spans(frames: &[Frame], first: i64, last: i64, ticks_per_second: f64) -> Vec<Span> {
    let inside: Vec<_> = frames.iter().filter(|f| f.start >= first && f.start < last).collect();
    let mut times: Vec<f64> = inside.iter().map(|f| f.ms).collect();
    times.sort_by(f64::total_cmp);
    let limit = times.get((times.len() as f64 * (1.0 - SLOW_SHARE)) as usize).copied().unwrap_or(f64::MAX);
    let end = |f: &Frame| f.start + (f.ms / 1000.0 * ticks_per_second) as i64;
    inside.into_iter().map(|f| Span { start: f.start, end: end(f), slow: f.ms >= limit }).collect()
}

/// Who can change this code.
fn who(owner: Owner) -> &'static str {
    match owner {
        Owner::Proxy => "proxy",
        Owner::Script => "script or mod",
        Owner::Game => "game exe",
        _ => "not fixable here",
    }
}

#[derive(Default)]
struct Finding {
    who: &'static str,
    ms: f64,
    slow_ms: f64,
    count: usize,
    traces: BTreeSet<usize>,
    callers: HashMap<String, f64>,
    wakers: HashMap<String, f64>,
    meanwhile: HashMap<String, f64>,
}

fn top(map: HashMap<String, f64>, count: usize) -> Vec<(String, f64)> {
    let mut rows: Vec<_> = map.into_iter().collect();
    rows.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
    rows.truncate(count);
    rows
}

/// The function a group belongs to. TBB's own time goes to the code that called it.
fn function(place: &[(String, Owner)]) -> (String, &'static str) {
    if place[0].1 == Owner::TaskLibrary && let Some(caller) = place.iter().find(|p| p.1 != Owner::TaskLibrary) {
        return (format!("{} (inside {})", caller.0, place[0].0), who(caller.1));
    }
    (place[0].0.clone(), who(place[0].1))
}

fn round(value: f64) -> f64 {
    (value * 10000.0).round() / 10000.0
}

/// Average and tail of the frame times outside the deep traces.
fn frame_times(frames: &[Frame]) -> Value {
    if frames.is_empty() {
        return Value::Null;
    }
    let mut times: Vec<f64> = frames.iter().map(|f| f.ms).collect();
    times.sort_by(f64::total_cmp);
    let mean = |v: &[f64]| v.iter().sum::<f64>() / v.len() as f64;
    let slowest = &times[times.len() - (times.len() / 100).max(1)..];
    let gpu: Vec<f64> = frames.iter().map(|f| f.gpu_ms).collect();
    json!({
        "count": times.len(),
        "average_ms": round(mean(&times)),
        "average_fps": round(1000.0 / mean(&times)),
        "slowest_1_percent_ms": round(mean(slowest)),
        "slowest_1_percent_fps": round(1000.0 / mean(slowest)),
        "longest_ms": round(times[times.len() - 1]),
        "gpu_busy_ms": round(mean(&gpu)),
    })
}

/// Everything the deep traces say, per frame.
pub fn findings(deep: &[(Report, Vec<Span>)]) -> Value {
    let frames = deep.iter().map(|d| d.1.len()).sum::<usize>().max(1) as f64;
    let slow_frames = deep.iter().flat_map(|d| &d.1).filter(|s| s.slow).count().max(1) as f64;
    let mut causes: BTreeMap<Cause, f64> = BTreeMap::new();
    let mut all: HashMap<(Cause, String), Finding> = HashMap::new();
    // What each function adds to the main thread's frame, also when it runs on a thread the main thread waits for.
    let mut critical: HashMap<String, f64> = HashMap::new();
    let mut inclusive: HashMap<&str, (Owner, f64)> = HashMap::new();
    let mut threads: HashMap<String, f64> = HashMap::new();
    let mut addresses: HashMap<&str, u32> = HashMap::new();
    for (i, (report, _)) in deep.iter().enumerate() {
        for (cause, ms) in &report.causes {
            *causes.entry(*cause).or_default() += ms;
        }
        for (name, owner, ms) in &report.inclusive {
            inclusive.entry(name).or_insert((*owner, 0.0)).1 += ms;
        }
        for (tid, name, ms) in &report.threads {
            let main = if *tid == report.main_tid { " (main)" } else { "" };
            *threads.entry(format!("{tid} {name}{main}")).or_default() += ms;
        }
        addresses.extend(report.addresses.iter().map(|(name, start)| (name.as_str(), *start)));
        for group in &report.groups {
            let (name, who) = function(&group.place);
            if !matches!(group.cause, Cause::Limiter | Cause::Tracing) {
                let ran: f64 = group.meanwhile.iter().map(|m| m.1).sum();
                let scale = if ran > group.ms { group.ms / ran } else { 1.0 };
                for (place, ms) in &group.meanwhile {
                    *critical.entry(place.split(" < ").next().unwrap_or("").to_string()).or_default() += ms * scale;
                }
                *critical.entry(name.clone()).or_default() += group.ms - ran * scale;
            }
            let finding = all.entry((group.cause, name)).or_default();
            finding.who = if group.cause == Cause::NoCore { "not fixable here" } else { who };
            finding.ms += group.ms;
            finding.slow_ms += group.slow_ms;
            finding.count += group.count;
            finding.traces.insert(i);
            let callers = group.place.iter().skip_while(|p| p.1 == Owner::TaskLibrary).skip(1).take(6).map(|p| p.0.as_str()).collect::<Vec<_>>().join(" < ");
            *finding.callers.entry(callers).or_default() += group.ms;
            for (name, ms) in &group.wakers {
                *finding.wakers.entry(name.clone()).or_default() += ms;
            }
            for (name, ms) in &group.meanwhile {
                *finding.meanwhile.entry(name.clone()).or_default() += ms;
            }
        }
    }
    let per_frame = |ms: f64| round(ms / frames);
    let total: f64 = causes.values().sum();
    let cause = |c: Cause| causes.get(&c).copied().unwrap_or(0.0);
    let work = total - cause(Cause::Limiter) - cause(Cause::Tracing);

    let mut all: Vec<_> = all.into_iter().filter(|(_, f)| f.ms / frames >= MIN_MS).collect();
    all.sort_by(|a, b| b.1.ms.total_cmp(&a.1.ms).then_with(|| a.0.cmp(&b.0)));
    let rows = |map, count| top(map, count).into_iter().map(|(code, ms)| json!({"code": code, "ms_per_frame": per_frame(ms)})).collect::<Vec<_>>();
    let findings: Vec<Value> = all.into_iter().enumerate().map(|(i, ((cause, name), f))| json!({
        "id": i + 1,
        "function": name,
        // Where the function starts in its file, counted from the file's load address.
        "address": addresses.get(name.split(" (inside").next().unwrap_or("")).map(|a| format!("0x{a:x}")),
        "type": cause.text(),
        "who_can_fix": f.who,
        "ms_per_frame": per_frame(f.ms),
        "ms_per_slow_frame": round(f.slow_ms / slow_frames),
        "share_of_work": if matches!(cause, Cause::Limiter | Cause::Tracing) { Value::Null } else { json!(round(f.ms / work)) },
        "samples": f.count,
        "in_traces": format!("{} of {}", f.traces.len(), deep.len()),
        "called_by": rows(f.callers, 3),
        "woken_by": rows(f.wakers, 2),
        "that_thread_was_running": rows(f.meanwhile, 6),
    })).collect();

    let mut inclusive: Vec<_> = inclusive.into_iter().filter(|(_, (_, ms))| ms / frames >= 0.02).collect();
    inclusive.sort_by(|a, b| b.1.1.total_cmp(&a.1.1).then_with(|| a.0.cmp(b.0)));
    json!({
        "per_frame": {
            "frames": frames,
            "frame_ms": per_frame(total),
            "work_ms": per_frame(work),
            "limiter_ms": per_frame(cause(Cause::Limiter)),
            "trace_cost_ms": per_frame(cause(Cause::Tracing)),
            "rough_fps_without_cap": round(1000.0 / (work / frames)),
            "causes": causes.iter().map(|(c, ms)| (c.text().to_string(), json!(per_frame(*ms)))).collect::<serde_json::Map<_, _>>(),
        },
        "findings": findings,
        "with_everything_it_called": inclusive.into_iter().take(150).map(|(name, (owner, ms))| json!({
            "function": name, "who_can_fix": who(owner), "ms_per_frame": per_frame(ms),
        })).collect::<Vec<_>>(),
        "threads": top(threads, 12).into_iter().map(|(name, ms)| json!({"thread": name, "cpu_ms_per_frame": per_frame(ms)})).collect::<Vec<_>>(),
        "main_thread_time_by_function": critical.into_iter().filter(|(_, ms)| ms / frames >= 0.002)
            .map(|(name, ms)| (name, json!(per_frame(ms)))).collect::<BTreeMap<_, _>>(),
    })
}

/// All call stacks of the main thread, and what the thread it waited for was running meanwhile. Names are stored once; a stack lists them by number, innermost first.
fn stacks<'a>(deep: &'a [(Report, Vec<Span>)]) -> Value {
    let mut ids: HashMap<&'a str, usize> = HashMap::new();
    let mut merged: BTreeMap<(&str, Vec<usize>), (f64, usize)> = BTreeMap::new();
    let mut add = |kind, place: &mut dyn Iterator<Item = &'a str>, ms: f64, count: usize| {
        let place = place.map(|name| {
            let next = ids.len();
            *ids.entry(name).or_insert(next)
        }).collect();
        let entry = merged.entry((kind, place)).or_default();
        entry.0 += ms;
        entry.1 += count;
    };
    for group in deep.iter().flat_map(|d| &d.0.groups) {
        add(group.cause.text(), &mut group.place.iter().map(|p| p.0.as_str()), group.ms, group.count);
        let ran: f64 = group.meanwhile.iter().map(|m| m.1).sum();
        for (place, ms) in &group.meanwhile {
            add("Running on the thread the main thread waited for", &mut place.split(" < "), ms * (group.ms / ran).min(1.0), *ms as usize);
        }
    }
    let mut names: Vec<_> = ids.into_iter().collect();
    names.sort_by_key(|n| n.1);
    json!({
        "names": names.into_iter().map(|n| n.0).collect::<Vec<_>>(),
        "stacks": merged.into_iter().map(|((kind, stack), (ms, count))| {
            json!({"type": kind, "ms": round(ms), "count": count, "stack": stack})
        }).collect::<Vec<_>>(),
    })
}

fn number(value: &Value) -> f64 {
    value.as_f64().unwrap_or(0.0)
}

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or("")
}

/// Template names can be hundreds of letters long. The full ones are in findings.json.
pub fn short(code: &str) -> String {
    code.split(" < ").map(|name| match name.char_indices().nth(90) {
        Some((at, _)) => format!("{}...{}", &name[..at], name.rfind("::").filter(|&i| i > at).map_or("", |i| &name[i..])),
        None => name.to_string(),
    }).collect::<Vec<_>>().join(" < ")
}

/// The one-page report.
pub fn page(run: &str, meta: &Value, data: &Value) -> String {
    let mut out = String::new();
    let frame = &data["per_frame"];
    let _ = writeln!(out, "# WoT Perf: {run}\n");
    if let Some(problems) = data["problems"].as_array().filter(|p| !p.is_empty()) {
        out += "**Don't use this run.** It can't be compared either.\n\n";
        for problem in problems {
            let _ = writeln!(out, "- {}", text(problem));
        }
        out += "\n";
    }
    let _ = writeln!(out, "The main thread needs **{:.2} ms of work per frame**. Lower is better, and this is the number to improve. Without an FPS cap that would be very roughly {:.0} FPS.\n",
        number(&frame["work_ms"]), number(&frame["rough_fps_without_cap"]));
    let cap = number(&meta["setup"]["rivatuner_fps_cap"]);
    if cap > 0.0 {
        let _ = writeln!(out, "RivaTuner caps the game at {cap:.0} FPS, so the main thread waits another {:.2} ms per frame. That wait is not a problem to fix.\n",
            number(&frame["limiter_ms"]));
    }
    if let Some(times) = data["frame_times"].as_object() {
        let _ = writeln!(out, "Measured without deep tracing: {:.1} FPS on average, {:.1} FPS in the slowest 1% of frames, longest frame {:.1} ms. The GPU was busy for {:.2} ms per frame.\n",
            number(&times["average_fps"]), number(&times["slowest_1_percent_fps"]), number(&times["longest_ms"]), number(&times["gpu_busy_ms"]));
    }
    out += "## Where the time goes\n\n| What the main thread does | ms per frame |\n|---|---|\n";
    let mut causes: Vec<_> = frame["causes"].as_object().into_iter().flatten().collect();
    causes.sort_by(|a, b| number(b.1).total_cmp(&number(a.1)));
    for (cause, ms) in causes {
        let _ = writeln!(out, "| {cause} | {:.3} |", number(ms));
    }
    let all = data["findings"].as_array().map_or(&[][..], Vec::as_slice);
    let (fixable, other): (Vec<_>, Vec<_>) = all.iter().partition(|f| f["who_can_fix"] != "not fixable here");
    out += "\n## Top findings\n\nNumbers match `findings.json`, which has all of them. The cost is the function's own time.\n";
    for f in fixable.iter().take(12) {
        let _ = writeln!(out, "\n### {}. `{}`\n", f["id"], short(text(&f["function"])));
        let _ = writeln!(out, "- **Cost:** {:.3} ms per frame, {:.3} ms in slow frames", number(&f["ms_per_frame"]), number(&f["ms_per_slow_frame"]));
        let _ = writeln!(out, "- **Type:** {}", text(&f["type"]));
        let _ = writeln!(out, "- **Who can fix it:** {}", text(&f["who_can_fix"]));
        if let Some(address) = f["address"].as_str() {
            let _ = writeln!(out, "- **Address:** {address} from the start of the module");
        }
        let _ = writeln!(out, "- **Evidence:** {} samples or waits, seen in {} deep traces", f["samples"], text(&f["in_traces"]));
        for (title, key, count) in [("Called by", "called_by", 1), ("Woken by", "woken_by", 1), ("That thread was running", "that_thread_was_running", 3)] {
            for row in f[key].as_array().into_iter().flatten().take(count).filter(|r| !text(&r["code"]).is_empty()) {
                let _ = writeln!(out, "- **{title}:** `{}` ({:.3} ms)", short(text(&row["code"])), number(&row["ms_per_frame"]));
            }
        }
    }
    out += "\n## Heaviest functions, with everything they called\n\n| Function | Who can fix it | ms per frame |\n|---|---|---|\n";
    // Above half of the work is only the game's main loop.
    let half = number(&frame["work_ms"]) / 2.0;
    let heavy = data["with_everything_it_called"].as_array().into_iter().flatten();
    for f in heavy.filter(|f| number(&f["ms_per_frame"]) < half && f["who_can_fix"] != "not fixable here").take(25) {
        let _ = writeln!(out, "| `{}` | {} | {:.3} |", short(text(&f["function"])), text(&f["who_can_fix"]), number(&f["ms_per_frame"]));
    }
    out += "\n## Not fixable here\n\n";
    for f in other.iter().take(6) {
        let _ = writeln!(out, "- {:.3} ms per frame: `{}` ({})", number(&f["ms_per_frame"]), short(text(&f["function"])), text(&f["type"]));
    }
    out += "\n## Good to know\n\n- This was a replay. Network and input handling differ from a live battle.\n";
    out += "- Work per frame comes from the deep traces. Tracing makes waits look longer than they are, so the sizes are approximate.\n";
    out += "- `fn_2a24880` means: no name is known, and the function starts at that address in its module.\n";
    for note in data["notes"].as_array().into_iter().flatten().filter(|n| !text(n).contains("Microsoft has none")) {
        let _ = writeln!(out, "- {}", text(note));
    }
    out
}

pub fn write(dir: &Path, meta: &Value, problems: &[String], notes: &[String], quiet: &[Frame], deep: &[(Report, Vec<analyze::Span>)]) -> Result<()> {
    let mut data = findings(deep);
    data["problems"] = json!(problems);
    data["notes"] = json!(notes);
    data["frame_times"] = frame_times(quiet);
    let run = dir.file_name().map_or(String::new(), |n| n.to_string_lossy().into_owned());
    fs::write(dir.join("meta.json"), serde_json::to_vec_pretty(meta)?)?;
    fs::write(dir.join("findings.json"), serde_json::to_vec_pretty(&data)?)?;
    fs::write(dir.join("stacks.json"), serde_json::to_vec(&stacks(deep))?)?;
    fs::write(dir.join("report.md"), page(&run, meta, &data))?; // last: it marks the run as complete
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::analyze::Group;

    fn group(cause: Cause, ms: f64, place: &[(&str, Owner)], meanwhile: &[(&str, f64)]) -> Group {
        Group {
            cause, ms, slow_ms: ms / 2.0, count: 1, place: place.iter().map(|(n, o)| (n.to_string(), *o)).collect(),
            wakers: Vec::new(), meanwhile: meanwhile.iter().map(|(n, ms)| (n.to_string(), *ms)).collect(),
        }
    }

    #[test]
    fn work_leaves_out_the_cap_and_the_trace() {
        let groups = vec![
            group(Cause::Computing, 30.0, &[("proxy!Map", Owner::Proxy), ("exe!a", Owner::Game)], &[]),
            group(Cause::TaskLibrary, 10.0, &[("tbb.dll", Owner::TaskLibrary), ("exe!a", Owner::Game)], &[]),
            group(Cause::Thread, 20.0, &[("exe!wait", Owner::Game)], &[("proxy!Map < exe!b", 15.0)]),
            group(Cause::Limiter, 35.0, &[("rtsshooks64.dll", Owner::Limiter)], &[]),
            group(Cause::Tracing, 5.0, &[("Windows event tracing", Owner::Kernel)], &[]),
        ];
        let causes = groups.iter().map(|g| (g.cause, g.ms)).collect();
        let report = Report {
            main_tid: 1, seconds: 0.1, causes, groups, threads: Vec::new(), inclusive: Vec::new(),
            addresses: HashMap::from([("exe!a".to_string(), 0x10)]),
        };
        let spans = (0..10).map(|i| Span { start: i, end: i + 1, slow: i == 0 }).collect();
        let data = findings(&[(report, spans)]);
        assert_eq!(data["per_frame"]["work_ms"], 6.0);
        assert_eq!(data["per_frame"]["limiter_ms"], 3.5);
        // Map costs 3 ms on the main thread and 1.5 ms on the thread the main thread waits for.
        assert_eq!(data["main_thread_time_by_function"]["proxy!Map"], 4.5);
        assert_eq!(data["main_thread_time_by_function"]["exe!wait"], 0.5);
        let tbb = data["findings"].as_array().unwrap().iter().find(|f| f["function"] == "exe!a (inside tbb.dll)").unwrap();
        assert_eq!((&tbb["who_can_fix"], &tbb["address"]), (&json!("game exe"), &json!("0x10")));
        assert_eq!(tbb["ms_per_slow_frame"], 5.0);
    }

    #[test]
    fn slow_frames_are_the_slowest_ones_inside_the_trace() {
        let frames: Vec<_> = (0..100).map(|i| Frame { start: i * 10, ms: if i % 20 == 3 { 9.0 } else { 5.0 }, gpu_ms: 1.0 }).collect();
        let spans = spans(&frames, 200, 600, 1000.0);
        assert_eq!(spans.len(), 40);
        assert_eq!(spans.iter().filter(|s| s.slow).count(), 2);
    }
}
