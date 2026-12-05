"""Deployment-supplied paths, mappings and private service credentials."""
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
import tomllib
from typing import Literal
from urllib.parse import urlsplit


@dataclass(frozen=True)
class MediaRoot:
    path: Path
    kind: str = "movies"
    provider: str = "local"
    allow_replace: bool = False
    mount_marker: str | None = None


@dataclass(frozen=True)
class Location:
    path: Path
    roles: tuple[str, ...]
    label: str
    worker_path: str | None = None
    worker_id: str | None = None
    volume_id: str | None = None
    mount_marker: str | None = None
    marker_value: str = ""
    report_file: Path | None = None


@dataclass(frozen=True)
class Service:
    url: str
    token: str = field(repr=False)
    mappings: dict[str, Path]
    library_id: str | None = None
    verify: bool = False


@dataclass(frozen=True)
class Settings:
    origin: str
    database: Path
    password: str = field(repr=False)
    roots: dict[str, MediaRoot]
    locations: dict[str, Location]
    selections: dict[str, str]
    services: dict[str, Service]
    encoder_headroom_bytes: int = 0


ROLES = {"staging", "scratch", "preview", "recovery"}
OpeningPage = Literal["auto", "library", "queue"]


def absolute(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("expected an absolute deployment path")
    return path.resolve()


def directory(value: str) -> Path:
    path = absolute(value)
    if path == Path("/") or (path.exists() and not path.is_dir()):
        raise ValueError(f"invalid directory {path}")
    return path


def read_secret(path: Path) -> str:
    secret = path.read_text().rstrip("\r\n")
    if not secret.strip():
        raise ValueError("secret file is empty")
    return secret


def marker(item: dict) -> str | None:
    value = item.get("mount_marker")
    if value is None:
        return None
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("mount marker must be a relative file path")
    return value


def flag(item: dict, key: str) -> bool:
    value = item.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a TOML boolean")
    return value


def load_config(path: Path) -> Settings:
    with path.open("rb") as stream:
        raw = tomllib.load(stream)
    origin = raw["origin"].rstrip("/")
    url = urlsplit(origin)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.path or url.query or url.fragment):
        raise ValueError("expected origin in the form https://example.com")
    roots = {}
    for name, item in raw.get("roots", {}).items():
        root = MediaRoot(directory(item["path"]), item.get("kind", "movies"), item.get("provider", "local"),
                         flag(item, "allow_replace"), marker(item))
        if root.kind not in ("movies", "series") or root.provider not in ("local", "jellyfin", "plex"):
            raise ValueError(f"invalid media kind or provider for {name}")
        if any(root.path.is_relative_to(other.path) or other.path.is_relative_to(root.path) for other in roots.values()):
            raise ValueError(f"overlapping media root {root.path}")
        roots[name] = root

    locations = {}
    for name, item in raw.get("locations", {}).items():
        location = Location(directory(item["path"]), tuple(item["roles"]), item.get("label", name),
                            item.get("worker_path"), item.get("worker_id"), item.get("volume_id"),
                            marker(item), item.get("marker_value", name),
                            absolute(item["report_file"]) if item.get("report_file") else None)
        if not location.roles or not set(location.roles) <= ROLES:
            raise ValueError(f"invalid storage roles for {name}")
        if any(location.path.is_relative_to(r.path) or r.path.is_relative_to(location.path) for r in roots.values()):
            raise ValueError(f"storage {name} overlaps a media root")
        if location.worker_path and not PurePosixPath(location.worker_path).is_absolute():
            raise ValueError(f"worker path must be absolute for {name}")
        locations[name] = location

    selections = dict(raw.get("selections", {}))
    for role, name in selections.items():
        if name not in locations or role not in locations[name].roles:
            raise ValueError(f"location {name} is ineligible for {role}")

    shared = [r.path for r in roots.values()] + [loc.path for loc in locations.values()]

    def private_path(value: str) -> Path:
        private = absolute(value)
        if any(private.is_relative_to(shared_path) for shared_path in shared):
            raise ValueError("place private state and credentials outside media and storage locations")
        return private

    services = {}
    for name, item in raw.get("services", {}).items():
        mappings = {}
        for mapping in item.get("mappings", []):
            remote = str(PurePosixPath(mapping["remote"]))
            if not remote.startswith("/") or ".." in PurePosixPath(remote).parts or remote in mappings:
                raise ValueError(f"invalid remote mapping for {name}")
            mappings[remote] = directory(mapping["local"])
        token = read_secret(private_path(item["token_file"])) if item.get("token_file") else ""
        services[name] = Service(item["url"].rstrip("/"), token,
                                 mappings, item.get("library_id"), flag(item, "verify"))
    headroom = raw.get("encoder_headroom_bytes", 0)
    if type(headroom) is not int or headroom < 0:
        raise ValueError("Invalid encoder headroom")
    return Settings(origin, private_path(raw["database"]), read_secret(private_path(raw["password_file"])),
                    roots, locations, selections, services, headroom)
