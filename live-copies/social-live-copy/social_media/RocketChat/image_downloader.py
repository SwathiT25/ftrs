
import json
import mimetypes
import os
import time
from pathlib import Path
from urllib.parse import urlparse, unquote

import requests


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = Path(os.getenv("ROCKETCHAT_OUTPUT_DIR") or BASE_DIR / "output")
IMAGE_DIR = OUTPUT_DIR / "downloaded_images"
IMAGE_REPORT_FILE = str(OUTPUT_DIR / "image_download_report.json")

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif",
    ".webp", ".bmp", ".tif", ".tiff"
}


def save_json(filename, data):
    with open(filename, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def absolute_url(value, base_url):
    """Convert a relative attachment URL into an absolute URL."""
    if not isinstance(value, str) or not value.strip():
        return None

    if value.startswith(("https://", "http://")):
        return value

    return base_url.rstrip("/") + "/" + value.lstrip("/")


def extract_media(message, base_url):
    """Extract image and file attachments from a Rocket.Chat message."""

    found = []
    seen = set()

    def add_item(item):
        if not isinstance(item, dict):
            return

        raw_url = (
            item.get("url")
            or item.get("image_url")
            or item.get("imageUrl")
            or item.get("title_link")
            or item.get("titleLink")
            or item.get("file_url")
            or item.get("download_url")
        )

        file_url = absolute_url(raw_url, base_url)

        file_name = (
            item.get("name")
            or item.get("title")
            or item.get("filename")
            or item.get("fileName")
        )

        mime_type = (
            item.get("type")
            or item.get("mimeType")
            or item.get("contentType")
            or item.get("format")
            or ""
        )

        extension = Path(
            unquote(urlparse(file_url or "").path)
        ).suffix.lower()

        if "image" in str(mime_type).lower() or extension in IMAGE_EXTENSIONS:
            media_type = "image"
        elif mime_type or extension:
            media_type = "file"
        else:
            media_type = "unknown"

        if not file_url and not file_name:
            return

        identity = (file_url, file_name)

        if identity in seen:
            return

        seen.add(identity)

        found.append({
            "file_name": file_name,
            "file_url": file_url,
            "type": media_type,
        })

    for item in message.get("files", []) or []:
        add_item(item)

    for item in message.get("attachments", []) or []:
        add_item(item)

    return found


def download_attachment(
    session,
    attachment,
    base_url,
    channel_name,
    message_id,
    attachment_number
):
    """Download an image attachment into the local image folder."""

    file_url = attachment.get("file_url")
    file_name = attachment.get("file_name") or "image"

    if attachment.get("type") != "image":
        return {
            "download_status": "SKIPPED_NOT_IMAGE",
            "local_path": None,
        }

    if not file_url:
        return {
            "download_status": "NO_URL",
            "local_path": None,
        }

    parsed_url = urlparse(file_url)
    base_host = urlparse(base_url).netloc

    # Do not send Rocket.Chat authentication headers to another host.
    if (
        parsed_url.scheme not in ("http", "https")
        or parsed_url.netloc.lower() != base_host.lower()
    ):
        return {
            "download_status": "SKIPPED_EXTERNAL_HOST",
            "local_path": None,
        }

    IMAGE_DIR.mkdir(parents=True, exist_ok=True)

    safe_channel = "".join(
        char if char.isalnum() or char in "-_" else "_"
        for char in str(channel_name)
    )

    safe_name = Path(unquote(file_name)).name
    safe_name = "".join(
        char if char.isalnum() or char in "._-" else "_"
        for char in safe_name
    )

    url_extension = Path(unquote(parsed_url.path)).suffix.lower()

    if not Path(safe_name).suffix:
        safe_name += url_extension or ".jpg"

    safe_message_id = "".join(
        char if char.isalnum() or char in "-_" else "_"
        for char in str(message_id)
    )

    destination = IMAGE_DIR / (
        f"{safe_channel}_{safe_message_id}_"
        f"{attachment_number}_{safe_name}"
    )

    if destination.exists() and destination.stat().st_size > 0:
        return {
            "download_status": "DOWNLOADED",
            "local_path": f"downloaded_images/{destination.name}",
            "file_size_bytes": destination.stat().st_size,
            "already_existed": True,
        }

    # Retry a rate-limited request a maximum of two times.
    for attempt in range(3):
        try:
            response = session.get(
                file_url,
                timeout=30,
                stream=True,
            )

            if response.status_code == 429 and attempt < 2:
                response.close()
                time.sleep(5 * (attempt + 1))
                continue

            if response.status_code != 200:
                status = response.status_code
                response.close()

                return {
                    "download_status": f"HTTP_{status}",
                    "local_path": None,
                }

            content_type = response.headers.get(
                "Content-Type", ""
            ).split(";")[0].lower()

            if not content_type.startswith("image/"):
                response.close()

                return {
                    "download_status": "NOT_AN_IMAGE_RESPONSE",
                    "local_path": None,
                }

            # If the filename has no extension, infer one from MIME type.
            if not Path(safe_name).suffix:
                inferred_extension = mimetypes.guess_extension(
                    content_type
                ) or ".jpg"

                destination = destination.with_suffix(
                    inferred_extension
                )

            total_size = 0

            try:
                with open(destination, "wb") as image_file:
                    for chunk in response.iter_content(
                        chunk_size=8192
                    ):
                        if chunk:
                            image_file.write(chunk)
                            total_size += len(chunk)
            finally:
                response.close()

            if total_size == 0:
                destination.unlink(missing_ok=True)

                return {
                    "download_status": "EMPTY_FILE",
                    "local_path": None,
                }

            return {
                "download_status": "DOWNLOADED",
                "local_path": f"downloaded_images/{destination.name}",
                "content_type": content_type,
                "file_size_bytes": total_size,
            }

        except requests.RequestException as error:
            if attempt < 2:
                time.sleep(2)
                continue

            return {
                "download_status": "DOWNLOAD_ERROR",
                "error": type(error).__name__,
                "local_path": None,
            }

    return {
        "download_status": "DOWNLOAD_FAILED",
        "local_path": None,
    }


def save_image_report(records):
    """Save the status of every image download attempt."""

    downloaded = sum(
        item.get("download_status") == "DOWNLOADED"
        for item in records
    )

    save_json(IMAGE_REPORT_FILE, {
        "total_image_attempts": len(records),
        "downloaded": downloaded,
        "failed_or_skipped": len(records) - downloaded,
        "images": records,
    })
