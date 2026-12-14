"""TankPort for WoT EU — Lesta quality-of-life and visual ports."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from shadows.proxy_config import ProxySettings, load_ini
from shadows.exe_patches import (
    inspect_exe_binary,
)
from shadows.build import (
    DEFAULT_CLIENT,
)
from shadows.patch_xml_optimizations import (
    STREAMING_MODES,
)

from shadows.profile_apply import (
    EXE_REL_PATH, INI_REL_PATH, UNIVERSAL_ATLAS_SCALES,
    PROFILE_NAMES, collect_status,
    apply_profile, restore_previous,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT, help="Path to WoT EU client root")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="Print status and exit")
    group.add_argument("--profile", choices=PROFILE_NAMES, help="Apply Universal, offline Replay Original, or Stock")
    group.add_argument("--restore-previous", action="store_true", help="Restore the previous configuration")
    group.add_argument("--enable", action="store_true", help="Alias for --profile replay")
    group.add_argument("--disable", action="store_true", help="Alias for --profile stock")
    parser.add_argument("--dry-run", action="store_true", help="Preview a profile switch without applying it")
    water = parser.add_mutually_exclusive_group()
    water.add_argument("--with-water", dest="water", action="store_true", default=None, help="Include the shallow-water port")
    water.add_argument("--no-water-mod", dest="water", action="store_false", help="Omit the shallow-water port")
    visual = parser.add_mutually_exclusive_group()
    visual.add_argument("--with-visual", dest="visual", action="store_true", default=None, help="Include the terrain blending port")
    visual.add_argument("--no-visual-mod", dest="visual", action="store_false", help="Omit the terrain blending port")
    parser.add_argument("--no-universal-shadow-patch", action="store_true",
                        help="Use the stock executable with Universal")
    detail = parser.add_mutually_exclusive_group()
    detail.add_argument("--extend-shadow-detail", dest="extend_shadow_detail", action="store_true", default=None,
                        help="Move dynamic shadow cascade splits farther out with Universal")
    detail.add_argument("--no-extend-shadow-detail", dest="extend_shadow_detail", action="store_false",
                        help="Use the usual Universal dynamic shadow cascade splits")
    parser.add_argument("--with-universal-atlas", action="store_true",
                        help="Enable the D32 Direct3D atlas proxy with Universal (default scale: 3x)")
    parser.add_argument("--probe", action="store_true", help="Install the diagnostic shadow package")
    parser.add_argument("--atlas-scale", type=int, choices=range(1, 5),
                        help="Atlas scale: 2x-4x with --with-universal-atlas, 1x-4x for Replay Original")
    depth = parser.add_mutually_exclusive_group()
    depth.add_argument("--depth32", dest="depth32", action="store_true", default=None, help="Use D32 for the replay atlas")
    depth.add_argument("--depth16", dest="depth32", action="store_false", help="Keep stock D16 for the replay atlas")
    parser.add_argument("--no-wotmod", action="store_true", help="Omit the shadow package from the replay profile")
    parser.add_argument("--streaming-profile", choices=STREAMING_MODES, default=None,
                        help="4K texture streaming profile (default: auto-detect 4K mods)")
    args = parser.parse_args()
    if args.dry_run and not (args.profile or args.enable or args.disable):
        parser.error("--dry-run requires --profile, --enable, or --disable")
    return args


def main() -> int:
    args = parse_args()
    client = args.client

    profile = "replay" if args.enable else "stock" if args.disable else args.profile
    if profile or args.restore_previous:
        try:
            if args.restore_previous:
                logs = restore_previous(client)
            else:
                replay = profile == "replay"
                settings = load_ini(client / INI_REL_PATH) if replay else ProxySettings()
                if replay and settings.universal_atlas:
                    settings = ProxySettings()
                if args.enable and not settings.binary_patch:
                    settings.binary_patch = True
                settings.enabled = True
                settings.use_wotmod = not args.no_wotmod
                settings.use_water_mod = replay if args.water is None else args.water
                settings.use_visual_mod = replay if args.visual is None else args.visual
                settings.universal_shadow_patch = not args.no_universal_shadow_patch
                if args.extend_shadow_detail is not None:
                    settings.extend_shadow_detail = args.extend_shadow_detail
                elif profile == "universal" and settings.universal_shadow_patch:
                    settings.extend_shadow_detail = inspect_exe_binary(client / EXE_REL_PATH).extended_shadow_detail
                settings.universal_atlas = args.with_universal_atlas
                settings.streaming_mode = args.streaming_profile
                if args.atlas_scale is not None:
                    settings.atlas_scale = args.atlas_scale
                elif profile == "universal" and settings.universal_atlas:
                    installed_ini = load_ini(client / INI_REL_PATH)
                    if installed_ini.universal_atlas and installed_ini.atlas_scale in UNIVERSAL_ATLAS_SCALES:
                        settings.atlas_scale = installed_ini.atlas_scale
                if args.depth32 is not None:
                    settings.upgrade_depth32 = args.depth32
                logs = apply_profile(client, profile, settings, probe=args.probe, preview=args.dry_run)
        except (BadZipFile, ParseError, KeyError, OSError, RuntimeError, ValueError) as error:
            print(f"Profile change failed: {error}", file=sys.stderr)
            return 1
        print("\n".join(logs))
        return 0

    if args.status:
        st = collect_status(client)
        ini: ProxySettings = st["ini"]  # type: ignore[assignment]
        eng: dict[str, object] = st["engine_config"]  # type: ignore[assignment]
        strm: dict[str, object] = st["streaming_config"]  # type: ignore[assignment]
        print(f"Client:            {st['client']}")
        print(f"WoT Running:       {st['wot_running']}")
        print(f"WorldOfTanks.exe:  {st['exe_state']} ({st['exe_details']})")
        print(f"Backup (.bak):     {st['bak_exists']}")
        print(f"Engine Config:     {eng['state']} ({eng['details']}, bak={eng['bak_exists']})")
        print(f"Streaming Config:  {strm['state']} ({strm['details']}, bak={strm['bak_exists']})")
        print(f"Proxy d3d11.dll:   installed={st['dll_installed']}, "
              f"recognized={st['dll_recognized']}, up_to_date={st['dll_up_to_date']}")
        if st["ini_exists"]:
            mode = "Universal atlas" if ini.universal_atlas else "Replay"
            print(f"Proxy INI:         {mode}, Enabled={int(ini.enabled)}, BinaryPatch={int(ini.binary_patch)}, "
                  f"AtlasScale={ini.atlas_scale}, D32={int(ini.upgrade_depth32)}, "
                  f"DynDist={ini.dynamic_shadow_distance}, TreeDist={ini.tree_shadow_distance}, "
                  f"CasterScale={ini.caster_bias_scale}, FixedCancel={ini.caster_fixed_bias_cancel}")
        else:
            print("Proxy INI:         Not installed")
        match = st["mod_up_to_date"] if st["shader_reference_available"] else "reference unavailable"
        print(f"Shader .wotmod:    {st['shader_variant']}, matches local variant={match}")
        print(f"Water .wotmod:     installed={st['water_mod_installed']}, up_to_date={st['water_mod_up_to_date']}")
        print(f"Visual .wotmod:    {st['visual_variant']}, matches full build={st['visual_mod_up_to_date']}")
        print(f"Profile recovery:  previous={st['previous_profile']}, pending={st['pending_profile']}")
        for conflict in st["conflicts"]:
            print(f"Resource conflict: {conflict}")
        return 0

    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

    import tkinter as tk
    from shadows.legacy_tk_gui import ShadowPatcherApp

    root = tk.Tk()
    ShadowPatcherApp(root, client)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
