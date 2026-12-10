//! The app's one window.
use crate::{compare, frames, jobs::{End, Jobs, MAX_RUNS}, link, replay};
use eframe::egui::{self, Button, Color32, RichText, ScrollArea, TextEdit, ViewportCommand};
use serde_json::Value;
use std::{env, ffi::OsStr, fs, io, os::windows::ffi::OsStrExt, path::{Path, PathBuf}, process::Command, ptr, sync::mpsc::{Receiver, channel}, thread, time::Duration};
use windows_sys::Win32::{
    System::Console::{FreeConsole, GetConsoleProcessList},
    UI::{Controls::Dialogs::*, Shell::ShellExecuteW, WindowsAndMessaging::{MB_ICONERROR, MessageBoxW, SW_SHOWNORMAL}},
};

const TITLE: &str = "WoT Perf";

/// Tells RivaTuner not to draw its overlay over this window. It looks for an exported variable with this name.
#[unsafe(no_mangle)]
#[used]
#[allow(non_upper_case_globals)]
pub static RTSSHooksCompatibility: u32 = 0;
std::arch::global_asm!(".section .drectve,\"yn\"", ".ascii \" -export:RTSSHooksCompatibility,data\"", ".text");

fn wide(text: impl AsRef<OsStr>) -> Vec<u16> {
    text.as_ref().encode_wide().chain([0]).collect()
}

/// Starts this program again with admin rights.
fn elevate(args: &[&str]) -> io::Result<()> {
    let exe = env::current_exe()?;
    let args = args.iter().map(|a| format!("\"{a}\"")).collect::<Vec<_>>().join(" ");
    let result = unsafe { ShellExecuteW(ptr::null_mut(), wide("runas").as_ptr(), wide(&exe).as_ptr(), wide(args).as_ptr(), ptr::null(), SW_SHOWNORMAL) };
    if result as usize > 32 { Ok(()) } else { Err(io::Error::other("WoT Perf needs admin rights to record what the CPU does")) }
}

fn show_error(text: &str) {
    unsafe { MessageBoxW(ptr::null_mut(), wide(text).as_ptr(), wide(TITLE).as_ptr(), MB_ICONERROR) };
}

/// Asks for a replay file. Runs on its own thread, so the window keeps working.
fn browse(start: Option<PathBuf>) -> Option<PathBuf> {
    let mut file = [0u16; 2048];
    let folder = start.and_then(|s| s.parent().map(wide)).unwrap_or(vec![0]);
    let filter = wide("World of Tanks replays\0*.wotreplay\0");
    let mut options: OPENFILENAMEW = unsafe { std::mem::zeroed() };
    options.lStructSize = size_of::<OPENFILENAMEW>() as u32;
    options.lpstrFilter = filter.as_ptr();
    options.lpstrFile = file.as_mut_ptr();
    options.nMaxFile = file.len() as u32;
    options.lpstrInitialDir = folder.as_ptr();
    options.Flags = OFN_FILEMUSTEXIST | OFN_EXPLORER | OFN_NOCHANGEDIR | OFN_HIDEREADONLY;
    if unsafe { GetOpenFileNameW(&mut options) } == 0 {
        return None;
    }
    let length = file.iter().position(|&c| c == 0)?;
    Some(String::from_utf16_lossy(&file[..length]).into())
}

struct Row {
    folder: PathBuf,
    name: String,
    label: String,
    work_ms: f64,
    problems: String,
    selected: bool,
}

/// All finished runs, newest first.
fn rows(runs: &Path) -> Vec<Row> {
    let mut rows: Vec<Row> = fs::read_dir(runs).into_iter().flatten().flatten().map(|d| d.path()).filter_map(|folder| {
        let read = |file: &str| serde_json::from_slice::<Value>(&fs::read(folder.join(file)).ok()?).ok();
        let (meta, data) = (read("meta.json")?, read("findings.json")?);
        Some(Row {
            name: folder.file_name()?.to_string_lossy().into_owned(),
            label: meta["label"].as_str()?.into(),
            work_ms: data["per_frame"]["work_ms"].as_f64()?,
            problems: data["problems"].as_array()?.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(" "),
            selected: false,
            folder,
        })
    }).collect();
    rows.sort_by(|a, b| b.name.cmp(&a.name));
    rows
}

