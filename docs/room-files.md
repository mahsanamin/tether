# Room files

An owner can post a note with files and an optional caption in an open
room. This never selects an agent, starts a turn or types into a terminal.
Closed and archived rooms allow reading the retained files. Reopen a room
before posting or removing a file.

## Who can see a file

| Reader | What the server shares |
|---|---|
| Authenticated owner | Caption, file details and available bytes |
| [Invited member](room-members.md) | Caption or `[Attachment]` for a file-only note, within the member's history window |
| Coding provider | Only the caption, as untrusted history on a later explicit turn if the agent's history window includes it |
| Legacy routine | Nothing from room files |

A file-only note advances a member's cursor like any other note. Members
and connectors receive no file metadata, location or download handle.
Removing files cannot recall earlier downloads, captions already read,
provider transcripts or backups. Keep private paths and credentials out
of captions. Anyone with the owner token has full operator access.

## Connect

Use [Tailscale Serve login](setup.md#sign-in-with-tailscale-serve) or set a
private `server.auth_token` or `TETHER_AUTH_TOKEN`. With a blank token or
`change-me`, only a verified Tailscale owner on the Serve address or signed-in
custom hostname can use room files. An unauthenticated installation has no
file access. Keep the service private and use HTTPS for remote access.
Keep `uploads.dir` outside the static web directory and
dedicate it to one database. The server creates a private `room-files`
subdirectory. Leave it under the server user's control.

After welcome, send `rooms_list` with `{"features":true,"members":true}`.
Check for `room_files` in the `rooms_state` payload's `features` array on
each connection. The same payload gives `room_file_limits` with `files`,
`file_bytes`, `post_bytes`, `days` for other files and `photo_days` for new
photos. Older servers use `days` for both. Disable controls without the feature.
Both settings of `legacy_routines` support the same API.

Use same-origin HTTP requests. When a private token is configured, send it
in `X-Tether-Token` on every operation, including after a Tailscale sign-in.
With Serve enabled, every request needs the verified owner identity. Send
`X-Tether-CSRF: 1` on POST and DELETE. With sign-in alone, writes require
both that header and a single `Origin` matching the exact HTTPS origin.
Preserve the original host and scheme at a reverse proxy. Omit query
strings. Never put the token in a link or log it.
All paths below are relative to `/api/rooms/{room_id}/files`.

| Method | Path | Request |
|---|---|---|
| POST | Base path | Send one multipart form with `request_id`, optional `text` and repeated `files` parts. |
| GET | `/{id}` | Download the stored file with a safe filename. Photos use the processed bytes. |
| GET | `/{id}/preview` | Fetch an available image with `preview: true`. |
| DELETE | `/{id}` | After confirmation send JSON with `request_id` and `confirmed: true`. |

Use a fresh lowercase UUID for each change. Select, paste or drop files
locally. Send only on an explicit post. Pass a basename per file and let
the browser set the multipart boundary. Omit the caption or send an empty
string for files alone. Other captions follow the plain text rules for
`room_note`, including the 32768 character limit.

Attach 1 to 5 nonempty files, up to 25 MiB each and 25 MiB combined.
A lower `uploads.max_mb` caps both sizes. The server checks bytes as they
arrive. It refuses duplicate files with the same safe name and contents.
Display names use up to 120 ASCII characters. Known executable formats,
active scripts, HTML, SVG and macro-enabled formats are blocked. Treat
downloads as untrusted. The server decodes and [processes still images](photos.md)
before saving them. Both input and output must fit the file and note limits.
The name, size, preview and download reflect the saved PNG or JPEG.
Other permitted files are download only. Tether never unpacks archives.

## Share a copy of a linked build or screenshot

An authenticated owner can add a private copy of a file that an agent
or joined session linked in a retained message. The original message,
byline and source link stay intact. The owner chooses the local file.
Tether never downloads a URL on the owner's behalf or reads a project path.
Only publish files you trust. A matching name does not prove the file is
the same one the link points to.

When `room_artifacts` is advertised, send a multipart POST to
`/api/rooms/{room_id}/files/{message_id}/artifacts` with the same owner
authentication and CSRF headers as for a file note. Supply a fresh
`request_id`, one `source_url` and one `files` part. Use an exact HTTPS
file URL from that message with a simple ASCII path, no credentials,
query or fragment. The last path segment must match the uploaded name.
For example, from a device signed in through Tailscale Serve, set
`ORIGIN` to the private HTTPS origin and `ROOM` and `MESSAGE` to the
IDs in the message link. Use the actual file and URL.

```sh
REQUEST_ID="$(uuidgen | tr '[:upper:]' '[:lower:]')"
curl --fail-with-body -H "Origin: $ORIGIN" -H "X-Tether-CSRF: 1" \
  -F "request_id=$REQUEST_ID" \
  -F 'source_url=https://example.org/build/app.apk' -F 'files=@app.apk' \
  "$ORIGIN/api/rooms/$ROOM/files/$MESSAGE/artifacts"
```

Success returns the existing message ID and an `artifact_id`. Retry an
interrupted transfer with the original request ID and identical contents.
Up to 20 distinct linked outputs can accompany one message, one copy per
URL. To replace an available copy, remove it first. Removal or expiry
allows a fresh share. The file size limit, photo processing and lifetimes
are the same as for notes. Only this endpoint accepts a linked Android
APK with a plain name and ZIP header. Treat it as an untrusted download.
Tether does not verify the app signature, install it or preview it.

Owner snapshots include an `artifacts` array on the original message.
Each record is a room file with an additional `source_url`. Use the
existing file ID routes for download, preview and confirmed removal.
Members and providers see only the original message text. Publishing
never starts a new turn or changes the room's saved work.

## Delivery and retries

Success returns HTTP 200 with `request_id`, `room_id` and `message_id`.
Removal also returns `file_id`. The first success broadcasts `rooms_state`.
Refresh with `rooms_list` after reconnect or a missed update. There is no
separate send or WebSocket acknowledgement.

Keep the caption and files until success. After a timeout, lost response
or `503 unconfirmed`, retry the identical request with the **same UUID**.
The server verifies the saved receipt against current history under the
room lock. For photos, it compares the private digest and safe name of
the original upload and checks the stored image against its own digest.
A replay never adds a second note or extends expiry. For a
different operation, changed contents, trimmed note or unavailable upload,
`409 stale_request` means review the room before starting a new request.

Other errors return `code` and `message`. Show the message and preserve the
draft. Check the form on 400, sign in as owner on 403, refresh the room on
404 or 410, and reopen a closed room on `409 room_closed`. A 413 means a
file, request or storage limit was reached. Retry later on `429 busy`.

## History and cleanup

The owner sees a note by You with `agent_id: null`, caption in `text` and
ordered `attachments`. Each entry contains `filename`, `size_bytes`,
`media_type`, `preview`, `expires_at` (UTC or `null` for no expiry) and
`status`. Only `available`
and `missing` entries include `id`. Missing files can still be removed.
Only available files can be fetched. Fetch previews and downloads as
authenticated blobs. Release temporary object URLs on close, removal or
expiry, even if no newer snapshot arrives.

New photos expire after 4 days by default. Set `uploads.room_photo_days`
to 0 for no automatic expiry. Other files expire after 14 days. Existing
deadlines stay in force. All files share a 2 GiB limit across all rooms.
`expired` and `removed` entries preserve the note without a link. Trimming
history to the last 100 messages and permanent room deletion also remove
the corresponding files. A sweep at startup and every minute removes
expired bytes, unfinished writes and leftovers from failed deletion.
