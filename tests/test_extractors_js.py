"""Extractors run in a real headless Chromium against saved fixtures; no network.

Uses Playwright's own Chromium if installed (`uv run playwright install chromium`),
otherwise an installed Chrome; skipped when neither is available.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from ochi import extractors
from ochi.browser import page_error, wrap

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        for kwargs in ({}, {"channel": "chrome"}):
            try:
                b = p.chromium.launch(**kwargs)
                break
            except PlaywrightError:
                continue
        else:
            pytest.skip("no Chromium: run `uv run playwright install chromium`")
        yield b
        b.close()


@pytest.fixture
def site(browser):
    """A page whose network is answered only by `routes`: (url regex, content_type, body | callable[, status])."""
    context = browser.new_context()
    routes, requests = [], []

    def handle(route):
        url = route.request.url
        requests.append(url)
        for pattern, ctype, body, *status in routes:
            if re.search(pattern, url):
                return route.fulfill(status=status[0] if status else 200, content_type=ctype,
                                     body=body(url) if callable(body) else body)
        return route.fulfill(status=404, body="not found")

    context.route("**/*", handle)
    page = context.new_page()
    page.routes, page.requests = routes, requests
    yield page
    context.close()


def run(page, url):
    page.goto(url)
    return page.evaluate(wrap(extractors.find(url).code))


HTML = "text/html; charset=utf-8"
JSON = "application/json"


def test_generic_keeps_main_text_and_drops_chrome(site):
    site.routes.append(("example.test", HTML, """<html><head><title>Hello</title></head><body>
        <nav>Menu Home About</nav><article><h1>Head line</h1><p>First   para.</p><script>var x=1</script>
        <aside>Ad</aside><p>Second para.</p></article><footer>Footer text</footer></body></html>"""))
    text = run(site, "https://example.test/post")
    assert text.splitlines()[:4] == ["# Hello", "https://example.test/post", "[mode: page]", ""]  # too short
    assert "Head line" in text and "First para." in text and "Second para." in text
    for junk in ("Menu", "Ad", "Footer", "var x"):
        assert junk not in text


def test_reddit_thread(site):
    site.routes += [(r"\.json", JSON, (FIXTURES / "reddit-thread.json").read_text(encoding="utf-8")),
                    ("reddit.com", HTML, "<html><body>thread</body></html>")]
    lines = run(site, "https://www.reddit.com/r/vinyl/comments/abc/best_pressing/").splitlines()
    assert lines == [
        "# Best pressing of Dark Side?",
        "r/vinyl · u/op_user · 42 pts · 3 comments",
        "",
        "## Comments",
        "- [10] u/alice: The 1973 UK first press. No doubt.",
        "  - [3] u/bob: Agreed",
        "- [1] u/carol: The 2016 remaster",
    ]


def test_reddit_sub(site):
    site.routes += [(r"\.json", JSON, (FIXTURES / "reddit-sub.json").read_text(encoding="utf-8")),
                    ("reddit.com", HTML, "<html><body>sub</body></html>")]
    lines = run(site, "https://www.reddit.com/r/vinyl/new/?t=week").splitlines()
    assert lines[0] == "# r/vinyl — https://www.reddit.com/r/vinyl/new/?t=week"
    assert lines[1].startswith("- 📌 [Meta] Weekly thread · 5↑ 100💬 ")
    assert lines[1].endswith("· https://reddit.com/r/vinyl/comments/1/weekly/ — Post your hauls here")
    assert re.fullmatch(r"- Look at this \(i\.redd\.it\) · 99↑ 7💬 \d+h · https://reddit\.com/r/vinyl/comments/2/look/",
                        lines[2])
    assert any("/r/vinyl/new.json?limit=40&raw_json=1&t=week" in u for u in site.requests)



LOGIN_WALL = "<!doctype html><html><head><title>reddit.com: Log in</title></head><body>log in</body></html>"


@pytest.mark.parametrize(("status", "expect"), [
    (200, 'an HTML page ("reddit.com: Log in") instead of JSON (HTTP 200) — probably a login or block page'),
    (403, "(HTTP 403) — not logged in in the ochi browser, or access is blocked"),
    (429, "(HTTP 429) — rate-limited"),
])
@pytest.mark.parametrize("url", ["https://www.reddit.com/r/vinyl/comments/abc/t/", "https://www.reddit.com/r/vinyl/"])
def test_reddit_html_instead_of_json_is_explained(site, url, status, expect):
    site.routes += [(r"\.json", HTML, LOGIN_WALL, status), ("reddit.com", HTML, "<html><body>page</body></html>")]
    with pytest.raises(PlaywrightError) as e:
        run(site, url)
    msg = page_error(e.value.message)
    assert msg.startswith("reddit.com returned ") and expect in msg, msg
    assert "Unexpected token" not in msg and msg.endswith("log in there if needed, then retry.")


def test_page_error_strips_stack_and_ignores_foreign_errors():
    raw = "Page.evaluate: Error: ochi: x returned an error\n    at eval (eval at evaluate (:370:30))\n    at U (<x>)"
    assert page_error(raw) == "x returned an error"
    assert page_error("Page.evaluate: TypeError: Cannot read properties of undefined") is None


YT = "https://www.youtube.com/watch?v=vid00000001"


@pytest.fixture
def youtube(site):
    """A watch page; captions answer only when asked for in json3 with the player's pot token."""
    page = (FIXTURES / "youtube-watch.html").read_text(encoding="utf-8")
    captions = (FIXTURES / "youtube-timedtext-en.json3.json").read_text(encoding="utf-8")

    def timedtext(url):
        q = parse_qs(urlsplit(url).query)
        return captions if q.get("fmt") == ["json3"] and "pot" in q else ""

    site.routes += [("/api/timedtext", JSON, timedtext), ("youtube.com/watch", HTML, lambda url: site.page_html)]
    site.page_html = page
    return site


