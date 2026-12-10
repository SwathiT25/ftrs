# KashmirFight – Element Desktop UI collector

Reads messages from the Element Desktop window through Windows UI Automation
(pywinauto) and appends new ones to `all_data.json`.
No Matrix API, no access tokens, no DevTools, no network inspection.

## Structure
```
kashmirfight/
├── all_data.json               # main output
├── config/
│   └── rooms.json              # enabled rooms and Matrix IDs
├── requirements.txt
├── src/
│   ├── main.py         # entry point, scroll loop, progress logging
│   ├── element_ui.py   # Element window automation (Windows only)
│   ├── msg_parser.py   # raw UI text -> record fields
│   └── storage.py      # JSON load/save, sequential IDs, duplicate detection
├── tests/test_core.py  # offline tests
├── media/{images,videos,documents}/
└── logs/               # run.log, ui_tree.txt
```
`all_data.json` contains a top-level JSON array of message records.
When `clean_data.py` finds duplicate media URLs, it keeps the removed records in
`all_data_removed_duplicates.json`.

## Setup (Windows 10/11)
1. Install Python 3.10+ and Element Desktop; log in to your own account and join the room.
2. `pip install -r requirements.txt`
3. Close Element, then start it with accessibility on (or let the script do it):
   `"C:\Users\<you>\AppData\Local\element-desktop\Element.exe" --force-renderer-accessibility`

## Run
```
python src/main.py --element-exe "<path to Element.exe>"   # or omit if already open with the flag
python src/main.py --dump-tree      # writes logs/ui_tree.txt to inspect what Windows exposes
python src/main.py --max-scrolls 50 # limit how far back to go
```
Press Ctrl+C to stop; data is saved after every batch.

## Media downloads and offline viewer

Before cleaning the archive, make a timestamped copy of
`all_data.json`. Then run:

```
python src/clean_data.py
python src/download_media.py --type image
python src/download_media.py --type document
python src/download_media.py --type video
python src/download_media.py --type audio
python src/build_viewer.py
```

Element Desktop must be open and logged in. The collector lists room names
visible in Element, lets you choose one, asks for its real Matrix room ID, and
adds new rooms to `config/rooms.json`. It appends messages to `all_data.json`
without removing existing records. Room IDs scope duplicate detection so
identical messages in different rooms are retained. Run
`python src/main.py --dump-tree` if the room list is not exposed by UI Automation.
To find a Matrix room ID, copy a message link in Element; it is the `!…:server`
part of the link before the event ID. For non-interactive selection, use
`python src/main.py --room-name "Room name" --matrix-room-id "!room:server"`.
The downloader saves only through Element's visible UI
and records paths after confirming a non-empty, stable file. Downloads are
limited to messages with confirmed 2026 dates, and identical video bytes are
kept only once in `media/videos`. Existing local files are skipped; a filename
collision gets the message ID as a prefix.

Open `viewer.html` by double-clicking it in Chrome or Edge. Run
`python src/build_viewer.py` again after changing the JSON. The viewer prefers a
verified local file from `local_path`, then uses an HTTPS URL from the matching
`image_url`, `video_url`, or `document_url` field (or `source_url`) when no local
file is available. Remote images, videos, and audio are shown with browser
controls where supported; documents and original media URLs can be opened in a
new tab. Link URLs stored in `links` are also clickable. Remote media may still
require access to its Matrix server, and some media formats may not play in the
browser.

## Testing
Offline (any OS): `python -m unittest discover tests` – covers parsing, sequential IDs,
duplicate prevention, preservation of existing records, atomic save, corrupt-file protection.

Live checklist (you must do this on Windows; it has NOT been run against real Element):
1. `--dump-tree` and confirm message text appears in `logs/ui_tree.txt`.
2. Run; confirm the log says the window title contains KashmirFight.
3. Compare 10 records in the JSON with what you see on screen.
4. Run again: "new 0" for already-saved messages; IDs continue from the last one.

## Limitations (please read)
- **Untested against live Element.** The selectors in `element_ui.py` (largest List = timeline) are
  reasonable assumptions; Element's layout changes. Use `--dump-tree` and adjust if needed.
- **message_id** is `null`: the Matrix event ID is not shown in the normal UI. Duplicates are
  detected with a local `dedupe_key` (hash of username+timestamp+content+filename). Two identical
  messages by the same user in the same second would be treated as one.
- **Timestamps**: the timeline shows only HH:MM; the date comes from the day separators.
  If no date is known, the timestamp stays `null` ("Today"/"Yesterday" separators are not guessed).
- **Media links** may require Matrix access; files downloaded locally are preferred
  for reliable offline viewing. Filenames/types are filled only when visible; images often have none.
- **Media download is not implemented**; folders are created for manual or future use.
- Display names are collected, not Matrix IDs; edits, replies and reactions are not modelled.
- Only the screen's accessibility tree is read, so the room must be loadable by your account.

## Responsible use
The data includes people's usernames and messages. Keep it secure, use it only for a lawful,
legitimate purpose, and follow Element/matrix.org terms and the room's rules.

## Update v4
- Dates come from the timeline separators (`Thu, Sep 24, 2026`, `today`, `Monday`...). Time (HH:MM) is read
  only if Element shows it: turn on Settings > Preferences > "Always show message timestamps".
  Timestamp = date+time when time is visible, otherwise date only (time is never guessed).
- image_url / video_url / document_url are read from the link's href that Windows UI Automation exposes.
  If Windows does not expose it, the value stays null. (Element media links may need your login to open.)
- Older records with null timestamp/URL are COMPLETED on the next run (only null fields are filled).
- Row-wise export of one person: `python src/export_by_user.py --user RMN` (or `--list`, `--all`).
