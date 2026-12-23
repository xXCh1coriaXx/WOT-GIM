"""Run the lab's AMD FSR 4.1.2 replay session for one validated replay instead of its pinned Cliff replay.

fsr_replay.run() starts this in the lab's Python context after it has checked the lab files and copied the
replay into the replay copy of the game. Everything else is the lab's own code: its preflight (game program,
proxy, INI, empty mod folders, packages, log), worker, temporary proxy swap, recovery and log checks.
Once that preflight has passed, the player's own mods are copied in, and they are removed when the session ends.
With a fourth argument "capture" it uses the lab's amd-capture-build, the same proxy plus the RenderDoc loader,
which loads RenderDoc when fsr_replay.py passes WOTGIM_RENDERDOC to the game.
Usage: fsr_session.py <replay inside the replay copy> <its SHA-256> <the player's game folder, or "" for no mods>
                      [capture]
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(os.environ.get("WOT_GIM_WORKSPACE_ROOT") or Path(__file__).resolve().parents[3]).resolve()
GATE_C = WORKSPACE / "fsr41-lab" / "gate-c"
# This checkout's own package, not one installed from another folder.
sys.path.append(str(Path(__file__).resolve().parents[2]))

from unified.replay_lab import fsr_mods


def _lab_module(name):
    """Load only the two pinned lab entry points. c3_session imports session by name."""
    spec = importlib.util.spec_from_file_location(name, GATE_C / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


if __name__ == "__main__":
    session = _lab_module("session")
    c3_session = _lab_module("c3_session")
else:
    import session
    import c3_session


def chosen_replay_problem(replay: Path, expected: str) -> str:
    """The lab's own rules for its replay, applied to the chosen file."""
    if replay.parent != session.CLIENT / "replays" or replay.suffix.casefold() != ".wotreplay":
        return f"The replay must be in {session.CLIENT / 'replays'}"
    if replay.resolve() != replay or replay.stat().st_nlink != 1 or session.digest(replay) != expected:
        return f"Unexpected file or link: {replay}"
    return ""


def main(argv: list[str]) -> None:
    if len(argv) not in (3, 4) or argv[3:] not in ([], ["capture"]):
        raise ValueError("Expected the replay path, its SHA-256 and the game folder")
    build = "amd-capture-build" if argv[3:] else "amd-build"
    replay, expected, live = Path(argv[0]), argv[1], Path(argv[2]) if argv[2] else None
    lab_preflight, cliff = session.preflight, session.REPLAY

    def preflight() -> None:
        # The lab's checks still include its own Cliff replay, which stays in place.
        session.REPLAY = cliff
        try:
            lab_preflight()
        finally:
            session.REPLAY = replay
        problem = chosen_replay_problem(replay, expected)
        if problem:
            raise ValueError(problem)
        print(f"Verified the chosen replay {replay.name}.", flush=True)
        if live is None:
            print("Starting without mods.", flush=True)
            return
        print("Copying your mods…", flush=True)
        files, size = fsr_mods.stage(session.CLIENT, live, fsr_mods.VERSION)
        print(f"Loaded {fsr_mods.describe(files, size)} from {live}.", flush=True)

    session.REPLAY = replay
    session.preflight = preflight
    c3_session.BUILD = c3_session.HERE / build
    try:
        c3_session.replay()
    finally:
        removed = fsr_mods.unstage(session.CLIENT)
        if removed:
            print(f"Removed the {removed} copied mod files from the replay copy.", flush=True)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Replay test incomplete. {error}")
