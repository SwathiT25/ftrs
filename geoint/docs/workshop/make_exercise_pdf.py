"""Builds Processing_Workshop_Exercise.pdf (the "From alert to feedback" exercise sheet) with reportlab.
Run:  python make_exercise_pdf.py <output.pdf>      (needs `pip install reportlab`)
The expected values in the trainer key were read from the 2026-11-16 21:30 backup of production; update them if you reuse the sheet later."""
import sys

from reportlab.graphics.shapes import Circle, Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle

NAVY, BLUE, LIGHT, GREY, GREEN, AMBER, RED = (colors.HexColor(c) for c in ("#0B1630", "#2563EB", "#EEF3FF", "#64748B", "#15803D", "#B45309", "#B91C1C"))
LINE = colors.HexColor("#CBD5E1")
W, H = A4
M = 18 * mm
CW = W - 2 * M

base = ParagraphStyle("base", fontName="Helvetica", fontSize=9.6, leading=13.2, textColor=NAVY)
S = {
    "title": ParagraphStyle("title", parent=base, fontName="Helvetica-Bold", fontSize=25, leading=29, textColor=NAVY, spaceAfter=4),
    "sub": ParagraphStyle("sub", parent=base, fontSize=12, leading=16, textColor=GREY, spaceAfter=10),
    "h1": ParagraphStyle("h1", parent=base, fontName="Helvetica-Bold", fontSize=14.5, leading=18, textColor=NAVY, spaceBefore=6, spaceAfter=6),
    "h2": ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=BLUE, spaceBefore=4, spaceAfter=2),
    "body": base,
    "small": ParagraphStyle("small", parent=base, fontSize=8.3, leading=11, textColor=GREY),
    "cell": ParagraphStyle("cell", parent=base, fontSize=9, leading=12),
    "cellb": ParagraphStyle("cellb", parent=base, fontSize=9, leading=12, fontName="Helvetica-Bold"),
    "head": ParagraphStyle("head", parent=base, fontSize=9, leading=12, fontName="Helvetica-Bold", textColor=colors.white),
    "num": ParagraphStyle("num", parent=base, fontSize=9, leading=12, alignment=TA_CENTER, fontName="Helvetica-Bold"),
}


def P(text, style="body"):
    return Paragraph(text, S[style])


def box(flow, bg=LIGHT, border=BLUE, pad=7):
    t = Table([[flow]], colWidths=[CW])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("BOX", (0, 0), (-1, -1), 0.8, border), ("LEFTPADDING", (0, 0), (-1, -1), pad + 2), ("RIGHTPADDING", (0, 0), (-1, -1), pad + 2),
                           ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad)]))
    return t