def test_youtube_reads_meta_description_and_the_spoken_language_transcript(youtube):
    lines = run(youtube, YT).splitlines()
    assert lines[:8] == [
        "# A talk about pressings",
        "Some Channel · 2026-01-02 · 1:35 · 12,345 views",
        YT,
        "",
        "## Description",
        "What makes a good pressing.",
        "",
        "0:00 Intro",
    ]
    assert lines[9:] == [
        "",
        "## Transcript (en) — other tracks: de; en, auto-generated",  # manual en beats asr en
        "[0:01] Hello and welcome. Today: pressings.",
        "[1:01] Now vinyl.",
        "[1:02:05] An hour in.",
    ]
    tt = [u for u in youtube.requests if "/api/timedtext" in u]
    assert "lang=en" in tt[0] and "kind=asr" not in tt[0]


def test_youtube_ochi_lang_and_skipping_the_transcript(youtube):
    text = run(youtube, YT + "&ochi_lang=de")
    assert "## Transcript (de) — other tracks: en, auto-generated; en" in text
    assert any("lang=de" in u and "fmt=json3" in u for u in youtube.requests)
    text = run(youtube, YT + "&ochi_lang=fr")
    assert "## Transcript (en; no fr track)" in text
    text = run(youtube, YT + "&ochi_transcript=0")
    assert text.endswith("1:00 Vinyl") and "Transcript" not in text


def test_youtube_without_an_auto_track_takes_the_players_default(youtube):
    youtube.page_html = youtube.page_html.replace('"languageCode": "en", "kind": "asr"', '"languageCode": "de"')
    assert "## Transcript (en) — other tracks: de; de" in run(youtube, YT)


def test_youtube_falls_back_to_the_transcript_panel(youtube):
    youtube.page_html = youtube.page_html.replace("&pot=TOKEN", "")  # a player request the extractor can't reuse
    lines = run(youtube, YT).splitlines()
    assert lines[-3:] == ["## Transcript (from the transcript panel, language as YouTube shows it) — other tracks: "
                          "de; en, auto-generated", "[0:00] Panel line one.", "[0:45] Panel line two."]


def test_youtube_without_captions(youtube):
    no_captions = r'"captions": \{.*?"defaultAudioTrackIndex": 0\}\}'
    youtube.page_html = re.sub(no_captions, '"x": 0', youtube.page_html, flags=re.S)
    assert run(youtube, YT).endswith("## Transcript\n(this video has no captions)")

SELLER = "https://www.discogs.com/seller/shopper/profile?format=Vinyl&ochi_pages=1"


@pytest.fixture
def seller(site):
    site.routes.append(("discogs.com/seller/", HTML, (FIXTURES / "discogs-seller.html").read_text(encoding="utf-8")))
    return lambda params="": run(site, SELLER + params)


def test_discogs_seller_table(seller):
    r = seller("&ochi_max=20")
    assert r["total_on_site"] == "1,204"
    assert r["fetched"] == 4 and r["shown"] == 3 and r["filters"] == {"max_price": 20}  # €1,234.50 is over
    assert r["common"] == {"seller": "shopper", "rating": "99.6%", "from": "Netherlands", "shipping": "+€14.00"}
    assert r["items"][0] == {"id": "101", "title": "Artist A - First LP (LP, Album)", "label": "Lab One · L-1",
                             "media": "Very Good Plus (VG+)", "sleeve": "Very Good (VG)", "price": "€12.50",
                             "total": 26.5}
    assert r["items"][1]["price"] == "8,99 €" and r["items"][1]["total"] == 22.99
    assert "ochi_" not in r["url"] and "limit=250" in r["url"]


