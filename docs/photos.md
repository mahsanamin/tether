# Share photos with a terminal

1. Choose the photo icon in the top bar or in a live terminal, including
   a room tab in full screen. Pick, paste or drop up to **six photos**.
   Choose **Add photos** or paste again to add to the selection. You can
   also drop or paste directly on the terminal. Any accompanying text
   stays out of the terminal.
2. Check the thumbnails. Use **×** to remove a photo. Tether explains
   which files it skipped and keeps the rest. Check the session and
   computer. If needed, choose **Open session** to attach in view only.
   Only running sessions on updated connectors appear. Agent progress
   displays cannot receive photos.
3. Choose **Share photo** for one photo or **Share photos** with the
   count for a batch. Tether sends one photo at a time in selection order.
   Keep the tab visible and connected. You can close the panel during a
   transfer and reopen it to check progress.
4. Choose **Copy path** for one photo. In a batch, use **Copy** beside a
   photo or **Copy paths** for all confirmed paths in order. Sharing and
   copying work in view only and never type or start an agent turn.

To type the paths, enable typing on the same connection, reopen the panel
and choose **Insert path** or **Insert paths**. This sends the saved paths
separated by single spaces, without pressing Enter. If any path contains
spaces, only copying is available.

## If a photo fails

**Retry failed** sends only photos that failed. **Share remaining** sends
only those that had not started when the batch paused. Saved paths stay
available. If delivery is **not confirmed**, Tether pauses and leaves
that photo out of both actions. Check `~/.tether-photos` on the selected
computer before sharing it again. It may already be there.

Closing the panel before sharing discards the draft. Switching the target,
leaving the tab or losing the connection clears the selection and paths.
Files already saved on the computer keep their original expiry.

The file belongs to the connector's operating system account. Other
processes running as that user can read it, subject to their own sandbox
rules. Over SSH the files live on the remote computer.

Update the server and the connector on each computer, including the
remote end of SSH. Terminal sharing uses the existing terminal connection
and works behind a private authenticated proxy with a blank Tether token.
Protect the entire service. [Room file notes](room-files.md) still
require a private owner token and never send files to a terminal or agent.

## What gets saved

For terminal photos, Room notes and legacy Chat, Tether accepts still
PNG, JPEG, WebP and GIF. It checks and decodes the image, applies EXIF
orientation, preserves proportions, shrinks the long edge to at most
2048 pixels and never enlarges small screenshots. It places transparent
pixels on white, strips metadata and keeps the smaller of a clean PNG
and a quality-60 JPEG. It discards the original. Animated, malformed
and unsupported pictures are refused.

Inputs must fit 25 MiB, 40 megapixels and 32768 pixels on either side.
The processed file must fit 8 MiB. A lower `uploads.max_mb` still applies.
Rooms also keep their 10 MiB per file and 20 MiB per note limits.

## Retention

Set each option under `uploads` in `config.yaml` or use its environment
override. Choose 1 to 4 days, or **0** to keep photos without a time limit.
Restart the server to apply the change to future uploads.

| Setting | Default | Environment override | Storage |
|---|---|---|---|
| `terminal_photo_days` | 1 | `TETHER_TERMINAL_PHOTO_DAYS` | Connector's `~/.tether-photos` |
| `chat_photo_days` | 4 | `TETHER_CHAT_PHOTO_DAYS` | Server's `uploads.dir/chat-photos` |
| `room_photo_days` | 4 | `TETHER_ROOM_PHOTO_DAYS` | Server's `uploads.dir/room-files` |

The deadline is set at upload. Reads, retries, restarts and later config
changes do not reset it. Older Chat uploads stay untouched. Existing Room
files retain their recorded deadlines. Non-photo Room files keep 14 days.
Removal, room deletion and history trimming still apply with a zero setting.
Expired images leave their messages in place. Copies already downloaded
or backed up are outside Tether's control.

The server and receiving connector sweep their own files at startup and
every minute while running. The connector keeps cleaning during reconnects.
An offline computer catches up when its connector starts again. The server
also cleans Chat photos with legacy routines disabled. Incomplete terminal
and Chat writes are removed after an hour. Keep these private directories
dedicated to Tether. Each terminal or Chat photo directory holds up to
512 MiB or 4096 files. Rooms share a 2 GiB limit. At capacity, remove
unneeded files before sharing more.
