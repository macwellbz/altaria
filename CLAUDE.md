# altaria

A self-run flight search with no ranking bias. `search.py` pulls real round-trip fares from ITA Matrix
(the fare engine airlines price with: no sponsored layer, and it flags risky connections) and Google
Flights (via fast-flights), sorts by price then duration, and saves every run to `results/`. The site
in `web/` searches Google only. `README.md` covers how it works, the trip reader and its settings, the
tests and the known limits.

These two sources are settled: Duffel needs a registered business for live access (its code is in the
git history), Amadeus Self-Service shut down in July 2026, and Kiwi's API is closed to new signups.

## Setup
```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
cd web && npm install && cd ..
./test.sh   # every suite: search, ai, web unit, built site, worker parity; fails without .venv
```

## Working on the site
- Run `.venv/bin/python server.py` and open http://localhost:8000. It serves `web/dist/`, so after
  editing `web/src/` run `npm run build` in `web/` and reload, or use `npm run dev` there
  (http://localhost:5173). Changes to `search.py` or `server.py` need a server restart.
- To check a change, leave port 8000 (usually the user's own server) and 8001 (OrbStack) alone: serve
  in-process on a free port with `ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)` and drive it
  with Playwright.
- A real search through `server.py` or the CLI saves to `results/` and becomes the local hero and
  board. For a live check call `search.run_search` directly, or delete what the check saved. Matrix
  has no live test: run one date pair through `search.run_search(..., ["matrix"], ...)`.
- After changing `web/src/vantaSky.js` or its colours: `npm run build`, then
  `.venv/bin/python posters.py` (it needs a GPU), then build again.
- The public site is a Cloudflare Worker (`worker/`) at https://altaria.macwell.workers.dev. It does
  not follow `main`: publish with `npm run deploy` from `worker/`, and `/api/version` then answers
  the commit that is live.
- Design work: the brief is `.claude/agents/site-builder.md`. A redesign or a new section goes to the
  `site-builder` agent; for a small fix, read the brief and make the change yourself. After editing
  the brief, tell a running agent to read it again. Run one agent on `web/` at a time.

## Claude's job here
The user describes a trip in plain English. Claude turns it into one or more `search.py` calls and
reports what comes back.

- Expand what the user said: date windows (`--out A..B`), nearby airports (one search takes several
  a side, joined by commas: `--from YYZ,BUF`, `--to VNO,KUN,RIX`), arrival windows that cross midnight
  (`--arrive-between`), and a cap on stops per leg (`--max-stops 0|1|2`).
- **Only cite prices and flights that appear in `search.py` output.** Never estimate or remember a fare.
- Ideas that come from web search (split tickets on Ryanair or Wizz via WAW/RIX/KUN, positioning
  flights, or buses such as Riga to Vilnius) are labelled **unverified: check on the airline's site**,
  and the self-transfer risk is stated: if the first flight is late, a missed connection on a separate
  ticket is the traveller's problem.
- Surface Matrix `warnings` (RISKY_CONNECTION, TIGHT_CONNECTION, CHANGE_OF_AIRPORT) next to any fare
  you recommend.
- Point out long layovers (compare `duration` with a direct-ish itinerary) and arrivals that land
  very close to the deadline.
- Matrix lists marketing flight numbers (AC9104) and Google operating ones (LH471), so the same
  flight can appear under two numbers.
- Use one of the 30 currencies api.frankfurter.dev converts. Matrix quotes in CAD here, so any other
  code makes a CLI Matrix run fail mid-search.
- Before the user books, tell them to confirm the top result on the operating airline's own site.
