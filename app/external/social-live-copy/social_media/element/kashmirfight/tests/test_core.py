"""Offline tests (no Element needed). Run: python -m unittest discover tests"""
import json, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import storage
from msg_parser import parse_item
import element_ui
import permalink


class CoreTests(unittest.TestCase):
    def test_element_connection_matches_only_exact_desktop_window_title(self):
        self.assertTrue(element_ui._is_room_window("Element | KashmirFight"))
        self.assertTrue(element_ui._is_room_window("Element * | KashmirFight"))
        self.assertTrue(element_ui._is_room_window("Element [2] | Matrix HQ"))
        self.assertFalse(element_ui._is_room_window(
            "Element | KashmirFight (app.element.io) - Visual Studio Code"
        ))
        self.assertTrue(element_ui._is_room_window("Element | Other room"))

    def test_collection_date_range_includes_only_2026(self):
        import main

        self.assertTrue(main.is_target_year("2026-01-01"))
        self.assertTrue(main.is_target_year("2026-12-31T23:59:59"))
        self.assertFalse(main.is_target_year("2025-12-31"))
        self.assertFalse(main.is_target_year("2027-01-01"))

    def test_parse_text(self):
        r = parse_item(["alice", "10:30", "Hello"], "2026-11-06")
        self.assertEqual((r["username"], r["message_content"], r["timestamp"], r["message_type"]),
                         ("alice", "Hello", "2026-11-06T10:30:00", "text"))
        self.assertIsNone(r["image_url"])

    def test_no_date_means_null_timestamp(self):
        self.assertIsNone(parse_item(["bob", "09:15", "hi"], None)["timestamp"])

    def test_media(self):
        r = parse_item(["carol", "11:00", "report.pdf"], "2026-11-06")
        self.assertEqual((r["message_type"], r["media_filename"], r["media_type"]),
                         ("document", "report.pdf", "application/pdf"))

    def test_audio_media(self):
        from msg_parser import classify_file

        for filename, mime in (
            ("clip.mp3", "audio/mpeg"),
            ("clip.ogg", "audio/ogg"),
            ("clip.oga", "audio/ogg"),
            ("clip.wav", "audio/wav"),
            ("clip.m4a", "audio/mp4"),
            ("clip.opus", "audio/opus"),
        ):
            with self.subTest(filename=filename):
                record = parse_item(["carol", "11:00", filename], "2026-11-06")
                self.assertEqual(record["message_type"], "audio")
                self.assertEqual(record["media_type"], mime)
                self.assertEqual(classify_file(filename), ("audio", mime))

    def test_video_and_rar_extensions_are_classified(self):
        from msg_parser import classify_file

        self.assertEqual(classify_file("clip.mkv"), ("video", "video/x-matroska"))
        self.assertEqual(classify_file("archive.rar"), ("document", "application/vnd.rar"))

    def test_build_record_uses_observed_audio_video_and_poll_controls(self):
        import main

        audio = main.build_record({
            "body": "Voice message",
            "attachments": [],
            "control_classes": ["mx_AudioPlayer"],
            "control_labels": ["Play"],
        }, "2026-11-06", "alice")
        self.assertEqual(audio["message_type"], "audio")

        video = main.build_record({
            "body": "Video",
            "attachments": [],
            "control_classes": ["mx_MVideoBody"],
            "control_labels": ["Play"],
        }, "2026-11-06", "alice")
        self.assertEqual(video["message_type"], "video")

        poll = main.build_record({
            "body": "Where should we meet? No votes cast",
            "attachments": [],
            "control_classes": ["mx_PollTile"],
            "control_labels": [],
        }, "2026-11-06", "alice")
        self.assertEqual(poll["message_type"], "poll")
        self.assertEqual(poll["poll_question"], "Where should we meet?")
        self.assertIsNone(poll["message_content"])

    def test_merge_fills_local_path_without_changing_id_or_existing_path(self):
        record = {
            "id": 8, "username": "RMN", "timestamp": "2026-01-01T10:00:00",
            "message_content": None, "media_filename": "photo.jpg",
            "message_type": "image", "local_path": None, "links": [],
        }
        data = {"room_name": "KashmirFight", "messages": [record]}
        candidate = dict(record, local_path="media/images/photo.jpg")

        self.assertEqual(storage.merge_new(data, [candidate]), (0, 1))
        self.assertEqual(len(data["messages"]), 1)
        self.assertEqual(record["id"], 8)
        self.assertEqual(record["local_path"], "media/images/photo.jpg")
        self.assertEqual(storage.merge_new(data, [candidate]), (0, 0))

        other = dict(candidate, local_path="media/images/other.jpg")
        self.assertEqual(storage.merge_new(data, [other]), (0, 0))
        self.assertEqual(record["local_path"], "media/images/photo.jpg")

    def test_fill_null_fields_includes_local_path_without_overwriting(self):
        record = {"id": 3, "local_path": None}
        self.assertTrue(storage.fill_null_fields(
            record, {"local_path": "media/images/photo.jpg"}
        ))
        self.assertEqual(record["id"], 3)
        self.assertFalse(storage.fill_null_fields(
            record, {"local_path": "media/images/other.jpg"}
        ))
        self.assertEqual(record["local_path"], "media/images/photo.jpg")

    def test_unique_media_destination_adds_suffix_without_overwrite(self):
        from download_media import unique_destination

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            (folder / "photo.jpg").write_bytes(b"existing")
            self.assertEqual(
                unique_destination(folder, "photo.jpg"),
                folder / "photo_1.jpg",
            )
            self.assertEqual(
                unique_destination(folder, "photo.jpg", 31),
                folder / "31_photo.jpg",
            )
            with self.assertRaises(ValueError):
                unique_destination(folder, "..\\outside.jpg")

    def test_image_download_deduplicates_identical_file_bytes(self):
        from download_media import _deduplicate_image_file

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            first = folder / "first.jpg"
            duplicate = folder / "duplicate.jpg"
            first.write_bytes(b"same image data")
            duplicate.write_bytes(b"same image data")

            self.assertEqual(_deduplicate_image_file(duplicate), first)
            self.assertTrue(first.is_file())
            self.assertFalse(duplicate.exists())

    def test_video_download_deduplicates_identical_file_bytes(self):
        from download_media import _deduplicate_media_file

        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            first = folder / "first.mp4"
            duplicate = folder / "duplicate.mp4"
            first.write_bytes(b"same video data")
            duplicate.write_bytes(b"same video data")

            self.assertEqual(_deduplicate_media_file(duplicate, "video"), first)
            self.assertTrue(first.is_file())
            self.assertFalse(duplicate.exists())

    def test_download_click_uses_requested_type_without_external_urls(self):
        from download_media import _click_download

        state = {"clicked": False}

        class FakeButton:
            def window_text(self):
                return "Download"

            def is_visible(self):
                return True

            def click_input(self):
                state["clicked"] = True

        class FakeTile:
            def descendants(self, control_type=None):
                return [FakeButton()]

        with patch("download_media._is_visible", return_value=True):
            lightbox = _click_download(
                object(), FakeTile(), {"body": "clip.mp4"},
                "document", "clip.pdf",
            )
        self.assertFalse(lightbox)
        self.assertTrue(state["clicked"])

    def test_video_download_hovers_tile_before_finding_download_action(self):
        from download_media import _click_download

        state = {"hovered": False, "clicked": False}

        class FakeButton:
            def window_text(self):
                return "Download"

            def is_visible(self):
                return True

            def click_input(self):
                state["clicked"] = True

        class FakeTile:
            def rectangle(self):
                return SimpleNamespace(left=10, top=10, right=110, bottom=110)

            def descendants(self, control_type=None):
                if state["hovered"] and control_type == "Button":
                    return [FakeButton()]
                return []

        def move_to(_x, _y):
            state["hovered"] = True

        with patch("download_media._is_visible", return_value=True), \
             patch("download_media.element_ui.pyautogui.size", return_value=(800, 600)), \
             patch("download_media.element_ui.pyautogui.moveTo", side_effect=move_to), \
             patch("download_media.time.sleep"):
            self.assertFalse(_click_download(
                object(), FakeTile(), {"body": "clip.mp4"}, "video", "clip.mp4"
            ))

        self.assertTrue(state["hovered"])
        self.assertTrue(state["clicked"])

    def test_downloader_retries_a_transient_scroll_failure(self):
        import download_media

        with patch.object(
            download_media.element_ui,
            "scroll_timeline",
            side_effect=[False, False, True],
        ) as scroll, patch.object(download_media.time, "sleep"):
            self.assertTrue(download_media._scroll(object(), "older"))
        self.assertEqual(scroll.call_count, 3)

    def test_media_match_uses_visible_filename_when_accessible_body_differs(self):
        from download_media import _find_matches, _find_media_matches

        record = {
            "id": 28,
            "username": "RMN",
            "timestamp": "2026-11-02T16:18:00",
            "message_content": None,
            "media_filename": "IMG_20261102_155401_475.jpg",
            "message_type": "image",
        }
        candidate = dict(record, message_content="Show image")
        self.assertEqual(_find_matches({"messages": [record]}, candidate), [record])
        self.assertEqual(
            len(_find_matches({"messages": [record, dict(record, id=31)]}, candidate)),
            2,
        )
        without_filename = dict(candidate, media_filename=None)
        self.assertEqual(
            _find_media_matches({"messages": [record]}, without_filename, "image"),
            [record],
        )
        self.assertEqual(
            len(_find_media_matches(
                {"messages": [record, dict(record, id=31)]},
                without_filename,
                "image",
            )),
            2,
        )

    def test_document_download_type_detects_ui_tile_filename_and_size(self):
        from download_media import _media_type

        class FakeDownloadButton:
            def is_visible(self):
                return True

            def window_text(self):
                return "Download"

        class FakeTile:
            def descendants(self, control_type=None):
                return [FakeDownloadButton()]

        event = {
            "attachments": [],
            "body": "Abbas Sheikh - Shuhada Kay �Phukaar.PDF7.06 MB",
        }
        self.assertEqual(_media_type(event, FakeTile()), ("document", None))

    def test_download_media_detects_observed_audio_and_video_classes(self):
        from download_media import _media_type

        class FakeControl:
            def __init__(self, class_name):
                self.element_info = SimpleNamespace(class_name=class_name)

            def window_text(self):
                return ""

        class FakeTile:
            def __init__(self, class_name):
                self.control = FakeControl(class_name)

            def descendants(self, control_type=None):
                return [self.control]

        event = {"attachments": [], "body": None}
        self.assertEqual(_media_type(event, FakeTile("mx_AudioPlayer")), ("audio", None))
        self.assertEqual(_media_type(event, FakeTile("mx_MVideoBody")), ("video", None))

    def test_truncated_filenames_are_not_used_as_download_names(self):
        from download_media import _filename_is_unreliable

        self.assertTrue(_filename_is_unreliable("report…pdf"))
        self.assertTrue(_filename_is_unreliable("report\ufffd.pdf"))
        self.assertFalse(_filename_is_unreliable("report.pdf"))

    def test_viewer_only_links_existing_local_media(self):
        from build_viewer import build_html

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media = root / "media" / "images"
            media.mkdir(parents=True)
            (media / "present.jpg").write_bytes(b"image")
            page = build_html([
                {
                    "message_type": "image",
                    "local_path": "media/images/present.jpg",
                    "image_url": "https://matrix-client.matrix.org/media/image.jpg",
                },
                {"message_type": "image", "local_path": "media/images/missing.jpg"},
                {"message_type": "image", "local_path": "..\\outside.jpg"},
            ], media_root=root)

        self.assertIn("media/images/present.jpg", page)
        self.assertIn('"viewer_media_path": null', page)
        self.assertIn('missing.textContent = "No local file or usable HTTPS media URL"', page)
        self.assertIn("image_url", page)
        self.assertIn("matrix-client.matrix.org", page)
        self.assertIn('image.src = path', page)
        self.assertIn('addWebLink(row, "Open image", path)', page)
        self.assertIn('id="date-from"', page)
        self.assertIn('id="date-to"', page)

    def test_viewer_uses_remote_media_urls_from_json(self):
        from build_viewer import build_html

        page = build_html([
            {"message_type": "image", "image_url": "https://media.example/image.jpg"},
            {"message_type": "video", "video_url": "https://media.example/video.mp4"},
            {"message_type": "document", "document_url": "https://media.example/file.pdf"},
            {"message_type": "link", "source_url": "https://example.com/page"},
        ])

        for url in (
            "https://media.example/image.jpg",
            "https://media.example/video.mp4",
            "https://media.example/file.pdf",
            "https://example.com/page",
        ):
            with self.subTest(url=url):
                self.assertIn(url, page)
        self.assertIn('video.src = path', page)
        self.assertIn('addWebLink(row, "Open video", path)', page)
        self.assertIn('new URL(value).protocol === "https:"', page)

    def test_viewer_renders_supported_local_media_controls(self):
        from build_viewer import build_html

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for folder, filename in (
                ("videos", "clip.mp4"),
                ("audio", "clip.ogg"),
                ("documents", "report.pdf"),
            ):
                target = root / "media" / folder / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"sample")
            page = build_html([
                {"message_type": "video", "local_path": "media/videos/clip.mp4"},
                {"message_type": "audio", "local_path": "media/audio/clip.ogg"},
                {"message_type": "document", "local_path": "media/documents/report.pdf"},
            ], media_root=root)

        self.assertIn("video.controls = true", page)
        self.assertIn("audio.controls = true", page)
        self.assertIn('link.textContent = "Open document"', page)
        self.assertIn("lightbox.showModal()", page)
        self.assertIn("image.loading = \"lazy\"", page)

    def test_dedupe_ids_and_preservation(self):
        d = storage.new_database("KashmirFight")
        a = parse_item(["alice", "10:30", "one"], "2026-11-06")
        b = parse_item(["bob", "10:31", "two"], "2026-11-06")
        self.assertEqual(storage.append_new(d, [a, b, dict(a)]), 2)
        before = json.dumps(d["messages"][:2], sort_keys=True)
        c = parse_item(["dan", "10:32", "three"], "2026-11-06")
        self.assertEqual(storage.append_new(d, [a, b, c]), 1)
        self.assertEqual([m["id"] for m in d["messages"]], [1, 2, 3])
        self.assertEqual(json.dumps(d["messages"][:2], sort_keys=True), before)

    def test_message_id_dedupe_key(self):
        self.assertEqual(
            storage.dedupe_key({"message_id": "$event123"}),
            "id:$event123",
        )

    def test_dedupe_keys_are_scoped_to_matrix_room(self):
        first = {
            "room_id": "!first:matrix.org",
            "username": "alice",
            "timestamp": "2026-01-01",
            "message_content": "same text",
        }
        second = dict(first, room_id="!second:matrix.org")
        self.assertNotEqual(storage.dedupe_key(first), storage.dedupe_key(second))
        data = {"messages": [dict(first, id=1)]}
        self.assertEqual(storage.merge_new(data, [dict(second)]), (1, 0))
        self.assertEqual([record["id"] for record in data["messages"]], [1, 2])

    def test_element_room_list_reads_visible_room_tiles(self):
        class FakeControl:
            def __init__(self, name, class_name, visible=True):
                self.element_info = SimpleNamespace(
                    class_name=class_name,
                    name=name,
                )
                self._visible = visible

            def window_text(self):
                return self.element_info.name

            def is_visible(self):
                return self._visible

            def descendants(self):
                return []

        class FakeWindow:
            def descendants(self):
                return [
                    FakeControl("Room One", "mx_RoomTile_name"),
                    FakeControl("Hidden Room", "mx_RoomTile_name", visible=False),
                    FakeControl("Message", "mx_EventTile"),
                ]

        self.assertEqual(
            [name for name, _control in element_ui.list_rooms(FakeWindow())],
            ["Room One"],
        )

    def test_room_registration_persists_matrix_id_without_replacing_rooms(self):
        import main

        self.assertTrue(main._is_matrix_room_id("!room:matrix.org"))
        self.assertTrue(main._is_matrix_room_id("!opaqueid"))
        self.assertFalse(main._is_matrix_room_id("!"))
        self.assertFalse(main._is_matrix_room_id("room:matrix.org"))
        self.assertFalse(main._is_matrix_room_id("!room with spaces"))

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "rooms.json"
            original = [{"room_id": 1, "enabled": True, "room_name": "First"}]
            with patch.object(main, "ROOMS_FILE", path):
                room = main.register_selected_room(
                    "Second", original, "!second:matrix.org"
                )
            config = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(room["room_id"], 2)
            self.assertEqual(len(config["rooms"]), 2)
            self.assertEqual(config["rooms"][1]["matrix_room_id"], "!second:matrix.org")

    def test_fill_permalink_fields_preserves_existing_values_and_id(self):
        record = {
            "id": 12,
            "message_id": None,
            "room_id": None,
            "element_web_link": "https://old.example/keep",
            "element_app_link": None,
            "dedupe_key": "old-fingerprint",
        }
        changed = storage.fill_null_fields(record, {
            "message_id": "$event123",
            "room_id": "!room:matrix.org",
            "element_web_link": "https://app.element.io/new",
            "element_app_link": "element://vector/webapp/new",
        })
        self.assertTrue(changed)
        self.assertEqual(record["id"], 12)
        self.assertEqual(record["message_id"], "$event123")
        self.assertEqual(record["room_id"], "!room:matrix.org")
        self.assertEqual(record["element_web_link"], "https://old.example/keep")
        self.assertEqual(
            record["dedupe_key"],
            "room:!room:matrix.org|id:$event123",
        )
        self.assertFalse(storage.fill_null_fields(record, {
            "element_app_link": "element://another",
        }))

    def test_blank_strings_are_treated_as_missing_for_fill_and_merge(self):
        record = {"id": 15, "message_id": "   ", "room_id": "", "local_path": ""}
        self.assertTrue(storage.fill_null_fields(record, {
            "message_id": "$event_blank",
            "room_id": "!room:matrix.org",
            "local_path": "media/images/photo.jpg",
        }))
        self.assertEqual(record["message_id"], "$event_blank")
        self.assertEqual(record["room_id"], "!room:matrix.org")
        self.assertEqual(record["local_path"], "media/images/photo.jpg")

        db = storage.new_database("KashmirFight")
        old = {"username": "RMN", "message_content": "hello", "timestamp": " ", "local_path": "", "links": []}
        storage.append_new(db, [old])
        candidate = {"username": "RMN", "message_content": "hello", "timestamp": "2026-09-24T10:00:00", "local_path": ""}
        self.assertEqual(storage.merge_new(db, [candidate]), (0, 1))
        self.assertEqual(db["messages"][0]["timestamp"], "2026-09-24T10:00:00")

    def test_clean_data_removes_duplicate_media_urls_and_strips_loading_prefix(self):
        import clean_data
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "archive.json"
            data = {
                "room_name": "KashmirFight",
                "messages": [
                    {"id": 10, "username": "RMN", "message_type": "image", "image_url": "https://example.com/a.png", "media_filename": "Loading… signal.png", "message_content": None},
                    {"id": 12, "username": "RMN", "message_type": "image", "image_url": "https://example.com/a.png", "media_filename": "signal.png", "message_content": None},
                    {"id": 14, "username": "RMN", "message_type": "text", "message_content": "Hello"},
                ],
            }
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            cleaned = clean_data.clean_database(path)
            self.assertEqual([m["id"] for m in cleaned["messages"]], [10, 14])
            self.assertEqual(cleaned["messages"][0]["media_filename"], "signal.png")
            self.assertEqual(cleaned["removed_duplicates"][0]["reason"], "duplicate_media_url")
            sidecar = path.with_name("archive_removed_duplicates.json")
            self.assertEqual(
                json.loads(sidecar.read_text(encoding="utf-8")),
                cleaned["removed_duplicates"],
            )
            self.assertEqual(
                clean_data.clean_database(path)["removed_duplicates"],
                cleaned["removed_duplicates"],
            )

    def test_clean_record_detects_document_tile_and_tracks_unknown_text(self):
        import clean_data
        record = {
            "id": 77,
            "username": "RMN",
            "message_type": "text",
            "message_content": "Abbas Sheikh - Shuhada Kay …Phukaar.PDF7.06 MB",
        }
        cleaned = clean_data.clean_record(record, [])
        self.assertEqual(cleaned["message_type"], "document")
        self.assertEqual(cleaned["media_filename"], "Abbas Sheikh - Shuhada Kay …Phukaar.PDF")
        self.assertEqual(cleaned["file_size"], "7.06 MB")

        unknown = {"id": 51, "username": "RMN", "message_type": "text", "message_content": None}
        log = []
        clean_data.clean_record(unknown, log)
        self.assertEqual(log[0]["id"], 51)

    def test_parse_matrix_permalink_requires_real_room_and_event_ids(self):
        result = permalink.parse_matrix_permalink(
            "https://matrix.to/#/!room:matrix.org/$event_123?via=matrix.org"
        )
        self.assertEqual(result, {
            "message_id": "$event_123",
            "room_id": "!room:matrix.org",
            "element_web_link": (
                "https://app.element.io/#/room/!room:matrix.org/$event_123"
            ),
            "element_app_link": (
                "element://vector/webapp/#/room/!room:matrix.org/$event_123"
            ),
        })
        self.assertIsNone(permalink.parse_matrix_permalink("not a link"))
        self.assertIsNone(
            permalink.parse_matrix_permalink("https://matrix.to/#/!room:matrix.org")
        )

    def test_copy_message_permalink_reads_clipboard_and_restores_it(self):
        state = {"menu": False, "dialog": False, "clipboard": "previous clipboard"}
        copied_link = (
            "https://matrix.to/#/!room:matrix.org/$event_123?via=matrix.org"
        )

        class FakeControl:
            def __init__(self, name, click=None):
                self.name = name
                self._click = click

            def is_visible(self):
                return True

            def click_input(self):
                if self._click:
                    self._click()

            def rectangle(self):
                return SimpleNamespace(left=10, top=10, right=510, bottom=110)

            def descendants(self, control_type=None):
                if self.name == "tile" and control_type == "Button":
                    return [FakeControl("Options", lambda: state.update(menu=True))]
                if self.name == "Share Room Message" and control_type == "Button":
                    return [FakeControl("Copy link", lambda: state.update(clipboard=copied_link))]
                return []

            def window_text(self):
                return self.name

        class FakeWindow:
            def descendants(self, control_type=None):
                if control_type == "MenuItem" and state["menu"]:
                    return [FakeControl("Share", lambda: state.update(dialog=True))]
                if control_type == "Window" and state["dialog"]:
                    return [FakeControl("Share Room Message")]
                return []

        original_copy = element_ui.pyperclip.copy
        original_paste = element_ui.pyperclip.paste

        def fake_copy(value):
            state["clipboard"] = value

        def fake_paste():
            return state["clipboard"]

        with patch.object(element_ui.pyperclip, "copy", side_effect=fake_copy), \
                patch.object(element_ui.pyperclip, "paste", side_effect=fake_paste), \
                patch.object(element_ui.pyautogui, "size", return_value=(1920, 1080)), \
                patch.object(element_ui.pyautogui, "moveTo"), \
                patch.object(element_ui.pyautogui, "press"), \
                patch.object(element_ui.time, "sleep"):
            result, reason = element_ui.copy_message_permalink(
                FakeWindow(), FakeControl("tile")
            )

        self.assertIsNone(reason)
        self.assertEqual(result["message_id"], "$event_123")
        self.assertEqual(state["clipboard"], "previous clipboard")

    def test_build_viewer_embeds_data_and_renders_message_text_safely(self):
        from build_viewer import build_html

        page = build_html([{
            "username": "RMN",
            "timestamp": "2026-01-01T10:00:00",
            "message_content": "</script><script>alert(1)</script>",
            "element_app_link": "element://vector/webapp/#/room/!r/$e",
            "element_web_link": "https://app.element.io/#/room/!r/$e",
        }])
        self.assertIn("\\u003c/script\\u003e", page)
        self.assertIn(
            "text.textContent = message.poll_question || message.message_content",
            page,
        )
        self.assertIn("element://vector/webapp/#/room/", page)

    def test_save_load_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "x.json"
            d = storage.new_database("KashmirFight")
            storage.append_new(d, [parse_item(["a", "1:00", "m"], "2026-01-01")])
            storage.save_database(p, d); storage.save_database(p, d)
            self.assertIsInstance(json.loads(p.read_text(encoding="utf-8")), list)
            self.assertEqual(storage.load_database(p, "KashmirFight"), d)
            self.assertTrue(p.with_suffix(".json.bak").exists())
            p.write_text("{broken")
            with self.assertRaises(RuntimeError):
                storage.load_database(p, "KashmirFight")
            self.assertEqual(p.read_text(), "{broken")   # untouched

    def test_load_legacy_database_object(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "legacy.json"
            message = {"id": 1, "message_content": "hello"}
            p.write_text(json.dumps({
                "room_name": "KashmirFight",
                "messages": [message],
            }), encoding="utf-8")
            self.assertEqual(
                storage.load_database(p, "KashmirFight")["messages"],
                [message],
            )


if __name__ == "__main__":
    unittest.main()


class NewFeatureTests(unittest.TestCase):
    def test_day_names(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
        from datetime import date
        import importlib, types
        # main.py imports storage/msg_parser only at top, safe to import
        main = importlib.import_module("main")
        today = date(2026, 11, 7)  # Saturday
        self.assertEqual(main.day_to_iso("Thu, Sep 24, 2026", today), "2026-09-24")
        self.assertEqual(main.day_to_iso("today", today), "2026-11-07")
        self.assertEqual(main.day_to_iso("Monday", today), "2026-11-02")
        self.assertEqual(main.day_to_iso("Saturday", today), "2026-10-31")
        self.assertIsNone(main.day_to_iso("???", today))

    def test_build_record_timestamp_and_urls(self):
        import main
        tile = {"sender": "RMN", "body": None, "time_text": "21:08",
                "attachments": [{"name": "a.jpg", "url": "https://x/y"}]}
        r = main.build_record(tile, "2026-09-24", "RMN")
        self.assertEqual((r["timestamp"], r["message_type"], r["image_url"]),
                         ("2026-09-24T21:08:00", "image", "https://x/y"))
        r2 = main.build_record({"body": "hi", "attachments": [], "time_text": None}, "2026-09-24", "RMN")
        self.assertEqual(r2["timestamp"], "2026-09-24")      # day only, time not invented
        r3 = main.build_record({"body": "Doc.PDF\n7.06 MB", "attachments": []}, "2026-09-24", "RMN")
        self.assertEqual((r3["message_type"], r3["media_filename"], r3["document_url"]),
                         ("document", "Doc.PDF", None))

    def test_enrich_old_null_records_without_duplicates(self):
        d = storage.new_database("KashmirFight")
        old = {"username": "RMN", "message_content": "hello", "media_filename": None, "links": []}
        storage.append_new(d, [old])
        self.assertIsNone(d["messages"][0]["timestamp"])
        cand = dict(old, timestamp="2026-09-24T10:00:00")
        self.assertEqual(storage.merge_new(d, [cand]), (0, 1))
        self.assertEqual(len(d["messages"]), 1)
        self.assertEqual(d["messages"][0]["timestamp"], "2026-09-24T10:00:00")
        self.assertEqual(storage.merge_new(d, [cand]), (0, 0))   # rerun adds nothing
        self.assertEqual(d["messages"][0]["id"], 1)


class UiTreeTests(unittest.TestCase):
    def test_dump_tree_includes_hyperlink_value_from_supported_interfaces(self):
        class FakeControl:
            def __init__(self, name, interface_value, legacy_value):
                self.element_info = SimpleNamespace(
                    control_type="Hyperlink",
                    name=name,
                    automation_id="",
                    class_name="",
                )
                self.iface_value = SimpleNamespace(CurrentValue=interface_value)
                self._legacy_value = legacy_value

            def window_text(self):
                return self.element_info.name

            def legacy_properties(self):
                return {"Value": self._legacy_value}

            def rectangle(self):
                return "(L0, T0, R10, B10)"

            def is_visible(self):
                return True

        class FakeWindow:
            handle = 1

            def window_text(self):
                return "Element | KashmirFight"

            def descendants(self):
                return [
                    FakeControl("primary.jpg", "mxc://primary", "ignored"),
                    FakeControl("fallback.pdf", None, "mxc://fallback"),
                ]

        with tempfile.TemporaryDirectory() as temp_dir:
            tree_path = Path(temp_dir) / "ui_tree.txt"
            element_ui.dump_tree(FakeWindow(), str(tree_path))
            tree = tree_path.read_text(encoding="utf-8")

        self.assertIn("Value: 'mxc://primary'", tree)
        self.assertIn("Value: 'mxc://fallback'", tree)

    def test_read_tile_uses_timestamp_as_time_not_attachment_or_body(self):
        class FakeControl:
            def __init__(self, control_type, name, class_name, value=None):
                self.element_info = SimpleNamespace(
                    control_type=control_type,
                    name=name,
                    class_name=class_name,
                )
                self.iface_value = SimpleNamespace(CurrentValue=value)

            def window_text(self):
                return self.element_info.name

        class FakeTile:
            element_info = SimpleNamespace(name="RMN18:56")

            def window_text(self):
                return self.element_info.name

            def descendants(self):
                return [
                    FakeControl("Button", "RMN", "mx_DisambiguatedProfile"),
                    FakeControl("Hyperlink", "18:56", "mx_MessageTimestamp", "https://matrix.to/event"),
                    FakeControl("Hyperlink", "photo.jpg", "_link", "https://media.example/photo.jpg"),
                ]

        tile = element_ui._read_tile(FakeTile())

        self.assertEqual(tile["time_text"], "18:56")
        self.assertIsNone(tile["body"])
        self.assertEqual(tile["attachments"], [
            {"name": "photo.jpg", "url": "https://media.example/photo.jpg"},
        ])

    def test_scroll_uses_pageup_on_timeline(self):
        class FakeTimeline:
            def __init__(self):
                self.rectangles = iter([
                    SimpleNamespace(left=0, top=-100, right=100, bottom=900),
                    SimpleNamespace(left=0, top=0, right=100, bottom=1000),
                ])

            def rectangle(self):
                return next(self.rectangles)

            def set_focus(self):
                self.focused = True

        timeline = FakeTimeline()
        with patch.object(element_ui.pyautogui, "press") as press, \
                patch.object(element_ui.time, "sleep"):
            moved = element_ui.scroll_up(timeline)

        self.assertTrue(timeline.focused)
        self.assertTrue(moved)
        press.assert_called_once_with("pageup")

    def test_scroll_timeline_detects_child_movement_for_both_directions(self):
        position = {"top": 100}

        class FakeChild:
            element_info = SimpleNamespace(class_name="mx_EventTile", name="message")

            def window_text(self):
                return "message"

            def rectangle(self):
                return SimpleNamespace(
                    left=0, top=position["top"], right=100, bottom=position["top"] + 50
                )

        class FakeTimeline:
            def children(self):
                return [FakeChild()]

            def set_focus(self):
                pass

        def move(key):
            position["top"] += -100 if key == "pageup" else 100

        with patch.object(element_ui.pyautogui, "size", return_value=(1920, 1080)), \
                patch.object(element_ui.pyautogui, "press", side_effect=move) as press, \
                patch.object(element_ui.time, "sleep"):
            self.assertTrue(element_ui.scroll_timeline(FakeTimeline(), "older"))
            self.assertTrue(element_ui.scroll_timeline(FakeTimeline(), "newer"))

        self.assertEqual([call.args[0] for call in press.call_args_list],
                         ["pageup", "pagedown"])

    def test_collection_keeps_scrolling_while_timeline_moves(self):
        import main

        class FakeUI:
            def __init__(self):
                self.scroll_results = iter([True, True, False])
                self.read_count = 0

            def find_timeline(self, _window):
                return object()

            def read_timeline(self, _timeline):
                self.read_count += 1
                return [{"kind": "date", "text": "today"}]

            def scroll_up(self, _timeline):
                return next(self.scroll_results)

        ui = FakeUI()
        with patch.object(main.storage, "load_database", return_value={"messages": []}), \
                patch.object(main.storage, "merge_new", return_value=(0, 0)):
            main.collect((object(), ui), max_scrolls=10, idle_limit=1)

        self.assertEqual(ui.read_count, 3)
