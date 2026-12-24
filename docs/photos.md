# Share a screenshot with a terminal

1. Choose the photo icon in the top bar or in a live terminal, including
   one inside a room. Pick a file, paste an image or drop it on the panel.
   You can also paste or drop directly on a live terminal. Tether captures
   any text accompanying the image so it cannot become terminal input.
2. Check the preview and the session and computer names. If needed, choose
   **Open session** to attach in view only. Only running sessions on
   updated connectors appear. Agent progress displays cannot receive files.
3. Choose **Share photo**. Keep the tab and stream connected. You can
   close the panel during transfer and reopen it to see the result.
4. Choose **Copy path** to use the file on that computer. **Insert path**
   appears only for a simple path when typing is already enabled on the
   same stream. It types the path alone and never presses Enter. Sharing
   does not start a turn or send anything to a shell.

The file belongs to the connector's operating system account. Other
processes running as that user can read it, subject to their own sandbox
rules. Over SSH it lives on the remote computer. A disconnect clears the
selection and path. If confirmation was lost, check that computer's
`~/.tether-photos` before sharing again. The file may already be there.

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
