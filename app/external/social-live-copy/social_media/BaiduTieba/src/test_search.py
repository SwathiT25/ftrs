import asyncio
import os

import aiotieba

FORUM = "\u539f\u795e"
KEYWORD = "\u539f\u795e"


async def attempt(label, client, **kw):
    try:
        res = await client.search_exact(FORUM, KEYWORD, 1, rn=20, **kw)
        print(f"{label}: err={res.err!r} hits={len(res)}")
        for o in list(res)[:2]:
            print("   ", o.tid, o.pid, o.title, getattr(o, "create_time", None))
    except Exception as e:
        print(f"{label}: EXC {type(e).__name__}: {e}")


async def main():
    async with aiotieba.Client() as c:
        await attempt("anon, only_thread=True ", c, only_thread=True)
        await attempt("anon, only_thread=False", c, only_thread=False)
    bduss = os.environ.get("TIEBA_BDUSS", "")
    if bduss:
        async with aiotieba.Client(BDUSS=bduss) as c:
            await attempt("login, only_thread=True ", c, only_thread=True)
            await attempt("login, only_thread=False", c, only_thread=False)
    else:
        print("TIEBA_BDUSS not set, skipping logged-in tests")


asyncio.run(main())
