"""HTTP compression, ETag, Cache-Control, and static asset caching utilities."""

import gzip
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Dict, Optional, Tuple

try:
    import brotli as _BROTLI_MOD  # type: ignore[import-not-found]
except ImportError:
    try:
        import brotlicffi as _BROTLI_MOD  # type: ignore[import-not-found]
    except ImportError:
        _BROTLI_MOD = None

_COMPRESS_MIN_BYTES = 512
MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".webp": "image/webp",
}
_COMPRESSIBLE_MIME_TYPES = frozenset({
    "text/html",
    "text/css",
    "application/javascript",
    "application/json",
    "image/svg+xml",
})
_STATIC_ASSET_CACHE: "OrderedDict[Tuple[str, int, int, str], Tuple[bytes, str]]" = OrderedDict()
_STATIC_ASSET_CACHE_LOCK = threading.Lock()
_STATIC_ASSET_CACHE_MAX = 64


def _brotli_mod():
    from unified.web.desktop_shell import _wg
    return _wg("_BROTLI_MOD", _BROTLI_MOD)


def _negotiate_encoding(accept_encoding: str) -> str:
    """Select best supported Content-Encoding ('br', 'gzip', or '') honoring q-values."""
    if not accept_encoding:
        return ""
    weights: Dict[str, float] = {}
    for raw_item in accept_encoding.split(","):
        item = raw_item.strip()
        if not item:
            continue
        parts = [p.strip() for p in item.split(";")]
        name = parts[0].lower()
        q = 1.0
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
        weights[name] = max(0.0, min(1.0, q))

    wildcard_q = weights.get("*", 0.0)
    br_q = weights.get("br", wildcard_q) if _brotli_mod() is not None else 0.0
    gzip_q = weights.get("gzip", wildcard_q)
    if br_q > 0.0 and br_q >= gzip_q:
        return "br"
    if gzip_q > 0.0:
        return "gzip"
    return ""


def _compress_bytes(data: bytes, encoding: str) -> bytes:
    """Compress payload using brotli or gzip."""
    br = _brotli_mod()
    if encoding == "br" and br is not None:
        return br.compress(data, quality=4)
    if encoding == "gzip":
        return gzip.compress(data, compresslevel=6)
    return data


def _get_cached_static_asset(full: Path, content_type: str, accept_encoding: str) -> Tuple[bytes, str, Optional[str]]:
    """Return (payload, etag, content_encoding) for a static file, using an in-memory LRU cache."""
    st = full.stat()
    base_mime = content_type.split(";", 1)[0].strip().lower()
    enc = _negotiate_encoding(accept_encoding) if (base_mime in _COMPRESSIBLE_MIME_TYPES and st.st_size >= _COMPRESS_MIN_BYTES) else ""
    etag = f'W/"{st.st_size:x}-{st.st_mtime_ns:x}-{enc or "id"}"'
    key = (str(full), st.st_size, st.st_mtime_ns, enc)
    with _STATIC_ASSET_CACHE_LOCK:
        cached = _STATIC_ASSET_CACHE.get(key)
        if cached is not None:
            _STATIC_ASSET_CACHE.move_to_end(key)
            return cached[0], cached[1], (enc or None)
    raw = full.read_bytes()
    payload = _compress_bytes(raw, enc) if enc else raw
    with _STATIC_ASSET_CACHE_LOCK:
        _STATIC_ASSET_CACHE[key] = (payload, etag)
        _STATIC_ASSET_CACHE.move_to_end(key)
        while len(_STATIC_ASSET_CACHE) > _STATIC_ASSET_CACHE_MAX:
            _STATIC_ASSET_CACHE.popitem(last=False)
    return payload, etag, (enc or None)


def _etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """Return True when an If-None-Match header matches the given ETag."""
    if not if_none_match or not etag:
        return False
    raw = if_none_match.strip()
    if raw == "*":
        return True
    norm_etag = etag[2:] if etag.startswith("W/") else etag
    for token in raw.split(","):
        candidate = token.strip()
        if candidate == etag:
            return True
        norm_cand = candidate[2:] if candidate.startswith("W/") else candidate
        if norm_cand == norm_etag:
            return True
    return False
