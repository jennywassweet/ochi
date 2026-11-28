"""Talking to the user's own Chrome over CDP via Playwright."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, async_playwright
from playwright.async_api import Error as PlaywrightError

from . import chrome, urlguard
from .extractors import Extractor

# one Playwright driver and CDP connection per event loop, reused across tool calls
_state: dict = {}


async def connect() -> Browser:
    """The ochi browser over CDP: connected on first use, then reused.
    Reconnects when the browser was closed or restarted (starting it again if autostart is on)."""
    loop = asyncio.get_running_loop()
    if _state.get("loop") is not loop:  # Playwright objects belong to the loop that made them
        _state.clear()
        _state.update(loop=loop, lock=asyncio.Lock())
    async with _state["lock"]:
        browser = _state.get("browser")
        if browser is not None and browser.is_connected():
            return browser
        await chrome.ensure()
        if "playwright" not in _state:
            _state["playwright"] = await async_playwright().start()
        _state["browser"] = await _state["playwright"].chromium.connect_over_cdp(chrome.cdp_url())
        return _state["browser"]


async def disconnect() -> None:
    """Drop the connection and stop Playwright's driver; the browser itself keeps running."""
    state = dict(_state)
    _state.clear()
    if (browser := state.get("browser")) is not None and browser.is_connected():
        await browser.close()  # for a CDP connection this only disconnects
    if (pw := state.get("playwright")) is not None:
        await pw.stop()


async def _context(browser: Browser) -> BrowserContext:
    return browser.contexts[0] if browser.contexts else await browser.new_context()


async def run(url: str, find_extractor, timeout_ms: int = 30000) -> tuple[str, str, object]:
    """Open url in a new tab, run the extractor for the URL it ended up at, close the tab.

    The extractor is chosen after redirects (a share link /s/… lands on a thread), and the final URL
    passes urlguard again and loses its tracking params. Returns (final url, extractor name, result).
    """
    page = await (await _context(await connect())).new_page()
    went = []  # main-frame navigations, redirects included
    page.on("request", lambda r: r.is_navigation_request() and r.frame == page.main_frame and went.append(r.url))
    try:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        except PlaywrightError:
            for u in went[1:]:  # a refused redirect explains a failed load better than net::ERR_…
                urlguard.check(u)
            raise
        for attempt in range(3):
            final = urlguard.clean(page.url)
            if page.url != url:  # callers check the url they pass; a redirect must not go where ochi would not
                urlguard.check(final)
            if final != page.url:  # same page, no reload: extractors read location
                await page.evaluate("u => history.replaceState(history.state, '', u)", final)
            extractor = find_extractor(final)
            if extractor is None:
                raise RuntimeError("No extractor available (extractors/ folder empty?).")
            if extractor.wait:
                try:
                    await page.wait_for_selector(extractor.wait, timeout=timeout_ms)
                except Exception:  # noqa: BLE001
                    pass  # extractor gets a chance anyway; it reports what it sees
            try:
                return final, extractor.name, await _wrap_and_eval(page, extractor)
            except PlaywrightError as e:
                # the page went on by itself (a script redirect, a site's own check reloading it): read where it lands
                if "Execution context was destroyed" not in e.message or attempt == 2:
                    raise
                left = page.url  # still the old one for a moment: wait for the new page, not just any load state
                try:
                    await page.wait_for_url(lambda u, left=left: u != left, wait_until="domcontentloaded",
                                            timeout=5000)
                except PlaywrightError:  # reloaded at the same URL
                    await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
        raise AssertionError("unreachable")
    finally:
        await page.close()  # only our tab: the browser is the user's


async def snapshot(url: str, out_dir: Path, timeout_ms: int = 30000) -> Path:
    """Save rendered HTML of a page, for writing new extractors and test fixtures."""
    page = await (await _context(await connect())).new_page()
    try:
        await page.goto(url, wait_until="networkidle", timeout=timeout_ms)
        html = await page.content()
    finally:
        await page.close()
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() else "_" for c in url.split("://", 1)[-1])[:120]
    path = out_dir / f"{safe}.html"
    path.write_text(html, encoding="utf-8")
    return path


def to_text(result, max_chars: int) -> str:
    """Compact rendering for the model: rows as one line each, or plain text."""
    if isinstance(result, str):
        text = result
    elif isinstance(result, dict) and isinstance(result.get("items"), list):
        head = {k: v for k, v in result.items() if k != "items"}
        lines = [json.dumps(head, ensure_ascii=False)]
        lines += [json.dumps(r, ensure_ascii=False) for r in result["items"]]
        text = "\n".join(lines)
    elif isinstance(result, list):
        text = "\n".join(json.dumps(r, ensure_ascii=False) for r in result)
    else:
        text = json.dumps(result, ensure_ascii=False, indent=1)
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n… [truncated, {len(text)} chars total]"
    return text


def wrap(code: str) -> str:
    """The extractor's code as a JS function expression that returns extract()'s result."""
    return f"async () => {{\n{code}\nreturn await extract();\n}}"


async def _wrap_and_eval(page, extractor: Extractor):
    """Run the extractor's code in the page and return extract()'s result."""
    try:
        return await page.evaluate(wrap(extractor.code))
    except PlaywrightError as e:
        if (msg := page_error(e.message)) is not None:
            raise RuntimeError(msg) from None
        raise


def page_error(message: str) -> str | None:
    """An extractor's own `ochi: …` error from a Playwright message, without the JS stack; else None."""
    _, sep, rest = message.partition("Error: ochi: ")
    if not sep:
        return None
    return rest.split("\n    at ", 1)[0].strip()


async def tabs() -> list[dict]:
    """Open tabs in the ochi browser, with which one is visible to the user."""
    out = []
    for page in [pg for ctx in (await connect()).contexts for pg in ctx.pages]:
        try:
            visible = await page.evaluate("document.visibilityState === 'visible'")
            title = await page.title()
        except Exception:  # noqa: BLE001
            visible, title = False, ""
        out.append({"index": len(out), "title": title, "url": page.url, "visible": visible})
    return out


async def look(index: int | None, find_extractor) -> tuple[str, str, object]:
    """Read a tab the user already has open (default: the visible one) without navigating or closing it."""
    pages = [pg for ctx in (await connect()).contexts for pg in ctx.pages]
    if not pages:
        raise RuntimeError("No open tabs in the ochi browser.")
    page = None
    if index is not None:
        if not 0 <= index < len(pages):
            raise ValueError(f"No tab {index}: there are {len(pages)} (see tabs()).")
        page = pages[index]
    else:
        for pg in reversed(pages):
            try:
                if await pg.evaluate("document.visibilityState === 'visible'"):
                    page = pg
                    break
            except Exception:  # noqa: BLE001
                continue
        page = page or pages[-1]
    ex = find_extractor(page.url)
    if ex is None:
        raise RuntimeError("No extractor available (extractors/ folder empty?).")
    return page.url, ex.name, await _wrap_and_eval(page, ex)


async def show(url: str) -> str:
    """Open url in a new tab and LEAVE it open, so the user sees it."""
    page = await (await _context(await connect())).new_page()
    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
    await page.bring_to_front()
    return await page.title()
