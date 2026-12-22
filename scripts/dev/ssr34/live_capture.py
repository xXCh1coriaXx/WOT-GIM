"""Launch only the isolated stock client and capture requested frames."""

import json
import os
from pathlib import Path
import time
import traceback
import renderdoc as rd

root = Path(os.environ["SSR34_VANILLA"])
client = Path(os.environ.get("SSR34_CLIENT", str(root / "client")))
replay = Path(os.environ.get("SSR34_REPLAY", str(root / "lakeville.wotreplay")))
log = root / "capture.log"


def report(value):
    with log.open("a", encoding="utf-8") as file:
        file.write(str(value) + "\n")


def main():
    env = [
        rd.EnvironmentModification(
            rd.EnvMod.Set, rd.EnvSep.NoSep, name, str(root / location)
        )
        for name, location in (
            ("APPDATA", "profile/roaming"),
            ("LOCALAPPDATA", "profile/local"),
        )
    ]
    opts = rd.CaptureOptions()
    opts.allowFullscreen = True
    reconnect = os.environ.get("SSR34_TARGET")
    if reconnect:
        ident = int(reconnect)
    else:
        result = rd.ExecuteAndInject(
            str(client / "win64/WorldOfTanks.exe"),
            str(client / "win64"),
            '"' + str(replay) + '"',
            env,
            str(root / "frames/vanilla"),
            opts,
            False,
        )
        report("Launch: " + str(result.result) + " ident=" + str(result.ident))
        if not result.ident:
            raise RuntimeError("launch failed")
        ident = result.ident
    control = rd.CreateTargetControl("", ident, "SSR34 vanilla", False)
    if not control:
        raise RuntimeError("target connection failed")
    (root / "pid.txt").write_text(str(control.GetPID()))
    seen = {"request-01.json", "request-02.json"} if reconnect else set()
    start = time.monotonic()
    try:
        while control.Connected() and time.monotonic() - start < 420:
            message = control.ReceiveMessage()
            if message.type != rd.TargetControlMessageType.Noop:
                report(message.type)
            for request in sorted(root.glob("request-*.json")):
                if request.name in seen:
                    continue
                try:
                    count = int(json.loads(request.read_text())["count"])
                except ValueError:
                    continue
                control.TriggerCapture(count)
                seen.add(request.name)
                report("Triggered " + str(count) + " " + request.name)
            if (root / "stop-capture.txt").exists():
                break
    finally:
        control.Shutdown()


try:
    main()
except BaseException:
    report(traceback.format_exc())
finally:
    os._exit(0)
