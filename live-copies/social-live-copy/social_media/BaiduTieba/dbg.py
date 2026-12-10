import asyncio, time, aiotieba

async def main():
    async with aiotieba.Client() as c:
        for q in ["india navy", "印度海军", "巴基斯坦"]:
            res = await c.search_global(q)
            print(q, "| err:", getattr(res, "err", None), "| n:", len(res),
                  "| has_more:", getattr(res, "has_more", None))
            for o in list(res)[:3]:
                age = round((time.time() - o.create_time) / 3600, 1) if o.create_time else None
                print("  tid", o.tid, "pid", o.pid, "is_comment", getattr(o, "is_comment", None),
                      "age_h", age, "|", str(getattr(o, "title", ""))[:30])

asyncio.run(main())