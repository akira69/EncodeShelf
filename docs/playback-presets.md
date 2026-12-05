# Choosing a playback preset

In **Library → Convert → Playback preset**, choose the device that runs the player. For example, use the Roku target when a Roku box runs Plex, even if the screen is a Samsung TV. For a built-in Plex app, check the TV's exact model and year. If the file already Direct Plays and its size suits you, you can leave it alone.

<img src="screenshots/playback-preset.png" width="331" alt="Convert keeps the main English and Spanish tracks. The removal list names English director commentary and untagged audio.">

| Choose this preset | Best fit | Output video | Video cap | CPU CRF / NVIDIA CQ |
| --- | --- | --- | --- | --- |
| Older smart TV · Plex HD | Built-in apps playing 8-bit SDR up to 1080p30 | H.264 High L4.0 in MP4 | 8 Mbps | 20 / 22 |
| Roku HD / 60 fps TV | Sports and other 8-bit SDR up to 1080p60 | H.264 High L4.2 in MP4 | 10 Mbps | 20 / 22 |
| 4K smart TV · Plex UHD | Compatible built-in apps playing 8-bit SDR up to 4K30 | HEVC L5.0 in MP4 | 25 Mbps | 21 / 24 |
| Roku 4K / modern UHD TV | Compatible players handling 8-bit or 10-bit SDR up to 4K60 | HEVC L5.1 in MP4 | 40 Mbps | 21 / 24 |
| Balanced HEVC · original container | A mixed library whose players decode HEVC | HEVC in the source container | Uncapped | 22 / 25 |
| Balanced HEVC · MP4 | An HEVC player that prefers MP4 | HEVC in MP4 | Uncapped | 22 / 25 |
| Home theater · higher detail | HEVC/MKV playback where preserving grain and texture matters | HEVC in MKV | Uncapped | 18 / 20 |
| HEVC · smaller library | Saving space on a library of HEVC-capable players | HEVC in the source container | Uncapped | 26 / 28 |

The quality settings are EncodeShelf starting points. Lower values retain more detail and generally produce larger files. CRF controls the software encoder on the slow preset. CQ controls NVIDIA variable bitrate on preset P7. The video caps use a two-second encoder buffer. Audio and network overhead add to the bandwidth needed for playback. Actual savings depend on the source. Compare a demanding scene before replacing the file.

### When a source exceeds a target

The four TV targets keep the source resolution, frame rate and bit depth. For example, a 1080p60 source exceeds the older smart TV target. Choose the 60 fps HD preset if your player supports it. The TV presets reject signaled HDR. EncodeShelf also blocks sources with HDR metadata it cannot verify, including PQ video. Preflight explains when a container change would alter or drop a track.

### Choosing audio tracks

In **Convert → Tracks to keep**, every audio track starts checked. Uncheck any track to remove it, or start with **Keep English only** and adjust individual checkboxes. Each row shows the language, stream number, codec, channel count and any track title. This lets you keep an English surround mix while removing a separate English commentary track. Untagged tracks are labeled explicitly.

**Audio to remove** lists the unchecked tracks by language before you queue. The replacement confirmation repeats this list alongside the tracks to keep. Keep at least one audio track when the source has audio. If you remove the default, the first retained track becomes the default unless another retained track already has that flag. Selected audio is copied without re-encoding, and subtitles in every language are kept.

To use English-only filtering on an existing installation, update the EncodeShelf app, the Tdarr classic plugin and the worker helper together.

### Checking Plex playback

Play a representative file in Plex on the intended device at original quality. In the Plex Dashboard, expand the stream in **Now Playing** and check video and audio separately. **Direct Play** uses the original file as delivered. **Direct Stream** can repackage the video without re-encoding it. Try the audio and subtitle selections you normally use. EncodeShelf copies those tracks. A client that cannot decode a surround track may need audio transcoding, and a subtitle that needs burning in can trigger video transcoding. [Plex playback modes](https://support.plex.tv/articles/200250387-streaming-media-direct-play-and-direct-stream/)

Plex lists H.264/AAC in MP4 as a common HD starting point for built-in smart TV apps. Roku publishes separate HD and 4K limits by device. Samsung publishes format support by model year, including audio restrictions such as DTS on its 2024 TVs. Check the actual player's specifications for codec, level and audio support. [Plex smart TV formats](https://support.plex.tv/articles/203810286-what-media-formats-are-supported/) · [Roku streaming specifications](https://developer.roku.com/dev/docs/media) · [Samsung 2024 TV video specifications](https://developer.samsung.com/smarttv/develop/specifications/media-specifications/2024-tv-video-specifications.html)
