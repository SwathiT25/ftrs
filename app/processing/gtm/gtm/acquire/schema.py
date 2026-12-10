"""Column schemas for GDELT 2.0 export / mentions / gkg files.

The raw files are header-less, tab-delimited (despite the .CSV extension).
Field order below is transcribed from:
  - GDELT-Event_Codebook-V2.0.pdf            (Event table 61 cols, Mentions 16)
  - GDELT-Global_Knowledge_Graph_Codebook-V2.1.pdf  (GKG 27 cols)

Run `uv run python gdelt_schema.py` to validate these against real data files.
"""

# --- Event table (export.CSV) : 61 fields -------------------------------------
# Codebook groups: EventID/date (5), Actor1 (10), Actor2 (10),
# Event action (10), geography 3x8 (24), data management (2).
_ACTOR_FIELDS = [
    "Code", "Name", "CountryCode", "KnownGroupCode", "EthnicCode",
    "Religion1Code", "Religion2Code", "Type1Code", "Type2Code", "Type3Code",
]
_GEO_FIELDS = [
    "Type", "Fullname", "CountryCode", "ADM1Code", "ADM2Code",
    "Lat", "Long", "FeatureID",
]

EXPORT_COLUMNS = (
    ["GlobalEventID", "Day", "MonthYear", "Year", "FractionDate"]
    + [f"Actor1{f}" for f in _ACTOR_FIELDS]
    + [f"Actor2{f}" for f in _ACTOR_FIELDS]
    + ["IsRootEvent", "EventCode", "EventBaseCode", "EventRootCode", "QuadClass",
       "GoldsteinScale", "NumMentions", "NumSources", "NumArticles", "AvgTone"]
    + [f"Actor1Geo_{f}" for f in _GEO_FIELDS]
    + [f"Actor2Geo_{f}" for f in _GEO_FIELDS]
    + [f"ActionGeo_{f}" for f in _GEO_FIELDS]
    + ["DATEADDED", "SOURCEURL"]
)

# --- Mentions table (mentions.CSV) : 16 fields --------------------------------
MENTIONS_COLUMNS = [
    "GlobalEventID", "EventTimeDate", "MentionTimeDate", "MentionType",
    "MentionSourceName", "MentionIdentifier", "SentenceID",
    "Actor1CharOffset", "Actor2CharOffset", "ActionCharOffset",
    "InRawText", "Confidence", "MentionDocLen", "MentionDocTone",
    "MentionDocTranslationInfo", "Extras",
]

# --- GKG table (gkg.csv) : 27 fields ------------------------------------------
# NOTE: field order changed substantially between GKG 2.0 and 2.1; this is 2.1.
GKG_COLUMNS = [
    "GKGRECORDID", "V2_1DATE", "V2SOURCECOLLECTIONIDENTIFIER",
    "V2SOURCECOMMONNAME", "V2DOCUMENTIDENTIFIER",
    "V1COUNTS", "V2_1COUNTS",
    "V1THEMES", "V2ENHANCEDTHEMES",
    "V1LOCATIONS", "V2ENHANCEDLOCATIONS",
    "V1PERSONS", "V2ENHANCEDPERSONS",
    "V1ORGANIZATIONS", "V2ENHANCEDORGANIZATIONS",
    "V1_5TONE", "V2_1ENHANCEDDATES", "V2GCAM",
    "V2_1SHARINGIMAGE", "V2_1RELATEDIMAGES",
    "V2_1SOCIALIMAGEEMBEDS", "V2_1SOCIALVIDEOEMBEDS",
    "V2_1QUOTATIONS", "V2_1ALLNAMES", "V2_1AMOUNTS",
    "V2_1TRANSLATIONINFO", "V2EXTRASXML",
]

SCHEMAS = {
    "export": EXPORT_COLUMNS,
    "mentions": MENTIONS_COLUMNS,
    "gkg": GKG_COLUMNS,
}


