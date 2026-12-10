from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from xml.sax.saxutils import escape


OUT = Path(__file__).resolve().parents[1] / "Facebook_Monitor_Testing_Guide.docx"


def run_xml(parts):
    body = []
    for kind, text in parts:
        value = escape(text)
        if kind == "title":
            body.append(f'<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:b/><w:sz w:val="34"/></w:rPr><w:t>{value}</w:t></w:r></w:p>')
        elif kind == "heading":
            body.append(f'<w:p><w:pPr><w:spacing w:before="240" w:after="100"/></w:pPr><w:r><w:rPr><w:b/><w:sz w:val="26"/></w:rPr><w:t>{value}</w:t></w:r></w:p>')
        elif kind == "bullet":
            body.append(f'<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>{value}</w:t></w:r></w:p>')
        elif kind == "code":
            body.append(f'<w:p><w:pPr><w:shd w:fill="F2F2F2"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/><w:sz w:val="20"/></w:rPr><w:t>{value}</w:t></w:r></w:p>')
        elif kind == "small":
            body.append(f'<w:p><w:r><w:rPr><w:sz w:val="18"/></w:rPr><w:t>{value}</w:t></w:r></w:p>')
        else:
            body.append(f'<w:p><w:r><w:t>{value}</w:t></w:r></w:p>')
    return "".join(body)


