//! Tells whether a change helped, from at least two runs on each side.
use crate::Result;
use serde_json::{Value, json};
use std::{collections::{BTreeMap, BTreeSet}, fmt::Write, fs, path::{Path, PathBuf}};

/// Runs on one side needed before anything can be said.
const MIN_RUNS: usize = 2;
/// The change must be this many times bigger than the difference between runs of the same side.
const TIMES_NOISE: f64 = 2.0;
/// A function's change must be at least this many ms per frame to be listed.
const MIN_FUNCTION_MS: f64 = 0.03;

/// A delay of 1.1 ms that was planted in the proxy showed up as 1.7 ms of work.
const ABOUT_SIZE: &str = "Trust the direction, not the exact size: deep tracing makes waits look longer than they are.";

/// Name, where it is in findings.json, and the smallest change that counts, as a share.
/// Unchanged runs recorded 80 minutes apart differed by 1.8% in work and 0.8% in the slowest frames.
const METRICS: [(&str, &str, f64); 3] = [
    ("Work per frame", "/per_frame/work_ms", 0.03),
    ("Average frame time", "/frame_times/average_ms", 0.01),
    ("Slowest 1% of frames", "/frame_times/slowest_1_percent_ms", 0.05),
];

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Verdict {
    Better,
    Worse,
    Unclear,
}

impl Verdict {
    pub fn text(self) -> &'static str {
        match self {
            Verdict::Better => "better",
            Verdict::Worse => "worse",
            Verdict::Unclear => "no clear answer",
        }
    }
}

fn mean(values: &[f64]) -> f64 {
    values.iter().sum::<f64>() / values.len() as f64
}

/// Lower is better. Clear only if the two sides don't overlap and the change stands out from the noise.
fn judge(before: &[f64], after: &[f64], smallest: f64) -> Verdict {
    let range = |v: &[f64]| (v.iter().copied().fold(f64::MAX, f64::min), v.iter().copied().fold(f64::MIN, f64::max));
    let ((a_low, a_high), (b_low, b_high)) = (range(before), range(after));
    let change = mean(after) - mean(before);
    let noise = (a_high - a_low).max(b_high - b_low);
    if a_low <= b_high && b_low <= a_high || change.abs() <= TIMES_NOISE * noise || change.abs() < smallest {
        Verdict::Unclear
    } else if change < 0.0 {
        Verdict::Better
    } else {
        Verdict::Worse
    }
}

struct Run {
    name: String,
    meta: Value,
    data: Value,
}

/// The usable runs with a label, or one run by its folder name. Also returns why others were left out.
fn load(runs: &Path, wanted: &str, skipped: &mut Vec<String>) -> Result<Vec<Run>> {
    let mut found = Vec::new();
    for dir in fs::read_dir(runs).map_err(|e| format!("Can't read {}: {e}", runs.display()))?.flatten().map(|d| d.path()) {
        let read = |file: &str| fs::read(dir.join(file)).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok());
        let (Some(meta), Some(data)) = (read("meta.json"), read("findings.json")) else { continue };
        let name = dir.file_name().map_or(String::new(), |n| n.to_string_lossy().into_owned());
        if meta["label"] != wanted && name != wanted {
            continue;
        }
        match data["problems"].as_array().filter(|p| !p.is_empty()) {
            Some(problems) => skipped.push(format!("{name} was left out: {}", problems.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(" "))),
            None => found.push(Run { name, meta, data }),
        }
    }
    found.sort_by(|a, b| a.name.cmp(&b.name));
    Ok(found)
}

/// The run folder with this name, or the newest finished run with this label.
pub fn newest(runs: &Path, wanted: &str) -> Option<PathBuf> {
    let mut found: Vec<PathBuf> = fs::read_dir(runs).ok()?.flatten().map(|d| d.path()).filter(|dir| {
        let meta = fs::read(dir.join("meta.json")).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok());
        dir.join("report.md").is_file() && (dir.file_name().is_some_and(|n| n == wanted) || meta.is_some_and(|m| m["label"] == wanted))
    }).collect();
    found.sort();
    found.pop()
}

/// All differences between two setups, as "name: before -> after".
fn differences(before: &Value, after: &Value, name: &str, out: &mut Vec<String>) {
    if let (Some(a), Some(b)) = (before.as_object(), after.as_object()) {
        for key in a.keys().chain(b.keys()).collect::<BTreeSet<_>>() {
            let name = if name.is_empty() { key.clone() } else { format!("{name}, {key}") };
            differences(before.get(key).unwrap_or(&Value::Null), after.get(key).unwrap_or(&Value::Null), &name, out);
        }
    } else if before != after {
        let show = |v: &Value| match v {
            Value::Null => "missing".to_string(),
            Value::String(s) if s.len() == 64 => s[..12].to_string(), // a hash
            Value::String(s) => s.clone(),
            other => other.to_string(),
        };
        out.push(format!("{name}: {} -> {}", show(before), show(after)));
    }
}

