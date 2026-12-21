import json
from pathlib import Path
import run
import export

export.WORKER = Path(__file__).with_name("draw_worker.py")
capture = next(
    x["capture"]
    for x in json.loads((run.V3 / "inventory.json").read_text())
    if x["frame"] == 7631
)
result = export.ask(Path(capture), "draw_postvs", events=[416, 422], out=str(run.ROOT))
(run.ROOT / "draw-probe.json").write_text(json.dumps(result, indent=2))
print(result)
