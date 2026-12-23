"""Write every copy of a graphics setting's facts from schema/graphics_settings.json. --check only reports drift.

Written: the fallback in js/graphics_schema.js, option names and slider limits in index.html, option names in
README.md (after an <!--opt:key--> mark) and docs/GRAPHICS_SETTINGS.md. Explanations stay hand-written.
"""

import argparse
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "schema/graphics_settings.json"
JS = "unified/gui_static/js/graphics_schema.js"
HTML = "unified/gui_static/index.html"
README = "README.md"
DOC = "docs/GRAPHICS_SETTINGS.md"


def replace_once(pattern: str, value: str, text: str, what: str) -> str:
    """Replace what stands between the pattern's two groups; it must stand there exactly once."""
    text, count = re.subn(pattern, lambda m: m[1] + value + m[2], text, flags=re.S)
    if count != 1:
        raise SystemExit(f"{what}: expected one place, found {count}")
    return text


def render_js(schema: dict, text: str) -> str:
    return replace_once(r"(// <generated>[^\n]*\n).*?(// </generated>)",
                        f"export const DEFAULT_GRAPHICS_SCHEMA = {json.dumps(schema, indent=2, ensure_ascii=False)};\n",
                        text, JS)


def render_html(schema: dict, text: str) -> str:
    for opt in schema["options"]:
        dom = opt.get("dom_id")
        if not dom:
            continue
        what, label = f"{HTML} #{dom}", html.escape(opt["label"], quote=False)
        if opt["type"] == "bool":
            text = replace_once(rf'(<input\b[^>]*\bid="{dom}"[^>]*>(?:(?!<input\b).)*?<strong>)[^<]*(</strong>)', label, text, what)
        elif f'<fieldset class="atlas-scale-wrap" id="{dom}">' in text:
            text = replace_once(rf'(<fieldset\b[^>]*\bid="{dom}"[^>]*>\s*<legend>)[^<]*(</legend>)', label, text, what)
            block = re.search(rf'<fieldset\b[^>]*\bid="{dom}".*?</fieldset>', text, re.S)[0]
            radios = [int(v) for v in re.findall(r'\bvalue="(\d+)"', block)]
            checked = re.findall(r'\bvalue="(\d+)"\s+checked', block)
            if radios != opt["allowed_values"] or checked != [str(opt["default"])]:
                raise SystemExit(f"{what}: choices {radios} (checked {checked}) differ from the schema; edit the choices by hand")
        else:
            values = opt["allowed_values"]
            if values != list(range(values[0], values[-1] + 1)):
                raise SystemExit(f"{what}: a slider needs whole numbers without gaps")
            for name, value in (("min", values[0]), ("max", values[-1]), ("step", 1), ("value", opt["default"])):
                text = replace_once(rf'(<input\b[^>]*\bid="{dom}"[^>]*?\s{name}=")[^"]*(")', str(value), text, f"{what} {name}")
            text = replace_once(rf'(<output\b[^>]*\bid="{dom}Value"[^>]*>)[^<]*(</output>)', str(opt["default"]), text, what)
    return text


def render_readme(schema: dict, text: str) -> str:
    labels = {opt["key"]: opt["label"] for opt in schema["options"]}
    for key in re.findall(r"<!--opt:(\w+)-->", text):
        if key not in labels:
            raise SystemExit(f"{README}: no setting named {key}")
        text = replace_once(rf"(<!--opt:{key}-->\*\*).*?(\*\*)", labels[key], text, f"{README} {key}")
    return text


def render_doc(schema: dict) -> str:
    labels = {opt["key"]: opt["label"] for opt in schema["options"]}
    kinds = {"mod": "Mod package", "program": "Game program", "diagnostic": "Diagnostics"}
    lines = [
        "# Graphics settings reference", "",
        f"Generated from `{SCHEMA}` by `python scripts/dev/graphics_schema.py`. Edit the schema, not this file.",
        "[README](../README.md) explains what each option does.", "",
        "| Setting | Key | Type | Default | Values | Needs |", "|---|---|---|---|---|---|",
    ]
    for opt in schema["options"]:
        values = opt.get("allowed_values")
        shown = "On or off" if not values else ", ".join(map(str, values)) if len(values) < 5 else f"{values[0]} to {values[-1]}"
        default = {True: "On", False: "Off"}.get(opt["default"]) if opt["type"] == "bool" else opt["default"]
        needs = ", ".join(labels[key] for key in opt["requires"]) or "-"
        lines.append(f"| {opt['label']} | `{opt['key']}` | {kinds[opt['tier']]} | {default} | {shown} | {needs} |")
    return "\n".join(lines) + "\n"


def render(root: Path = ROOT) -> dict[str, str]:
    """New text of every file that differs from the schema."""
    def read(name: str) -> str:
        path = root / name
        return path.read_bytes().decode("utf-8").replace("\r\n", "\n") if path.is_file() else ""

    schema = json.loads(read(SCHEMA))
    new = {
        JS: render_js(schema, read(JS)),
        HTML: render_html(schema, read(HTML)),
        README: render_readme(schema, read(README)),
        DOC: render_doc(schema),
    }
    return {name: text for name, text in new.items() if text != read(name)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="exit 1 if a file differs from the schema; write nothing")
    check = parser.parse_args().check
    changed = render()
    for name, text in changed.items():
        if not check:
            path = ROOT / name
            crlf = path.is_file() and b"\r\n" in path.read_bytes()  # keep the checkout's line endings
            path.write_text(text, encoding="utf-8", newline="\r\n" if crlf else "\n")
        print(f"{'differs from the schema' if check else 'updated'}: {name}")
    if check and changed:
        print("Run: python scripts/dev/graphics_schema.py")
    return int(check and bool(changed))


if __name__ == "__main__":
    raise SystemExit(main())