pub fn compare(runs: &Path, before: &str, after: &str) -> Result<(Verdict, Value)> {
    let mut notes = Vec::new();
    let (a, b) = (load(runs, before, &mut notes)?, load(runs, after, &mut notes)?);
    let hint = if notes.is_empty() { String::new() } else { format!("\n{}", notes.join("\n")) };
    for (label, side) in [(before, &a), (after, &b)] {
        if side.len() < MIN_RUNS {
            return Err(format!("\"{label}\" has {} usable run(s), and at least {MIN_RUNS} are needed.{hint}", side.len()).into());
        }
    }
    let setup = |run: &Run| run.meta["setup"].clone();
    for (label, side) in [(before, &a), (after, &b)] {
        for run in &side[1..] {
            let mut inside = Vec::new();
            differences(&setup(&side[0]), &setup(run), "", &mut inside);
            if !inside.is_empty() {
                return Err(format!("The runs of \"{label}\" weren't recorded with the same setup, so use another label for one of them:\n{}", inside.join("\n")).into());
            }
        }
    }
    for (key, what) in [("replay_sha256", "replays"), ("game_version", "game versions")] {
        if a[0].meta["setup"][key] != b[0].meta["setup"][key] {
            return Err(format!("The two sides used different {what}, so they can't be compared.").into());
        }
    }
    let mut changed = Vec::new();
    differences(&setup(&a[0]), &setup(&b[0]), "", &mut changed);

    let mut verdicts = Vec::new();
    let mut metrics = Vec::new();
    for (name, at, share) in METRICS {
        let values = |side: &[Run]| side.iter().map(|r| r.data.pointer(at).and_then(Value::as_f64)).collect::<Option<Vec<_>>>();
        let (Some(x), Some(y)) = (values(&a), values(&b)) else { return Err(format!("A run has no value for \"{name}\".").into()) };
        let verdict = judge(&x, &y, share * mean(&x));
        verdicts.push(verdict);
        metrics.push(json!({"name": name, "before_ms": x, "after_ms": y, "change_ms": mean(&y) - mean(&x), "verdict": verdict.text()}));
    }
    let verdict = match (verdicts.contains(&Verdict::Better), verdicts.contains(&Verdict::Worse)) {
        (true, false) => Verdict::Better,
        (false, true) => Verdict::Worse,
        _ => Verdict::Unclear,
    };

    let mut functions: BTreeMap<&str, (Vec<f64>, Vec<f64>)> = BTreeMap::new();
    let table = |run: &'_ Run| run.data["main_thread_time_by_function"].as_object().cloned().unwrap_or_default();
    let tables: (Vec<_>, Vec<_>) = (a.iter().map(table).collect(), b.iter().map(table).collect());
    let get = |side: &[serde_json::Map<String, Value>], name: &str| side.iter().map(|t| t.get(name).and_then(Value::as_f64).unwrap_or(0.0)).collect::<Vec<_>>();
    for name in tables.0.iter().chain(&tables.1).flat_map(|t| t.keys()) {
        functions.entry(name).or_insert_with(|| (get(&tables.0, name), get(&tables.1, name)));
    }
    let mut functions: Vec<_> = functions.into_iter()
        .map(|(name, (x, y))| (name, mean(&y) - mean(&x), judge(&x, &y, MIN_FUNCTION_MS), mean(&x), mean(&y)))
        .filter(|f| f.2 != Verdict::Unclear).collect();
    functions.sort_by(|x, y| y.1.abs().total_cmp(&x.1.abs()));
    let names = |side: &[Run]| side.iter().map(|r| r.name.clone()).collect::<Vec<_>>();
    Ok((verdict, json!({
        "verdict": verdict.text(),
        "before": {"label": before, "runs": names(&a)},
        "after": {"label": after, "runs": names(&b)},
        "metrics": metrics,
        "about_the_size": ABOUT_SIZE,
        "functions": functions.iter().take(15).map(|(name, change, verdict, x, y)| json!({
            "function": name, "change_ms_per_frame": change, "before_ms": x, "after_ms": y, "verdict": verdict.text(),
        })).collect::<Vec<_>>(),
        "what_differs": changed,
        "notes": notes,
    })))
}

