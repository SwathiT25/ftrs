"""Builds Processing_Workshop_Training.pdf: the workshop training handout with REAL screenshots (taken from production through SNSF, read-only on 2026-11-18).
Run:  python make_training_pdf.py <output.pdf>      (needs reportlab; screenshots in ./shots_final)"""
import os, sys
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import BaseDocTemplate, Frame, Image, KeepTogether, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle

NAVY, BLUE, LIGHT, GREY, GREEN, RED = (colors.HexColor(c) for c in ("#0B1630", "#2563EB", "#EEF3FF", "#64748B", "#15803D", "#B91C1C"))
LINE = colors.HexColor("#CBD5E1")
W, H = A4; M = 16 * mm; CW = W - 2 * M
HERE = os.path.dirname(os.path.abspath(__file__))
base = ParagraphStyle("b", fontName="Helvetica", fontSize=9.6, leading=13.2, textColor=NAVY)
S = {"title": ParagraphStyle("t", parent=base, fontName="Helvetica-Bold", fontSize=26, leading=30, spaceAfter=4),
     "sub": ParagraphStyle("s", parent=base, fontSize=12, leading=16, textColor=GREY, spaceAfter=10),
     "h1": ParagraphStyle("h1", parent=base, fontName="Helvetica-Bold", fontSize=15, leading=19, spaceBefore=4, spaceAfter=6),
     "h2": ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=BLUE, spaceBefore=3, spaceAfter=2),
     "body": base, "small": ParagraphStyle("sm", parent=base, fontSize=8.2, leading=11, textColor=GREY),
     "cap": ParagraphStyle("cap", parent=base, fontSize=8.4, leading=11, textColor=GREY, alignment=TA_CENTER),
     "cell": ParagraphStyle("c", parent=base, fontSize=9, leading=12),
     "head": ParagraphStyle("hd", parent=base, fontSize=9, leading=12, fontName="Helvetica-Bold", textColor=colors.white)}
P = lambda t, s="body": Paragraph(t, S[s])

def box(flow, bg=LIGHT, border=BLUE):
    t = Table([[flow]], colWidths=[CW]); t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("BOX", (0, 0), (-1, -1), 0.8, border), ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)])); return t

def grid(rows, widths):
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("GRID", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])); return t

def _img(name, crop=None):
    from PIL import Image as PI
    path = os.path.join(HERE, "shots_final", name + ".png")
    im = PI.open(path).convert("RGB")
    if crop:
        im = im.crop(crop)
    return im

def _flow(im, width):
    import io
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=82); buf.seek(0)
    w, h = im.size
    img = Image(buf, width=width, height=width * h / w)
    t = Table([[img]], colWidths=[width]); t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.8, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return t

def shot(name, caption, width=CW, crop=None):
    return KeepTogether([_flow(_img(name, crop), width), Spacer(1, 2), P(caption, "cap"), Spacer(1, 6)])

def pair(items, cols=2, crop=None):
    """items: [(name, caption, crop)]  in a grid, `cols` per row."""
    gap = 4 * mm; w = (CW - gap * (cols - 1)) / cols
    cells = [[_flow(_img(n, c), w), P(cap, "cap")] for n, cap, c in items]
    rows = []
    for i in range(0, len(cells), cols):
        row = cells[i:i + cols]
        rows.append([[c[0], Spacer(1, 2), c[1]] for c in row] + [""] * (cols - len(row)))
    t = Table(rows, colWidths=[w] * cols, hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), gap), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t

CARD = (575, 305, 1090, 655)
CHAT = (1240, 40, 1600, 935)
NOTOP = (0, 40, 1600, 960)

def step(n, title, do, see):
    t = Table([[P(f"<font size=15 color='white'><b>{n}</b></font>", "cell"), [P(f"<b>{title}</b>", "h2")] + [P(f"&bull; {d}", "cell") for d in do] + [P(f"<font color='#15803D'><b>You should see:</b></font> {see}", "cell")]]], colWidths=[11 * mm, CW - 11 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, 0), BLUE), ("VALIGN", (0, 0), (0, 0), "MIDDLE"), ("ALIGN", (0, 0), (0, 0), "CENTER"), ("BOX", (0, 0), (-1, -1), 0.6, LINE), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return t

