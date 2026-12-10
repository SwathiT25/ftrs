"""Worker logic tested with a fake database connection and a fake model (no DB, no torch)."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from ner_pipeline import config as C
from ner_pipeline.extract import should_wait_for_translation
from ner_pipeline.worker import Worker


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, q, params=None):
        self.conn.executed.append((q, params))

    def fetchall(self):
        return self.conn.rows


class FakeConn:
    closed = False

    def __init__(self, rows):
        self.rows, self.executed, self.commits, self.rollbacks = rows, [], 0, 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def updates(self):
        return [(q, p) for q, p in self.executed if q.startswith("UPDATE")]


class FakeModel:
    """Finds the word 'Delhi' and nothing else."""
    def extract(self, sources):
        out = []
        for s in sources:
            i = s.find("Delhi")
            out.append([{"start": i, "end": i + 5, "entity_group": "geographic_location", "score": 0.9}] if i >= 0 else [])
        return out


MIXED = "भारत भारत भारत Delhi"   # labelled 'en' but mostly Devanagari
ROWS = [
    (1, "en", "Delhi news", None, False),              # English -> processed now, original text
    (2, "hi", "xxx", "Delhi translated", False),        # translated -> uses the translation
    (3, "en", MIXED, None, False),                      # mixed 'en', translation not there yet -> wait
    (4, "en", MIXED, None, True),                       # same, but grace period over -> original text
]


def make(rows=ROWS):
    w = Worker(C.Settings(grace_minutes=60, fetch_rows=10), FakeModel())
    w.conn = FakeConn(rows)
    return w, C.BY_NAME["twitter_posts"]


def test_should_wait_for_translation():
    assert should_wait_for_translation("en", MIXED, None)
    assert not should_wait_for_translation("en", MIXED, "India India")      # translation arrived
    assert not should_wait_for_translation("en", "plain English", None)
    assert not should_wait_for_translation("hi", MIXED, None)               # non-English handled by SQL


def test_writes_ready_rows_and_defers_the_waiting_one():
    w, t = make()
    assert w.process_batch(t) == 4
    ups = w.conn.updates()
    assert sorted(p[1] for _, p in ups) == [1, 2, 4]            # row 3 is NOT written
    assert all(q.endswith("AND entities IS NULL") for q, _ in ups)   # never overwrites existing entities
    payload = {p[1]: p[0].adapted for _, p in ups}
    assert payload[1]["entities"][0]["entity"] == "delhi"
    assert payload[2]["entities"][0]["entity"] == "delhi"       # from the translated text
    assert w.conn.commits == 1
    assert "3" in w.deferred["twitter_posts"]                   # picked up again after DEFER_SECONDS


def test_deferred_row_is_excluded_from_next_fetch_so_it_cannot_block_others():
    w, t = make()
    w.process_batch(t)
    w.conn.executed.clear()
    w.process_batch(t)
    select_params = w.conn.executed[0][1]
    assert select_params["skip"] == ["3"]


def test_dry_run_writes_nothing():
    w, t = make()
    w.process_batch(t, dry_run=True)
    assert w.conn.updates() == [] and w.conn.commits == 0 and w.conn.rollbacks == 1


def test_model_crash_on_one_row_does_not_lose_the_others():
    class Crashy(FakeModel):
        def extract(self, sources):
            if len(sources) > 1 or "Delhi translated" in sources[0]:
                raise RuntimeError("boom")
            return super().extract(sources)
    w, t = make()
    w.model = Crashy()
    w.process_batch(t)
    ids = sorted(p[1] for _, p in w.conn.updates())
    assert 2 not in ids and 1 in ids and 4 in ids               # row 2 crashed, others written
    assert "2" in w.bad["twitter_posts"]


def test_empty_result_still_marks_row_as_done():
    w, t = make([(9, "en", "nothing to see", None, False)])
    w.process_batch(t)
    (q, p), = w.conn.updates()
    assert p[0].adapted == {"entities": []}                     # {"entities": []} so it is not retried forever


def test_select_has_age_column_and_audit_sql():
    t = C.BY_NAME["twitter_posts"]
    assert "make_interval(mins => %(grace)s))," not in C.build_select(t)  # sanity: column list ends cleanly
    assert C.build_select(t).split("\n")[0].count(",") >= 4
    a = C.build_audit(t)
    assert "%(older)s" in a and "entities IS NULL" in a and '"scraped_at" >= %(since)s' in a
