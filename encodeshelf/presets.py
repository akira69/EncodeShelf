"""Built-in playback targets. Quality and VBV values are EncodeShelf starting points."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    label: str
    advice: str
    extension: str = ""
    codec: str = "hevc"
    crf: int = 22
    cq: int = 25
    limit: tuple[int, int, int] | None = None  # width, height, frames per second
    max_mbps: int = 0
    level: str = ""
    allow_10bit: bool = True

    def encoder(self):
        return dict(codec=self.codec, crf=self.crf, cq=self.cq, max_mbps=self.max_mbps, level=self.level)


PRESETS = {
    "preserve": Preset("Balanced HEVC · original container", "A starting point for a mixed library when your players decode HEVC."),
    "mp4": Preset("Balanced HEVC · MP4", "For an HEVC player that prefers MP4. Requires MP4-compatible tracks.", ".mp4"),
    "plex-hd": Preset("Older smart TV · Plex HD", "Choose for a built-in TV app with H.264 support. AAC stereo gives the broadest audio compatibility.",
                      ".mp4", "h264", 20, 22, (1920, 1080, 30), 8, "4.0", False),
    "hd60": Preset("Roku HD / 60 fps TV", "For sports and other high-frame-rate SDR video on a player supporting H.264 High Level 4.2.",
                   ".mp4", "h264", 20, 22, (1920, 1080, 60), 10, "4.2", False),
    "plex-uhd": Preset("4K smart TV · Plex UHD", "For compatible 4K TV apps playing 8-bit HEVC movies up to 30 fps.",
                       ".mp4", "hevc", 21, 24, (3840, 2160, 30), 25, "5.0", False),
    "uhd60": Preset("Roku 4K / modern UHD TV", "For a player supporting HEVC Main or Main 10 at Level 5.1. Keeps 8-bit or 10-bit SDR.",
                    ".mp4", "hevc", 21, 24, (3840, 2160, 60), 40, "5.1"),
    "cinema": Preset("Home theater · higher detail", "For an HEVC/MKV-capable player when fine detail matters more than file size. Copies surround audio and subtitles.",
                     ".mkv", crf=18, cq=20),
    "compact": Preset("HEVC · smaller library", "A stronger compression starting point for HEVC players. Compare grain, motion and shadow detail before replacing.",
                      crf=26, cq=28),
}


def catalog():
    return [dict(id=key, label=p.label, advice=p.advice, container=p.extension or "original container",
                 limit=p.limit, max_bit_depth=10 if p.allow_10bit else 8, **p.encoder()) for key, p in PRESETS.items()]


def check_target(preset, video, fps):
    if not preset.limit:
        return
    width, height, rate = preset.limit
    if not (0 < video.get("width", 0) <= width and 0 < video.get("height", 0) <= height and fps and 0 < fps <= rate + 0.001):
        raise ValueError(f"This target accepts up to {width} × {height} at {rate} fps. Choose a different preset to keep the source resolution and frame rate.")
    if video.get("color_transfer") in {"arib-std-b67", "smpte2084"}:
        raise ValueError("This TV preset targets SDR. HDR tone mapping is unavailable.")
    if not preset.allow_10bit and video.get("pix_fmt") != "yuv420p":
        raise ValueError("This TV preset requires 8-bit SDR. Choose a 10-bit-capable target to preserve the source.")
