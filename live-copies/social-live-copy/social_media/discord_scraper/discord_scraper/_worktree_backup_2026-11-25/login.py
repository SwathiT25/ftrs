#!/usr/bin/env python3
"""One-time: opens a visible browser with a persistent profile. Log in to Discord (2FA/captcha by hand), then press Enter."""
import asyncio
from playwright.async_api import async_playwright
from social_media.discord_scraper.discord_scraper.dscrape.common import load_config, ROOT

async def main():
    cfg = load_config()
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(str(ROOT / cfg["profile_dir"]), headless=False,
                                                         viewport={"width": 1600, "height": 1000})
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("https://discord.com/login")
        await asyncio.to_thread(input, "Log in in the browser window, then press Enter here... ")
        await ctx.close()
    print("Session saved to", cfg["profile_dir"])

asyncio.run(main())
