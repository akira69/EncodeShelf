<img src="web/public/encodeshelf.svg" width="72" height="72" alt="">

# EncodeShelf

EncodeShelf is a single-owner, self-hosted review queue for media conversions. Browse movies and episodes from configured folders, inspect duplicate versions, send one exact file to a dedicated Tdarr library, and compare the result before approving a replacement. The default Compose configuration mounts the media library read-only.

## What you can do

- Browse movies and episodes by folder, expand duplicate groups, and see which exact file an encode will use.
- Review a smaller HEVC candidate with synchronized playback and a draggable wipe. Discard it or confirm replacement of the selected original.
- Set separate locations for Tdarr scratch, staged files, previews, and original backups. The queue identifies the filesystem that is short on space.
- Choose light, dark, or system appearance and one of twelve accent colors.

## How review works

1. Choose one movie or episode and send a staged copy to a dedicated Tdarr library.
2. Compare the original and candidate at the same timestamp. Check the exact filename, streams and size difference.
3. Discard the conversion or explicitly confirm replacement. EncodeShelf retains a verified recovery copy through filesystem and optional Jellyfin verification.

This repository currently contains the project overview and logo.
