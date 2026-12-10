"""Download message attachments from the logged-in Element Desktop UI."""
import argparse
import hashlib
import logging
import re
import sys
import time
from pathlib import Path

from pywinauto import Desktop

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import element_ui
import main as collector
import db
import storage
from msg_parser import classify_file

DATA_FILE = ROOT / "all_data.json"
DOWNLOADS = Path.home() / "Downloads"
MEDIA_FOLDERS = {
    "image": "images",
    "video": "videos",
    "audio": "audio",
    "document": "documents",
}
LOG = logging.getLogger("download_media")
SCROLL_IDLE_LIMIT = 5
BODY_FILE_EXTENSION = re.compile(
    r"\.([a-z0-9]{2,5})(?=(?:\d+(?:\.\d+)?\s*[kmg]?b)?(?:\s|$))",
    re.IGNORECASE,
)


def _record_key(record):
    """Prefer sender/time/filename; otherwise match sender/time/content."""
    normalize = lambda value: " ".join(str(value or "").split()).casefold()
    sender = normalize(record.get("username"))
    timestamp = normalize(record.get("timestamp"))
    filename = normalize(record.get("media_filename"))
    if filename:
        return sender, timestamp, "filename", filename
    return sender, timestamp, "content", normalize(record.get("message_content"))


def _filename_is_unreliable(filename):
    """Treat visible truncation or replacement characters as incomplete names."""
    if not isinstance(filename, str):
        return True
    return any(marker in filename for marker in ("\u2026", "...", "\ufffd"))


def _is_visible(control):
    try:
        rect = control.rectangle()
        width, height = element_ui.pyautogui.size()
        return (
            rect.right > 0 and rect.bottom > 0
            and rect.left < width and rect.top < height
        )
    except Exception:
        return False


def _is_fully_visible(control):
    try:
        rect = control.rectangle()
        width, height = element_ui.pyautogui.size()
        return (
            rect.left >= 0 and rect.top >= 0
            and rect.right <= width and rect.bottom <= height
        )
    except Exception:
        return False


def unique_destination(folder, filename, record_id=None):
    """Choose a new path without replacing an existing file."""
    if (not filename or Path(filename).name != filename
            or any(char in filename for char in '<>:"/\\|?*')):
        raise ValueError(f"Unsafe or empty media filename: {filename!r}")

    folder = Path(folder)
    target = folder / filename
    if target.exists() and record_id is not None:
        target = folder / f"{record_id}_{filename}"
    index = 1
    while target.exists():
        if record_id is None:
            target = folder / f"{Path(filename).stem}_{index}{Path(filename).suffix}"
        else:
            target = folder / (
                f"{record_id}_{index}_{Path(filename).stem}{Path(filename).suffix}"
            )
        index += 1
    return target


def _media_type(event, tile=None):
    for attachment in event.get("attachments", []):
        media_type, _mime = classify_file(attachment.get("name"))
        if media_type:
            return media_type, attachment.get("name")
    if tile is None:
        return None, None

    controls = tile.descendants()
    observed_classes = " ".join(
        getattr(getattr(control, "element_info", None), "class_name", "") or ""
        for control in controls
    ).casefold()
    observed_labels = " ".join(
        element_ui._control_name(control) for control in controls
    ).casefold()
    observed = observed_classes + " " + observed_labels
    image = any(
        "mx_imagebody_image" in (
            getattr(getattr(control, "element_info", None), "class_name", "") or ""
        ).casefold()
        for control in controls
    )
    if image:
        name = next(
            (element_ui._control_name(control) for control in controls
             if element_ui._control_name(control)
             and classify_file(element_ui._control_name(control))[0] == "image"),
            None,
        )
        return "image", name

    if "audio" in observed_classes or "voice" in observed_classes:
        return "audio", None
    if "video" in observed_classes:
        return "video", None

    button_names = {
        element_ui._control_name(control).casefold()
        for control in tile.descendants(control_type="Button")
    }
    has_play = any("play" in name for name in button_names)
    if has_play:
        if "audio" in observed or "voice" in observed:
            return "audio", None
        if "video" in observed:
            return "video", None

    if "download" in button_names:
        match = BODY_FILE_EXTENSION.search(event.get("body") or "")
        if match:
            media_type, _mime = classify_file("attachment." + match.group(1))
            if media_type:
                return media_type, None
    return None, None


