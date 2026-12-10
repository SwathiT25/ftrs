"""Turn the raw text pieces of one timeline item into a record.

The UI gives us a list of text strings per message, e.g.
    ["alice", "10:30", "Hello everyone"]
We never guess: anything we cannot identify becomes None.
"""
import re
from datetime import datetime
from pathlib import PurePath

TIME_RE = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?\s?([AaPp][Mm])?$")
FILE_RE = re.compile(r"^[^\\/:*?\"<>|]+\.([A-Za-z0-9]{2,5})$")

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}
VIDEO_EXT = {"mp4", "webm", "mov", "mkv"}
AUDIO_EXT = {"mp3", "ogg", "oga", "wav", "m4a", "opus"}
DOC_EXT = {
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv",
    "zip", "rar",
}
MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
        "gif": "image/gif", "webp": "image/webp", "mp4": "video/mp4",
        "webm": "video/webm", "mov": "video/quicktime", "mkv": "video/x-matroska",
        "mp3": "audio/mpeg", "oga": "audio/ogg", "pdf": "application/pdf",
        "ogg": "audio/ogg", "wav": "audio/wav",
        "m4a": "audio/mp4", "opus": "audio/opus",
        "txt": "text/plain", "csv": "text/csv", "zip": "application/zip",
        "rar": "application/vnd.rar"}
DATE_FORMATS = ["%a, %b %d, %Y, %H:%M:%S", "%a, %b %d, %Y, %I:%M:%S %p",
                "%a, %d %b %Y, %H:%M:%S", "%A, %B %d, %Y, %H:%M:%S",
                "%a, %b %d, %Y, %H:%M", "%d %b %Y, %H:%M"]


def parse_full_date(text):
    """Return ISO timestamp if text is a full date/time, else None."""
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).isoformat()
        except ValueError:
            pass
    return None


def parse_item(texts, date_context=None):
    """texts: list[str] from one timeline item. date_context: 'YYYY-MM-DD' or None."""
    texts = [t.strip() for t in texts if t and t.strip()]
    if not texts:
        return None

    timestamp, time_text, rest = None, None, []
    for t in texts:
        full = parse_full_date(t)
        if full and not timestamp:
            timestamp = full
        elif TIME_RE.match(t) and not time_text:
            time_text = t
        else:
            rest.append(t)

    if not timestamp and time_text and date_context:
        for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p"):
            try:
                tm = datetime.strptime(time_text.upper(), fmt).time()
                timestamp = f"{date_context}T{tm.isoformat()}"
                break
            except ValueError:
                pass
    # If only HH:MM with no date is known, timestamp stays None (not invented).

    if not rest:
        return None
    username = rest[0] if len(rest) > 1 else None
    body = rest[1:] if len(rest) > 1 else rest

    filename = next((b for b in body if FILE_RE.match(b)), None)
    ext = filename.rsplit(".", 1)[1].lower() if filename else None
    if ext in IMAGE_EXT:
        mtype = "image"
    elif ext in VIDEO_EXT:
        mtype = "video"
    elif ext in AUDIO_EXT:
        mtype = "audio"
    elif ext in DOC_EXT:
        mtype = "document"
    else:
        mtype = "text"
        filename = None
    content = " ".join(b for b in body if b != filename) or None

    return {
        "username": username, "message_id": None, "message_content": content,
        "timestamp": timestamp, "message_type": mtype,
        "image_url": None, "video_url": None, "document_url": None,  # not visible in UI
        "media_filename": PurePath(filename).name if filename else None,
        "media_type": MIME.get(ext) if filename else None,
    }


FILE_TILE_RE = re.compile(
    r"^(?P<name>.+\.(?:pdf|docx?|xlsx?|pptx?|zip|rar|txt|csv))"
    r"\s*(?P<size>[\d.]+\s*[KMG]?B)$",
    re.I | re.S,
)


def classify_file(filename):
    """Return (message_type, mime) from a filename, or (None, None)."""
    if not filename or "." not in filename:
        return None, None
    ext = filename.rsplit(".", 1)[1].lower()
    if ext in IMAGE_EXT:
        return "image", MIME.get(ext)
    if ext in VIDEO_EXT:
        return "video", MIME.get(ext)
    if ext in AUDIO_EXT:
        return "audio", MIME.get(ext)
    if ext in DOC_EXT:
        return "document", MIME.get(ext)
    return None, None


def normalize_time(text):
    """'21:08', '9:05 PM' -> 'HH:MM:SS' (24h) or None."""
    if not text:
        return None
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M:%S %p", "%I:%M%p"):
        try:
            return datetime.strptime(text.strip().upper(), fmt).time().isoformat()
        except ValueError:
            pass
    return None