pub fn page(result: &Value) -> String {
    let number = |v: &Value| v.as_f64().unwrap_or(0.0);
    let text = |v: &Value| v.as_str().unwrap_or("").to_string();
    let list = |v: &Value| v.as_array().into_iter().flatten().map(|n| format!("{:.3}", number(n))).collect::<Vec<_>>().join(", ");
    let mut out = format!("Verdict: {}\n\n", text(&result["verdict"]).to_uppercase());
    for m in result["metrics"].as_array().into_iter().flatten() {
        let _ = writeln!(out, "{}: {} ({:+.3} ms)\n    before: {} ms\n    after:  {} ms",
            text(&m["name"]), text(&m["verdict"]), number(&m["change_ms"]), list(&m["before_ms"]), list(&m["after_ms"]));
    }
    let _ = writeln!(out, "{ABOUT_SIZE}");
    let functions = result["functions"].as_array().map_or(&[][..], Vec::as_slice);
    out += if functions.is_empty() { "\nNo single function changed clearly.\n" } else { "\nFunctions that changed, in ms per frame:\n" };
    for f in functions {
        let _ = writeln!(out, "  {:+.3}  {} ({:.3} -> {:.3})", number(&f["change_ms_per_frame"]), text(&f["function"]), number(&f["before_ms"]), number(&f["after_ms"]));
    }
    let changed = result["what_differs"].as_array().map_or(&[][..], Vec::as_slice);
    out += if changed.is_empty() { "\nBoth sides were recorded with the same setup.\n" } else { "\nWhat differs between the two sides:\n" };
    for line in changed.iter().chain(result["notes"].as_array().into_iter().flatten()) {
        let _ = writeln!(out, "  {}", text(line));
    }
    out
}

#[cfg(test)]
pub mod tests {
    use super::*;

    pub fn save(runs: &Path, name: &str, label: &str, proxy: &str, work: f64, map: f64, problem: &[&str]) {
        let dir = runs.join(name);
        fs::create_dir_all(&dir).unwrap();
        let meta = json!({"label": label, "setup": {"replay_sha256": "r", "game_version": "1", "proxy_sha256": proxy}});
        let data = json!({
            "problems": problem, "per_frame": {"work_ms": work}, "frame_times": {"average_ms": 6.06, "slowest_1_percent_ms": 9.0},
            "main_thread_time_by_function": {"proxy!Map": map, "exe!a": 1.0},
        });
        fs::write(dir.join("meta.json"), meta.to_string()).unwrap();
        fs::write(dir.join("findings.json"), data.to_string()).unwrap();
    }

    #[test]
    fn only_clear_changes_count() {
        assert_eq!(judge(&[5.0, 5.05], &[4.5, 4.52], 0.05), Verdict::Better);
        assert_eq!(judge(&[5.0, 5.05], &[6.0, 6.1], 0.05), Verdict::Worse);
        assert_eq!(judge(&[5.0, 5.2], &[5.1, 5.3], 0.05), Verdict::Unclear, "the sides overlap");
        assert_eq!(judge(&[5.0, 5.2], &[5.3, 5.4], 0.05), Verdict::Unclear, "runs of one side differ almost as much");
        assert_eq!(judge(&[5.0, 5.0], &[5.01, 5.01], 0.05), Verdict::Unclear, "too small to matter");
    }

    #[test]
    fn finds_the_change_the_fps_cap_hides() {
        let runs = std::env::temp_dir().join("wotperf-test-compare");
        let _ = fs::remove_dir_all(&runs);
        save(&runs, "1_before", "before", "old", 4.30, 0.10, &[]);
        save(&runs, "2_before", "before", "old", 4.35, 0.11, &[]);
        save(&runs, "3_after", "after", "new", 5.31, 1.10, &[]);
        assert!(compare(&runs, "before", "after").unwrap_err().to_string().contains("\"after\" has 1 usable"));
        save(&runs, "4_after", "after", "new", 9.99, 1.12, &["The window was not in front."]);
        assert!(compare(&runs, "before", "after").unwrap_err().to_string().contains("4_after was left out"));
        save(&runs, "5_after", "after", "new", 5.36, 1.12, &[]);
        let (verdict, result) = compare(&runs, "before", "after").unwrap();
        assert_eq!(verdict, Verdict::Worse);
        assert_eq!(result["functions"][0]["function"], "proxy!Map");
        assert_eq!(result["functions"].as_array().unwrap().len(), 1);
        assert_eq!(result["what_differs"], json!(["proxy_sha256: old -> new"]));
        assert!(page(&result).starts_with("Verdict: WORSE"));
        save(&runs, "6_after", "after", "newer", 5.36, 1.12, &[]);
        assert!(compare(&runs, "before", "after").unwrap_err().to_string().contains("same setup"));
        fs::remove_dir_all(&runs).unwrap();
    }
}
