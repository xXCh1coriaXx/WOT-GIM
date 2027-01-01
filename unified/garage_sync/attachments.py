"""Resolve customization attachment definitions to verified client texture members."""

import json
import os
import re
import struct
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from textures.scripts import app_paths
from textures.scripts.wot_common import decode_packed_xml, parse_dds_header
from textures.scripts.wot_discovery import detect_client_paths, effective_upscale_factor

_DEFINITIONS = "scripts/item_defs/customization/attachments/list.xml"
_REFERENCE = re.compile(rb"(?:content|vehicles|objects|particles)/[a-z0-9_./-]+\.(?:model|visual_processed|prefab|dds)", re.I)

_INDEX_LOCK = threading.Lock()
_INDEX_MEM: dict[tuple, dict] = {}
_KEPT = threading.local()


def _cache_path() -> Path:
    if os.environ.get(app_paths.DATA_DIR_ENV, "").strip() or app_paths.is_installed():
        return Path(app_paths.resolve_data_root()) / "attachment_index.json"
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "WOT-GIM" / "attachment_index.json"


def _should_persist(stamps) -> bool:
    if os.environ.get(app_paths.DATA_DIR_ENV, "").strip():
        return True
    if not stamps:
        return False
    tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    first = os.path.normcase(os.path.abspath(stamps[0][0]))
    return not (first == tmp or first.startswith(tmp + os.sep))


def _stamp_signature(stamps) -> list[list]:
    return [
        [os.path.basename(p), int(sz), int(mt), os.path.normcase(os.path.abspath(p))]
        for p, sz, mt in stamps
    ]


@contextmanager
def _keep_archives():
    """Open each package once per call: parsing a large package's directory costs far more than one read."""
    if getattr(_KEPT, "archives", None) is not None:
        yield
        return
    _KEPT.archives = {}
    try:
        yield
    finally:
        archives, _KEPT.archives = _KEPT.archives, None
        for archive in archives.values():
            archive.close()


@contextmanager
def _archive(path):
    archives = getattr(_KEPT, "archives", None)
    if archives is None:
        with zipfile.ZipFile(path) as archive:
            yield archive
        return
    archive = archives.get(path)
    if archive is None:
        archive = archives[path] = zipfile.ZipFile(path)
    yield archive


def _extract_references(key: str, data: bytes) -> list[str]:
    refs: list[str] = []
    if key.endswith(".prefab"):
        refs.extend(m.decode("ascii") for m in _REFERENCE.findall(data))
    else:
        try:
            root = decode_packed_xml(data)
            for field, value in _strings(root):
                if field in ("nodefullVisual", "nodelessVisual") and "/" in value:
                    refs.append(value + ".visual_processed")
                elif field == "parent" and "/" in value:
                    refs.append(value + ".model")
                elif field == "Texture" and value.lower().endswith(".dds"):
                    refs.append(value)
        except (ValueError, IndexError, UnicodeError, struct.error):
            return []
    out: list[str] = []
    for raw in refs:
        norm = raw.replace("\\", "/").lstrip("/").lower()
        if not norm:
            continue
        out.append(norm)
        if norm.endswith(".dds") and not norm.endswith("_hd.dds"):
            out.append(norm[:-4] + "_hd.dds")
    return out


def _parse_definitions_bytes(data: bytes) -> dict:
    try:
        root = decode_packed_xml(data)
    except (ValueError, IndexError, UnicodeError, struct.error):
        return {}
    result = {}
    for group in root.children:
        for node in group.children:
            if node.name != "attachment":
                continue
            fields = {child.name: child.value for child in node.children if not child.children}
            try:
                item_id = int(fields.get("id", 0))
            except (TypeError, ValueError):
                continue
            if item_id > 0:
                models = [fields[k] for k in ("modelName", "leftModelName", "rightModelName") if isinstance(fields.get(k), str)]
                result[item_id] = (str(fields.get("name") or item_id), models)
    return result


