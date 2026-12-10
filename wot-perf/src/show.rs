//! Everything one run knows about one function: what it cost, who called it and what it called.
use crate::{Result, compare, report::short};
use serde_json::{Value, json};
use std::{collections::{BTreeMap, HashMap}, fmt::Write, path::Path};

fn ranked(map: HashMap<&str, f64>, frames: f64) -> Vec<Value> {
    let mut rows: Vec<_> = map.into_iter().collect();
    rows.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(b.0)));
    rows.into_iter().take(12).map(|(name, ms)| json!({"function": name, "ms_per_frame": ms / frames})).collect()
}

/// `run` is a folder name or a label (then its newest run). `wanted` is a full name or a part of one.
pub fn show(runs: &Path, run: &str, wanted: &str) -> Result<Value> {
    let folder = compare::newest(runs, run).ok_or_else(|| format!("There is no finished run called \"{run}\"."))?;
    let read = |file: &str| -> Result<Value> { Ok(serde_json::from_slice(&std::fs::read(folder.join(file))?)?) };
    let (data, stacks) = (read("findings.json")?, read("stacks.json")?);
    let names: Vec<&str> = stacks["names"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();

    let lower = wanted.to_lowercase();
    let found: Vec<usize> = match names.iter().position(|n| n.eq_ignore_ascii_case(wanted)) {
        Some(exact) => vec![exact],
        None => (0..names.len()).filter(|&i| names[i].to_lowercase().contains(&lower)).collect(),
    };
    let id = match found[..] {
        [] => return Err(format!("No call stack in this run has a function like \"{wanted}\".").into()),
        [one] => one,
        _ => return Err(format!("Several functions match. Use a full name:\n  {}", found.iter().take(30).map(|&i| names[i]).collect::<Vec<_>>().join("\n  ")).into()),
    };

    let frames = data["per_frame"]["frames"].as_f64().unwrap_or(1.0);
    let (mut own, mut with_calls): (BTreeMap<&str, f64>, BTreeMap<&str, f64>) = Default::default();
    let (mut callers, mut callees): (HashMap<&str, f64>, HashMap<&str, f64>) = Default::default();
    let mut paths: Vec<(f64, &str, Vec<&str>)> = Vec::new();
    for entry in stacks["stacks"].as_array().into_iter().flatten() {
        let stack: Vec<usize> = entry["stack"].as_array().into_iter().flatten().filter_map(|i| Some(i.as_u64()? as usize)).collect();
        // Innermost first. In a recursive function the outermost call has the real caller.
        let (Some(first), Some(last)) = (stack.iter().position(|&i| i == id), stack.iter().rposition(|&i| i == id)) else { continue };
        let (kind, ms) = (entry["type"].as_str().unwrap_or(""), entry["ms"].as_f64().unwrap_or(0.0));
        *with_calls.entry(kind).or_default() += ms;
        if first == 0 {
            *own.entry(kind).or_default() += ms;
        } else {
            *callees.entry(names[stack[first - 1]]).or_default() += ms;
        }
        if let Some(&caller) = stack.get(last + 1) {
            *callers.entry(names[caller]).or_default() += ms;
        }
        paths.push((ms, kind, stack.iter().map(|&i| names[i]).collect()));
    }
    paths.sort_by(|a, b| b.0.total_cmp(&a.0));
    let table = |map: BTreeMap<&str, f64>| map.into_iter().map(|(kind, ms)| (kind.to_string(), json!(ms / frames))).collect::<serde_json::Map<_, _>>();
    let findings: Vec<&Value> = data["findings"].as_array().into_iter().flatten()
        .filter(|f| f["function"].as_str().is_some_and(|n| n == names[id] || n.strip_prefix(names[id]).is_some_and(|r| r.starts_with(" (inside")))).collect();
    Ok(json!({
        "run": folder.file_name().map(|n| n.to_string_lossy()),
        "function": names[id],
        "own_ms_per_frame": table(own),
        "ms_per_frame_with_everything_it_called": table(with_calls),
        "called_by": ranked(callers, frames),
        "it_called": ranked(callees, frames),
        "heaviest_stacks": paths.into_iter().take(8).map(|(ms, kind, stack)| json!({"type": kind, "ms_per_frame": ms / frames, "stack": stack})).collect::<Vec<_>>(),
        "findings": findings,
    }))
}

pub fn page(result: &Value) -> String {
    let number = |v: &Value| v.as_f64().unwrap_or(0.0);
    let text = |v: &Value| v.as_str().unwrap_or("").to_string();
    let mut out = format!("{}\nin {}, all times in ms per frame\n", text(&result["function"]), text(&result["run"]));
    for (title, key) in [("Its own time", "own_ms_per_frame"), ("With everything it called", "ms_per_frame_with_everything_it_called")] {
        let _ = writeln!(out, "\n{title}:");
        for (kind, ms) in result[key].as_object().into_iter().flatten() {
            let _ = writeln!(out, "  {:.3}  {kind}", number(ms));
        }
    }
    for (title, key) in [("Called by", "called_by"), ("It called", "it_called")] {
        let _ = writeln!(out, "\n{title}:");
        for row in result[key].as_array().into_iter().flatten() {
            let _ = writeln!(out, "  {:.3}  {}", number(&row["ms_per_frame"]), short(&text(&row["function"])));
        }
    }
    out += "\nHeaviest call stacks, innermost function first:\n";
    for row in result["heaviest_stacks"].as_array().into_iter().flatten().take(4) {
        let _ = writeln!(out, "  {:.3}  {}", number(&row["ms_per_frame"]), text(&row["type"]));
        for name in row["stack"].as_array().into_iter().flatten().take(14) {
            let _ = writeln!(out, "         {}", short(&text(name)));
        }
    }
    for finding in result["findings"].as_array().into_iter().flatten() {
        for row in finding["woken_by"].as_array().into_iter().flatten() {
            let _ = writeln!(out, "\nWaits ended by: {} ({:.3})", short(&text(&row["code"])), number(&row["ms_per_frame"]));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn callers_and_callees() {
        let runs = std::env::temp_dir().join("wotperf-test-show");
        let _ = fs::remove_dir_all(&runs);
        let dir = runs.join("1_x");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("meta.json"), r#"{"label": "x"}"#).unwrap();
        fs::write(dir.join("findings.json"), r#"{"per_frame": {"frames": 10.0}, "findings": [{"function": "b", "id": 1}]}"#).unwrap();
        let stacks = json!({"names": ["a", "bb", "b", "c"], "stacks": [
            {"type": "Computing", "ms": 10.0, "count": 1, "stack": [0, 2, 3]},
            {"type": "Computing", "ms": 5.0, "count": 1, "stack": [2, 3]},
            {"type": "Computing", "ms": 1.0, "count": 1, "stack": [1, 3]},
        ]});
        fs::write(dir.join("stacks.json"), stacks.to_string()).unwrap();
        fs::write(dir.join("report.md"), "").unwrap();
        let result = show(&runs, "x", "B").unwrap();
        assert_eq!(result["function"], "b", "an exact name wins over a part of one");
        assert_eq!(result["own_ms_per_frame"]["Computing"], 0.5);
        assert_eq!(result["ms_per_frame_with_everything_it_called"]["Computing"], 1.5);
        assert_eq!(result["it_called"], json!([{"function": "a", "ms_per_frame": 1.0}]));
        assert_eq!(result["called_by"], json!([{"function": "c", "ms_per_frame": 1.5}]));
        assert_eq!(result["findings"][0]["id"], 1);
        assert!(show(&runs, "x", "nothing").is_err());
        assert!(show(&runs, "y", "b").is_err());
        fs::remove_dir_all(&runs).unwrap();
    }
}
