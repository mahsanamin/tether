# Share files with a terminal

1. Choose **Files** in the top bar or the photo icon in a live terminal,
   including a room tab in full screen. Pick, paste or drop up to **six
   files**, including PDFs and screenshots. You can also drop or paste
   files directly on the terminal. Accompanying text stays out of the
   terminal.
2. Check names, sizes, image thumbnails and the destination. Use **×** to
   remove a file. Tether explains which files it skipped and keeps the rest.
   If needed, choose **Open session** to attach in view only. Only running
   sessions on compatible connectors appear. Agent progress displays cannot
   receive uploads.
3. Choose **Share file** or **Share files**. For images alone the button
   says **Share photo** or **Share photos**. Tether sends one file at a time
   in selection order. Keep the tab visible and connected. You can close
   the panel during a transfer and reopen it to check progress.
4. Choose **Copy path** for one file. In a batch, use **Copy** beside a
   file or **Copy paths** for all confirmed paths in order. Sharing and
   copying work in view only and never type or start an agent turn.

To type the paths, enable typing on the same connection, reopen the panel
and choose **Insert path** or **Insert paths**. This sends the saved paths
separated by single spaces, without pressing Enter. If any path contains
spaces, only copying is available. Expired paths are removed.

## If a file fails

**Retry failed** sends only files that failed. **Share remaining** sends
only those that had not started when the batch paused. Saved paths stay
available. If delivery is **not confirmed**, Tether pauses and leaves
that file out of both actions. Check `~/.tether-photos` on the selected
computer before sharing it again. It may already be there.

Closing the panel before sharing discards the draft. Switching the target,
leaving the tab or losing the connection clears the selection and paths.
Files already saved on the computer keep their original expiry.

## If you see Photos only

Update and restart the server and `tether-term` on each destination. For
[SSH](rooms.md#reach-a-computer-over-ssh), update the bridge or pairing
manager too. A [paired computer](rooms.md#keep-a-computer-connected) uses
its own pinned connector. Restarting the local manager leaves that copy
unchanged. When the computer is idle, use the updated pairing flow to
refresh the remote install. Until the entire connection supports documents, a
photo-capable session continues to offer still images only.

Terminal sharing uses the existing connection, including behind a private
authenticated proxy with a blank Tether token. Transfers use 192 KiB chunks
before base64. No larger SSH line or WebSocket message limit is needed.

## What gets saved

Terminal files belong to the connector's operating system account. Other
processes running as that user can read them, subject to their own sandbox
rules. Over SSH the files live on the remote computer. The connector
generates a private name ending in `.file.pdf` for a PDF, for example, or
`.file.bin` without a usable suffix. It receives no original filename or
destination path. Images keep their generated PNG or JPEG names.

Terminal sharing, [Room notes](room-files.md) and legacy Chat accept
nonempty files up to **25 MiB each**. Lower `uploads.max_mb` or
`TETHER_MAX_MB` settings apply. Room notes hold up to five files and
25 MiB combined. Allow room for captions and multipart headers on the
HTTP proxy. A 26 MiB request limit accommodates the default maximum.

Tether blocks known executable, script, active web and macro-enabled files.
It checks PDF headers and never unpacks archives. Treat downloads as
untrusted. Rooms and Chat offer documents as downloads without previews.
A Room file stays with its note. A legacy Chat file reaches a routine
only when you send the message.

For still PNG, JPEG, WebP and GIF, Tether checks and decodes the image,
applies EXIF orientation, preserves proportions, shrinks the long edge to
at most 2048 pixels and never enlarges small screenshots. It places
transparent pixels on white, strips metadata and keeps the smaller of a
clean PNG and a quality-60 JPEG. It discards the original. Animated,
malformed and unsupported pictures are refused. Inputs must fit
40 megapixels and 32768 pixels on either side. The processed file must
fit 8 MiB and the configured upload limit.

## Retention

Set each option under `uploads` in `config.yaml` or use its environment
override. Choose 1 to 4 days, or **0** for no automatic expiry.
Restart the server to apply the change to future uploads.

| Setting | Default | Environment override | Storage |
|---|---|---|---|
| `terminal_photo_days` | 1 | `TETHER_TERMINAL_PHOTO_DAYS` | All terminal uploads in the connector's `~/.tether-photos` |
| `chat_photo_days` | 4 | `TETHER_CHAT_PHOTO_DAYS` | Server's `uploads.dir/chat-photos` |
| `room_photo_days` | 4 | `TETHER_ROOM_PHOTO_DAYS` | Server's `uploads.dir/room-files` |

The deadline is set at upload. Reads, retries, restarts and later config
changes do not reset it. Older Chat uploads stay untouched. New Chat
documents in `uploads.dir/chat-files` have no automatic expiry. Other
Room files keep 14 days. Removal, room deletion and history trimming
still apply with a zero setting. Expired images leave their messages in
place. Copies already downloaded or backed up are outside Tether's control.

The server and receiving connector sweep their own files at startup and
every minute while running. The connector keeps cleaning during reconnects.
An offline computer catches up when its connector starts again. The server
also cleans managed Chat uploads with legacy routines disabled. Incomplete
terminal and Chat writes are removed after an hour. Keep these private
directories dedicated to Tether. Each terminal or Chat upload directory
holds up to 512 MiB or 4096 files. Rooms share a 2 GiB limit. At capacity,
remove unneeded files before sharing more.
