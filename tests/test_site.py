"""Run: python tests/test_site.py, after npm run build in web/. It drives the built site in headless Chromium against
server.py in-process. Searches replay test_site_run.json (the first rows of a real saved run) and the trip box's model
is a stand-in, so nothing searches live, no model is called, and nothing is written to results/."""
import json
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root, for search, ai and server
import ai
import server

RUN = json.loads((Path(__file__).parent / "test_site_run.json").read_text())
ROWS = RUN["rows"]
# One departure day of a real nine-search run and its three return days: fares that differ only by the day they return.
DATES = json.loads((Path(__file__).parent / "test_site_dates.json").read_text())["rows"]
replayed = ROWS   # the rows a search finds
NOW = datetime(2026, 11, 16, 12)   # the page's clock, so the run's dates stay ahead of "today" whenever this runs
OFF = "The trip reader is off because ALTARIA_AI=off. Unset it and restart the server to turn it on."
# What the stand-in model says for the trip: the saved run's own search. It leaves the origin open.
SAID = {"from": "", "to": "VNO", "out-from": "2026-12-26", "out-to": "2026-12-27", "arr-from": "", "arr-to": "",
        "ret-from": "2027-01-10", "ret-to": "2027-01-10", "stops": "1", "currency": "CAD"}
TRIP = "Vilnius on Boxing Day or the day after, back on January 10th, one stop at most, in Canadian dollars"
FILLED = "filled in from your description"   # how each blank the trip box filled is named to a screen reader
assert (server.SITE / "index.html").is_file(), "build the site first: cd web && npm run build"

# --- the server: the saved run as the newest in results/, searches replayed from it, a model that answers on cue ---

tmp = Path(tempfile.mkdtemp(prefix="altaria-site-"))
(tmp / "results").mkdir()
(tmp / "results" / "20260927-183130-YYZ-VNO.json").write_text(json.dumps(RUN))
server.ROOT = tmp
searched, saved = [], []
broken = set()   # the days, (out, ret), whose search fails
returns = threading.Event()   # shut, a run waits where search.py looks up the cheapest fares' return flights
returns.set()


def replay(orig, dest, pairs, sources, currency, window=None, progress=lambda *a: None, stops=None):
    searched.append({"orig": orig, "dest": dest, "pairs": pairs, "sources": sources, "currency": currency, "window": window, "stops": stops})
    for out, ret in pairs:
        for src in sources:
            progress(src, out, ret, None)
            progress(src, out, ret, Exception("Google sent a page with no results in it") if (out, ret) in broken
                     else [r for r in replayed if (r["search_out"], r["search_ret"]) == (out, ret)])
    returns.wait(10)
    return [r for r in replayed if (r["search_out"], r["search_ret"]) not in broken]


server.search.run_search = replay
server.search.save = lambda args, rows: saved.append(args)


class Model:
    """Stands in for Claude Code behind ai.read_trip, so ai.check still judges every value. It replies with `said`
    as JSON, or raises it, once `gate` is open."""
    name, model, label = "claude", None, "Claude via Claude Code"

    def __init__(self):
        self.said, self.heard, self.gate = SAID, [], threading.Event()
        self.gate.set()

    def ask(self, system, user, timeout):
        self.heard.append(user)
        self.gate.wait(10)
        if isinstance(self.said, Exception):
            raise self.said
        return json.dumps(self.said)


model = Model()
ai.provider = lambda fresh=False: (model, None) if model else (None, OFF)
server.Handler.log_message = lambda *args: None
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{httpd.server_address[1]}"


def visit(browser, width=1440, height=900, motion="no-preference", touch=False):
    page = browser.new_context(viewport={"width": width, "height": height}, reduced_motion=motion, has_touch=touch, is_mobile=touch).new_page()
    page.clock.set_fixed_time(NOW)
    page.errors, page.urls = [], []
    page.on("console", lambda m: m.type == "error" and page.errors.append(m.text))
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.on("request", lambda r: page.urls.append(r.url))
    page.goto(URL + "/", wait_until="networkidle")
    return page


