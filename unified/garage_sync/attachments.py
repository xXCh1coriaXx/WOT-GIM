"""Resolve customization attachment definitions to verified client texture members."""

import os
import re
import struct
import threading
import zipfile
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache

from textures.scripts.wot_common import decode_packed_xml, parse_dds_header
from textures.scripts.wot_discovery import detect_client_paths, effective_upscale_factor

_DEFINITIONS = "scripts/item_defs/customization/attachments/list.xml"
_REFERENCE = re.compile(rb"(?:content|vehicles|objects|particles)/[a-z0-9_./-]+\.(?:model|visual_processed|prefab|dds)", re.I)


_POOL = threading.local()


@contextmanager
def _shared_archives():
    """Keep each package open for one lookup: parsing a package's directory again per read took ~10 s."""
    _POOL.archives = {}
    try:
        yield
    finally:
        archives, _POOL.archives = _POOL.archives, None
        for archive in archives.values():
            archive.close()


@contextmanager
def _archive(path):
    archives = getattr(_POOL, "archives", None)
    if archives is None:
        with zipfile.ZipFile(path) as archive:
            yield archive
        return
    if path not in archives:
        archives[path] = zipfile.ZipFile(path)
    yield archives[path]


@lru_cache(maxsize=4)
def _index(stamps):
    entries = {}
    for path, _size, _mtime in stamps:
        try:
            with _archive(path) as archive:
                for member in archive.infolist():
                    key = member.filename.lower()
                    if key == _DEFINITIONS or key.endswith(('.prefab', '.model', '.visual_processed', '.dds')):
                        entries.setdefault(key, (path, member.filename, member.CRC, member.file_size))
        except (OSError, zipfile.BadZipFile):
            continue
    return entries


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
    _index.cache_clear()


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
    with _shared_archives():
        for item_id in sorted(requested):
            result[item_id] = deepcopy(_resolve_item(stamps, item_id))
    return result