def _validate():
    """Structural checks that each declared name lands on the right column."""
    import glob
    import re
    from pathlib import Path

    root = Path(__file__).parent
    ok = True

    checks = {
        # (column name, predicate, human description)
        "export": [
            ("GlobalEventID", lambda v: v.isdigit(), "all digits"),
            ("Day", lambda v: re.fullmatch(r"\d{8}", v), "YYYYMMDD"),
            ("MonthYear", lambda v: re.fullmatch(r"\d{6}", v), "YYYYMM"),
            ("Year", lambda v: re.fullmatch(r"\d{4}", v), "YYYY"),
            ("FractionDate", lambda v: re.fullmatch(r"\d{4}\.\d+", v), "YYYY.FFFF"),
            ("QuadClass", lambda v: v in {"1", "2", "3", "4"}, "1-4"),
            ("GoldsteinScale", lambda v: -10.0 <= float(v) <= 10.0, "-10..+10"),
            ("AvgTone", lambda v: -100.0 <= float(v) <= 100.0, "-100..+100"),
            ("ActionGeo_Type", lambda v: v in {"", "0", "1", "2", "3", "4", "5"}, "0-5"),
            ("ActionGeo_Lat", lambda v: v == "" or -90 <= float(v) <= 90, "lat range"),
            ("ActionGeo_Long", lambda v: v == "" or -180 <= float(v) <= 180, "long range"),
            ("DATEADDED", lambda v: re.fullmatch(r"\d{14}", v), "YYYYMMDDHHMMSS"),
            ("SOURCEURL", lambda v: v == "" or v.startswith("http"), "url/blank"),
        ],
        "mentions": [
            ("GlobalEventID", lambda v: v.isdigit(), "all digits"),
            ("EventTimeDate", lambda v: re.fullmatch(r"\d{14}", v), "YYYYMMDDHHMMSS"),
            ("MentionTimeDate", lambda v: re.fullmatch(r"\d{14}", v), "YYYYMMDDHHMMSS"),
            ("MentionType", lambda v: v in {"1", "2", "3", "4", "5", "6"}, "1-6"),
            ("SentenceID", lambda v: v.isdigit(), "all digits"),
            ("InRawText", lambda v: v in {"0", "1"}, "0/1"),
            ("Confidence", lambda v: 0 <= int(v) <= 100, "0-100 pct"),
            ("MentionDocLen", lambda v: v.isdigit(), "all digits"),
            ("MentionDocTone", lambda v: -100.0 <= float(v) <= 100.0, "-100..+100"),
        ],
        "gkg": [
            ("GKGRECORDID", lambda v: re.fullmatch(r"\d{14}-T?\d+", v), "ts-N / ts-TN"),
            ("V2_1DATE", lambda v: re.fullmatch(r"\d{14}", v), "YYYYMMDDHHMMSS"),
            ("V2SOURCECOLLECTIONIDENTIFIER",
             lambda v: v in {"1", "2", "3", "4", "5", "6"}, "1-6"),
            ("V1_5TONE", lambda v: len(v.split(",")) == 7, "7 comma floats"),
            ("V2GCAM", lambda v: v == "" or v.startswith("wc:"), "starts wc:"),
        ],
    }

    for ftype, cols in SCHEMAS.items():
        files = sorted(glob.glob(str(root / "data" / ftype / "*.csv")))
        if not files:
            print(f"{ftype}: NO FILES YET, skipped")
            continue
        sample = files[0]
        all_rows = [
            ln.rstrip("\n").split("\t")
            for ln in Path(sample).read_text(errors="replace").splitlines()
            if ln.strip()
        ]
        widths = {len(r) for r in all_rows}
        if widths != {len(cols)}:
            print(f"{ftype}: FAIL width, expected {len(cols)}, saw {sorted(widths)}")
            ok = False
            continue

        # Line 1 is the header download_gdelt.py prepends. Check it *is* the schema, then
        # exclude it -- feeding it to the value predicates below reports one bogus violation
        # per column (e.g. "V1_5TONE" failing "7 comma floats").
        header, rows = all_rows[0], all_rows[1:]
        if header != cols:
            diff = [(i, h, c) for i, (h, c) in enumerate(zip(header, cols), 1) if h != c]
            print(f"{ftype}: FAIL header does not match SCHEMAS, {len(diff)} differing: {diff[:5]}")
            ok = False
            continue

        print(f"{ftype}: {len(cols)} cols x {len(rows)} data rows OK "
              f"(+ verified header)  ({Path(sample).name})")

        for colname, pred, desc in checks[ftype]:
            idx = cols.index(colname)
            bad = 0
            for r in rows:
                v = r[idx].strip()
                if v == "" and colname not in {"SOURCEURL", "ActionGeo_Type",
                                              "ActionGeo_Lat", "ActionGeo_Long",
                                              "V2GCAM", "AvgTone"}:
                    continue
                try:
                    if not pred(v):
                        bad += 1
                except Exception:
                    bad += 1
            status = "OK " if bad == 0 else "FAIL"
            if bad:
                ok = False
            print(f"    [{status}] col {idx + 1:>2} {colname:<30} {desc}"
                  + (f"  ({bad} violations)" if bad else ""))

    print("\nALL SCHEMA CHECKS PASSED" if ok else "\nSCHEMA MISMATCH — see FAIL above")
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if _validate() else 1)
