"""Build a message viewer with local media and JSON-provided media links."""
import argparse
import json
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
DATA_FILE = ROOT / "all_data.json"
OUTPUT_FILE = ROOT / "viewer.html"
MEDIA_TYPES = {"image", "video", "audio", "document"}


def _available_media(message, media_root):
    """Return a safe relative path only when its file exists under media_root."""
    relative = message.get("local_path")
    if not isinstance(relative, str) or not relative.strip():
        return None
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative:
        return None
    root = Path(media_root).resolve()
    full_path = (root / Path(*path.parts)).resolve()
    if (full_path == root or root not in full_path.parents
            or not full_path.is_file() or full_path.stat().st_size <= 0):
        return None
    return quote(path.as_posix(), safe="/")


def build_html(messages, media_root=ROOT):
    """Create a viewer using verified local files before remote JSON URLs."""
    viewer_messages = []
    for message in messages:
        item = {
            field: message.get(field)
            for field in (
                "id", "username", "timestamp", "message_content",
                "message_type", "media_filename", "media_type", "file_size",
                "local_path", "image_url", "video_url", "document_url",
                "source_url", "links", "element_web_link",
                "element_app_link", "poll_question",
            )
        }
        item["viewer_media_path"] = _available_media(message, media_root)
        viewer_messages.append(item)

    data = json.dumps(viewer_messages, ensure_ascii=False)
    data = (data.replace("&", "\\u0026").replace("<", "\\u003c")
            .replace(">", "\\u003e").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>KashmirFight message archive</title>
<style>
body { font: 16px system-ui, sans-serif; margin: 2rem auto; max-width: 1100px; padding: 0 1rem; color: #202124; }
header, .filters { display: flex; flex-wrap: wrap; gap: .75rem 1rem; align-items: center; }
.counts { color: #444; margin: 1rem 0; }
article { border: 1px solid #ccc; border-radius: 6px; margin: 1rem 0; padding: 1rem; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: .5rem 0; }
.media-image { display: block; max-width: 240px; max-height: 180px; object-fit: contain; margin: .5rem 0; cursor: zoom-in; }
video { display: block; max-width: 100%; max-height: 480px; margin: .5rem 0; }
audio { display: block; margin: .5rem 0; }
a, button { margin-right: .5rem; }
.missing { color: #777; }
dialog { border: 0; padding: 1rem; max-width: 95vw; max-height: 95vh; background: #111; color: white; }
dialog::backdrop { background: rgb(0 0 0 / 80%); }
dialog img { display: block; max-width: 90vw; max-height: 85vh; }
</style>
</head>
<body>
<h1>KashmirFight message archive</h1>
<section class="filters" aria-label="Message filters">
<label>Sender: <select id="sender"><option value="">All senders</option></select></label>
<label>Type: <select id="type"><option value="">All types</option></select></label>
<label>From: <input id="date-from" type="date"></label>
<label>To: <input id="date-to" type="date"></label>
</section>
<p id="counts" class="counts" aria-live="polite"></p>
<main id="messages"></main>
<dialog id="lightbox">
<button id="close-lightbox" type="button">Close image</button>
<img id="lightbox-image" alt="">
</dialog>
<script id="data" type="application/json">""" + data + """</script>
<script>
"use strict";
const messages = JSON.parse(document.getElementById("data").textContent);
const senderFilter = document.getElementById("sender");
const typeFilter = document.getElementById("type");
const dateFrom = document.getElementById("date-from");
const dateTo = document.getElementById("date-to");
const output = document.getElementById("messages");
const counts = document.getElementById("counts");
const lightbox = document.getElementById("lightbox");
const lightboxImage = document.getElementById("lightbox-image");
const senders = [...new Set(messages.map(message => message.username || "Unknown"))].sort();
for (const sender of senders) {
    const option = document.createElement("option");
    option.value = sender;
    option.textContent = sender;
    senderFilter.appendChild(option);
}
const types = [...new Set(messages.map(message => message.message_type || "unknown"))].sort();
for (const type of types) {
    const option = document.createElement("option");
    option.value = type;
    option.textContent = type;
    typeFilter.appendChild(option);
}
function safeWebLink(value) {
    if (typeof value !== "string") return false;
    try {
        return new URL(value).protocol === "https:";
    } catch {
        return false;
    }
}
function addWebLink(row, label, value) {
    if (!safeWebLink(value)) return;
    const link = document.createElement("a");
    link.href = value;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = label;
    row.appendChild(link);
}
function addMedia(row, message) {
    if (!["image", "video", "audio", "document"].includes(message.message_type)) return;
    const urlField = {
        image: "image_url",
        video: "video_url",
        audio: "source_url",
        document: "document_url"
    }[message.message_type];
    const remotePath = [message[urlField], message.source_url]
        .find(value => safeWebLink(value));
    const path = message.viewer_media_path || remotePath;
    if (!path) {
        const missing = document.createElement("p");
        missing.className = "missing";
        missing.textContent = "No local file or usable HTTPS media URL";
        row.appendChild(missing);
        return;
    }
    if (message.message_type === "image") {
        const image = document.createElement("img");
        image.className = "media-image";
        image.src = path;
        image.alt = message.media_filename || "Image attachment";
        image.loading = "lazy";
        image.addEventListener("click", () => {
            lightboxImage.src = path;
            lightboxImage.alt = image.alt;
            lightbox.showModal();
        });
        row.appendChild(image);
        addWebLink(row, "Open image", path);
    } else if (message.message_type === "video") {
        const video = document.createElement("video");
        video.controls = true;
        video.src = path;
        row.appendChild(video);
        addWebLink(row, "Open video", path);
    } else if (message.message_type === "audio") {
        const audio = document.createElement("audio");
        audio.controls = true;
        audio.src = path;
        row.appendChild(audio);
        addWebLink(row, "Open audio", path);
    } else {
        const link = document.createElement("a");
        link.href = path;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Open document";
        row.appendChild(link);
    }
}
function render() {
    output.replaceChildren();
    const visible = messages.filter(message => {
        const sender = message.username || "Unknown";
        const type = message.message_type || "unknown";
        const day = typeof message.timestamp === "string" ? message.timestamp.slice(0, 10) : "";
        return (!senderFilter.value || sender === senderFilter.value)
            && (!typeFilter.value || type === typeFilter.value)
            && (!dateFrom.value || (day && day >= dateFrom.value))
            && (!dateTo.value || (day && day <= dateTo.value));
    });
    const typeCounts = new Map();
    for (const message of visible) {
        const type = message.message_type || "unknown";
        typeCounts.set(type, (typeCounts.get(type) || 0) + 1);
    }
    counts.textContent = [...typeCounts.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([type, count]) => `${type}: ${count}`).join(" | ") || "No matching messages";
    for (const message of visible) {
        const sender = message.username || "Unknown";
        const row = document.createElement("article");
        const heading = document.createElement("h2");
        heading.textContent = `${sender} · ${message.message_type || "unknown"}`;
        row.appendChild(heading);
        const timestamp = document.createElement("p");
        timestamp.textContent = message.timestamp || "Timestamp unavailable";
        row.appendChild(timestamp);
        const text = document.createElement("pre");
        text.textContent = message.poll_question || message.message_content || message.media_filename || "";
        row.appendChild(text);
        addMedia(row, message);
        const mediaSource = message[{
            image: "image_url",
            video: "video_url",
            audio: "source_url",
            document: "document_url"
        }[message.message_type]] || "";
        if (message.source_url && message.source_url !== mediaSource) {
            addWebLink(row, "Open source", message.source_url);
        }
        for (const item of message.links || []) {
            addWebLink(row, item.title || "Open web link", item.url);
        }
        if (typeof message.element_app_link === "string"
                && message.element_app_link.startsWith("element://vector/webapp/#/room/")) {
            const appLink = document.createElement("a");
            appLink.href = message.element_app_link;
            appLink.textContent = "Open in Element";
            row.appendChild(appLink);
        }
        addWebLink(row, "Open in Element web", message.element_web_link);
        output.appendChild(row);
    }
}
for (const filter of [senderFilter, typeFilter, dateFrom, dateTo]) {
    filter.addEventListener("change", render);
}
document.getElementById("close-lightbox").addEventListener("click", () => lightbox.close());
lightbox.addEventListener("click", event => {
    if (event.target === lightbox) lightbox.close();
});
render();
</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(
        description="Build the offline Element message and media viewer."
    )
    parser.add_argument("--data", type=Path, default=None, help="optional JSON file; default = SQLite DB")
    parser.add_argument("--output", type=Path, default=OUTPUT_FILE)
    args = parser.parse_args()
    if args.data and args.data.exists():
        database = json.loads(args.data.read_text(encoding="utf-8"))
        messages = database if isinstance(database, list) else database.get("messages")
    else:
        import storage
        messages = storage.load_database(None, "")["messages"]
    if not isinstance(messages, list):
        raise ValueError("No messages list found.")
    args.output.write_text(build_html(messages, ROOT), encoding="utf-8")
    print(f"Viewer created: {args.output}")


if __name__ == "__main__":
    main()