struct App {
    jobs: Jobs,
    label: String,
    runs: u64,
    rows: Vec<Row>,
    /// How many reports the current job had when `rows` was read.
    seen: usize,
    picking: Option<Receiver<Option<PathBuf>>>,
    /// The last comparison or error.
    message: String,
    closing: bool,
}

impl App {
    fn new(jobs: Jobs, message: String) -> Self {
        let mut app = App { jobs, label: "before".into(), runs: 2, rows: Vec::new(), seen: 0, picking: None, message, closing: false };
        app.refresh();
        app
    }

    fn refresh(&mut self) {
        self.rows = rows(&self.jobs.places().runs_dir);
    }

    fn replay_row(&mut self, ui: &mut egui::Ui, busy: bool) {
        let replay = self.jobs.replay();
        ui.horizontal(|ui| {
            ui.label("Replay");
            if ui.add_enabled(!busy && self.picking.is_none(), Button::new("Browse...")).clicked() {
                let (send, receive) = channel();
                let (context, start) = (ui.ctx().clone(), replay.clone());
                thread::spawn(move || {
                    let _ = send.send(browse(start));
                    context.request_repaint();
                });
                self.picking = Some(receive);
            }
            let name = replay.as_ref().and_then(|r| r.file_name()).map_or("None picked".into(), |n| n.to_string_lossy());
            ui.label(RichText::new(name).strong());
        });
        if let Some(answer) = self.picking.as_ref().and_then(|p| p.try_recv().ok()) {
            self.picking = None;
            if let Some(file) = answer && let Err(error) = self.jobs.pick_replay(&file) {
                self.message = error.to_string();
            }
        }
    }

    fn record_row(&mut self, ui: &mut egui::Ui, busy: bool) {
        ui.horizontal(|ui| {
            ui.label("Label");
            ui.add_enabled(!busy, TextEdit::singleline(&mut self.label).desired_width(140.0));
            ui.label("Runs");
            ui.add_enabled(!busy, egui::DragValue::new(&mut self.runs).range(1..=MAX_RUNS));
            if busy {
                if ui.add_enabled(!self.closing, Button::new("Cancel")).clicked() {
                    self.jobs.cancel();
                }
            } else if ui.add_enabled(self.jobs.replay().is_some(), Button::new("Record")).clicked()
                && let Err(error) = self.jobs.start(&self.label, self.runs, false) {
                self.message = error;
            }
        });
        ui.label(match self.jobs.job() {
            _ if self.closing => "Closing the game first, then this window closes.".to_string(),
            None => "Ready.".into(),
            Some(job) => match job.end {
                None => format!("\"{}\", run {} of {}: {} ({} s)", job.label, job.run, job.runs, job.step, job.since.elapsed().as_secs()),
                Some(End::Done) => format!("\"{}\" is done.", job.label),
                Some(End::Cancelled) => format!("\"{}\" was cancelled.", job.label),
                Some(End::Failed(error)) => format!("\"{}\" failed: {error}", job.label),
            },
        });
    }

