import json, re

def norm(s):
    return re.sub(r"[\s\-_]+", " ", s.lower()).strip()

class Matcher:
    """Whole-word / whole-phrase match. Hyphens, underscores and spaces are equivalent."""
    def __init__(self, data):
        """data: {group: [keyword, ...]} - see dscrape.common.load_keyword_groups()."""
        self.items, seen = [], set()
        for group, kws in data.items():
            for kw in kws:
                k = norm(kw)
                if not k or (group, k) in seen:
                    continue
                seen.add((group, k))
                self.items.append((group, k, re.compile(r"(?<!\w)" + re.escape(k) + r"(?!\w)")))

    def match(self, text):
        t = norm(text)
        hits = {}
        for group, k, pat in self.items:
            if pat.search(t):
                hits.setdefault(group, []).append(k)
        return hits
