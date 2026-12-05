"""Folder metadata adapters. Remote paths join only through configured mount mappings."""
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

import httpx

from . import jellyfin, plex

ART_LIMIT = 8 * 1024 * 1024


def mapped_path(service, value):
    path = PurePosixPath(value or "")
    if not path.is_absolute() or ".." in path.parts:
        return None
    for prefix in sorted(service.mappings, key=lambda p: len(PurePosixPath(p).parts), reverse=True):
        if path.is_relative_to(prefix):
            return service.mappings[prefix] / path.relative_to(prefix)
    return None


def client(service, provider):
    header = "X-Emby-Token" if provider == "jellyfin" else "X-Plex-Token"
    return httpx.Client(base_url=service.url.rstrip("/") + "/", timeout=8, follow_redirects=False,
                        headers={header:service.token,"Accept":"application/json"})


def fetch(http, route, params=None, limit=4*1024*1024):
    with http.stream("GET", route, params=params) as response:
        response.raise_for_status()
        data = bytearray()
        for part in response.iter_bytes(65536):
            if len(data) + len(part) > limit:
                raise ValueError("Provider response exceeds the size limit")
            data.extend(part)
        return bytes(data)


def records(http, service, provider, kind):
    module = jellyfin if provider == "jellyfin" else plex
    result = defaultdict(dict)
    for remote_path, item in module.records(lambda route, params=None: json.loads(fetch(http, route, params)), kind):
        local = mapped_path(service, remote_path)
        if local is not None:
            result[local][item["provider_item_id"]] = item
    return result


def image_type(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def cache_art(settings, data):
    if not data or len(data) > ART_LIMIT or not image_type(data):
        return None
    directory = settings.database.parent / "artwork"
    directory.mkdir(mode=0o700, exist_ok=True)
    key = sha256(data).hexdigest()
    target = directory / key
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
            try:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
                os.replace(f.name, target)
            finally:
                Path(f.name).unlink(missing_ok=True)
    return key
