import asyncio, os, glob
from playwright.async_api import async_playwright

EXE = glob.glob(os.path.expanduser('~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome'))[0]
SHOT = "/home/erik/workspace/ynh2844"

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=EXE, args=["--no-sandbox", "--host-resolver-rules=MAP dev.ynh.test 10.76.173.230"])
        ctx = await browser.new_context(ignore_https_errors=True, viewport={"width": 1400, "height": 900}, storage_state="/tmp/ynh_state.json")
        page = await ctx.new_page()
        pending = []
        page.on("requestfinished", lambda r: pending.remove(r.url) if r.url in pending else None)
        import time
        t0 = time.time()
        try:
            await page.goto("https://dev.ynh.test/yunohost/admin", wait_until="domcontentloaded", timeout=90000)
            print("page dom loaded at %.1fs" % (time.time()-t0))
        except Exception as e:
            print("goto:", type(e).__name__)
        for wait in (10, 20, 40):
            await page.wait_for_timeout(0 if wait == 10 else (wait - 10 if wait == 20 else 20000))
            await page.screenshot(path=f"{SHOT}/HANG_{wait}s.png")
            try:
                body = (await page.inner_text("body", timeout=2000)).strip().replace("\n", " | ")[:250]
            except Exception:
                body = "<unreadable>"
            print(f"[{wait}s] url={page.url} body: {body}", flush=True)
        # pending XHR list
        reqs = await page.evaluate("() => performance.getEntriesByType('resource').filter(e => e.responseEnd === 0).map(e => e.name)")
        print("still-pending requests:", reqs[:10])
        await browser.close()

asyncio.run(main())
