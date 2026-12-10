# Guide for the agent

Your job: find what costs CPU time in World of Tanks on this PC, change **one** thing, and prove with a measurement that it helped. This page is all you need to start.

The shell is PowerShell 5.1: chain commands with `;`, not `&&`. Below, `wotperf` means `& "<path>\wotperf.exe"`. The program is in the same folder as this guide, or in `target\release` next to it when it was built from source.

`wotperf status` prints the game folder and the runs folder. Below they are `<game>` and `<runs>`. `<gim>` is the folder with the G.I.M. source, which is the one above this guide's folder when you work from a source checkout.

## Before you start

1. The user must have the **WoT Perf window open** with a replay picked. Check with `wotperf status`. Exit code 2 means it isn't open. Then **ask the user to open it and wait. Never start `wotperf.exe` without a command yourself:** your shell may run on a hidden desktop, where nobody sees the window and the game can't start. Don't try to get admin rights either.
2. **Ask the user before your first recording.** Each run starts the real game, fills the screen for about 6 minutes, and the user can't use the PC meanwhile. If another window comes to the front, the run can't be used.
3. World of Tanks must be closed. Never close it yourself, except with `wotperf cancel` during a recording.

## The loop

1. **Measure:** `wotperf record --label map-cache-before --runs 2`
2. **Read** the newest `report.md`. Pick one finding you may change (see below) and say why you think it can be faster.
3. **Back up** every file you are about to change, see "Back up and undo".
4. **Make one change.** Two changes at once can't be told apart.
5. **Measure again:** `wotperf record --label map-cache-after --runs 2`
6. **Compare:** `wotperf compare map-cache-before map-cache-after`
7. Verdict **better**: keep it. Anything else: undo it, also when it is "no clear answer".
8. Tell the user what you changed, the verdict with its numbers, and whether the change is still installed.

Name the labels after your change, and use new ones every time: runs with an old label are added to the old ones. After you keep a change, its "after" runs are the "before" of the next one, so you don't have to measure again.

If `record` takes longer than your shell allows, the recording goes on anyway. Wait for it with `wotperf status --wait`. Never start a second one.

## Commands

| Command | What it does |
|---|---|
| `wotperf record --label NAME --runs 2` | Plays the replay and records it. Prints the report paths. |
| `wotperf status` | What the window is doing. With `--wait`, returns when the recording ends. |
| `wotperf cancel` | Stops the recording and closes the game. |
| `wotperf compare BEFORE AFTER` | Compares all usable runs of two labels. |
| `wotperf show LABEL --function NAME` | Callers, callees and call stacks of one function, from the newest run with that label. |

`record`, `status`, `compare` and `show` also take `--json`.

| Exit code | Meaning |
|---|---|
| 0 | It worked. For `compare`: better. |
| 1 | Error, the message says what to do |
| 2 | The window isn't open |
| 3 | Worse |
| 4 | No clear answer |

`record` can finish and still say that a run "can't be compared". Then record one more run with the same label.

## How to read a report

Each run has a folder `<runs>\<date>_<time>_<label>`:

| File | What's in it |
|---|---|
| `report.md` | One page. Start here. |
| `findings.json` | All findings, with more callers |
| `stacks.json` | Every call stack of the main thread. `wotperf show` reads it for you. |
| `frames.csv` | Every frame |
| `meta.json` | File hashes, settings and mods used |

- **Work per frame is the number to improve.** It is the main thread's time without RivaTuner's FPS limiter and without the cost of tracing. Average FPS hides changes, because the limiter holds the game at 165.
- **Trust the direction, not the exact size.** Tracing makes waits look longer than they are.
- **"Waiting for another game thread"** means the main thread is held up by work somewhere else. Making the waiting function faster does nothing. Look at **That thread was running**, which names the code it waited for.
- **"Inside TBB"** is the game's job system, busy handing out work or spinning until its workers finish.
- **Cost in slow frames** matters for stutter, the plain cost matters for average FPS.
- `fn_2a24880` is a function without a known name, at that address from the start of its module. For the game EXE, add the module's image base to look it up in a disassembler.
- `python27.dll` is the game's scripts and mods. Names of single script functions aren't known yet.
- The smallest change in work per frame that counts is 3%, about 0.15 ms. The game drifts by almost 2% on its own. Don't spend a test on a finding smaller than that, unless you can fix several with the same change.

## What you may change

| "Who can fix it" | Where the source is | Build and install |
|---|---|---|
| `proxy` | `<gim>\shadows\proxy` | `python -B shadows/proxy/build_proxy.py --install`, from `<gim>`. This also runs its tests. It needs a source checkout, not only the installed app. |
| `script or mod` | Our mods: `<gim>\unified`. The game's own scripts can be overridden by a mod of your own. | Put one new `.wotmod` in `<game>\mods\<version>`. It must be an uncompressed zip. |
| `game exe` | No source. Patches are byte changes in `win64\WorldOfTanks.exe`. | Ask the user first, every time, and show them the bytes you want to change and why. |
| `not fixable here` | Windows, the driver, RivaTuner | Leave it. |

Our shaders (`<gim>\shadows`) may be changed too, but they cost GPU time, and this tool measures the CPU. Read `<gim>\AGENTS.md` before you change anything in that project. It says never to touch the real game from tests. Installing the one change you are measuring in this loop is the exception.

**Never:**
- change game, graphics, RivaTuner or Windows **settings**. The user doesn't want faster settings, but faster code.
- change how the game plays or what the player can see. Only its speed.
- delete or replace a mod that you didn't make.
- edit files in `<runs>`, or change WoT Perf itself to get a better number.
- change anything while the game or a recording is running.

## Back up and undo

**`<gim>` may have work in it that isn't committed. Never use `git checkout`, `git restore`, `git reset`, `git stash` or `git clean` there**, they would destroy it. Undo with your own copies:

```powershell
$gim = "<gim>"; $game = "<game>"
$backup = "$gim\wot-perf\backups\map-cache-1"
New-Item -ItemType Directory -Force "$backup\dist"
Copy-Item "$game\win64\d3d11.dll" $backup
Copy-Item "$gim\shadows\proxy\proxy_d3d11.cpp" $backup
Copy-Item "$gim\shadows\dist\proxy\d3d11.*" "$backup\dist"
```

To undo, copy all of them back, then check that the installed file is the old one again:

```powershell
(Get-FileHash "$game\win64\d3d11.dll").Hash
```

It must be the same as the hash of your copy. Copying back `dist\proxy` matters too: `d3d11.pdb` gives the proxy's functions their names, and it only fits the DLL it was built with. If you added a `.wotmod`, undo means deleting that one file.

## When something goes wrong

- **The recording failed:** read the message. If World of Tanks is still open, tell the user. Nobody force-closes it.
- **`compare` says the runs of one label weren't recorded with the same setup:** something changed between those runs, even if it was only a file's date. Record both runs again under a new label.
- **The proxy shows up as `proxy!fn_...`:** the PDB doesn't fit the installed DLL. Build and install it again.
- **The game crashes or looks wrong with your change:** undo it, and tell the user what you saw.