    fn runs_list(&mut self, ui: &mut egui::Ui) {
        let chosen: Vec<usize> = (0..self.rows.len()).filter(|&i| self.rows[i].selected).collect();
        ui.horizontal(|ui| {
            ui.heading("Runs");
            if ui.add_enabled(chosen.len() == 1, Button::new("Open report")).clicked() {
                // Through Explorer, so the editor doesn't get admin rights.
                let _ = Command::new("explorer.exe").arg(self.rows[chosen[0]].folder.join("report.md")).spawn();
            }
            if ui.add_enabled(chosen.len() == 1, Button::new("Copy path")).clicked() {
                ui.ctx().copy_text(self.rows[chosen[0]].folder.join("report.md").to_string_lossy().into_owned());
            }
            let different = chosen.len() == 2 && self.rows[chosen[0]].label != self.rows[chosen[1]].label;
            let compare = ui.add_enabled(different, Button::new("Compare"))
                .on_disabled_hover_text("Select two runs with different labels. All runs with those labels are compared.");
            if compare.clicked() {
                // The list is newest first, so the second one is "before".
                let (after, before) = (&self.rows[chosen[0]].label, &self.rows[chosen[1]].label);
                self.message = match compare::compare(&self.jobs.places().runs_dir, before, after) {
                    Ok((_, result)) => format!("{before} -> {after}\n{}", compare::page(&result)),
                    Err(error) => error.to_string(),
                };
            }
        });
        let height = if self.message.is_empty() { ui.available_height() } else { ui.available_height() * 0.45 };
        ScrollArea::vertical().id_salt("runs").max_height(height).auto_shrink(false).show(ui, |ui| {
            if self.rows.is_empty() {
                ui.label("No runs yet.");
            }
            for row in &mut self.rows {
                ui.horizontal(|ui| {
                    ui.checkbox(&mut row.selected, &row.name);
                    if row.problems.is_empty() {
                        ui.weak(format!("{:.2} ms of work per frame", row.work_ms));
                    } else {
                        ui.colored_label(Color32::from_rgb(200, 90, 60), "not usable").on_hover_text(&row.problems);
                    }
                });
            }
        });
    }
}

impl App {
    fn content(&mut self, ui: &mut egui::Ui) {
        let busy = self.jobs.is_recording();
        self.replay_row(ui, busy);
        self.record_row(ui, busy);
        ui.separator();
        self.runs_list(ui);
        if !self.message.is_empty() {
            ui.separator();
            if ui.button("Clear").clicked() {
                self.message.clear();
            }
            ScrollArea::both().id_salt("message").auto_shrink(false).show(ui, |ui| {
                ui.add(egui::Label::new(RichText::new(&self.message).monospace()).extend());
            });
        }
    }
}

impl eframe::App for App {
    fn logic(&mut self, context: &egui::Context, _: &mut eframe::Frame) {
        let busy = self.jobs.is_recording();
        if context.input(|i| i.viewport().close_requested()) && busy {
            context.send_viewport_cmd(ViewportCommand::CancelClose);
            self.jobs.cancel();
            self.closing = true;
        } else if self.closing && !busy {
            context.send_viewport_cmd(ViewportCommand::Close);
        }
        if busy {
            context.request_repaint_after(Duration::from_secs(1));
        }
        let reports = self.jobs.job().map_or(0, |j| j.reports.len());
        if reports != self.seen {
            self.seen = reports;
            self.refresh();
        }
    }

    fn ui(&mut self, ui: &mut egui::Ui, _: &mut eframe::Frame) {
        egui::CentralPanel::default().show(ui, |ui| self.content(ui));
    }
}