def _window_save_dialog():
    for window in Desktop(backend="uia").windows():
        try:
            if window.element_info.class_name != "#32770":
                continue
            save_button = next((
                control for control in window.descendants(control_type="Button")
                if element_ui._control_name(control).casefold() == "save"
            ), None)
            filename = next((
                control for control in window.descendants(control_type="Edit")
                if str(control.element_info.automation_id) == "1001"
            ), None)
            if save_button and filename:
                return window, filename, save_button
        except Exception as exc:
            LOG.debug("Could not inspect a native save dialog: %s", exc)
    return None


def _save_dialog_to(folder, filename, record_id=None):
    controls = _window_save_dialog()
    if controls is None:
        return False
    _window, filename_control, save_button = controls
    target_name = filename
    if not target_name:
        try:
            target_name = Path(filename_control.get_value()).name
        except Exception as exc:
            raise RuntimeError(
                f"Save dialog did not expose its original filename: {exc}"
            ) from exc
    if not target_name:
        raise RuntimeError("Save dialog exposed an empty original filename.")
    path = unique_destination(folder, target_name, record_id)
    filename_control.set_edit_text(str(path))
    save_button.click_input()
    return path, target_name


def _matching_downloads(before, filename):
    suffix_pattern = None
    if filename:
        stem, suffix = Path(filename).stem, Path(filename).suffix
        suffix_pattern = re.compile(rf"^{re.escape(stem)}(?: \(\d+\))?$", re.I)
    found = []
    try:
        for path in DOWNLOADS.iterdir():
            if not path.is_file() or path.resolve() in before:
                continue
            if path.suffix.casefold() in {".tmp", ".crdownload"}:
                continue
            if suffix_pattern is None or (
                path.suffix.casefold() == suffix.casefold()
                and suffix_pattern.fullmatch(path.stem)
            ):
                found.append(path)
    except OSError as exc:
        raise RuntimeError(f"Cannot inspect Element download folder: {exc}") from exc
    return found


def _wait_for_download(before, filename, timeout):
    deadline = time.monotonic() + timeout
    previous_size = None
    stable_checks = 0
    while time.monotonic() < deadline:
        candidates = _matching_downloads(before, filename)
        if len(candidates) > 1:
            raise RuntimeError(
                f"Multiple new files match {filename!r}; refusing ambiguous assignment."
            )
        if candidates:
            path = candidates[0]
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise RuntimeError(f"Cannot inspect downloaded file {path}: {exc}") from exc
            if size > 0 and size == previous_size:
                stable_checks += 1
            else:
                stable_checks = 0
            if size > 0 and stable_checks >= 2:
                return path
            previous_size = size
        time.sleep(0.5)
    raise TimeoutError(
        f"Element did not finish downloading {filename!r} within {timeout} seconds."
    )


