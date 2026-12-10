import asyncio
from tieba_scraper.gateway import Gateway


async def main():
    async with Gateway(rps=1.0, concurrency=1) as gw:
        res = await gw.call("search_global", "\u539f\u795e", 1, rn=20)
        print("err:", res.err, "| hits:", len(res), "| has_more:", res.has_more)
        for o in list(res)[:3]:
            print(o.tid, o.pid, o.title, "| agree:", o.agree,
                  "| replies:", o.post_num, "| time:", o.create_time,
                  "| is_comment:", o.is_comment)
        print(gw.stats)


asyncio.run(main())