def footer(c, d):
    c.saveState(); c.setFont("Helvetica", 8); c.setFillColor(GREY)
    c.drawString(M, 9 * mm, "GeoInt workshop: from alert to expert review"); c.drawRightString(W - M, 9 * mm, f"Page {d.page}"); c.restoreState()

def build(out):
    doc = BaseDocTemplate(out, pagesize=A4, leftMargin=M, rightMargin=M, topMargin=14 * mm, bottomMargin=16 * mm, title="GeoInt workshop training handout", author="GeoInt")
    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(M, 16 * mm, CW, H - 30 * mm, 0, 0, 0, 0)], onPage=footer)])
    f = []
    # ---- cover / overview
    f += [P("From alert to expert review", "title"), P("GeoInt training handout with golden examples and real screenshots", "sub"),
          box([P("<b>What you will do.</b> Take a change alert that GeoInt already raised, open the before and after pictures, read the numbers, and decide whether the result is right. "
                 "This is the <b>expert review</b>: a person checks the machine's result and either confirms it (<b>This is correct</b>) or fixes it (<b>Fix this result</b>).", "cell")]), Spacer(1, 6),
          P("Three places, three lessons", "h1"),
          grid([[P(x, "head") for x in ("Place", "Alert period", "What it teaches")],
                [P("<b>Asaphila</b>", "cell"), P("07 Nov 2026 to 08 Nov 2026", "cell"), P("Clouds. Tiny change (0.10 %) and cloud shapes you must switch on to understand the picture.", "cell")],
                [P("<b>Dingxin Air Base</b>", "cell"), P("28 Sep 2026 to 12 Nov 2026", "cell"), P("Clear sky, a lot of real change (2.79 %). Buildings, roads and apron.", "cell")],
                [P("<b>Korla Air Base</b>", "cell"), P("07 Nov 2026 to 08 Nov 2026", "cell"), P("Clear sky, medium change (1.85 %). Mostly fields and small works around the base.", "cell")]],
               [38 * mm, 48 * mm, CW - 86 * mm]), Spacer(1, 8),
          P("The golden answers (what the review must show)", "h1"),
          grid([[P(x, "head") for x in ("Place", "Changed areas", "Changed area", "Change", "Cloud before / after")],
                [P("Asaphila", "cell"), P("166", "cell"), P("206,563 m&sup2; (0.2066 km&sup2;)", "cell"), P("0.10 %", "cell"), P("8.6 % / 8.5 %", "cell")],
                [P("Dingxin Air Base", "cell"), P("215", "cell"), P("1,352,690 m&sup2;", "cell"), P("2.79 %", "cell"), P("0 % / 0 %", "cell")],
                [P("Korla Air Base", "cell"), P("282", "cell"), P("988,721 m&sup2;", "cell"), P("1.85 %", "cell"), P("0 % / 0 %", "cell")]],
               [38 * mm, 28 * mm, 50 * mm, 22 * mm, CW - 138 * mm]), Spacer(1, 4),
          P("Small differences in the last digit are normal (the screen rounds). A big difference is a finding: write it down and tell the trainer.", "small"), Spacer(1, 6),
          box([P("<b>Words used in GeoInt.</b> <b>Alert</b>: GeoInt found a change at a place. <b>Review</b>: the before/after viewer. <b>Layers</b>: the list on the left of the review (Change, Cloud, After, Before). "
                 "<b>Expert review</b>: your decision on the result.", "cell")], bg=colors.HexColor("#F0FDF4"), border=GREEN), PageBreak()]
    # ---- steps 1-2
    f += [P("Step 1. Sign in and know the screen", "h1"),
          step(1, "Open GeoInt", ["Sign in to SNSF with your own user name, then open <b>Satellite imagery</b>.", "Find the <b>bell</b> (top right), the <b>Tools</b> menu (top left) and the round <b>assistant</b> button (bottom right)."], "the map and the Mosaic Timeline list of places on the left."), Spacer(1, 4),
          shot("u-1-landing", "What you see after sign-in (user view, real screenshot)."), PageBreak(),
          P("Step 2. Warm-up: measure an area", "h1"),
          step(2, "Measure an area", ["Open <b>Tools</b> and choose <b>Measure area</b>.", "Click the corners on the map and double-click to finish."], "the area in the unit you choose. Nothing is saved: this is only to get used to the map."), Spacer(1, 4),
          pair([("u-4-tools", "Tools menu: Measure distance and Measure area.", None), ("u-5-measure", "A measured area at Dingxin Air Base: 5.32 km&sup2;.", None)], cols=1), PageBreak()]
    # ---- steps 3-4
    f += [P("Step 3. Find your alert", "h1"),
          step(3, "Open the alert list", ["Click the <b>bell</b>, then <b>View all alerts</b>.", "In <b>Region</b> choose your place, then click the row of your period."], "a card with Region, Before and After date, Total area, Changed area and Change %."), Spacer(1, 4),
          pair([("s-asaphila-0-bell", "1. Click the bell: the newest alerts appear. Click View all alerts.", None), ("s-asaphila-1-list", "2. Filter Region = Asaphila, click the row 07-11-2026 to 08-11-2026.", None)]),
          P("Golden example: the alert card of each place", "h2"),
          pair([("s-asaphila-2-card", "Asaphila: 1750.70 km&sup2; total, 0.2066 km&sup2; changed, 0.10 %.", CARD), ("s-dingxin-2-card", "Dingxin Air Base: 28-09 to 12-11, change 2.79 %.", CARD), ("s-korla-2-card", "Korla Air Base: 07-11 to 08-11, change 1.85 %.", CARD)], cols=3), PageBreak()]
    f += [P("Step 4. Open the review and read the layers", "h1"),
          step(4, "Open before/after review", ["On the card click <b>Open before/after review</b>.", "In <b>Layers</b> each row has an <b>eye</b>: click it to show or hide that layer.", "Use the magnifier on the <b>Change</b> row to zoom to the result."], "red outlines where the ground changed; small tags: change % on Change, cloud % on the Cloud rows."), Spacer(1, 4),
          shot("s-dingxin-3-review", "Dingxin Air Base review. Layers from top: Change (2.8 %), Cloud after (0 %), Cloud before (0 %), After, Before, Background. Buttons: Fix this result, This is correct, Download this result."), PageBreak()]
    # ---- golden: layer by layer
    def seq(key, title, items):
        return [P(title, "h1"), pair(items)]
    f += seq("dingxin", "Golden example A. Dingxin Air Base, layer by layer", [
        ("s-dingxin-4-basemap", "1. Only the Background (basemap) is on.", None), ("s-dingxin-5-before", "2. Add Before (28-09-2026).", None),
        ("s-dingxin-6-after", "3. Switch to After (12-11-2026): compare with 2.", None), ("s-dingxin-8-change", "4. Add Change: red = what is new. Tag 2.8 %, clouds 0 %.", None)])
    f += [Spacer(1, 4), box([P("<b>What to say.</b> The sky is clear (0 % cloud on both days) so the red areas can be trusted: buildings, apron and roads changed between 28 Sep and 12 Nov. Golden values: 215 areas, 1,352,690 m&sup2;, 2.79 %.", "cell")], bg=colors.HexColor("#F0FDF4"), border=GREEN), PageBreak()]
    f += seq("korla", "Golden example B. Korla Air Base", [
        ("s-korla-4-basemap", "1. Only the Background (basemap) is on.", None), ("s-korla-8-change", "2. After + Change on: many small red patches, 1.9 %.", None)])
    f += [Spacer(1, 4), box([P("<b>What to say.</b> Clear sky on both days. The red patches are mostly fields and small works around the base. Golden values: 282 areas, 988,721 m&sup2;, 1.85 %.", "cell")], bg=colors.HexColor("#F0FDF4"), border=GREEN), Spacer(1, 10),
          P("Golden example C. Asaphila: when the picture is dark, check the clouds", "h1"),
          pair([("s-asaphila-4-basemap", "1. Basemap only: this is the real ground.", None), ("s-asaphila-6-after", "2. After (08-11-2026) on: the picture is dark here.", None),
                ("s-asaphila-7-cloud", "3. Cloud after on: the blue shapes are the clouds (8.5 %). The dark picture is cloud cover.", None), ("s-asaphila-8-change", "4. Change on: only tiny red specks (0.01 % on the layer, 0.10 % on the alert).", None)]),
          box([P("<b>What to say.</b> The change is tiny and the sky was not clear (8.6 % / 8.5 % cloud), so this result tells us very little. Golden values: 166 areas, 206,563 m&sup2;, 0.10 %.", "cell")], bg=colors.HexColor("#F0FDF4"), border=GREEN), PageBreak()]
    # ---- fix result
    f += [P("Step 5. Fix this result (expert review)", "h1"),
          step(5, "Correct the result and save it", ["In the review click <b>Fix this result</b>.", "Select outlines (click one, or hold <b>Shift</b> and drag a box around many). Choose the <b>Feature label</b>: Road, Infrastructure, Military Deployment or Others.", "Tools: draw a new area, reshape an outline, or delete a wrong one (bin icon).", "Optional: open <b>Add a note</b> and write why.", "Click <b>Save my correction</b>. If everything was right, use <b>This is correct</b> in the review instead."],
               "a green message: <b>Your review was saved</b>, and the button turns to <b>Saved</b>. An administrator checks it later."), Spacer(1, 4),
          pair([("x-2-fixmode", "1. Fix this result opens the editing panel with the tools.", NOTOP), ("x-3b-labelled", "2. All 215 outlines selected and labelled Infrastructure.", NOTOP),
                ("x-4-note", "3. A short note says what you did.", NOTOP), ("x-5-saved", "4. Saved: the result is now with the administrator.", NOTOP)]),
          P("These four screenshots come from the GeoInt training copy (a copy of the live data), so no real result was changed. The screen is the same as in the live system.", "small"), PageBreak()]
    # ---- chatbot
    f += [P("Step 6. Ask the AI assistant", "h1"),
          step(6, "Ask in plain words", ["Click the round <b>assistant</b> button at the bottom right.", "Type: <i>What is the change percentage at Dingxin Air Base between 28 Sep 2026 and 12 Nov 2026?</i>", "Press Enter and wait a few seconds."],
               "a Change Detection Summary with the same numbers as the alert, and a button <b>View before/after imagery</b> that opens the review for you."), Spacer(1, 4),
          pair([("chat-dingxin", "Dingxin Air Base: 1.3527 km&sup2;, 2.79 %.", CHAT), ("chat-korla", "Korla Air Base: same period as the alert, 1.85 %.", CHAT), ("chat-asaphila", "Asaphila: 0.2066 km&sup2;, 0.1 %, cloud 8.58 % / 8.52 %.", CHAT)], cols=3),
          P("If the assistant and the alert disagree, write it down: that is a finding.", "small"), PageBreak()]
    # ---- answer key
    f += [P("Golden answer key (what the screen must show)", "h1"),
          grid([[P(x, "head") for x in ("Place", "Changed areas", "Changed area", "Change", "Cloud before / after")],
                [P("Asaphila", "cell"), P("166", "cell"), P("206,563 m&sup2;", "cell"), P("0.10 %", "cell"), P("8.6 % / 8.5 %", "cell")],
                [P("Dingxin Air Base", "cell"), P("215", "cell"), P("1,352,690 m&sup2;", "cell"), P("2.79 %", "cell"), P("0 % / 0 %", "cell")],
                [P("Korla Air Base", "cell"), P("282", "cell"), P("988,721 m&sup2;", "cell"), P("1.85 %", "cell"), P("0 % / 0 %", "cell")]],
               [38 * mm, 30 * mm, 44 * mm, 24 * mm, CW - 136 * mm]), Spacer(1, 8),
          pair([("s-dingxin-8-change", "Answer screenshot: Dingxin review with Change on.", None), ("chat-dingxin", "Answer screenshot: assistant answer for Dingxin.", CHAT)]), PageBreak()]
    rows = [[P(x, "head") for x in ("Question", "Your answer")]]
    for q in ["My place and alert period", "Total area / changed area", "Change % on the alert card", "Cloud before % / Cloud after %", "Are the clouds a problem here? (yes/no, why)", "Does the assistant give the same numbers? (yes/no)", "Expert review: This is correct / Fix this result, and why"]:
        rows.append([P(q, "cell"), P("<br/><br/>", "cell")])
    f += [P("Your answer sheet", "h1"), grid(rows, [70 * mm, CW - 70 * mm]), Spacer(1, 8),
          P("Take a screenshot of your answer (alert card, review and assistant) and keep it with this sheet. Compare with the golden answer key. Small differences in the last digit are normal; a big difference is a finding.", "body"), Spacer(1, 8),
          P("Screenshots: real GeoInt screens with a normal user account, taken on 18 Nov 2026. Steps 1 to 4 and 6 come from the live system (read only); step 5 comes from the training copy.", "small")]
    # ---- pages 12-13: new features (training copy)
    f += [PageBreak(), box([P("<b>New in the next GeoInt version.</b> Pages 12 and 13 show features that are ready on the training copy and not yet in the live system. Screens are real, taken on 18 Nov 2026 with the same user account.", "cell")], bg=colors.HexColor("#FFFBEB"), border=colors.HexColor("#B45309")), Spacer(1, 6),
          P("12. Check any area yourself: Processing &rarr; Change Detection", "h1"),
          P("Until now you could only read alerts for the saved places. Now you can compare <b>any area, between any two dates</b>, without saving a place. The result is kept for a few days and then removed.", "body"), Spacer(1, 4),
          pair([("v-3-cd", "Menu: <b>Processing &rarr; Change Detection</b> has five choices: Draw a polygon, Upload GeoJSON, Upload past and present pictures, History of this session, Saved place or two images.", (250, 40, 700, 280)),
                ("v-4-draw0", "<b>Draw a polygon</b>: click the corners on the map, then Close outline. Undo and Clear are there too. You can also drag a corner afterwards.", (940, 40, 1600, 360))]),
          pair([("v-5-draw1", "Step 2 of 3 <b>Dates &amp; pictures</b>: GeoInt says &quot;Allowed: 6.56 km&sup2;, about 16 picture tiles&quot;. Choose Past date and Present date (or Last month / 3 months / 6 months / year) and press <b>Check the pictures</b>.", None)], cols=1),
          step("A", "How it works", ["<b>Draw</b> the area (or <b>Upload GeoJSON</b> / KML / Shapefile with your shapes).", "Pick the <b>past</b> and <b>present</b> date. <b>Check the pictures</b> shows which days really have a satellite picture and offers the nearest days if one is missing.", "Press <b>Detect changes</b>. When it is done, open the <b>before/after review</b> (the same screen as step 4) and fix or confirm it."], "Result: the same red Change layer and Cloud layers you already know."), PageBreak()]
    f += [P("13. Your own pictures, history and saved places", "h1"),
          pair([("v-6-pics", "<b>Upload past and present pictures</b>: choose two pictures (and their world files .pgw if you have them), optional dates, a name, then Detect changes. <b>My comparisons</b> lists what you made; kept for 7 days.", (930, 40, 1600, 590)),
                ("v-8-saved", "<b>Saved place or two images</b>: compare two Mosaic Timeline dates of a saved place (choose Location, Before, After, Model, Threshold) or two local images.", (560, 220, 1100, 740))]),
          pair([("v-7-history", "<b>History of this session</b> (Processing history): everything you compared since opening the page. Tabs: This session, All kept, and Everyone's (administrators). Open any row again in the before/after review, show it on the map, or delete it.", (970, 40, 1600, 300))], cols=1),
          grid([[P(x, "head") for x in ("You want to...", "Use")],
                [P("Read an alert of a saved place", "cell"), P("Bell &rarr; View all alerts (steps 3 and 4)", "cell")],
                [P("Compare an area that is not a saved place", "cell"), P("Processing &rarr; Change Detection &rarr; Draw a polygon / Upload GeoJSON", "cell")],
                [P("Compare two pictures you already have", "cell"), P("Processing &rarr; Change Detection &rarr; Upload past and present pictures", "cell")],
                [P("Find a comparison you made earlier", "cell"), P("Processing &rarr; Change Detection &rarr; History of this session", "cell")],
                [P("Measure a distance or area only", "cell"), P("Tools &rarr; Measure", "cell")],
                [P("Ask a question in plain words", "cell"), P("The assistant button, bottom right", "cell")]], [78 * mm, CW - 78 * mm]), Spacer(1, 6),
          P("Not shown: pressing <b>Check the pictures</b> or <b>Detect changes</b>, because these fetch satellite pictures and the training copy is not connected to the picture service. On the live system they work as described.", "small")]
    doc.build(f)

if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "Processing_Workshop_Training.pdf")