def _move_without_overwrite(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite {destination}")
    source.rename(destination)
    if not destination.is_file() or destination.stat().st_size <= 0:
        raise RuntimeError(f"Downloaded file is missing or empty: {destination}")


def _file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as media_file:
        for chunk in iter(lambda: media_file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def _deduplicate_media_file(path, media_type):
    """Keep one byte-identical media file per folder and return its existing path."""
    path = Path(path)
    digest = _file_sha256(path)
    for existing in path.parent.iterdir():
        if existing == path or not existing.is_file():
            continue
        if existing.stat().st_size != path.stat().st_size:
            continue
        if _file_sha256(existing) == digest:
            path.unlink()
            LOG.info(
                "Skipped duplicate %s bytes in %s; using %s",
                media_type,
                path,
                existing,
            )
            return existing
    return path


def _deduplicate_image_file(path):
    return _deduplicate_media_file(path, "image")


def _click_download(win, tile, event, message_type, filename):
    """Use a visible Element Download action; never open a media URL directly."""
    image = None
    if message_type == "video":
        rect = tile.rectangle()
        width, height = element_ui.pyautogui.size()
        x = max(1, min(width - 1, (rect.left + rect.right) // 2))
        y = max(1, min(height - 1, (rect.top + rect.bottom) // 2))
        element_ui.pyautogui.moveTo(x, y)
        time.sleep(0.8)

    if message_type == "image":
        image = next((
            control for control in tile.descendants()
            if control.element_info.control_type == "Image"
            and "mx_ImageBody_image" in (
                control.element_info.class_name or ""
            )
            and (not filename or element_ui._control_name(control) == filename)
        ), None)
        hover_target = image if image is not None and _is_visible(image) else tile
        rect = hover_target.rectangle()
        width, height = element_ui.pyautogui.size()
        x = max(1, min(width - 1, (rect.left + rect.right) // 2))
        y = max(1, min(height - 1, (rect.top + rect.bottom) // 2))
        element_ui.pyautogui.moveTo(x, y)
        time.sleep(0.8)
        direct = next((
            control for control in tile.descendants(control_type="Button")
            if element_ui._control_name(control) == "Download"
            and control.is_visible() and _is_visible(control)
        ), None)
        if direct is not None:
            direct.click_input()
            return False

        if image is None:
            image = next((
                control for control in tile.descendants()
                if control.element_info.control_type == "Hyperlink"
                and element_ui._control_name(control) == filename
            ), None)
        if image is None:
            image_controls = [
                control for control in tile.descendants()
                if control.element_info.control_type == "Image"
                and "mx_ImageBody_image" in (
                    control.element_info.class_name or ""
                )
            ]
            if len(image_controls) == 1:
                image = image_controls[0]
        if image is not None and _is_visible(image):
            image_rect = image.rectangle()
            image.click_input()
            time.sleep(1.5)
            viewer_download = [
                control for control in win.descendants(control_type="Button")
                if element_ui._control_name(control) == "Download"
                and control.is_visible()
                and _is_visible(control)
            ]
            if viewer_download:
                image_center = (
                    (image_rect.left + image_rect.right) / 2,
                    (image_rect.top + image_rect.bottom) / 2,
                )
                nearest = min(
                    viewer_download,
                    key=lambda control: (
                        (control.rectangle().left + control.rectangle().right) / 2
                        - image_center[0]
                    ) ** 2 + (
                        (control.rectangle().top + control.rectangle().bottom) / 2
                        - image_center[1]
                    ) ** 2,
                )
                nearest.click_input()
                return True
            element_ui.pyautogui.press("esc")

    direct = next((
        control for control in tile.descendants(control_type="Button")
        if element_ui._control_name(control) == "Download"
        and control.is_visible() and _is_visible(control)
    ), None)
    if direct is not None:
        direct.click_input()
        return False

    options = next((
        control for control in tile.descendants(control_type="Button")
        if element_ui._control_name(control) == "Options"
        and control.is_visible() and _is_visible(control)
    ), None)
    if options is None:
        raise RuntimeError(f"No Element download action exposed for {filename!r}")
    options.click_input()
    time.sleep(0.4)
    download = next((
        control for control in win.descendants(control_type="MenuItem")
        if element_ui._control_name(control).casefold() == "download"
    ), None)
    if download is None:
        element_ui.pyautogui.press("esc")
        raise RuntimeError(f"Options menu has no Download action for {filename!r}")
    download.click_input()
    return False


def _download_to_media(win, tile, event, message_type, filename, timeout, record_id=None):
    folder = ROOT / "media" / MEDIA_FOLDERS[message_type]
    folder.mkdir(parents=True, exist_ok=True)
    wait_timeout = timeout
    if wait_timeout is None:
        wait_timeout = 60 if message_type == "image" else 600 if message_type == "video" else 180
    before = {
        path.resolve() for path in DOWNLOADS.iterdir()
        if path.is_file()
    } if DOWNLOADS.is_dir() else set()

    lightbox = _click_download(win, tile, event, message_type, filename)
    try:
        save_target = _save_dialog_to(folder, filename, record_id)
        if save_target:
            save_path, actual_filename = save_target
            deadline = time.monotonic() + wait_timeout
            previous_size = None
            stable_checks = 0
            while time.monotonic() < deadline:
                if save_path.is_file():
                    size = save_path.stat().st_size
                    if size > 0 and size == previous_size:
                        stable_checks += 1
                    else:
                        stable_checks = 0
                    if size > 0 and stable_checks >= 2:
                        return save_path, actual_filename
                    previous_size = size
                time.sleep(0.5)
            raise TimeoutError(
                f"Element did not save {filename or 'the attachment'!r} "
                f"to the requested media folder within {wait_timeout} seconds."
            )

        downloaded = _wait_for_download(before, filename, wait_timeout)
        destination = unique_destination(
            folder, filename or downloaded.name, record_id
        )
        _move_without_overwrite(downloaded, destination)
        return destination, downloaded.name
    finally:
        if lightbox:
            element_ui.pyautogui.press("esc")


def _append_media_record(data, candidate, filename, media_type, media_mime,
                         local_path, links):
    """Append a UI-observed message only when no unambiguous row already matches."""
    record = dict(candidate)
    record["media_filename"] = filename
    record["message_type"] = media_type
    record["media_type"] = media_mime
    record["local_path"] = local_path
    record["file_size"] = None
    source_url = (
        candidate.get("image_url") if media_type == "image" else
        candidate.get("video_url") if media_type == "video" else
        candidate.get("document_url") if media_type == "document" else None
    )
    record["source_url"] = source_url or record.get("source_url")
    record["image_url"] = candidate.get("image_url") if media_type == "image" else None
    record["video_url"] = candidate.get("video_url") if media_type == "video" else None
    record["document_url"] = (
        candidate.get("document_url") if media_type == "document" else None
    )
    if links:
        record.update(links)
    record["id"] = max((item.get("id", 0) for item in data["messages"]), default=0) + 1
    record["dedupe_key"] = storage.dedupe_key(record)
    data["messages"].append(record)
    return record


def _find_matches(data, candidate):
    key = _record_key(candidate)
    return [record for record in data["messages"] if _record_key(record) == key]


def _find_media_matches(data, candidate, media_type):
    matches = _find_matches(data, candidate)
    if matches or not media_type:
        return matches

    sender = str(candidate.get("username") or "").casefold()
    timestamp = candidate.get("timestamp")
    if not sender or not timestamp:
        return []
    return [
        record for record in data["messages"]
        if str(record.get("username") or "").casefold() == sender
        and record.get("timestamp") == timestamp
        and record.get("message_type") == media_type
        and record.get("media_filename")
    ]


def _scan_page(win, timeline, data, attempted_downloads, attempted_links,
               totals, timeout, requested=None):
    current_day = None
    last_sender = None
    for event, tile in element_ui.read_timeline_controls(timeline):
        if event["kind"] == "date":
            current_day = collector.day_to_iso(event["text"])
            last_sender = None
            continue
        if tile is None or not current_day:
            continue

        sender = event.get("sender") or last_sender
        last_sender = sender or last_sender
        candidate = collector.build_record(event, current_day, sender)
        if not collector.is_target_year(candidate.get("timestamp")):
            continue
        if not _is_fully_visible(tile):
            continue
        media_type, filename = _media_type(event, tile)
        if media_type:
            candidate["message_type"] = media_type
            if filename:
                if _filename_is_unreliable(filename):
                    filename = None
                else:
                    candidate["media_filename"] = filename
                    candidate["media_type"] = classify_file(filename)[1]
            if not filename and not classify_file(candidate.get("media_filename"))[0]:
                candidate["media_filename"] = None
                candidate["media_type"] = None
        if requested is not None and media_type != requested:
            continue
        matches = _find_media_matches(data, candidate, media_type)
        if len(matches) > 1:
            LOG.warning(
                "Ambiguous database match for %r at %s (%d rows); skipped.",
                filename or candidate.get("message_content"),
                candidate.get("timestamp"),
                len(matches),
            )
            continue
        record = matches[0] if matches else None
        if record and media_type and not filename:
            stored_name = record.get("media_filename")
            if not _filename_is_unreliable(stored_name):
                filename = stored_name
                LOG.info(
                    "Matched attachment by unique sender/time/type; UI filename was not "
                    "separately exposed (record %s).",
                    record.get("id"),
                )
            else:
                LOG.info(
                    "Record %s has a truncated stored filename; using the name "
                    "exposed by Element's Save dialog.",
                    record.get("id"),
                )
        identity = record.get("id") if record else _record_key(candidate)
        links = None

        if (requested is None and (record or media_type)
                and identity not in attempted_links):
            attempted_links.add(identity)
            if not record or not record.get("message_id"):
                links, reason = element_ui.copy_message_permalink(win, tile)
                if links:
                    totals["linked"] += 1
                    if record:
                        storage.fill_null_fields(record, links)
                        storage.save_database(DATA_FILE, data)
                else:
                    totals["link_failed"] += 1
                    LOG.warning(
                        "Record %s: permalink unavailable: %s",
                        record.get("id") if record else "unmatched",
                        reason,
                    )

        if not media_type:
            continue
        if identity in attempted_downloads:
            continue
        attempted_downloads.add(identity)
        if record and not storage._is_missing(record.get("local_path")):
            existing = ROOT / Path(record["local_path"].replace("/", "\\"))
            if existing.is_file() and existing.stat().st_size > 0:
                totals["already_downloaded"] += 1
                continue
            LOG.error(
                "Record %s has a non-null local_path but the file is missing: %s",
                record.get("id"),
                record["local_path"],
            )
            totals["failed"][media_type] += 1
            record["local_path"] = None
            record["file_size"] = None
            storage.save_database(DATA_FILE, data)
            continue
        if not filename:
            LOG.info(
                "Record %s: filename is not exposed in the timeline; trying the "
                "Element Save dialog for its original name.",
                record.get("id") if record else "unmatched",
            )

        try:
            path, actual_filename = _download_to_media(
                win, tile, event, media_type, filename, timeout,
                record.get("id") if record else None,
            )
            if media_type in ("image", "video"):
                path = _deduplicate_media_file(path, media_type)
            relative = path.relative_to(ROOT).as_posix()
            if record:
                if storage._is_missing(record.get("local_path")):
                    record["local_path"] = relative
                record["file_size"] = path.stat().st_size
                if _filename_is_unreliable(record.get("media_filename")):
                    record["media_filename"] = actual_filename
                record_id = record.get("id")
            else:
                actual_type, actual_mime = classify_file(actual_filename)
                if actual_type != media_type:
                    raise RuntimeError(
                        f"Downloaded filename {actual_filename!r} does not match "
                        f"the observed {media_type} attachment."
                    )
                _append_media_record(
                    data, candidate, actual_filename, media_type,
                    actual_mime, relative, links
                )
                data["messages"][-1]["file_size"] = path.stat().st_size
                record_id = data["messages"][-1].get("id")
                LOG.info(
                    "Appended UI-observed media record %s for %s.",
                    record_id,
                    filename,
                )
            storage.save_database(DATA_FILE, data)
            totals["downloaded"][media_type] += 1
            LOG.info(
                "Saved record %s to %s (%d downloaded).",
                record_id,
                relative,
                sum(totals["downloaded"].values()),
            )
        except (KeyboardInterrupt, element_ui.pyautogui.FailSafeException):
            raise
        except Exception as exc:
            totals["failed"][media_type] += 1
            if record:
                record["local_path"] = None
                record["file_size"] = None
                storage.save_database(DATA_FILE, data)
            LOG.exception(
                "Record %s media download failed for %s: %s",
                record.get("id") if record else "unmatched",
                filename,
                exc,
            )
        time.sleep(1.2)


def _scroll(timeline, direction):
    for attempt in range(3):
        if element_ui.scroll_timeline(timeline, direction):
            return True
        if attempt < 2:
            LOG.debug(
                "Timeline %s did not move on attempt %d; retrying.",
                direction,
                attempt + 1,
            )
            time.sleep(1.0)
    return False


def _go_to_latest(win, timeline):
    button = next((
        control for control in win.descendants(control_type="Button")
        if element_ui._control_name(control) == "Scroll to most recent messages"
        and control.is_visible() and _is_visible(control)
    ), None)
    if button is not None:
        button.click_input()
        time.sleep(1.5)
        return True
    for _ in range(200):
        if not _scroll(timeline, "newer"):
            return False
    LOG.warning("Stopped latest-position scan at the 200-page safety limit.")
    return True


def _wait_for_timeline(timeline, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if any(
                element_ui.EVENT_TILE_MARKER in (
                    child.element_info.class_name or ""
                )
                for child in timeline.children()
            ):
                return
        except Exception as exc:
            LOG.debug("Waiting for Element timeline controls: %s", exc)
        time.sleep(0.5)
    raise TimeoutError(
        "Element's message timeline did not populate within "
        f"{timeout} seconds."
    )


def _setup_logging():
    (ROOT / "logs").mkdir(exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    stream = logging.StreamHandler()
    stream.setLevel(logging.INFO)
    stream.setFormatter(formatter)
    errors = logging.FileHandler(
        ROOT / "logs" / "download_errors.log", encoding="utf-8"
    )
    errors.setLevel(logging.WARNING)
    errors.setFormatter(formatter)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(stream)
    root_logger.addHandler(errors)


def collect(max_scrolls=200, timeout=None, element_exe=None, media_type=None, limit=None):
    allowed = {"all": None, "image": "image", "video": "video", "audio": "audio", "document": "document"}
    requested = allowed.get((media_type or "all").lower(), None)
    win = element_ui.connect(element_exe)
    element_ui.pyautogui.press("esc")
    element_ui.open_room(win, collector.ROOM_ALIAS)
    timeline = element_ui.find_timeline(win)
    data = storage.load_database(DATA_FILE, collector.ROOM_NAME)
    schema_changed = False
    for record in data["messages"]:
        if "local_path" not in record:
            record["local_path"] = None
            schema_changed = True
        for field in ("message_id", "room_id", "element_web_link", "element_app_link"):
            if field not in record:
                record[field] = None
                schema_changed = True
    if schema_changed:
        storage.save_database(DATA_FILE, data)

    _wait_for_timeline(timeline, timeout=60)
    _go_to_latest(win, timeline)
    timeline = element_ui.find_timeline(win)
    _wait_for_timeline(timeline, timeout=60)
    attempted_downloads = set()
    attempted_links = set()
    totals = {
        "linked": 0,
        "link_failed": 0,
        "already_downloaded": 0,
        "downloaded": {key: 0 for key in MEDIA_FOLDERS},
        "failed": {key: 0 for key in MEDIA_FOLDERS},
    }

    idle_scrolls = 0
    for page in range(max_scrolls + 1):
        if limit is not None and sum(totals["downloaded"].values()) >= limit:
            LOG.info("Stop requested: reached download limit %d.", limit)
            break
        _scan_page(
            win, timeline, data, attempted_downloads, attempted_links,
            totals, timeout, requested
        )
        if requested is not None:
            totals["downloaded"][requested] = totals["downloaded"].get(requested, 0)
        LOG.info(
            "Page %d/%d | new downloads=%d | failures=%d | permalinks=%d/%d",
            page,
            max_scrolls,
            sum(totals["downloaded"].values()),
            sum(totals["failed"].values()),
            totals["linked"],
            len(attempted_links),
        )
        if page == max_scrolls:
            break
        if _scroll(timeline, "older"):
            idle_scrolls = 0
        else:
            idle_scrolls += 1
            LOG.warning(
                "Timeline did not move older (%d/%d consecutive attempts).",
                idle_scrolls,
                SCROLL_IDLE_LIMIT,
            )
            if idle_scrolls >= SCROLL_IDLE_LIMIT:
                LOG.warning("Stopping after repeated older-timeline scroll failures.")
                break
    return totals


@db.tracked("download_media")
def main():
    parser = argparse.ArgumentParser(
        description="Download Element message attachments using the Desktop UI."
    )
    parser.add_argument("--max-scrolls", type=int, default=200)
    parser.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Override the per-file timeout (default: 60s images, 600s videos, 180s other media).",
    )
    parser.add_argument("--element-exe")
    parser.add_argument("--type", choices=["all", "image", "video", "audio", "document"], default="all")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    if args.max_scrolls < 1:
        parser.error("--max-scrolls must be at least 1")
    if args.timeout is not None and args.timeout < 1:
        parser.error("--timeout must be at least 1")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    _setup_logging()
    try:
        totals = collect(args.max_scrolls, args.timeout, args.element_exe, args.type, args.limit)
        LOG.info("Run totals: %s", totals)
    except KeyboardInterrupt:
        LOG.warning("Stopped by Ctrl+C; all completed messages were saved.")
    except element_ui.pyautogui.FailSafeException:
        LOG.warning("Stopped by the pyautogui corner failsafe; saves are intact.")
    except Exception:
        LOG.exception("Media collection stopped because of an error.")
        raise


if __name__ == "__main__":
    main()