# Text on the page that breaks the type's rules: smaller than the scale's smallest step, or in italics.
TYPE = """() => {
  const root = getComputedStyle(document.documentElement), least = parseFloat(root.getPropertyValue('--t-xs')) * parseFloat(root.fontSize);
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), off = new Set();
  for (let n; (n = walk.nextNode());) {
    const el = n.parentElement, s = getComputedStyle(el), said = n.data.trim().slice(0, 40);
    if (!said || !el.getClientRects().length) continue;
    if (parseFloat(s.fontSize) < least - .01) off.add(`${s.fontSize}: ${said}`);
    if (s.fontStyle !== 'normal') off.add(`${s.fontStyle}: ${said}`);
  }
  return [...off];
}"""
# Everything the page says, to the eye and to a screen reader.
WORDS = """() => [document.body.innerText, ...[...document.querySelectorAll('[aria-label]')].map((el) => el.ariaLabel)].join('\\n')"""


def done(page, expected=()):
    """However a visit ends: no console errors but the expected ones, no request to another origin, no text too small
    or in italics, and neither of the words the owner keeps off the page."""
    assert [e for e in page.errors if not any(x in e for x in expected)] == [], page.errors
    assert all(u.startswith(URL + "/") or u.startswith(("data:", "blob:")) for u in page.urls), [u for u in page.urls if URL not in u]
    off = page.evaluate(TYPE)
    assert not off, f"text under the type scale's smallest step, or in italics: {off}"
    off = re.findall(r".*(?:\bblanks\b|\bdate pairs?\b).*", page.evaluate(WORDS), re.I)
    assert not off, f'a visitor reads "search", "date" or "trip", never "blanks" or "date pair": {off}'
    page.context.close()


def text(page, sel):   # a split-flap's final text is in .flap-text from the first paint
    return page.locator(sel).first.text_content().strip()


def money(v):
    return f"{round(v):,}"


def prices(page, sel):
    return [float(re.sub(r"[^\d.]", "", t)) for t in page.eval_on_selector_all(sel, "els => els.map((el) => (el.querySelector('.flap-text') || el).textContent)")]


def wide(page):
    """Whatever spills past the right edge: the page scrolling sideways, or anything in the search cut off."""
    return page.evaluate("""() => document.documentElement.scrollWidth > innerWidth ? ['the page'] :
      [...document.querySelectorAll('#search *')].filter((el) => !el.closest('.table-scroll, .flap-board, .vh')
        && el.getBoundingClientRect().right > innerWidth + 1).map((el) => el.id || el.className || el.tagName)""")


def airport(page, sel):
    return page.get_attribute(sel, "aria-label")


def airports(page, side):
    """The codes one side of the search holds, from how each is named."""
    return [b.get_attribute("aria-label").split(": ")[1] for b in page.locator(f".code > button[id^={side}]").all()]


def backing(page):   # how far the header's backing has come in, 0 to 1
    return page.evaluate("+getComputedStyle(document.getElementById('nav')).getPropertyValue('--backing')")


def blank(page, sel):
    """The blank round a control: its ring, and how wide it is."""
    return page.eval_on_selector(sel, """(el) => { const b = el.closest('.blank');
      return { ring: getComputedStyle(b).outlineStyle !== 'none', width: b.getBoundingClientRect().width }; }""")


def top(page, sel):   # how far down the page something starts
    return page.eval_on_selector(sel, "(el) => el.getBoundingClientRect().top + scrollY")


def rest(page):
    """Waits until nothing moves: no glide under way, the scroll still for a few frames, and no animation running."""
    for _ in range(200):
        if page.evaluate("""() => new Promise((done) => {
          const y = scrollY, still = () => scrollY === y && !document.documentElement.classList.contains('lenis-scrolling')
            && document.getAnimations().every((a) => a.playState !== 'running');
          requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(() => done(still()))));
        })"""):
            return
    raise AssertionError("the page never came to rest")


# Every element Tab should reach, and at each stop, once the page is still: which it is, and whether a focus ring
# shows on it, or on the blank around it, since a blank's native control is see-through.
STOPS = """() => {
  const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden' && !el.closest('[inert], [aria-hidden="true"]');
  window.stops = [...document.querySelectorAll('a[href], button, input, select, textarea, summary, [tabindex]')]
    .filter((el) => el.tabIndex >= 0 && !el.disabled && shown(el));
  return window.stops.length;
}"""
AT = """() => {
  const el = document.activeElement, host = el.closest('.blank') || el, s = getComputedStyle(host), r = host.getBoundingClientRect();
  let seen = 1;
  for (let n = host; n; n = n.parentElement) seen *= Number(getComputedStyle(n).opacity);
  return { i: window.stops.indexOf(el), what: el.id || el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40) || el.tagName,
           ring: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2 && seen > .5 && r.bottom > 0 && r.top < innerHeight };
}"""

