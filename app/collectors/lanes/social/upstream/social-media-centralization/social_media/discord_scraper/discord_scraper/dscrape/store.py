import hashlib, re, sqlite3, time

class Store:
    """Persistent dedup: by message id, and by normalised content hash (crossposts / copy-pastes)."""
    def __init__(self, path, min_len=40):
        self.min_len = min_len
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS seen(mid TEXT PRIMARY KEY, ts REAL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS hashes(h TEXT PRIMARY KEY, mid TEXT, ts REAL)")
        self.db.commit()

    def check(self, mid, text):
        """Returns (is_new, reason). Marks the message as seen either way."""
        now = time.time()
        if self.db.execute("SELECT 1 FROM seen WHERE mid=?", (mid,)).fetchone():
            return False, "duplicate_message_id"
        self.db.execute("INSERT INTO seen VALUES(?,?)", (mid, now))
        reason = None
        norm = re.sub(r"\W+", " ", text.lower()).strip()
        if len(norm) >= self.min_len:
            h = hashlib.sha1(norm.encode()).hexdigest()
            if self.db.execute("SELECT 1 FROM hashes WHERE h=?", (h,)).fetchone():
                reason = "duplicate_content"
            else:
                self.db.execute("INSERT INTO hashes VALUES(?,?,?)", (h, mid, now))
        self.db.commit()
        return reason is None, reason

    def prune(self, days):
        cut = time.time() - days * 86400
        self.db.execute("DELETE FROM seen WHERE ts<?", (cut,))
        self.db.execute("DELETE FROM hashes WHERE ts<?", (cut,))
        self.db.commit()