def _load_disk_index(stamps) -> dict | None:
    if not _should_persist(stamps):
        return None
    cache_file = _cache_path()
    if not cache_file.is_file():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            return None
        if data.get("packages") != _stamp_signature(stamps):
            return None
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, dict):
            return None
        return {
            str(k): (str(v[0]), str(v[1]), int(v[2]), int(v[3]))
            for k, v in raw_entries.items()
            if isinstance(v, list) and len(v) == 4
        }
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _save_disk_index(stamps, entries: dict) -> None:
    if not _should_persist(stamps):
        return
    cache_file = _cache_path()
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "packages": _stamp_signature(stamps),
            "entries": {k: [v[0], v[1], v[2], v[3]] for k, v in entries.items()},
        }
        fd, tmp_path = tempfile.mkstemp(prefix=".att_idx_", suffix=".tmp", dir=str(cache_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, separators=(",", ":"))
            os.replace(tmp_path, cache_file)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except OSError:
        pass


def _scan_relevant_entries(stamps) -> dict:
    """Scan .pkg archives one at a time, retaining only attachment list.xml + referenced assets."""
    entries: dict = {}
    defs_data: bytes | None = None

    # Check scripts.pkg first since WoT always keeps item_defs there.
    ordered_for_defs = sorted(
        stamps,
        key=lambda item: (0 if os.path.basename(item[0]).lower() == "scripts.pkg" else 1),
    )
    for path, _size, _mtime in ordered_for_defs:
        try:
            with zipfile.ZipFile(path) as archive:
                for member in archive.infolist():
                    if member.filename.lower() == _DEFINITIONS:
                        entries[_DEFINITIONS] = (path, member.filename, member.CRC, member.file_size)
                        defs_data = archive.read(member.filename)
                        break
        except (OSError, zipfile.BadZipFile, KeyError):
            continue
        if defs_data is not None:
            break

    if not defs_data:
        return entries

    definitions = _parse_definitions_bytes(defs_data)
    frontier: set[str] = set()
    for _name, models in definitions.values():
        for model in models:
            norm = model.replace("\\", "/").lstrip("/").lower()
            if norm:
                frontier.add(norm)
                if norm.endswith(".dds") and not norm.endswith("_hd.dds"):
                    frontier.add(norm[:-4] + "_hd.dds")

    visited_refs: set[str] = set()
    # Lowercase member names per package, so later waves only reopen packages that hold something wanted.
    pkg_names: dict[str, set[str]] = {}
    wave = 0
    while frontier and wave < 12:
        wave += 1
        next_frontier: set[str] = set()
        for path, _size, _mtime in stamps:
            known = pkg_names.get(path)
            if known is not None and known.isdisjoint(frontier):
                continue
            try:
                with zipfile.ZipFile(path) as archive:
                    names = set() if wave == 1 else None
                    for member in archive.infolist():
                        key = member.filename.lower()
                        if names is not None:
                            names.add(key)
                        if key in frontier:
                            if key not in entries:
                                entries[key] = (path, member.filename, member.CRC, member.file_size)
                            if (
                                key not in visited_refs
                                and entries[key][0] == path
                                and key.endswith((".prefab", ".model", ".visual_processed"))
                            ):
                                visited_refs.add(key)
                                try:
                                    raw = archive.read(member.filename)
                                except (OSError, KeyError, zipfile.BadZipFile):
                                    continue
                                for ref in _extract_references(key, raw):
                                    if ref not in entries and ref not in frontier:
                                        next_frontier.add(ref)
                    if names is not None:
                        pkg_names[path] = names
            except (OSError, zipfile.BadZipFile):
                continue
        frontier = next_frontier - set(entries.keys())
    return entries


def _index(stamps):
    with _INDEX_LOCK:
        cached = _INDEX_MEM.get(stamps)
        if cached is not None:
            return cached
    disk = _load_disk_index(stamps)
    if disk is None:
        disk = _scan_relevant_entries(stamps)
        _save_disk_index(stamps, disk)
    with _INDEX_LOCK:
        if len(_INDEX_MEM) >= 1 and stamps not in _INDEX_MEM:
            _INDEX_MEM.clear()
        _INDEX_MEM[stamps] = disk
        return disk


def _read(index, name):
    found = index.get(name.lower())
    if not found:
        return None
    try:
        with _archive(found[0]) as archive:
            return archive.read(found[1])
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def _strings(node):
    if isinstance(node.value, str):
        yield node.name, node.value
    for child in node.children:
        yield from _strings(child)


def _definitions(index):
    data = _read(index, _DEFINITIONS)
    if not data:
        return {}
    try:
        root = decode_packed_xml(data)
    except (ValueError, IndexError, UnicodeError, struct.error):
        return {}
    result = {}
    for group in root.children:
        for node in group.children:
            if node.name != 'attachment':
                continue
            fields = {child.name: child.value for child in node.children if not child.children}
            try:
                item_id = int(fields.get('id', 0))
            except (TypeError, ValueError):
                continue
            if item_id > 0:
                models = [fields[k] for k in ('modelName', 'leftModelName', 'rightModelName') if isinstance(fields.get(k), str)]
                result[item_id] = (str(fields.get('name') or item_id), models)
    return result


@lru_cache(maxsize=4)
def _definition_cache(stamps):
    return _definitions(_index(stamps))


def _texture(index, entry):
    found = index.get(entry.lower())
    if not found:
        return None
    try:
        with _archive(found[0]) as archive:
            with archive.open(found[1]) as source:
                header = parse_dds_header(source.read(128))
        return {'entry': found[1], 'package': found[0], 'crc': found[2],
                'width': header['width'], 'height': header['height'],
                'format': header['fourcc'], 'mips': header['mips'],
                'size': found[3], 'expected_size': header['expected_size']}
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return None


def _resolve_models(index, models):
    pending = list(models)
    visited = set()
    textures = {}
    blocked = ''
    while pending:
        name = pending.pop().replace("\\", "/").lstrip("/")
        key = name.lower()
        if key in visited:
            continue
        visited.add(key)
        if key.endswith('.dds'):
            if not key.endswith(('_am.dds', '_anm.dds')):
                continue
            low = _texture(index, name)
            high = _texture(index, name[:-4] + '_hd.dds')
            if ((name.lower() in index and not low) or
                    ((name[:-4] + '_hd.dds').lower() in index and not high)):
                blocked = 'Referenced texture is invalid'
            selected = high or low
            if selected:
                textures[selected['entry'].lower()] = {**selected, 'split': high is not None, 'low': low if high else None}
            else:
                blocked = 'Referenced texture is missing or invalid'
            continue
        data = _read(index, name)
        if not data:
            blocked = 'Referenced model or prefab is missing'
            continue
        if key.endswith('.prefab'):
            pending.extend(m.decode('ascii') for m in _REFERENCE.findall(data))
        else:
            try:
                root = decode_packed_xml(data)
                for field, value in _strings(root):
                    if field in ('nodefullVisual', 'nodelessVisual') and '/' in value:
                        pending.append(value + '.visual_processed')
                    elif field == 'parent' and '/' in value:
                        pending.append(value + '.model')
                    elif field == 'Texture' and value.lower().endswith('.dds'):
                        pending.append(value)
            except (ValueError, IndexError, UnicodeError, struct.error):
                continue
    records = [textures[k] for k in sorted(textures)]
    for record in records:
        try:
            if any(part in ('', '.', '..') for part in record['entry'].split('/')):
                raise ValueError('Unsafe texture path')
            low = record['low']
            for source in (record, low):
                if source and (source['format'] not in ('DXT1', 'DXT5') or source['size'] != source['expected_size']):
                    raise ValueError('Unsupported or invalid DDS texture')
            if record['entry'].lower().endswith(('_anm.dds', '_anm_hd.dds')) and record['format'] != 'DXT5':
                raise ValueError('Normal textures require DXT5')
            if record['split'] and (not low or record['mips'] != 1 or record['format'] != low['format'] or
                    (record['width'], record['height']) != (2 * low['width'], 2 * low['height'])):
                raise ValueError('Unsupported HD/SD mip layout')
            effective_upscale_factor(record['width'], record['height'], 2)
        except ValueError as exc:
            blocked = str(exc)
            break
    if not records and not blocked:
        blocked = 'No supported attachment textures found'
    return ([] if blocked else records), blocked


@lru_cache(maxsize=1024)
def _resolve_item(stamps, item_id):
    index = _index(stamps)
    name, models = _definition_cache(stamps).get(item_id, (str(item_id), []))
    textures, blocked = _resolve_models(index, models)
    return {'id': item_id, 'name': name, 'textures': textures, 'blocked_reason': blocked}


def clear_attachment_discovery_cache():
    _resolve_item.cache_clear()
    _definition_cache.cache_clear()
    with _INDEX_LOCK:
        _INDEX_MEM.clear()
    try:
        cache_file = _cache_path()
        if cache_file.is_file():
            cache_file.unlink()
    except OSError:
        pass


def resolve_attachment_assets(game_dir, ids):
    """Return verified source members for definition IDs, including unresolved IDs."""
    requested = set()
    for value in ids:
        try:
            item_id = int(value)
            if item_id > 0:
                requested.add(item_id)
        except (TypeError, ValueError):
            continue
    if not requested:
        return {}
    stamps = []
    for path in detect_client_paths(game_dir).get('packages', []):
        try:
            stat = os.stat(path)
            stamps.append((path, stat.st_size, stat.st_mtime_ns))
        except OSError:
            continue
    stamps = tuple(stamps)
    result = {}
    with _keep_archives():
        for item_id in sorted(requested):
            result[item_id] = deepcopy(_resolve_item(stamps, item_id))
    return result