/// Opens the window. `args` are passed on when it has to start again as admin.
pub fn open(places: replay::Places, args: &[&str]) -> crate::Result<()> {
    if !replay::win::on_the_users_desktop() {
        return Err("This shell isn't on the user's desktop, so nobody would see the window. Ask the user to open wotperf.exe themselves.".into());
    }
    if !places.game_dir.join(r"win64\WorldOfTanks.exe").is_file() {
        let error = format!("World of Tanks was not found in {}. Open WoT Perf from G.I.M.'s Performance tab, or start it with --game-dir and the game's folder.", places.game_dir.display());
        show_error(&error);
        return Err(error.into());
    }
    if !replay::win::is_elevated() {
        return Ok(elevate(args)?);
    }
    // Close the console, but only if nobody else is using it.
    if unsafe { GetConsoleProcessList([0; 2].as_mut_ptr(), 2) } == 1 {
        unsafe { FreeConsole() };
    }
    let cleaned = replay::recover(&places);
    let jobs = Jobs::new(places);
    if let Err(error) = link::serve(jobs.clone()) {
        let open = error.kind() == io::ErrorKind::PermissionDenied;
        show_error(&if open { "WoT Perf is already open.".into() } else { format!("WoT Perf can't start: {error}") });
        return Err(error.into());
    }
    let mut message = String::new();
    if cleaned {
        message += "Cleaned up what a stopped run left in the game (the helper mod and the window mode).\n";
    }
    if let Err(error) = frames::presentmon() {
        message += &error.to_string();
    }
    let app = App::new(jobs.clone(), message);
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default().with_inner_size([720.0, 560.0]).with_min_inner_size([480.0, 320.0]),
        ..Default::default()
    };
    let result = eframe::run_native(TITLE, options, Box::new(move |creation| {
        let context = creation.egui_ctx.clone();
        jobs.on_change(move || context.request_repaint());
        Ok(Box::new(app))
    }));
    if let Err(error) = &result {
        show_error(&error.to_string());
    }
    Ok(result?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use eframe::egui::{Event, Modifiers, PointerButton, Pos2, RawInput, Rect, Shape, vec2};

    /// Shows one frame. Returns every text in it with its position.
    fn show(app: &mut App, context: &egui::Context, events: Vec<Event>) -> Vec<(String, Pos2)> {
        fn texts(shape: &Shape, into: &mut Vec<(String, Pos2)>) {
            match shape {
                Shape::Text(text) => into.push((text.galley.text().into(), text.pos + text.galley.size() / 2.0)),
                Shape::Vec(shapes) => shapes.iter().for_each(|s| texts(s, into)),
                _ => {}
            }
        }
        let input = RawInput { screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(720.0, 560.0))), events, ..Default::default() };
        let mut output = context.run_ui(input, |ui| app.content(ui));
        output.textures_delta.clear(); // nothing is drawn here
        let mut found = Vec::new();
        output.shapes.iter().for_each(|s| texts(&s.shape, &mut found));
        found
    }

    fn click(app: &mut App, context: &egui::Context, name: &str) {
        show(app, context, vec![]);
        let pos = show(app, context, vec![]).into_iter().find(|t| t.0 == name).unwrap_or_else(|| panic!("no {name}")).1;
        let button = |pressed| Event::PointerButton { pos, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE };
        show(app, context, vec![Event::PointerMoved(pos), button(true)]);
        show(app, context, vec![button(false)]);
    }

    #[test]
    fn buttons_do_their_job() {
        let root = env::temp_dir().join("wotperf-test-window");
        let _ = fs::remove_dir_all(&root);
        let runs = root.join("runs");
        for (name, label, work) in [("1_a", "a", 4.0), ("2_a", "a", 4.0), ("3_b", "b", 5.0), ("4_b", "b", 5.0)] {
            compare::tests::save(&runs, name, label, label, work, 1.0, &[]);
        }
        compare::tests::save(&runs, "5_b", "b", "b", 9.0, 1.0, &["Too short."]);
        let places = replay::Places { game_dir: root.join("game"), preferences: root.join("p.xml"), runs_dir: runs };
        let context = egui::Context::default();
        let mut app = App::new(Jobs::new(places), String::new());
        assert!(show(&mut app, &context, vec![]).iter().any(|t| t.0 == "not usable"));

        click(&mut app, &context, "Record"); // greyed out without a replay
        assert!(app.jobs.job().is_none() && app.message.is_empty());

        click(&mut app, &context, "3_b");
        click(&mut app, &context, "Compare"); // greyed out with one run
        assert!(app.message.is_empty());
        click(&mut app, &context, "4_b");
        click(&mut app, &context, "Compare"); // greyed out with one label
        assert!(app.message.is_empty());
        click(&mut app, &context, "4_b");
        click(&mut app, &context, "1_a");
        click(&mut app, &context, "Compare");
        assert!(app.message.starts_with("a -> b\nVerdict: WORSE"), "the older one is \"before\": {}", app.message);
        click(&mut app, &context, "Clear");
        assert!(app.message.is_empty());

        app.label = "not ok!".into();
        app.jobs.set_replay_for_test(&root.join("x.wotreplay"));
        click(&mut app, &context, "Record");
        assert!(app.message.starts_with("The label must be"));
        fs::remove_dir_all(&root).unwrap();
    }
}
