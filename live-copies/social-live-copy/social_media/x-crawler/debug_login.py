import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        ctx = await b.new_context(
            storage_state="config/storage_state.json",
            viewport={"width": 1280, "height": 1000},
            locale="en-US",
        )
        page = await ctx.new_page()
        await page.goto("https://x.com/home", wait_until="domcontentloaded")
        await page.wait_for_timeout(8000)
        print("URL:  ", page.url)
        print("TITLE:", await page.title())
        await page.screenshot(path="debug.png", full_page=True)
        await b.close()

asyncio.run(main())