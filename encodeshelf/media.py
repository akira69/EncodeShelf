"""Describe a reviewed source and verify a converted file through an opened descriptor."""
import json
import math
import os
from fractions import Fraction
from pathlib import Path
import subprocess

from .presets import PRESETS, check_target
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


def is_english(tag):
    return tag == "english" or tag.replace("_", "-").partition("-")[0] in {"en", "eng"}


def select_audio(tracks, keep):
    stream_map, summary, retained_audio = [], [], []
    dropped_default = False
    for source_index, track in enumerate(tracks):
        if track["type"] != "audio":
            stream_map.append(source_index)
            continue
        tag = track["language"]
        language = "untagged" if tag in {"", "und"} else tag
        label = f"stream {source_index} · {language} · {track['codec'].upper()} · {track.get('channels', '?')} ch"
        summary.append(("Keep" if source_index in keep else "Remove") + " · " + label)
        if source_index in keep:
            retained_audio.append(len(stream_map))
            stream_map.append(source_index)
        elif "default" in track["flags"]:
            dropped_default = True
    if not retained_audio:
        raise ValueError("Select at least one audio track to keep.")
    retained = [tracks[i] for i in stream_map]
    default_audio = None
    if dropped_default and not any("default" in retained[i]["flags"] for i in retained_audio):
        default_audio = retained_audio[0]
        first = retained[default_audio]
        first["flags"] = sorted([*first["flags"], "default"])
        summary.append(f"New default audio · stream {stream_map[default_audio]}")
    return retained, dict(stream_map=stream_map, default_audio=default_audio, audio_summary=summary)


def inspect_source(path, expected, profile_id, audio_policy="all", selected_audio=None, audio_tracks=None):
    preset = PRESETS.get(profile_id)
    if preset is None:
        raise ValueError("Unknown conversion profile")
    if audio_policy not in {"all", "english", "custom"}:
        raise ValueError("Unknown audio track selection")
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
    available = {i for i, t in enumerate(tracks) if t["type"] == "audio"}
    keep = available
    if audio_policy == "custom":
        if not isinstance(selected_audio, list) or any(type(i) is not int or i not in available for i in selected_audio):
            raise ValueError("Audio selection contains an unknown source track. Open Convert again.")
        keep = set(selected_audio)
    elif audio_policy == "english":
        keep = {i for i in available if is_english(tracks[i]["language"])}
    if audio_tracks is not None:
        for i in sorted(available):
            track = tracks[i]
            audio_tracks.append(dict(index=i, language=track["language"], codec=track["codec"], channels=track.get("channels"),
                                     flags=list(track["flags"]), title=probe["streams"][i].get("tags", {}).get("title", ""),
                                     keep=i in keep))
    if audio_policy == "english" and not keep:
        raise ValueError("No audio track is tagged English. Select a track to keep or choose Keep all audio.")
    target = preset.extension or suffix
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
    check_target(preset, video, metrics["fps"])
    if preset.limit:
        # A variable-rate stream can fit on average but exceed the target when it speeds up.
        try:
            nominal_rate = Fraction(probe["streams"][videos[0]]["r_frame_rate"])
        except (KeyError, ValueError, ZeroDivisionError) as exc:
            raise ValueError("Cannot verify the nominal frame rate for this TV preset") from exc
        check_target(preset, video, nominal_rate)
    selection = {}
    video_index = videos[0]
    if audio_policy != "all":
        tracks, selection = select_audio(tracks, keep)
        video_index = selection["stream_map"].index(video_index)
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
            if i != video_index and track["codec"] not in allowed.get(track["type"], set()):
                raise ValueError(f"Cannot preserve the {track['codec']} track in this container")
    elif suffix != ".mkv":
        # MP4 timed text and auxiliary data tracks cannot be stream-copied to Matroska.
        copyable = {"audio": {"aac", "ac3", "eac3", "alac", "flac", "mp3", "dts", "truehd", "opus", "vorbis"},
                    "subtitle": {"subrip", "ass", "dvd_subtitle", "hdmv_pgs_subtitle"}}
        for i, track in enumerate(tracks):
            if i != video_index and track["codec"] not in copyable.get(track["type"], set()):
                raise ValueError(f"Cannot verify a lossless copy of the {track['codec']} track into MKV. Choose an original-container preset.")
    encoding = {} if audio_policy == "all" and profile_id in {"preserve", "mp4"} else {"encoding": preset.encoder()}
    return dict(**selection, **encoding, profile_id=profile_id, target_extension=target, muxer=muxer,
                video_index=video_index, tracks=tracks, chapters=chapters, metrics=metrics)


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
        encoding = profile.get("encoding", {})
        codec = encoding.get("codec", "hevc")
        if len(tracks) <= idx or tracks[idx]["codec"] != codec:
            raise ValueError(f"Converted file does not contain the expected {codec.upper()} video")
        if level := encoding.get("level"):
            stream = probe["streams"][idx]
            max_level = round(float(level) * (30 if codec == "hevc" else 10))
            if not 0 < (stream.get("level") or 0) <= max_level:
                raise ValueError("Converted video exceeds the selected decoder level or has no verifiable level")
            allowed = {"High", "Main", "Baseline", "Constrained Baseline"} if codec == "h264" else {"Main", "Main 10"}
            if profile["profile_id"] == "plex-uhd":
                allowed = {"Main"}
            if stream.get("profile") not in allowed:
                raise ValueError("Converted video has an unsupported decoder profile")
            if stream.get("codec_tag_string") != ("avc1" if codec == "h264" else "hvc1"):
                raise ValueError("Converted MP4 video tag differs from the playback target")
        expected = [dict(t) for t in profile["tracks"]]
        expected[idx]["codec"] = codec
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
