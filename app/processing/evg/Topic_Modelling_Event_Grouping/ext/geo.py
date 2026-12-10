"""Location candidate finder: GeoNames countries + admin1 + larger cities (pop >= 150k), matched on capitalised n-grams in the item text.
Used (with GLiNER location spans) to propose location mentions that the actor->location linker scores."""
import re, csv, pathlib, sys, functools
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

G = config.EXT / "geonames"
ALIASES = {"us": "United States", "u.s.": "United States", "usa": "United States", "uk": "United Kingdom", "u.k.": "United Kingdom", "uae": "United Arab Emirates", "eu": "European Union", "un": None}
_STOP = {"said", "may", "march", "mobile", "reading", "turkey", "jordan", "chad", "nice", "wellington", "washington"}   # ambiguous with common words/names handled by capitalisation + not stoplisted below
_AMBIG_LOWER = {"nice", "reading", "mobile", "said", "may", "march", "chad", "wellington"}


@functools.lru_cache(1)
def gazetteer():
    names = {}                                   # lowercase name -> kind
    for line in open(G / "countryInfo.txt", encoding="utf8"):
        if line.startswith("#") or not line.strip():
            continue
        p = line.rstrip("\n").split("\t")
        if len(p) > 4 and p[4]:
            names[p[4].lower()] = "country"
    for k, v in ALIASES.items():
        if v:
            names[k] = "country"
    for line in open(G / "admin1CodesASCII.txt", encoding="utf8"):
        p = line.rstrip("\n").split("\t")
        if len(p) >= 3:
            for n in {p[1], p[2]}:
                if len(n) > 3 and n.lower() not in names:
                    names[n.lower()] = "admin1"
    for line in open(G / "cities15000.txt", encoding="utf8"):
        p = line.split("\t")
        try:
            pop = int(p[14])
        except (ValueError, IndexError):
            continue
        if pop >= 150000:
            for n in {p[1], p[2]}:
                if len(n) > 3 and n.lower() not in names:
                    names[n.lower()] = "city"
    return names


_TOK = re.compile(r"U\.S\.|U\.K\.|[A-Za-zÀ-ɏ][\w'’-]*")


def find_locations(text, max_n=4):
    """-> [(char_start, char_end, surface, kind)] capitalised n-gram matches (longest match wins)"""
    names = gazetteer()
    toks = [(m.group(), m.start(), m.end()) for m in _TOK.finditer(text)]
    out, i = [], 0
    while i < len(toks):
        hit = None
        for n in range(min(max_n, len(toks) - i), 0, -1):
            seg = toks[i:i + n]
            surf = text[seg[0][1]:seg[-1][2]]
            if "\n" in surf or not (surf[0].isupper() or surf.lower() in ALIASES and surf.isupper()):
                continue
            k = names.get(surf.lower())
            if k and not (surf.lower() in _AMBIG_LOWER and n == 1 and not surf.isupper()):
                hit = (seg[0][1], seg[-1][2], surf, k); i += n; break
        if hit:
            out.append(hit)
        else:
            i += 1
    return out