parts = [
    ("title", "Facebook Monitor - Testing Team Guide"),
    ("small", "Version: current project build | Date: 04 November 2026"),
    ("p", "This guide explains how to test the Facebook Monitor, what inputs it uses, how to run each pipeline, and where to find the expected output."),
    ("heading", "1. What the application does"),
    ("p", "The application has two independent scraping pipelines:"),
    ("bullet", "Profile URL pipeline: opens each configured Facebook profile/page and collects posts available after the profile checkpoint."),
    ("bullet", "Keyword pipeline: searches each keyword in Facebook's search box, enables Recent posts, and collects the posts returned by Facebook after the keyword checkpoint."),
    ("bullet", "For each collected post, the application attempts to save the canonical post URL, full text, timestamp, engagement counts, comments, images, videos, and other metadata."),
    ("heading", "2. Main input files"),
    ("p", "sources.json contains the profile URL list. Each enabled item has an id, name, and Facebook URL."),
    ("p", "keywords.json contains the keyword list. Each enabled item has an id, keyword text, and category."),
    ("p", "config.json contains browser, timestamp, scrolling, comment, cutoff fallback, and output settings."),
    ("code", "D:\\facebook_monitor\\sources.json"),
    ("code", "D:\\facebook_monitor\\keywords.json"),
    ("code", "D:\\facebook_monitor\\config.json"),
    ("heading", "3. One-time setup"),
    ("code", "cd D:\\facebook_monitor"),
    ("code", ".\\.venv\\Scripts\\python.exe save_session.py"),
    ("p", "Complete the Facebook login in the browser window. Then verify the session:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py login-check --headed"),
    ("p", "Expected result: LOGIN CHECK: OK - logged in."),
    ("heading", "4. Test commands"),
    ("p", "Run one profile URL (profile ID 1), with at most three posts:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py profiles --only 1 --max-posts 3 --headed -v"),
    ("p", "Run selected profile URLs:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py profiles --only 1 2 3 --headed -v"),
    ("p", "Run all enabled profile URLs:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py profiles --headed -v"),
    ("p", "Run one keyword (keyword ID 1):"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py search --keywords 1 --headed -v"),
    ("p", "Run selected keywords:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py search --keywords 1 2 3 --headed -v"),
    ("p", "Run all enabled keywords:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py search --headed -v"),
    ("p", "Run both pipelines:"),
    ("code", ".\\.venv\\Scripts\\python.exe main.py all --headed -v"),
    ("p", "Use --no-download when testing extraction only. Use --max-posts N for a small profile test and --max-results N for a small keyword test."),
    ("heading", "5. Automatic cutoff/checkpoint behavior"),
    ("bullet", "Each profile URL has its own previous stop timestamp."),
    ("bullet", "Each keyword has its own previous stop timestamp."),
    ("bullet", "When multiple profile URLs are selected, the first selected URL's previous checkpoint is used for the batch."),
    ("bullet", "When multiple keywords are selected, the first selected keyword's previous checkpoint is used for the batch."),
    ("bullet", "When one URL or keyword is selected, only that item's checkpoint is used."),
    ("bullet", "If an item has never run, profile scanning uses the configured profile fallback date and keyword scanning uses the configured window, currently 36 hours."),
    ("bullet", "The checkpoint is written into the run log as finished_at. Do not delete the relevant run log if incremental behavior is required."),
    ("heading", "6. Output files"),
    ("p", "Profile output is split into one file per profile:"),
    ("code", "output\\profile_posts_by_url\\1_Bamar_People_s_Liberation_Army_-_BPLA.json"),
    ("p", "Keyword output is split into one file per keyword:"),
    ("code", "output\\keyword_posts_by_keyword\\175_PAK_occupied_Kashmir.json"),
    ("p", "Run summaries and per-item checkpoint timestamps are stored in:"),
    ("code", "output\\profile_log.json"),
    ("code", "output\\keyword_log.json"),
    ("code", "output\\logs\\run_YYYYMMDD_HHMMSS.log"),
    ("p", "Debug screenshots and captured Facebook page data are stored in output/debug when enabled."),
    ("heading", "7. Important fields to verify in JSON"),
    ("bullet", "url: canonical Facebook post URL. It should identify the same post as the text and engagement data."),
    ("bullet", "post_text: extracted post text, including visible content and emoji where available."),
    ("bullet", "timestamp: normalized UTC timestamp in ISO format."),
    ("bullet", "reactions_count and reactions: total and reaction-type breakdown when Facebook exposes it."),
    ("bullet", "comments_count and comments: displayed count and extracted comment records."),
    ("bullet", "shares_count: displayed share count when Facebook exposes it."),
    ("bullet", "media_items: images, videos, posters, and media metadata."),
    ("bullet", "extraction.warnings: explains estimated timestamps, unavailable fields, login issues, or incomplete data."),
    ("heading", "8. Recommended tester checklist"),
    ("bullet", "Run login-check and confirm the result is OK."),
    ("bullet", "Run profile ID 1 with --max-posts 3 and confirm one profile JSON file is updated."),
    ("bullet", "Run one keyword with --keywords 1 and confirm only that keyword file is updated."),
    ("bullet", "Check that each saved record has a non-empty URL and timestamp."),
    ("bullet", "Compare one Facebook post manually with its JSON URL, text, reaction count, comment count, share count, and media."),
    ("bullet", "Run the same URL or keyword again and confirm duplicates are not created."),
    ("bullet", "Check the log for the cutoff UTC/IST values and finished_at checkpoint."),
    ("bullet", "Test a multi-item command and confirm the selected batch follows the first selected item's checkpoint."),
    ("heading", "9. Troubleshooting"),
    ("bullet", "Login failure: run save_session.py again, complete every Facebook security prompt, then run login-check."),
    ("bullet", "No posts: use --headed -v and inspect output/debug plus output/logs/run_*.log."),
    ("bullet", "Browser appears stuck: stop the process with Ctrl+C once, then rerun the same command."),
    ("bullet", "Unexpected cutoff: check the item's finished_at in profile_log.json or keyword_log.json. The item-specific checkpoint is used before the configured fallback."),
    ("bullet", "Media is not downloaded: main.py currently has download switches disabled. Enable DOWNLOAD_MEDIA and the relevant media switches at the top of main.py for a download test."),
    ("heading", "10. Test evidence to report"),
    ("p", "For every test, record the command, selected IDs, start time, end time, number of records found, number of records added/updated, warnings, and the output file checked. Include the relevant run log filename when reporting a failure."),
    ("small", "Privacy note: output may contain public post content, comments, names, profile URLs, and downloaded media. Store test results securely and follow the organization's Facebook and data-handling policies."),
]


content_types = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>'
rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
doc_rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/></Relationships>'
numbering = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:abstractNum w:abstractNumId="0"><w: lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/></w: lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'.replace('<w: lvl', '<w:lvl').replace('</w: lvl>', '</w:lvl>')
document = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + run_xml(parts) + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="900" w:right="900" w:bottom="900" w:left="900"/></w:sectPr></w:body></w:document>'

OUT.parent.mkdir(parents=True, exist_ok=True)
with ZipFile(OUT, "w", ZIP_DEFLATED) as zf:
    zf.writestr("[Content_Types].xml", content_types)
    zf.writestr("_rels/.rels", rels)
    zf.writestr("word/_rels/document.xml.rels", doc_rels)
    zf.writestr("word/numbering.xml", numbering)
    zf.writestr("word/document.xml", document)
print(OUT)