def ids(r):
    return [i["id"] for i in r["items"]]


@pytest.mark.parametrize(("params", "expected"), [
    ("", ["101", "102", "103", "104"]),
    ("&ochi_min_media=NM", ["102", "103"]),            # M and NM pass, VG+ and G+ don't
    ("&ochi_min_media=vg%2B", ["101", "102", "103"]),  # case-insensitive, "+" URL-encoded
    ("&ochi_min_sleeve=VG", ["101", "102", "103"]),    # a Generic sleeve has no grade
    ("&ochi_max_total=25", ["102", "104"]),            # 8.99+14, 3+14; 12.50+14 is 26.50
    ("&ochi_sort=price", ["104", "102", "101", "103"]),
    ("&ochi_sort=total&ochi_min_media=VG", ["102", "101", "103"]),
])
def test_discogs_filters(seller, params, expected):
    assert ids(seller(params)) == expected


def test_discogs_fields(seller):
    r = seller("&ochi_fields=price,media&ochi_max=10")
    assert r["items"] == [{"id": "102", "media": "Mint (M)", "price": "8,99 €"},
                          {"id": "104", "media": "Good Plus (G+)", "price": "€3.00"}]


@pytest.mark.parametrize("params", ["&ochi_min_media=excellent", "&ochi_sort=rating"])
def test_discogs_bad_filter_is_reported(seller, params):
    assert "error" in seller(params)


def test_discogs_shop_list_graphql(site):
    data = json.loads((FIXTURES / "discogs-shop-list.graphql.json").read_text(encoding="utf-8"))
    edges = data["data"]["marketplaceSearch"]["edges"]
    graphql_vars = []

    def graphql(url):
        graphql_vars.append(json.loads(parse_qs(urlsplit(url).query)["variables"][0]))
        return json.dumps(data)

    # the real page is a React app that fires this query itself; stand in for it with a tiny script
    page_html = """<html><body><div class="msr-results-footer">1 – 25</div><script>
        fetch('/graphql?operationName=MarketplaceSearch&variables='
              + encodeURIComponent(JSON.stringify({first: 25, filters: {genre: ['Rock']}})));
        </script></body></html>"""
    site.routes += [("/graphql", JSON, graphql), ("discogs.com/shop/", HTML, page_html)]
    r = run(site, "https://www.discogs.com/shop/list?genre=Rock&formatName=Vinyl&ochi_max=20&ochi_pages=1")

    assert graphql_vars[-1] == {"first": 250, "filters": {"genre": ["Rock"]}}  # page's filters kept, size raised
    assert r["total_on_site"] == data["data"]["marketplaceSearch"]["totalCount"]
    assert r["fetched"] == len(edges)
    cheap = [e["node"] for e in edges if (e["node"].get("buyerPrice") or e["node"]["price"])["amount"] <= 20]
    assert r["shown"] == len(cheap) > 0
    first = next(i for i in r["items"] if i["id"] == str(cheap[0]["id"]))
    assert re.fullmatch(r"€\d+\.\d\d", first["price"])
    assert " - " in first["title"]


def test_discogs_shop_list_filters(site):
    data = json.loads((FIXTURES / "discogs-shop-list.graphql.json").read_text(encoding="utf-8"))
    nodes = [e["node"] for e in data["data"]["marketplaceSearch"]["edges"]]
    page_html = """<html><body><script>
        fetch('/graphql?operationName=MarketplaceSearch&variables=' + encodeURIComponent('{"first":25}'));
        </script></body></html>"""
    site.routes += [("/graphql", JSON, json.dumps(data)), ("discogs.com/shop/", HTML, page_html)]
    r = run(site, "https://www.discogs.com/shop/list?ochi_pages=1&ochi_min_media=NM&ochi_sort=total")

    good = [n for n in nodes if n["mediaCondition"] in ("MINT", "NEAR_MINT")]
    assert r["shown"] == len(good) > 0
    totals = [i.get("total", 0) for i in r["items"]]
    assert totals == sorted(totals)
    for item in r["items"]:
        assert item.get("media", r["common"].get("media")) in ("Mint (M)", "Near Mint (NM or M-)")