def grid(rows, widths, header=True, zebra=True):
    t = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    st = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("GRID", (0, 0), (-1, -1), 0.5, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
          ("TOPPADDING", (0, 0), (-1, -1), 4.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5)]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), NAVY)]
    if zebra:
        st += [("ROWBACKGROUNDS", (0, 1 if header else 0), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")])]
    t.setStyle(TableStyle(st))
    return t


def lines(n, label=None):
    """Blank answer lines."""
    rows = [[P(f"<b>{label}</b>", "cell")]] if label else []
    return rows + [[""] for _ in range(n)]


# ------------------------------------------------------------------------------------------------------------- the two schematics
def screen_drawing():
    w, h = CW, 235
    d = Drawing(w, h)
    d.add(Rect(0, 0, w, h, rx=6, ry=6, fillColor=colors.HexColor("#0F172A"), strokeColor=NAVY))
    d.add(Rect(0, h - 24, w, 24, fillColor=colors.HexColor("#111C3A"), strokeColor=None))
    d.add(String(12, h - 16, "GeoInt", fontName="Helvetica-Bold", fontSize=9, fillColor=colors.white))
    d.add(String(62, h - 16, "Tools", fontName="Helvetica", fontSize=8.5, fillColor=colors.HexColor("#CBD5E1")))
    d.add(Circle(w - 52, h - 12, 7, fillColor=colors.HexColor("#E11D48"), strokeColor=None))
    d.add(String(w - 55, h - 15, "9", fontName="Helvetica-Bold", fontSize=7, fillColor=colors.white))
    d.add(Circle(w - 20, h - 12, 8, fillColor=BLUE, strokeColor=None))
    d.add(String(w - 25, h - 15, "AB", fontName="Helvetica-Bold", fontSize=6.5, fillColor=colors.white))
    d.add(Rect(0, 0, 40, h - 24, fillColor=colors.HexColor("#0B1224"), strokeColor=None))
    for i, label in enumerate(("Mosaic timeline", "Layers", "Trend analysis", "Border scan")):
        y = h - 42 - i * 44
        d.add(Rect(8, y - 30, 24, 36, rx=3, ry=3, fillColor=colors.HexColor("#16213F"), strokeColor=colors.HexColor("#334155")))
        d.add(String(11, y - 12, label.split()[0][:7], fontName="Helvetica", fontSize=5.8, fillColor=colors.HexColor("#CBD5E1")))
    d.add(Rect(46, 8, 150, h - 40, rx=4, ry=4, fillColor=colors.HexColor("#0B1224"), strokeColor=colors.HexColor("#334155")))
    d.add(String(54, h - 52, "Layers panel", fontName="Helvetica-Bold", fontSize=8, fillColor=colors.white))
    for i, name in enumerate(("Change", "Cloud after", "Cloud before", "After", "Before")):
        y = h - 70 - i * 22
        d.add(Rect(54, y - 12, 134, 18, rx=3, ry=3, fillColor=colors.HexColor("#16213F"), strokeColor=colors.HexColor("#334155")))
        d.add(String(62, y - 6, name, fontName="Helvetica", fontSize=7.5, fillColor=colors.HexColor("#E2E8F0")))
    d.add(Rect(202, 8, w - 210, h - 40, rx=4, ry=4, fillColor=colors.HexColor("#6B5B45"), strokeColor=colors.HexColor("#334155")))
    d.add(String(222, h / 2 - 8, "Map (satellite picture of your place)", fontName="Helvetica-Oblique", fontSize=8, fillColor=colors.HexColor("#F1E9D8")))
    d.add(Circle(w - 30, 28, 14, fillColor=BLUE, strokeColor=colors.white))
    d.add(String(w - 36, 25, "Ask", fontName="Helvetica-Bold", fontSize=7, fillColor=colors.white))
    callouts = [(1, w - 37, h - 12, None), (2, w - 73, h - 12, None), (3, 104, h - 12, None), (4, 36, h - 40, None), (5, 36, h - 84, None),
                (6, 36, h - 128, None), (7, w - 46, 44, None)]
    for n, x, y, _ in callouts:
        d.add(Circle(x, y, 7.5, fillColor=colors.HexColor("#F59E0B"), strokeColor=colors.white, strokeWidth=0.8))
        d.add(String(x - (2.6 if n < 10 else 4), y - 3, str(n), fontName="Helvetica-Bold", fontSize=8.5, fillColor=NAVY))
    return d


def review_drawing():
    w, h = CW, 182
    d = Drawing(w, h)
    d.add(Rect(0, 0, w, h, rx=6, ry=6, fillColor=colors.HexColor("#0F172A"), strokeColor=NAVY))
    px = 12
    d.add(Rect(px, 10, 190, h - 20, rx=4, ry=4, fillColor=colors.HexColor("#0B1224"), strokeColor=colors.HexColor("#334155")))
    d.add(String(px + 8, h - 28, "Review of your alert", fontName="Helvetica-Bold", fontSize=8, fillColor=colors.white))
    d.add(String(px + 8, h - 40, "dates  before > after   model", fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#94A3B8")))
    for i, (label, fill, txt) in enumerate((("Fix this result", BLUE, colors.white), ("This is correct", colors.HexColor("#111827"), colors.white), ("Download this result", colors.HexColor("#111827"), colors.HexColor("#94A3B8")))):
        y = h - 62 - i * 22
        d.add(Rect(px + 8, y - 8, 174, 18, rx=3, ry=3, fillColor=fill, strokeColor=colors.HexColor("#475569")))
        d.add(String(px + 52, y - 2, label, fontName="Helvetica-Bold", fontSize=7.8, fillColor=txt))
    y0 = 56
    for i, (name, tag) in enumerate((("Change", "0.25%"), ("Cloud after", "9%"), ("Cloud before", "9%"), ("After", ""), ("Before", ""))):
        y = y0 - i * 12
        d.add(Rect(px + 8, y - 3, 174, 10, fillColor=colors.HexColor("#16213F"), strokeColor=None))
        d.add(String(px + 14, y, name, fontName="Helvetica", fontSize=6.6, fillColor=colors.HexColor("#E2E8F0")))
        if tag:
            d.add(String(px + 156, y, tag, fontName="Helvetica-Bold", fontSize=6.3, fillColor=colors.HexColor("#FBBF24")))
    d.add(Rect(215, 10, w - 227, h - 20, rx=4, ry=4, fillColor=colors.HexColor("#6B5B45"), strokeColor=colors.HexColor("#334155")))
    d.add(Rect(215 + 60, h - 82, 80, 46, fillColor=None, strokeColor=colors.HexColor("#EF4444"), strokeWidth=1.6))
    d.add(String(215 + 64, h - 56, "changed area", fontName="Helvetica-Bold", fontSize=7, fillColor=colors.HexColor("#FEE2E2")))
    d.add(Rect(215 + 170, h - 122, 50, 32, rx=8, ry=8, fillColor=colors.HexColor("#7DD3FC"), strokeColor=None, fillOpacity=0.55))
    d.add(String(215 + 176, h - 110, "cloud", fontName="Helvetica", fontSize=7, fillColor=NAVY))
    sx = 215 + 30
    d.add(Rect(sx, 20, w - 227 - 60, 14, rx=7, ry=7, fillColor=colors.HexColor("#0B1224"), strokeColor=colors.HexColor("#475569")))
    d.add(String(sx + 8, 24, "before date", fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#CBD5E1")))
    d.add(Line(sx + 70, 27, sx + 150, 27, strokeColor=colors.HexColor("#60A5FA"), strokeWidth=2))
    d.add(Circle(sx + 112, 27, 4, fillColor=colors.HexColor("#60A5FA"), strokeColor=None))
    d.add(String(sx + 160, 24, "after date", fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#CBD5E1")))
    for n, x, y in ((1, px + 202, h - 62 + 1), (2, px + 202, y0 - 9), (3, sx + 112, 41), (4, 215 + 140, h - 28)):
        d.add(Circle(x, y, 7.5, fillColor=colors.HexColor("#F59E0B"), strokeColor=colors.white, strokeWidth=0.8))
        d.add(String(x - 2.6, y - 3, str(n), fontName="Helvetica-Bold", fontSize=8.5, fillColor=NAVY))
    return d


# ------------------------------------------------------------------------------------------------------------- content
STEPS = [
    ("1", "Find it on the timeline", "6 min", [
        "Open <b>Mosaic timeline</b> (left bar, number 4 on the screen guide) and choose <b>your place</b>.",
        "Move the date control between the <b>two dates of your alert</b> (in the table on the first page) and watch the picture change.",
        "Open <b>Tools &gt; Measure area</b>. Click around the spot that changed, then finish the shape as the screen tells you.",
    ], ["Your picture changes when you move the date.", "The Measure panel shows an area (m<super>2</super> or km<super>2</super>)."],
     ["The two dates you compared", "The area you measured"]),
    ("2", "Open your alert and read the result", "6 min", [
        "Click the <b>alert bell</b> (number 2) and find the alert of <b>your place</b> with the dates from the first page.",
        "Open it. The <b>review</b> opens (see the section <b>Read the review</b>). Check the <b>Layers</b> panel: Change, Cloud after, Cloud before, After, Before.",
        "Use the <b>slider at the bottom</b> to move between the before and the after picture.",
        "<b>Group Asaphila only:</b> switch <b>Cloud before</b> and <b>Cloud after</b> on and off and look at the blue shapes.",
    ], ["Red outlines on the map: the changed areas.", "Small tags on the layers: the percentage (change, cloud before, cloud after).", "Asaphila: blue cloud shapes when Cloud is on. Dingxin and Korla: no shapes, because the sky was clear (that is a correct answer)."],
     ["Number of changed areas and total area changed", "Percent changed", "Cloud before % and cloud after %", "Asaphila: what the cloud shapes cover"]),
    ("3", "Check the trend", "4 min", [
        "Open <b>Trend analysis</b> (left bar, number 6) and choose your place.",
        "Look at the chart: how many points does it have, and where does the latest one sit compared with the others?",
    ], ["A chart of changes over time for your place.", "Asaphila has a long history, Dingxin a very short one, Korla a few points."],
     ["How many points are on the chart?", "Is the latest change unusual? (yes / no, and why)"]),
    ("4", "Give feedback on the result", "8 min", [
        "Go back to your open review (open the alert again if you closed it).",
        "<b>Either</b> press <b>This is correct</b> if the red outlines look right, <b>or</b> press <b>Fix this result</b> to correct them.",
        "In <b>Fix this result</b>: pick one outline and delete it if it is wrong, or draw one that was missed. Add a short note, then submit.",
        "Each pair submits <b>one</b> feedback.",
    ], ["After submitting: a green box saying <b>Saved</b> and <b>Status: Awaiting review (submitted)</b>.", "The review then shows <b>Your correction</b> with its decision."],
     ["Which button did you use?", "What did you change (one sentence)?"]),
    ("5", "Ask the assistant", "6 min", [
        "Click the round <b>Ask</b> button (number 7).",
        "Type: <b>What changed at [your place] in the latest scan? Give the dates, the area and the percentage.</b>",
        "Compare the answer with the numbers you wrote in step 2.",
    ], ["A written answer that mentions your place, dates and a changed area.", "The numbers should be close to the review. If they differ, that is a finding, not a mistake: write it down."],
     ["Do the assistant and the review agree? (yes / no)", "If not, what is different?"]),
    ("6", "Add a place and remove it", "6 min", [
        "Open your <b>account menu</b> (number 1, your initials) &gt; <b>Administration</b> &gt; <b>Places</b> (ask the trainer if you cannot find it).",
        "Press <b>Add place</b>. Name it <b>WS-</b> and your initials (for example <b>WS-AB</b>). Choose a spot near your site, a <b>small radius (500 m)</b>, and save.",
        "Check that it appears in the list. <b>Then remove it</b> (you may remove your own place while it has no scans).",
    ], ["Your WS- place appears in the Places list.", "After removing it, it is gone from the list."],
     ["Did your place appear? (yes / no)", "Did you remove it? (yes / no)"]),
    ("7", "Download the result", "3 min", [
        "Open your alert's review again and press <b>Download this result</b>.",
        "Open the downloaded file and look inside.",
    ], ["A file is downloaded (a compressed archive of the result)."], ["File name", "What is inside (one line)"]),
]


def step_card(num, title, mins, do, see, write):
    head = Table([[P(f"STEP {num}", "head"), P(title, "head"), P(mins, "head")]], colWidths=[22 * mm, CW - 22 * mm - 22 * mm, 22 * mm])
    head.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                              ("ALIGN", (2, 0), (2, 0), "RIGHT")]))
    do_cell = [P("<b>Do</b>", "h2")] + [P(f"<b>{i + 1}.</b> {t}", "cell") for i, t in enumerate(do)]
    see_cell = [P("<b>You should see</b>", "h2")] + [P(f"&bull; {t}", "cell") for t in see]
    wr = [P("<b>Write down</b> (on the answer sheet)", "h2")] + [P(f"&bull; {t}", "cell") for t in write]
    body = Table([[do_cell, [see_cell, Spacer(1, 4), wr]]], colWidths=[CW * 0.55, CW * 0.45])
    body.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOX", (0, 0), (-1, -1), 0.6, LINE), ("LINEAFTER", (0, 0), (0, 0), 0.4, LINE), ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#F8FAFC")),
                              ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    return KeepTogether([head, body, Spacer(1, 9)])


def on_page(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(NAVY)
    canvas.rect(0, H - 11 * mm, W, 11 * mm, stroke=0, fill=1)
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 8.5)
    canvas.drawString(M, H - 7.2 * mm, "GeoInt  |  Workshop exercise: From alert to feedback")
    canvas.setFont("Helvetica", 8.5)
    canvas.drawRightString(W - M, H - 7.2 * mm, "Pairs exercise")
    canvas.setFillColor(GREY)
    canvas.setFont("Helvetica", 8)
    canvas.drawString(M, 9 * mm, "Use only the features named on this sheet. Delete the test place you add.")
    canvas.drawRightString(W - M, 9 * mm, f"Page {doc.page}")
    canvas.restoreState()


def build(path):
    doc = BaseDocTemplate(path, pagesize=A4, leftMargin=M, rightMargin=M, topMargin=18 * mm, bottomMargin=16 * mm, title="Workshop exercise: From alert to feedback", author="GeoInt")
    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(M, 16 * mm, CW, H - 34 * mm, id="f", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)], onPage=on_page)])
    st = []

    # ---- page 1
    st += [P("From alert to feedback", "title"), P("A 40-minute exercise for pairs. You will find a change, read it, check it, correct it, ask the assistant about it, and download it.", "sub")]
    st.append(grid([[P("Time", "head"), P("Work in", "head"), P("You need", "head")],
                    [P("About 40 minutes", "cell"), P("Pairs (one screen, one writes, one clicks; swap at step 4)", "cell"), P("Your own login, a browser, the places assigned to you, this sheet", "cell")]], [CW * 0.2, CW * 0.45, CW * 0.35]))
    st += [Spacer(1, 8), P("Your place and your alert", "h1"),
           P("The trainer gives each pair one place. Open <b>that alert</b>, the one with the dates below, even if newer alerts appear.", "body"), Spacer(1, 4)]
    st.append(grid([[P("Group", "head"), P("Place", "head"), P("Open this alert", "head"), P("What to notice", "head")],
                    [P("A", "num"), P("<b>Asaphila</b>", "cell"), P("Before <b>7 Nov 2026</b>, after <b>8 Nov 2026</b>", "cell"), P("The only place here with <b>cloud</b> shapes on the map", "cell")],
                    [P("B", "num"), P("<b>Dingxin Air Base</b>", "cell"), P("Before <b>28 Sep 2026</b>, after <b>12 Nov 2026</b>", "cell"), P("A larger change (notable); a very short trend", "cell")],
                    [P("C", "num"), P("<b>Korla Air Base</b>", "cell"), P("Before <b>7 Nov 2026</b>, after <b>8 Nov 2026</b>", "cell"), P("A notable change; a few points in the trend", "cell")]],
                   [CW * 0.09, CW * 0.24, CW * 0.37, CW * 0.30]))
    st += [Spacer(1, 10), P("The seven steps", "h1")]
    st.append(grid([[P("#", "head"), P("What you do", "head"), P("Time", "head")]] + [[P(n, "num"), P(t, "cell"), P(m, "cell")] for n, t, m, *_ in STEPS], [CW * 0.08, CW * 0.74, CW * 0.18]))
    st += [Spacer(1, 10), box([P("<b>Ground rules</b>", "h2"), P("&bull; Use only what the steps name. &bull; Do not change other people's places or results. &bull; The place you add in step 6 is yours to remove: <b>remove it before you leave</b>. "
                                "&bull; If something looks empty, tell the trainer before you assume it is broken.", "cell")])]

    # ---- page 2
    st += [PageBreak(), P("Know your screen", "h1"), P("The numbers match the steps. This is a drawing to show where things are, not a screenshot: your screen may look slightly different.", "small"), Spacer(1, 6), screen_drawing(), Spacer(1, 8)]
    st.append(grid([[P("#", "head"), P("What it is", "head"), P("Used in step", "head")],
                    [P("1", "num"), P("<b>Account menu</b> (your initials, top right): Administration and Places", "cell"), P("6", "cell")],
                    [P("2", "num"), P("<b>Alert bell</b>: the list of alerts; opening one opens its review", "cell"), P("2, 4, 7", "cell")],
                    [P("3", "num"), P("<b>Tools menu</b>: Measure distance and Measure area", "cell"), P("1", "cell")],
                    [P("4", "num"), P("<b>Mosaic timeline</b> (left bar): satellite pictures of your place over time", "cell"), P("1", "cell")],
                    [P("5", "num"), P("<b>Layers</b> (left bar): switch what is drawn on the map on and off, and the layer opacity", "cell"), P("2", "cell")],
                    [P("6", "num"), P("<b>Trend analysis</b> (left bar): changes over time for a place", "cell"), P("3", "cell")],
                    [P("7", "num"), P("<b>Ask</b> button (bottom right): the assistant you can ask questions", "cell"), P("5", "cell")]], [CW * 0.08, CW * 0.76, CW * 0.16]))

    # ---- pages 3-5
    st += [PageBreak(), P("Step by step", "h1")]
    for s in STEPS[:3]:
        st.append(step_card(*s))
    st += [P("Read the review", "h1"), P("An opened alert looks like this. <b>1</b> the three buttons, <b>2</b> the layers and their tags, <b>3</b> the before/after slider, <b>4</b> the red outlines (changed areas) and, if there was cloud, blue shapes.", "small"),
           Spacer(1, 5), review_drawing(), PageBreak()]
    for s in STEPS[3:]:
        st.append(step_card(*s))

    # ---- page 6: the participant answer sheet
    def field(label, n=1):
        return [[P(f"<b>{label}</b>", "cell"), ""] for _ in range(n)]
    rows = [[P("Step", "head"), P("Question", "head"), P("Your answer", "head")]]
    items = [("1", "The two dates you compared"), ("1", "The area you measured"), ("2", "Number of changed areas, and total area changed"), ("2", "Percent changed"), ("2", "Cloud before % / cloud after %"),
             ("2", "Asaphila only: what the cloud shapes cover"), ("3", "How many points on the trend chart?"), ("3", "Is the latest change unusual? Why?"), ("4", "Button used, and what you changed"),
             ("5", "Do the assistant and the review agree? What differs?"), ("6", "Place appeared? Removed?"), ("7", "Downloaded file name, and what is inside")]
    for step, q in items:
        rows.append([P(step, "num"), P(q, "cell"), ""])
    t = grid(rows, [CW * 0.08, CW * 0.47, CW * 0.45], zebra=False)
    t.setStyle(TableStyle([("TOPPADDING", (0, 1), (-1, -1), 11), ("BOTTOMPADDING", (0, 1), (-1, -1), 11)]))
    st += [PageBreak(), P("Answer sheet", "h1"),
           grid([[P("Names", "head"), P("Group / place", "head"), P("Time finished", "head")], ["", "", ""]], [CW * 0.4, CW * 0.35, CW * 0.25], zebra=False), Spacer(1, 8), t]

    # ---- page 7+: trainer key
    key = grid([[P("Step / value", "head"), P("Asaphila (A)", "head"), P("Dingxin Air Base (B)", "head"), P("Korla Air Base (C)", "head")],
                [P("Alert to open", "cellb"), P("before 7 Nov, after 8 Nov", "cell"), P("before 28 Sep, after 12 Nov", "cell"), P("before 7 Nov, after 8 Nov", "cell")],
                [P("Changed areas", "cellb"), P("166", "cell"), P("215", "cell"), P("282", "cell")],
                [P("Area changed", "cellb"), P("206,563 m<super>2</super> (about 0.21 km<super>2</super>)", "cell"), P("1,352,690 m<super>2</super> (about 1.35 km<super>2</super>)", "cell"), P("988,721 m<super>2</super> (about 0.99 km<super>2</super>)", "cell")],
                [P("Percent changed", "cellb"), P("0.10 %", "cell"), P("2.79 %", "cell"), P("1.85 %", "cell")],
                [P("Severity of the alert", "cellb"), P("minor", "cell"), P("notable", "cell"), P("notable", "cell")],
                [P("Cloud before / after", "cellb"), P("8.6 % / 8.5 % (cloud shapes drawn)", "cell"), P("0 % / 0 % (no shapes)", "cell"), P("0 % / 0 % (no shapes)", "cell")],
                [P("Trend chart", "cellb"), P("44 comparisons, Dec 2019 to 10 Nov 2026", "cell"), P("3 comparisons (very short)", "cell"), P("5 comparisons, 17 Oct to 8 Nov", "cell")],
                [P("Assistant (step 5)", "cellb"), P("Should give about the figures above", "cell"), P("Same", "cell"), P("Same", "cell")]],
               [CW * 0.2, CW * 0.27, CW * 0.27, CW * 0.26])
    st += [PageBreak(), box([P("<b>TRAINER ONLY</b>: do not hand out this page.", "cell")], bg=colors.HexColor("#FEF2F2"), border=RED, pad=4), Spacer(1, 6), P("Trainer key and checklist", "h1"),
           P("Expected values come from the production backup of <b>16 Nov 2026, 21:30</b>. Alerts created after that are not included; the three alerts above stay in each place's list, so pairs can still open them.", "small"), Spacer(1, 6), key, Spacer(1, 10),
           P("Before the session", "h2"),
           P("&bull; <b>Assign the three places to every participant.</b> A User sees only the places granted to them: without this the map is empty (on 16 Nov only 28 of 51 Users had any place).<br/>"
             "&bull; <b>Do one full dry run with a test User account</b>, especially step 4 (feedback has not been submitted in production before) and step 6 (add and remove a place). "
             "Confirm the exact menu names for Administration > Places and the Add and Remove buttons.<br/>"
             "&bull; Try the assistant question once for each place.<br/>"
             "&bull; Split the room: about 4 pairs on Asaphila, 3 on Dingxin Air Base, 3 on Korla Air Base.", "cell"),
           Spacer(1, 6), P("During", "h2"),
           P("&bull; A place that is empty or an alert that is missing is almost always a missing place assignment.<br/>"
             "&bull; Cloud shapes exist only on Asaphila's 2 to 8 Nov results. For Dingxin and Korla 0 % cloud and no shapes is the right answer.<br/>"
             "&bull; Remind everyone to remove their <b>WS-</b> place: a place left in production would be picked up by the next daily scan.", "cell"),
           Spacer(1, 6), P("Closing the loop (last 10 minutes)", "h2"),
           P("Open <b>Administration &gt; Corrections</b> as an administrator and <b>approve</b> a few of the feedback entries pairs submitted. Ask those pairs to reload their alert's review: "
             "the approved outlines now replace the model's, shown as <i>Primary feedback</i>. This is the feedback loop end to end.", "cell"),
           Spacer(1, 6), P("Not used today (not in production yet)", "h2"),
           P("Processing menu, Draw a polygon, Upload GeoJSON, temporary comparisons, History of this session, nearby-day choice and the all-scans Scan history page. Do not mention them as available.", "cell")]
    doc.build(st)


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "Processing_Workshop_Exercise.pdf")
