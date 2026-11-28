"""browser.run in a real headless Chromium: the extractor is chosen by the URL a page ends up at."""
from __future__ import annotations

import dataclasses

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from ochi import browser, extractors

pytestmark = [pytest.mark.browser, pytest.mark.anyio]

SHARE = "https://www.reddit.com/r/vinyl/s/AbC123"
THREAD = "https://www.reddit.com/r/vinyl/comments/abc/best_pressing/"
TRACKED = THREAD + "?share_id=xyz&utm_medium=web3x&utm_source=share&utm_term=1"
POST = ('[{"data":{"children":[{"data":{"title":"Best pressing?","subreddit":"vinyl","author":"op","score":1,'
        '"num_comments":0,"url":"https://www.reddit.com/r/vinyl/comments/abc/best_pressing/",'
        '"permalink":"/r/vinyl/comments/abc/best_pressing/","selftext":""}}]}},{"data":{"children":[]}}]')

SLOW = "async function extract() { await new Promise(r => setTimeout(r, 3000)); return 'too late'; }"


@pytest.fixture
async def chromium(monkeypatch):
    async with async_playwright() as p:
        for kwargs in ({}, {"channel": "chrome"}):
            try:
                b = await p.chromium.launch(**kwargs)
                break
            except PlaywrightError:
                continue
        else:
            pytest.skip("no Chromium: run `uv run playwright install chromium`")
        seen = []

        async def handle(route):
            # route() does not see the hops of an HTTP redirect, so redirects here are script ones
            url = route.request.url
            seen.append(url)
            if "/s/" in url:
                return await route.fulfill(content_type="text/html",
                                           body=f"<script>location.replace('{TRACKED}')</script>")
            if "/r/away" in url:
                return await route.fulfill(content_type="text/html",
                                           body="<script>location.replace('http://192.168.1.1/admin')</script>")
            if url.endswith(".json?limit=500&raw_json=1"):
                return await route.fulfill(content_type="application/json", body=POST)
            return await route.fulfill(content_type="text/html", body="<html><body>page</body></html>")

        ctx = await b.new_context()
        await ctx.route("**/*", handle)

        async def connect():
            return b
        monkeypatch.setattr(browser, "connect", connect)
        b.seen = seen
        yield b
        await b.close()


async def test_share_link_is_read_by_the_thread_extractor_at_its_clean_url(chromium):
    final, name, text = await browser.run(SHARE, extractors.find)
    assert (final, name) == (THREAD, "reddit-thread")
    assert text.splitlines()[0] == "# Best pressing?"
    assert any(u.endswith("/best_pressing.json?limit=500&raw_json=1") for u in chromium.seen)
    assert not any(".json" in u and ("utm_" in u or "share_id" in u) for u in chromium.seen)


async def test_page_that_navigates_while_read_is_read_where_it_lands(chromium):
    """A page that moves on after load (as a site's own check does) gets the extractor of its new URL."""
    later = f"<script>setTimeout(() => location.replace('{THREAD}'), 50)</script>"
    await chromium.contexts[0].route("**/r/vinyl/later/", lambda r: r.fulfill(content_type="text/html", body=later))
    extractors_seen = []

    def find(u):
        ex = extractors.find(u)
        extractors_seen.append(ex.name)
        if ex.name == "reddit-sub":  # still busy when the page moves on
            ex = dataclasses.replace(ex, code=SLOW)
        return ex

    final, name, _ = await browser.run("https://www.reddit.com/r/vinyl/later/", find)
    assert (final, name) == (THREAD, "reddit-thread") and extractors_seen == ["reddit-sub", "reddit-thread"]


async def test_redirect_to_a_private_host_is_refused(chromium):
    with pytest.raises(ValueError, match="local/private address"):
        await browser.run("https://www.reddit.com/r/away/", extractors.find)