def test_discogs_release_sellers_in_buyer_currency(site):
    """Real page (anonymized): sellers in EUR and USD; totals use Discogs' conversion to the buyer's currency."""
    html = (FIXTURES / "discogs-release-sellers.html").read_text(encoding="utf-8")
    site.routes.append(("discogs.com/sell/release/", HTML, html))
    r = run(site, "https://www.discogs.com/sell/release/13844130?ochi_pages=1&ochi_sort=total")
    assert r["fetched"] == 10 and r["total_on_site"] == "10"
    items = r["items"]
    usd = next(i for i in items if i["id"] == "4410581886")
    assert (usd["price"], usd["shipping"], usd["total"]) == ("$30.00", "+$15.00", 40.05)
    assert usd["from"] == "United Arab Emirates" and usd["free_over"] == "$1,000.00"
    known = [i["total"] for i in items if "total" in i]
    assert known == sorted(known) and len(known) == 8
    assert [i["shipping"] for i in items[-2:]] == ["?", "?"]  # unknown shipping sorts last
    assert all(i.get("from") for i in items)

    cheap = run(site, "https://www.discogs.com/sell/release/13844130?ochi_pages=1&ochi_max=41")
    # $44.99 is about €40.04 for the buyer, so it passes a 41 (EUR) limit; €45.00 doesn't
    assert {"4413292671", "4410581886"} <= {i["id"] for i in cheap["items"]}
    assert "3248375315" not in {i["id"] for i in cheap["items"]}


ARTICLE = """<html><head><title>Site | Long read</title>
<meta name="author" content="Jane Writer"><meta property="article:published_time" content="2026-10-01T10:00:00Z">
</head><body>
<div class="top">Home Music Film Books Sign in Subscribe Search</div>
<div class="layout"><div class="sidebar">Most viewed: one, two, three. Newsletter: sign up now.</div>
<div class="story"><h1>Long read</h1><p class="byline">By Jane Writer</p>
""" + "".join(f"<p>Paragraph {i}: the band recorded the album in a farmhouse, with tape machines, borrowed amps "
              f"and a great deal of patience, and the result still sounds strange and wonderful today.</p>"
              for i in range(12)) + """
<h2>Afterwards</h2><ul><li>First pressing on a small label</li><li>Reissued twice</li></ul>
</div></div><footer>© Site. Cookies. Terms. Contact.</footer></body></html>"""

LISTING = """<html><head><title>Reviews</title></head><body><main><h1>Album reviews</h1>
""" + "".join(f"<div class='card'><a href='/r/{i}'>Artist {i} – Album {i}</a> <span>Rating {i % 10}</span> "
              f"<p>A short teaser sentence about album number {i} that runs to a few words.</p></div>"
              for i in range(40)) + "</main></body></html>"


def test_generic_article_mode(site):
    site.routes.append(("example.test", HTML, ARTICLE))
    lines = run(site, "https://example.test/long-read").splitlines()
    assert lines[0].endswith("Long read")  # Readability's pick of the title
    assert lines[2].startswith("[mode: article") and "2026-10-01" in lines[2]
    body = "\n".join(lines[4:])
    assert "Paragraph 0: the band" in body and "Paragraph 11:" in body
    assert "## Afterwards" in body and "- Reissued twice" in body
    for junk in ("Most viewed", "Sign in", "Cookies"):
        assert junk not in body


def test_generic_listing_stays_page_mode(site):
    site.routes.append(("example.test", HTML, LISTING))
    lines = run(site, "https://example.test/reviews").splitlines()
    assert lines[2] == "[mode: page]"
    assert sum("Artist" in line for line in lines) >= 40


@pytest.mark.parametrize(("html", "param", "mode"), [(ARTICLE, "page", "[mode: page]"),
                                                       (LISTING, "article", "[mode: article")])
def test_generic_mode_can_be_forced(site, html, param, mode):
    site.routes.append(("example.test", HTML, html))
    assert run(site, f"https://example.test/x?ochi_mode={param}").splitlines()[2].startswith(mode)


def test_discogs_release_stats(site):
    site.routes.append(("discogs.com/release/", HTML, (FIXTURES / "discogs-release.html").read_text(encoding="utf-8")))
    r = run(site, "https://www.discogs.com/release/13844130-Possessed-Revelations-Of-Oblivion?ref=x")
    assert r == {
        "id": 13844130,
        "title": "Possessed – Revelations Of Oblivion",
        "url": "https://www.discogs.com/release/13844130-Possessed-Revelations-Of-Oblivion",
        "stats": {"have": 110, "want": 66, "avg_rating": "4 / 5", "ratings": 16, "last_sold": "2026-10-10",
                  "low": "€10.00", "median": "€31.00", "high": "€50.00"},
        "sellers_url": "https://www.discogs.com/sell/release/13844130",
        "sales_history_url": "https://www.discogs.com/sell/history/13844130",
    }


def test_discogs_release_never_sold(site):
    site.routes.append(("discogs.com/release/", HTML, """<html><body><h1>A – B</h1><section id="release-stats"><ul>
        <li><span>Have:</span><a href="#">1,204</a></li><li><span>Last Sold:</span><span>Never</span></li>
        </ul></section></body></html>"""))
    r = run(site, "https://www.discogs.com/release/7")
    assert r["stats"] == {"have": 1204, "last_sold": "Never"}