# How the sentence sets: any clause that takes more than two lines, and any phrase meant to stay whole that broke.
SET = """() => [...document.querySelectorAll('.clause')]
  .filter((c) => Math.round(c.getBoundingClientRect().height / parseFloat(getComputedStyle(c).lineHeight)) > 2)
  .concat([...document.querySelectorAll('.range, .tail')].filter((el) => el.getClientRects().length > 1))
  .map((el) => el.textContent.trim().slice(0, 40))"""
# The sentence's controls that answer a press less than 32px tall, measured through each one's middle.
SMALL = """() => [...document.querySelectorAll('.say :is(button, input, select)')].map((el) => {
  const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  let tall = 1;
  for (const way of [-1, 1]) for (let i = 1; i < 40 && document.elementFromPoint(x, y + way * i) === el; i++) tall++;
  return [el.id, tall];
}).filter(([, tall]) => tall < 32)"""

with sync_playwright() as p:
    browser = p.chromium.launch()

    # --- the page as most see it: wide, motion welcome, a model to read with ---

    page = visit(browser)
    cheapest = min(ROWS, key=lambda r: r["price_cmp"])
    page.wait_for_selector(".pass.in")
    assert text(page, ".pass .fare-big .flap-text") == money(cheapest["price_cmp"]) == "1,147", "the hero's fare is the run's cheapest"
    assert text(page, ".pass .fare-big small") == "CAD round trip"
    board = prices(page, ".board tbody td.price")
    assert board == sorted(board) == [r["price_cmp"] for r in ROWS[:5]], board
    tint, paper = page.evaluate("[document.querySelector('.board tr.first td'), document.body].map((el) => getComputedStyle(el).backgroundColor)")
    assert tint != paper, "the cheapest fare's tint stands apart from the page"
    assert backing(page) == 0 and page.evaluate("getComputedStyle(document.querySelector('.brand .on-sky')).opacity") == "1", \
        "over the sky the header is bare, with the ink lockup"
    assert page.evaluate("document.documentElement.classList.contains('lenis')"), "Lenis smooths the scroll"

    # the sentence's blanks: the search needs the first days but can do without the second, and each is as wide as what it holds
    assert [page.eval_on_selector(f"#{f}", "(el) => el.required") for f in ("out-from", "ret-from", "out-to", "ret-to")] == [True, True, False, False]
    any_stops = blank(page, "#stops")["width"]
    page.select_option("#stops", "0")
    assert blank(page, "#stops")["width"] < any_stops / 2, "a blank is as wide as its value, so the sentence keeps its word spacing"
    page.select_option("#stops", "")
    assert page.get_attribute("#go", "aria-describedby") == "estimate" and text(page, "#estimate") == ""

    page.click("#from")   # the finder, by city name
    page.keyboard.type("toronto")
    page.wait_for_selector("#finder-0 >> text=YYZ")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    assert not blank(page, "#from")["ring"], "arrows in a finder opened with the pointer move through its matches, and bring no focus ring"
    page.keyboard.press("Enter")
    assert airport(page, "#from") == "From airport: YYZ" and page.evaluate("document.activeElement.id") == "from"
    assert page.locator("#finder").count() == 0
    page.click("#out-from")
    assert page.evaluate("document.activeElement.id") == "out-from" and not blank(page, "#out-from")["ring"], \
        "pressed with the pointer, a blank shows its accent line, not the keyboard's ring"
    page.keyboard.press("Escape")   # the calendar

    # the trip box: busy while the model reads, then it fills the blanks the answer settles and leaves the search to Search
    assert page.locator(".trip-by").count() == 0
    model.gate.clear()
    sentence = top(page, ".say")
    page.fill("#trip", TRIP)
    page.press("#trip", "Enter")
    page.wait_for_selector(".trip-go[aria-disabled=true]")
    assert page.input_value("#trip") == TRIP and page.get_attribute("#trip", "readonly") is not None
    assert text(page, ".trip-note") == "Reading your trip…"
    assert page.get_by_role("button", name="Fill in the search").count() == 1, "busy, the button shows its rail and keeps its name"
    model.gate.set()
    page.wait_for_selector(".trip-note[data-tone=done]")
    assert top(page, ".say") == sentence, "the reading's line is beside its button, so it never moves the sentence"
    assert model.heard == [f"The trip:\n{TRIP}"]
    assert "7" in text(page, ".trip-note"), "the note says how many blanks the reading filled"
    assert airport(page, "#from") == "From airport: YYZ", "a blank the answer leaves open keeps the person's choice"
    assert airport(page, "#to") == "To airport: VNO, filled in from your description"
    assert [page.input_value(f"#{f}") for f in ("out-from", "out-to", "arr-from", "arr-to", "ret-from", "ret-to", "stops", "currency")] == [
        "2026-12-26", "2026-12-27", "", "", "2027-01-10", "2027-01-10", "1", "CAD"]
    assert page.get_by_label(FILLED).count() == 7, "each blank the reading filled says so"
    assert page.evaluate("document.activeElement.id") == "go", "nothing required is open, so focus goes to Search"
    assert text(page, "#estimate").startswith("2 searches")
    page.wait_for_timeout(500)
    assert not any("/api/search" in u for u in page.urls) and page.locator(".turn").count() == 0, "reading a trip never searches"
    page.evaluate(STOPS)   # Shift+Tab from the trip box goes back up into the hero, which the scroll scene has faded out
    rest(page)
    page.focus("#trip")
    page.keyboard.press("Shift+Tab")
    rest(page)
    assert page.evaluate("!!document.activeElement.closest('.hero-copy')") and page.evaluate(AT)["ring"], "the hero's button shows"

    # the search: the saved run comes back through the real server, and renders its lead price and every row
    page.click("#go")
    page.wait_for_selector(".fares-table tbody tr")
    assert searched == [{"orig": "YYZ", "dest": "VNO", "pairs": [("2026-12-26", "2027-01-10"), ("2026-12-27", "2027-01-10")],
                         "sources": ["google"], "currency": "CAD", "window": None, "stops": 1}], searched
    assert saved == [{"orig": "YYZ", "dest": "VNO", "out": "2026-12-26..2026-12-27", "ret": "2027-01-10", "arrive_between": None,
                      "source": "google", "currency": "CAD", "max_stops": 1}], saved
    assert text(page, ".brief .lead .flap-text") == money(cheapest["price_cmp"])
    assert prices(page, ".fares-table tbody .c-price .price") == [r["price_cmp"] for r in ROWS]
    assert page.locator(".fares-table tbody a[href^='https://www.google.com/travel/flights']").count() == len(ROWS)
    assert text(page, ".turn .status").endswith("2 of 2 searches came back.")

    # the cheapest fare by date: a price for each day searched, each the run's own cheapest that day, the lowest marked
    by_day = [min(r["price_cmp"] for r in ROWS if r["search_out"] == out) for out in ("2026-12-26", "2026-12-27")]
    assert prices(page, ".dates td button .p") == by_day == [1147, 1443]
    assert page.get_by_role("button", name=re.compile("the cheapest$")).get_attribute("aria-label").startswith("Out Sat Dec 26, back Sun Jan 10: 1,147 CAD")
    # choosing a price lists that day's fares alone; "Show every date" brings the rest back
    sunday = page.get_by_role("button", name=re.compile("^Out Sun Dec 27"))
    sunday.click()
    assert sunday.get_attribute("aria-pressed") == "true"
    assert prices(page, ".fares-table tbody .c-price .price") == [r["price_cmp"] for r in ROWS if r["search_out"] == "2026-12-27"]
    page.get_by_role("button", name="Show every date").click()
    assert sunday.get_attribute("aria-pressed") == "false"
    assert prices(page, ".fares-table tbody .c-price .price") == [r["price_cmp"] for r in ROWS]
    # the prices are one stop for Tab, and the arrow keys move through them
    page.get_by_role("button", name=re.compile("^Out Sat Dec 26")).focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.getAttribute('aria-label')").startswith("Out Sun Dec 27")
    assert page.eval_on_selector_all(".dates td button", "els => els.filter((el) => el.tabIndex === 0).length") == 1
    rest(page)   # the glide to the new turn
    assert backing(page) == 1, "over the page the header has its backing"
    assert page.get_by_label(FILLED).count() == 0 and text(page, ".trip-note") == "", "searching clears the marks"

    # the keyboard: Tab reaches everything, each with a visible ring, from the skip link round to it again
    rest(page)
    assert page.evaluate(STOPS) > 30
    page.focus(".skip")
    reached, faint = set(), []
    for _ in range(600):
        page.keyboard.press("Tab")
        rest(page)
        at = page.evaluate(AT)
        if at["i"] < 0:
            continue   # the page itself, between the last stop and the first
        reached.add(at["i"])
        if not at["ring"]:
            faint.append(at["what"])
        if at["i"] == 0:
            break
    missing = page.evaluate("(seen) => window.stops.filter((el, i) => !seen.includes(i)).map((el) => el.id || el.outerHTML.slice(0, 80))", sorted(reached))
    assert not missing, f"Tab never reaches {missing}"
    assert not faint, f"no visible focus ring on {sorted(set(faint))}"

    page.click("button.theme")   # the theme toggle, remembered
    page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
    page.reload(wait_until="networkidle")
    assert page.evaluate("document.documentElement.dataset.theme") == "dark" and page.get_attribute("button.theme", "aria-pressed") == "true"
    page.click("button.theme")
    page.wait_for_function("!document.documentElement.dataset.theme")
    page.reload(wait_until="networkidle")
    assert page.evaluate("[document.documentElement.dataset.theme, localStorage.getItem('theme')]") == [None, "light"]
    done(page)

    # --- a 360px phone: nothing scrolls sideways, through the finder, the trip box and the results ---

    page = visit(browser, 360, 740)
    assert wide(page) == []
    assert page.evaluate(SET) == [], "each clause turns over once at most, as whole phrases"
    seen = []
    for y in (0, 32, 200):   # the header's backing comes in with the scroll rather than at a threshold
        page.evaluate(f"scrollTo(0, {y})")
        rest(page)
        seen.append(backing(page))
    assert seen[0] == 0 and 0 < seen[1] < 1 and seen[2] == 1, seen
    page.evaluate("scrollTo(0, 0)")
    page.click("#to")
    page.keyboard.type("vil")
    page.wait_for_selector("#finder-0")
    assert wide(page) == []
    page.keyboard.press("Escape")
    model.said = dict(SAID, **{"from": "YYZ"})
    page.fill("#trip", TRIP)
    page.click(".trip-go")
    page.wait_for_selector(".trip-note[data-tone=done]")
    assert wide(page) == []
    rest(page)   # the glide to Search, which leaves the sentence in view
    assert page.evaluate(SET) == [], "filled in, the sentence sets the same way"
    assert page.evaluate(SMALL) == [], "every blank answers a press anywhere on its line"
    page.click("#go")
    page.wait_for_selector(".fares-table tbody tr")
    page.wait_for_timeout(1500)
    assert wide(page) == []
    done(page)
    model.said = SAID

    # --- a wide search on that phone: 8 days out by 2 back, where one search fails and most find nothing ---

    page = visit(browser, 360, 740)
    model.said = dict(SAID, **{"from": "YYZ", "out-from": "2026-12-20", "ret-to": "2027-01-11"})
    broken.add(("2026-12-26", "2027-01-11"))
    returns.clear()
    page.fill("#trip", TRIP)
    page.click(".trip-go")
    page.wait_for_selector(".trip-note[data-tone=done]")
    assert text(page, "#estimate").startswith("16 searches")
    page.click("#go")
    # every search is back, and the run isn't over: the line says what it's still doing
    page.wait_for_function("document.querySelector('.turn .status')?.textContent.includes('return flights')")
    assert page.get_by_role("button", name="Stop").is_visible() and page.locator(".fares-table").count() == 0
    assert page.locator(".rail i").count() == 16
    assert 0 < page.locator(".tasks li").count() < 16, "too many searches to list one a line: they're listed a day to a line"
    assert wide(page) == []
    returns.set()
    page.wait_for_selector(".fares-table tbody tr")
    assert text(page, ".turn .status").endswith("15 of 16 searches came back; 1 failed.")
    assert page.locator(".tasks li", has_text="failed").count() == 1
    # by date: a price where fares came back, and a failed search told apart from one that found nothing
    assert prices(page, ".dates td button .p") == by_day
    assert page.locator(".dates tbody th").count() == 8 and page.locator(".dates td").count() == 16
    assert page.locator(".dates td", has_text="failed").count() == 1 and page.locator(".dates td", has_text="none").count() == 13
    assert page.locator(".dates td", has_text="failed").get_attribute("title") == "Google sent a page with no results in it"
    page.wait_for_timeout(1500)
    assert wide(page) == []
    done(page)
    broken.clear()
    model.said = SAID

    # --- on that phone, three return days: fares that differ only by the day they return share a row ---

    page = visit(browser, 360, 740)
    replayed = DATES
    model.said = dict(SAID, **{"from": "YYZ", "out-from": "2026-12-30", "out-to": "2026-12-30", "ret-to": "2027-01-13", "stops": ""})
    model.said["ret-from"] = "2027-01-11"
    page.fill("#trip", TRIP)
    page.click(".trip-go")
    page.wait_for_selector(".trip-note[data-tone=done]")
    page.click("#go")
    page.wait_for_selector(".fares-table tbody tr")
    by_price = {p: [r for r in DATES if r["price_cmp"] == p] for p in dict.fromkeys(r["price_cmp"] for r in DATES)}   # in this run, a row each
    assert prices(page, ".fares-table tbody .c-price .price") == list(by_price)
    assert page.locator(".fares-table tbody a").count() == len(DATES), "every fare has one link, and no row a link that could be any of them"
    for row, fares in zip(page.locator(".fares-table tbody tr").all(), by_price.values()):
        back = row.locator("td[data-label=Return]")
        assert [a.get_attribute("href") for a in row.locator("a").all()] == [r["link"] for r in fares], "each date opens its own trip"
        if len(fares) == 1:
            continue
        for a, r in zip(row.locator("a").all(), fares):   # a shared row's links are its dates, each named in full
            assert a.locator("xpath=ancestor::td").get_attribute("data-label") == "Return"
            assert datetime.strptime(r["search_ret"], "%Y-%m-%d").strftime("%a %b %d").replace(" 0", " ") in a.text_content()
        legs = {json.dumps([[s["flight"], s["depart"][11:], s["arrive"][11:]] for s in r["return_segments"] or []]) for r in fares}
        assert len(legs) == 1, "the fixture's shared rows fly one return"
        flights = json.loads(legs.pop())
        assert back.locator(".fl").count() == len(flights), "the flights home are listed once, or not at all when they weren't looked up"
        said = back.locator(".leg-h, .hops").all_text_contents()
        for flight, leaves, lands in flights:
            assert any(flight in t and leaves in t and lands in t for t in said)
        assert not any(re.search(r"Jan|Mon|Tue|Wed|Thu|Fri|Sat|Sun", t) for t in said), "times shared by several days name no day"
    assert [len(f) for f in by_price.values()] == [2, 1, 1, 2] and [bool(f[0]["return_depart"]) for f in by_price.values()] == [True, True, True, False]
    page.wait_for_timeout(1500)
    assert wide(page) == []
    done(page)
    replayed = ROWS
    model.said = SAID

    # --- a small phone under a finger: the sentence scales to the sheet, and nothing that opens leaves the screen ---

    page = visit(browser, 320, 700, touch=True)
    assert wide(page) == []
    assert page.evaluate(SET) == [], "under 360px the sentence scales down, so its phrases stay whole"
    page.tap("#from")
    assert page.evaluate("parseFloat(getComputedStyle(document.getElementById('finder-q')).fontSize)") >= 16, \
        "a phone zooms the whole page in on a field under 16px"
    page.keyboard.type("tor")
    page.wait_for_selector("#finder-0")
    rest(page)
    assert page.evaluate("document.getElementById('from').getBoundingClientRect().top") < 120, \
        "the blank goes to the top of the screen, so its matches stand clear of the keyboard"
    assert wide(page) == []
    # A phone sends a mousedown after a tap, and that is what would blur the search box and close the finder under
    # the finger: the page stops it, and leaves the pointerdown alone, which Safari needs for the tap's click.
    assert page.evaluate("""() => { const press = (type, Kind) => document.getElementById('finder-0').dispatchEvent(new Kind(type, { bubbles: true, cancelable: true }));
      return [press('pointerdown', PointerEvent), press('mousedown', MouseEvent)]; }""") == [True, False]
    code = text(page, "#finder-0 b")
    page.tap("#finder-0")
    assert airport(page, "#from") == f"From airport: {code}" and page.locator("#finder").count() == 0, "a tap on a match picks it"
    assert wide(page) == []
    assert page.evaluate("getComputedStyle(document.documentElement).overflowX") == "clip", \
        "the page clips sideways at the root too: clipped at the body alone, a phone still pans past its edge"
    # the trip line's ice nests in the sheet's rounded corner: as far from its sides as from its top, on a corner less that gap
    top, left, right, corner, sheet = page.evaluate("""() => { const c = document.getElementById('composer'), t = document.getElementById('trip'),
      a = c.getBoundingClientRect(), b = t.getBoundingClientRect(), r = (el) => parseFloat(getComputedStyle(el).borderTopLeftRadius);
      return [b.top - a.top, b.left - a.left, a.right - b.right, r(t), r(c)]; }""")
    assert max(top, left, right) - min(top, left, right) < 1 and abs(corner - (sheet - top)) < 1, (top, left, right, corner, sheet)
    page.evaluate("scrollTo(0, scrollY + document.getElementById('currency').getBoundingClientRect().bottom - innerHeight + 40)")   # low on the screen
    rest(page)
    page.tap("#currency")
    page.wait_for_function("document.getElementById('currency').matches(':open')")
    assert page.evaluate("""() => [...document.getElementById('currency').options].slice(0, 3).every((o) => {
      const r = o.getBoundingClientRect();
      return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth && document.elementFromPoint(r.left + 8, r.top + 8) === o; })"""), \
        "with no room under its blank, the list opens above it rather than off the screen"
    page.keyboard.press("Escape")
    done(page)

    # --- asked for less motion: no Lenis, and the page is all there ---

    page = visit(browser, motion="reduce")
    assert not page.evaluate("document.documentElement.classList.contains('lenis')")
    assert text(page, ".pass .fare-big .flap-text") == "1,147"
    done(page)

    # --- no model: no trip box, and no hint of one ---

    model = None
    page = visit(browser)
    assert page.locator("#go").is_visible() and page.locator(".trip, #trip").count() == 0
    # beside Search: what the search will take, and above that, when it can't start, what's in the way
    page.fill("#out-from", "2026-12-26")
    page.fill("#ret-from", "2027-01-10")
    assert text(page, "#estimate").startswith("1 search") and page.locator("#form-error").is_hidden()
    page.click("#go")
    assert text(page, "#form-error").startswith("Pick both airports") and page.locator("#estimate").is_visible()
    assert page.evaluate("""() => { const [b, e, t] = ['go', 'form-error', 'estimate'].map((id) => document.getElementById(id).getBoundingClientRect());
      return e.left > b.right && e.top < b.bottom && e.bottom > b.top && t.left === e.left && t.top >= e.bottom - 1; }"""), \
        "the error is beside the button that raised it, with the estimate under it"
    assert page.evaluate("document.activeElement.id") == "from" and not any("/api/search" in u for u in page.urls)
    page.fill("#ret-from", "2027-01-11")   # the estimate stays, and follows the blanks, while the error is up
    assert text(page, "#estimate").startswith("1 search") and page.locator("#form-error").is_visible()
    page.fill("#ret-to", "2027-01-12")
    assert text(page, "#estimate").startswith("2 searches")

    # several airports on a side: another is added from a code's finder and one is removed, by keyboard and by pointer,
    # and the search asks the server for them all at once
    page.fill("#ret-from", "2027-01-10")
    page.fill("#ret-to", "")
    page.focus("#from")
    for code in ("yyz", "edi"):   # the keyboard alone: typing on a blank searches, Enter picks, Tab moves on
        page.keyboard.type(code)
        page.wait_for_selector(f"#finder-0 >> text={code.upper()}")
        page.keyboard.press("Enter")
        page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Enter")   # EDI's finder: before anything is typed, Tab goes on to what else it can do
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.textContent") == page.get_by_role("button", name="Add another airport").text_content()
    page.keyboard.press("Enter")
    page.keyboard.type("gla")
    page.wait_for_selector("#finder-0 >> text=GLA")
    page.keyboard.press("Enter")
    assert airports(page, "to") == ["EDI", "GLA"] and airports(page, "from") == ["YYZ"]
    assert page.locator("#finder").count() == 0 and page.evaluate("document.activeElement.getAttribute('aria-label')").endswith("GLA"), \
        "focus lands on the airport just added"
    page.keyboard.press("Delete")
    assert airports(page, "to") == ["EDI"] and page.evaluate("document.activeElement.id") == "to", "Delete removes the airport under focus"
    page.keyboard.press("Delete")
    assert airports(page, "to") == ["EDI"], "a side keeps its last airport"
    page.click("#to")   # the pointer
    page.get_by_role("button", name="Add another airport").click()
    page.keyboard.type("gla")
    page.click("#finder-0 >> text=GLA")
    page.click("#to")
    assert "Edinburgh Airport" in text(page, "#finder"), "a code's finder names its airport, as airports.json does"
    page.get_by_role("button", name="Remove EDI").click()
    assert airports(page, "to") == ["GLA"] and page.evaluate("document.activeElement.id") == "to", \
        "the finder's Remove takes its airport off, and focus lands on the one in its place"
    page.click("#to")
    page.get_by_role("button", name="Add another airport").click()
    page.keyboard.press("Escape")
    assert airports(page, "to") == ["GLA"], "a line opened for another airport goes when nothing is picked"
    page.click("#to")
    page.get_by_role("button", name="Add another airport").click()
    page.keyboard.type("edi")
    page.click("#finder-0 >> text=EDI")
    assert airports(page, "to") == ["GLA", "EDI"]
    page.click("#swap")
    assert airports(page, "from") == ["GLA", "EDI"] and airports(page, "to") == ["YYZ"], "the swap turns round both sides whole"
    assert page.evaluate("document.activeElement.id") == "swap"
    page.click("#swap")
    page.click("#go")
    page.wait_for_selector(".fares-table tbody tr")
    assert (searched[-1]["orig"], searched[-1]["dest"]) == ("YYZ", "GLA,EDI"), searched[-1]
    assert (saved[-1]["orig"], saved[-1]["dest"]) == ("YYZ", "GLA,EDI")
    assert all(c in text(page, ".turn .said") for c in ("YYZ", "GLA", "EDI")), "the search is said back with every airport"
    done(page)

    # --- a value the server throws out, and a model that fails: said as given ---

    model = Model()
    # --- a trip with as many airports as a side takes, on a 360px phone: the reading fills them all, and nothing spills ---
    page = visit(browser, 360, 740)
    model.said = dict(SAID, **{"from": "YYZ,YTZ,YHM,BUF", "to": "EDI,GLA,PIK,LGW"})
    page.fill("#trip", TRIP)
    page.click(".trip-go")
    page.wait_for_selector(".trip-note[data-tone=done]")
    assert airports(page, "from") == [f"{c}, {FILLED}" for c in ("YYZ", "YTZ", "YHM", "BUF")]
    assert airports(page, "to") == [f"{c}, {FILLED}" for c in ("EDI", "GLA", "PIK", "LGW")]
    rest(page)
    assert wide(page) == []
    page.click("#to-2")
    assert page.get_by_role("button", name="Remove GLA").count() == 1 and page.get_by_role("button", name="Add another airport").count() == 0, \
        "a full side offers to remove an airport, not to add one"
    assert wide(page) == []
    page.keyboard.press("Escape")
    done(page)

    page = visit(browser)
    model.said = dict.fromkeys(ai.FIELDS, "") | {"from": "YTO"}   # Toronto's city-wide code, which no flight leaves from
    page.fill("#trip", "Out of Toronto, any airport")
    page.click(".trip-go")
    page.wait_for_selector(".trip-note[data-tone=done]")
    assert "YTO" in text(page, ".trip-note")
    assert airport(page, "#from") == "From airport: not chosen yet" and page.evaluate("document.activeElement.id") != "go"
    model.said = ai.ProviderError("Claude Code failed: Not logged in")
    page.click(".trip-go")
    page.wait_for_selector(".trip-note[data-tone=error]")
    assert text(page, ".trip-note") == "Claude Code failed: Not logged in" and page.input_value("#trip") == "Out of Toronto, any airport"
    assert not any("/api/search" in u for u in page.urls)
    done(page, expected=["status of 502"])   # Chrome logs the failed request itself

    browser.close()

httpd.shutdown()
shutil.rmtree(tmp)
print("ok")
