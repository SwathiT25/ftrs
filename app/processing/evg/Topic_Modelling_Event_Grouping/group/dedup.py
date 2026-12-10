"""Near-duplicate (syndicated copy) detection: MinHash LSH on word 5-shingles. Copies count as mentions, not as unique sources."""
import re
from datasketch import MinHash, MinHashLSH


def _shingles(text, k=5, limit=3000):
    w = re.findall(r"\w+", (text or "").lower()[:limit])
    return {" ".join(w[i:i + k]) for i in range(max(1, len(w) - k + 1))} if len(w) >= k else set(w)


def near_duplicate_groups(texts, threshold=0.8, num_perm=128):
    """-> list of group ids (int, = smallest member index of the group); items that are near-copies share an id."""
    n = len(texts)
    lsh = MinHashLSH(threshold=threshold, num_perm=num_perm)
    mh = []
    for i, t in enumerate(texts):
        m = MinHash(num_perm=num_perm)
        for s in _shingles(t):
            m.update(s.encode("utf8"))
        mh.append(m); lsh.insert(i, m)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    for i in range(n):
        for j in lsh.query(mh[i]):
            if j != i:
                a, b = find(i), find(j)
                if a != b:
                    parent[max(a, b)] = min(a, b)
    return [find(i) for i in range(n)]
