"""Describe a reviewed source and verify a converted file through an opened descriptor."""
import json
import math
import os
from pathlib import Path
import subprocess

from .catalog import probe_fd, technical
from .files import fingerprint, identity, opened


def inventory(probe):
    tracks = []
    for stream in probe["streams"]:
        language = stream.get("tags", {}).get("language", "und").lower()
        track = dict(type=stream["codec_type"], codec=stream["codec_name"], language=language,
                     flags=sorted(k for k, v in stream.get("disposition", {}).items() if v))
        for key in ("width", "height", "sample_rate", "channels", "channel_layout", "color_space",
                    "color_range", "color_transfer", "color_primaries", "pix_fmt", "field_order"):
            if key in stream and stream[key] not in ("unknown", "unspecified"):
                track[key] = stream[key]
        if track.get("color_range") == "tv":
            track.pop("color_range")  # FFmpeg also represents limited range by omitting this tag.
        if track.get("field_order") == "progressive":
            track.pop("field_order")
        tracks.append(track)
    chapters = [[round(float(c["start_time"]), 2), round(float(c["end_time"]), 2),
                 c.get("tags", {}).get("title", "")] for c in probe.get("chapters", [])]
    return tracks, chapters


def inspect_source(path, expected, profile_id):
    if profile_id not in {"preserve", "mp4"}:
        raise ValueError("Unknown conversion profile")
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in {".mp4", ".mkv", ".m4v", ".mov"}:
        raise ValueError("Source container is unsupported")
    with opened(path) as handle:
        if identity(os.fstat(handle.fileno())) != expected:
            raise ValueError("Source changed since the library scan")
        try:
            probe = probe_fd(handle.fileno())
            tracks, chapters = inventory(probe)
            metrics = technical(probe)
        except (subprocess.SubprocessError, KeyError, ValueError, StopIteration) as exc:
            raise ValueError("Cannot verify source streams and duration") from exc
        if fingerprint(path) != expected:
            raise ValueError("Source changed during preflight")
    target = ".mp4" if profile_id == "mp4" else suffix
    muxer = "matroska" if target == ".mkv" else "mov" if target == ".mov" else "mp4"
    if (("matroska" if suffix == ".mkv" else "mov") not in probe["format"]["format_name"].split(",")
            or not math.isfinite(metrics["duration"]) or metrics["duration"] <= 0):
        raise ValueError("Source container or duration cannot be verified")
    videos = [i for i, track in enumerate(tracks) if track["type"] == "video" and "attached_pic" not in track["flags"]]
    if len(videos) != 1:
        raise ValueError("The profile requires one primary video track")
    video = tracks[videos[0]]
    # PQ streams may carry HDR10+ or mastering metadata solely in picture SEI.
    # Block these until the encoder can round-trip and verify frame-level metadata.
    side_data = probe["streams"][videos[0]].get("side_data_list", [])
    if (video.get("color_transfer") == "smpte2084" or side_data
            or probe["streams"][videos[0]].get("codec_tag_string", "").lower() in {"dvhe", "dvh1"}):
        raise ValueError("Cannot verify preservation of HDR or video side data for this source")
    if video.get("field_order") or video.get("pix_fmt") not in {"yuv420p", "yuv420p10le"}:
        raise ValueError("The video field order or pixel format is unsupported")
    if muxer != "matroska":
        for kind in ("video", "audio"):
            group = [t for t in tracks if t["type"] == kind and "attached_pic" not in t["flags"]]
            if group and not any("default" in t["flags"] for t in group):
                raise ValueError(f"MP4 cannot preserve the unset default {kind} disposition")
        if chapters and suffix == ".mkv":
            raise ValueError("MP4 would add a chapter track and change the stream inventory")
        for i, track in enumerate(tracks):
            allowed = {"audio": {"aac", "alac", "ac3", "eac3", "mp3"},
                       "subtitle": {"mov_text"}, "video": {"mjpeg", "png"}}
            if i != videos[0] and track["codec"] not in allowed.get(track["type"], set()):
                raise ValueError(f"Cannot preserve the {track['codec']} track in this container")
    return dict(profile_id=profile_id, target_extension=target, muxer=muxer,
                video_index=videos[0], tracks=tracks, chapters=chapters, metrics=metrics)


def validate_candidate(path, profile):
    with opened(path) as handle:
        fd = handle.fileno()
        before = identity(os.fstat(fd))
        try:
            probe = probe_fd(fd)
            tracks, chapters = inventory(probe)
            metrics = technical(probe)
        except (subprocess.SubprocessError, KeyError, ValueError, StopIteration) as exc:
            raise ValueError("Converted file has an unreadable media inventory") from exc
        idx = profile["video_index"]
        if len(tracks) <= idx or tracks[idx]["codec"] != "hevc":
            raise ValueError("Converted file does not contain the expected HEVC video")
        expected = [dict(t) for t in profile["tracks"]]
        expected[idx]["codec"] = "hevc"
        if tracks != expected or chapters != profile["chapters"]:
            raise ValueError("Converted stream, language, disposition, color or chapter inventory changed")
        mux = "matroska" if profile["muxer"] == "matroska" else "mov"
        if mux not in probe["format"]["format_name"].split(","):
            raise ValueError("Unexpected output container")
        duration = metrics["duration"]
        if (not math.isfinite(duration) or duration <= 0
                or abs(duration - profile["metrics"]["duration"]) > 1
                or abs((metrics["fps"] or 0) - (profile["metrics"]["fps"] or 0)) > 0.05):
            raise ValueError("Converted duration or frame rate differs from the source")
        for point in (0, duration / 2, max(0, duration - 1)):
            try:
                result = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-ss", str(point),
                    "-i", f"/proc/self/fd/{fd}", "-map", f"0:{idx}", "-frames:v", "1",
                    "-f", "framemd5", "-"], pass_fds=(fd,), capture_output=True, timeout=60, check=True)
                if not any(line.startswith(b"0,") for line in result.stdout.splitlines()):
                    raise ValueError("No decodable picture at a required sample")
            except subprocess.SubprocessError as exc:
                raise ValueError("Converted file failed decode sampling") from exc
        if identity(os.fstat(fd)) != before or fingerprint(path) != before:
            raise ValueError("Converted file changed during validation")
        return before, metrics
