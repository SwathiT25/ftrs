"""Discord: central_run around scrape.run_once_sync (real run_once, stubbed playwright) and bot_collect.main."""
import sys, os, asyncio, tempfile, logging
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
from unittest.mock import MagicMock
sys.modules.setdefault("playwright", MagicMock()); sys.modules.setdefault("playwright.async_api", MagicMock())
D = SM_ROOT / "discord_scraper" / "discord_scraper"
sys.path.insert(0, str(D))
import scrape
from dscrape.common import load_keyword_groups, load_config
from dscrape.matcher import Matcher

check('scrape.py: @central_run("discord", "discord_scraper"', source_has(D / "scrape.py", '@central_run("discord", "discord_scraper"'))
check('bot_collect.py: @central_run("discord", "discord_bot_collector"', source_has(D / "bot_collect.py", '@central_run("discord", "discord_bot_collector"'))
conn = db(); ids = []
S = {"boom": False}


class FakeCtx:
    pages = []
    async def new_page(self): return MagicMock(goto=MagicMock(side_effect=lambda *a, **k: asyncio.sleep(0)),
                                               wait_for_selector=MagicMock(side_effect=lambda *a, **k: asyncio.sleep(0)))

class FakePW:
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

async def fake_launch(p, cfg): return FakeCtx()
async def fake_guilds(page): return {"624955124824932372": "Little Think Tank", "257838262943481857": "Forum Gotterfunken"}
async def fake_close(ctx): pass

async def fake_scrape_guild(page, net, gid, gname, cutoff, cfg, matcher, store, records, stats):
    if S["boom"]:
        raise RuntimeError("guild exploded")
    stats["messages_seen"] += 10; stats["records"] += 3; stats["duplicate_message_id"] += 2; stats["duplicate_content"] += 1
    records.extend([{}] * 3)
    scrape.log.warning("[%s] soft problem in channel", gname)

class FakeNet:
    def handle(self, *a): pass
    async def drain(self): pass

scrape.async_playwright = lambda: FakePW()
scrape.launch, scrape.discover_guilds, scrape.safe_close = fake_launch, fake_guilds, fake_close
scrape.scrape_guild, scrape.Net = fake_scrape_guild, FakeNet
scrape.write_output = lambda out, records, meta: "run_file.json"
cfg = load_config(); cfg.update(window_hours=1, matched_only=True, delay_seconds=[0, 0])
matcher = Matcher(load_keyword_groups())
store = MagicMock()

def go():
    t0 = now_minus(3)
    try:
        scrape.run_once_sync(cfg, matcher, store, None); exc = None
    except BaseException as e:   # noqa
        exc = e
    row = newest_run(conn, "discord", t0)
    if row: ids.append(str(row[0]))
    return exc, row

exc, row = go()
check(f"success: exc={exc} row={row[1:8] if row else None}", exc is None and row and row[1] == "SUCCESS")
check("counters: servers loaded=9? processed=2 (see below)", row[3] == 2 and row[4] == 20 and row[5] == 6 and row[6] == 6, str(row))
print("NOTE targets_loaded =", row[2], "(= servers from monitor_targets that the fake account has joined: 2 of", len(scrape.load_known_servers() or []), ")")
ents = entries_for(conn, row[0])
check("WARNING from the scraper's logger reached platform_log_entries", any(l == "WARNING" and "soft problem" in m for l, m in ents), str(ents[:6]))
check("INFO 'run start' reached platform_log_entries", any(l == "INFO" and "run start" in m for l, m in ents))
check("'requested server(s) not joined' WARNING (servers in DB the account lacks) present",
      any(l == "WARNING" and "not joined" in m for l, m in ents))

S["boom"] = True       # run_once swallows per-server failures -> counted as errors
exc, row = go()
check(f"per-server failure -> errors counted, run not SUCCESS ({row[1] if row else None}, errors={row[7] if row else None})",
      row and row[7] >= 1 and row[1] in ("PARTIAL", "FAILED"), str(row))
S["boom"] = False

async def die(*a, **k): raise SystemExit("Not logged in (or Discord blocked headless).")
scrape.launch = lambda *a, **k: die()
exc, row = go()
check("crash (SystemExit 'Not logged in') propagates unchanged", isinstance(exc, SystemExit) and "Not logged in" in str(exc))
check("crash: run FAILED", row and row[1] == "FAILED", str(row))
txt = monthly_file_text("discord_scraper", "discord")
check("monthly file discord_scraper/logs/discord_YYYY-MM.log under temp root", "soft problem" in txt)
cur = conn.cursor(); cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", (ids,))
check("platform column = discord", [r[0] for r in cur.fetchall()] == ["discord"])

# ---- bot_collect: stub discord.py and run main() end to end
import types, importlib
dm = types.ModuleType("discord")
class _Intents:
    @staticmethod
    def default(): return types.SimpleNamespace(message_content=False, guilds=False)
dm.Intents = _Intents; dm.TextChannel = type("TextChannel", (), {}); dm.ForumChannel = type("ForumChannel", (), {})
dm.Forbidden = type("Forbidden", (Exception,), {})
class _Client:
    def __init__(self, intents=None): self.guilds = []; self.handlers = {}
    def event(self, fn): self.handlers[fn.__name__] = fn; return fn
    def run(self, token, log_handler=None):
        asyncio.run(self._go())
    async def _go(self): await self.handlers["on_ready"]()
    async def close(self): pass
dm.Client = _Client
sys.modules["discord"] = dm
os.environ["DISCORD_BOT_TOKEN"] = "x"
import bot_collect
bot_collect.ROOT = Path(tempfile.mkdtemp(prefix="dsc_bot_"))
(bot_collect.ROOT / "data").mkdir()
bot_collect.write_output = lambda *a, **k: "bot_run.json"
async def fake_collect(client, cfg, matcher, store):
    bot_collect.log.warning("bot soft warning")
    bot_collect.report_run(targets_processed=4, items_processed=30, items_saved=5, duplicates=2)
orig_collect = bot_collect.collect
bot_collect.collect = fake_collect
sys.argv = ["bot_collect.py"]
t0 = now_minus(3)
bot_collect.main()
row = [r for r in runs_for(conn, "discord", t0) if r[8] == "discord_bot_collector"][-1]; ids.append(str(row[0]))
check(f"bot_collect.main: run SUCCESS with counters {row[1:8]}", row[1] == "SUCCESS" and row[3] == 4 and row[4] == 30 and row[5] == 5 and row[6] == 2)
check("bot_collect: warning reached the central log", any(l == "WARNING" and "bot soft warning" in m for l, m in entries_for(conn, row[0])))
async def explode(*a, **k): raise ValueError("bot crashed")
bot_collect.collect = explode
t0 = now_minus(3)
try:
    bot_collect.main(); exc = None
except BaseException as e:   # noqa
    exc = e
rows = [r for r in runs_for(conn, "discord", t0) if r[8] == "discord_bot_collector"]
ids.append(str(rows[-1][0]))
# the exception is raised inside discord's event loop here (stub client), so it propagates through run()
check("bot_collect crash propagates and run is FAILED", isinstance(exc, ValueError) and rows[-1][1] == "FAILED", f"{exc!r} {rows[-1]}")
cleanup(conn, ids)
finish()
