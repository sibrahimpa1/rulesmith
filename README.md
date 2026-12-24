# Rulesmith

Writes the extraction rules for a web page, watches the data they produce, and gets them working again when
the site changes.

[**Live demo**](https://sibrahimpa1.github.io/rulesmith/)

![Repairing rules on a redesigned page](docs/screenshots/workbench.png)

![All watched pages, with one held](docs/screenshots/overview.png)

- **Generate.** Point it at a page and a schema. It drives a real browser, finds the records, and writes
  versioned JSON rules with fallbacks for every field.
- **Monitor.** Each scheduled visit is captured and checked against earlier runs. Data that looks wrong is held,
  and the last good data stays published.
- **Repair.** Click a value on the captured page, or let it repair everything at once. Every edit shows the
  values it reads, what it would have read on past runs, and how much page change it survives.
- **Fill gaps.** Held visits keep their pages. Once the rules work again, one click reads those days again, checks them
  and puts them in the history of every record.
- **Release.** New rules run next to the active ones first. A failed check stops them. If they fail right after
  going live and the old rules would not, the old rules come back.

It works without an API key. With `ANTHROPIC_API_KEY` set, a Claude tool-use agent writes the rules instead of the
built-in heuristics; validation, monitoring and releases are the same code either way.

## Run it

```bash
git clone https://github.com/sibrahimpa1/rulesmith && cd rulesmith
uv sync
uv run playwright install chromium
uv run rulesmith serve
```

Open <http://127.0.0.1:8640>. The first start loads a demo history for four fictional sites. One of them, Fathom
Chandlery, has just been redesigned and its latest run is held. `RULESMITH_SEED=0` starts empty.

The demo history was recorded by `scripts/build_demo.py`, which runs the real pipeline over two simulated weeks. The
sites and every name on them are made up.

The live demo is the same UI without a server: `site/` runs the engine in the browser on the recorded pages, and "Run
now" reads the next recorded day of the shop. Tests hold every result to what the Python engine returns.

```bash
uv run python scripts/build_site.py        # writes dist/
python -m http.server -d dist
```

With Docker (refuses to start without a token):

```bash
docker build -t rulesmith .
docker run -p 8640:8640 -v rulesmith-data:/data -e RULESMITH_TOKEN="$(openssl rand -hex 24)" rulesmith
```

Command line:

```bash
uv run rulesmith generate --app northwind-shop --page catalog
uv run rulesmith run northwind-shop catalog              # visit, check, publish or hold (exit code 2)
uv run rulesmith drift northwind-shop catalog --url http://127.0.0.1:8640/demo/shop-v2/index.html
uv run rulesmith export northwind-shop catalog --adapter crawl4ai
uv run rulesmith generate https://example.com/products --schema schemas/my_products.yaml --app shop --page products
```

## Notable parts

**Wrong data is worse than no data.** A run is compared with earlier good runs: record count, missing fields, values of
the wrong type, one value on every record, and prices that jump more than three times over or fall to zero. Each finding says whether
the page layout moved (fix the rules) or stayed the same (the site itself is wrong).

![A run held because of a price feed error](docs/screenshots/held-run.png)

**Strength is tested, not guessed.** The captured page is changed the way front-end releases change pages: classes and
test ids renamed, wrappers and badges added, blocks reordered, labels reworded. Selectors run on every variant, and strength
is the weighted share they survive. The best chain of up to three selectors is found by trying every ordered combination
of the leading candidates, where silently reading another element counts against a chain twice as much as a miss.

**Repair checks itself against known records.** After a redesign two numbers can both look like a stock count. The
records have the same keys as last time, so the right element is the one that still says roughly what it said.

**Releases separate bad rules from a bad day.** A canary is judged on the same visit as the active version. If the
site's own data looks wrong, the verdict is put on hold and the run does not count for or against it.

![Release history with a stopped canary](docs/screenshots/releases.png)

**A broken day is not a lost day.** The history shows one value of every record on every visit. Held visits are read again
from their stored pages with the active version, the one in release or an earlier active one, and pass the same checks
against the visits before them. A day with a real error on the site stays held. If the old rules could not reach page two,
the first page fills the history only and never replaces the published data. What was held is kept, so a fill can be undone.

![A record's price over two weeks with one visit read again](docs/screenshots/history.png)

**Drafts merge.** A draft is a base version plus a list of edits. Saving on top of a version that moved on carries over
edits to untouched fields and reports the ones that clash.

## Results on the demo sites

From [`eval/results-heuristic.md`](eval/results-heuristic.md), built-in engine, scored against labelled data. Labelled
fields without a rule count as wrong.

| Scenario | Page | Before repair | After |
|---|---|---:|---:|
| generate | all five demo pages | 100% | 100% |
| new release, repaired without labels | shop catalogue, hashed classes and renamed test ids | 0% | 100% |
| new release, repaired without labels | CRM contact, every label reworded | 21.4% | 100% |

These sites were built for this project, so read the numbers as a regression check and not as a promise about the open
web. `uv run rulesmith eval` reproduces them.

## How it fits together

```mermaid
flowchart LR
  S[Schedule or Run now] --> J[(Job queue<br/>SQLite)] --> B[Browser behind<br/>the network guard]
  B --> C[(Captures<br/>HTML, boxes, picture)]
  C --> X[Extractor]
  R[(Rule versions)] --> X
  X --> Q{Quality checks}
  Q -->|ok| P[(Published data)]
  Q -->|fail| H[Held]
  X --> K[Canary verdict] --> R
  C --> W[Workbench<br/>pick, impact, strength, repair] --> R
```

| Module | What it does |
|---|---|
| `analyze/`, `pipeline.py`, `llm/` | find records and fields, write rules, optional Claude agent |
| `engine.py` | runs rules in the browser, or replays them on a capture |
| `quality.py`, `monitor.py` | checks, held data, canary state machine, schedule |
| `history.py` | records over time, held visits read again from their pages |
| `workbench.py`, `strength.py` | edits on captures, impact on past runs, selector strength |
| `guard.py`, `auth.py` | crawler network guard, politeness and budgets, sign-in |
| `store.py`, `jobs.py`, `registry.py`, `snapshots.py` | SQLite state, leased jobs, rule versions, captures |

The rule format is documented in [docs/rule-format.md](docs/rule-format.md). The API schema is at `/openapi.json`.

Choices worth knowing:

- The workbench runs on stored captures, so trying an idea never visits the site.
- The UI shows a picture of the captured page with boxes on top. Captured HTML is never sent to your browser.
- One SQLite file and one worker. That fits one machine and keeps a page from overlapping itself.

## Security

- All crawler traffic goes through a built-in proxy that resolves each name once, refuses private, loopback and
  link-local addresses, and connects to the address it checked. Redirects and requests made by the page go the same way.
  Private hosts need `RULESMITH_ALLOW_HOSTS`.
- Login values expand only in the app that names them and are typed only into that app's origin.
- `RULESMITH_TOKEN` gives full access, `RULESMITH_VIEW_TOKEN` read only. Without a token the server listens on this
  computer only and checks the Host and Origin headers.
- Page loads are spaced per host, robots.txt and `Crawl-delay` are followed, 429 and 503 end the run, and every run has
  a page, time and download limit. A site that is down counts as a failed visit, never against the rules. A page that
  keeps failing backs off and then pauses.
- A job whose worker died is picked up again. Repeating it does not add a second version or count a canary run twice.
- CSV exports neutralise cells that a spreadsheet would run as a formula.

## Using Claude

Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`. The agent gets the screenshot, the accessibility tree, the
cleaned HTML and the heuristic pre-analysis, inspects the page with tools, and submits rules that pass through the same
validation as everything else. It never sees the labels, and the browser steps it may add are limited to clicks, scrolls
and waits. `RULESMITH_RECORD=1` saves responses and `RULESMITH_LLM=replay` replays them offline.

This path is tested with a scripted client. No results with a live model are included here.

## Adding a site

```yaml
# apps/acme-portal.yaml
name: acme-portal
base_url: https://portal.acme.example
pages:
  - id: invoices
    url: "{base_url}/invoices"
    schema: ../schemas/acme_invoices.yaml        # fields can reuse `component: money`, `date`, `email`
    ground_truth: ../labels/acme-invoices.json   # optional
    steps:
      - {type: fill, selector: {css: "#email"}, value: "${ACME_USER}"}
      - {type: fill, selector: {css: "#password"}, value: "${ACME_PASSWORD}"}
      - {type: click, selector: {css: "button[type=submit]"}}
```

## Limits

- Only for sites you are allowed to read. There is no CAPTCHA or bot-detection bypass.
- Quality checks need history. The first runs of a page are judged on missing required fields and types only.
- The history covers the last 30 visits, and the screen shows the first 500 records. Records without a key are only in the
  CSV. Only pages that were captured can be read again.
- A column like `03/04/2026` with no day above 12 is read month first, unless the dates are written with dots.
- The weights in the strength score are a judgement about how often each kind of change happens.
- The exported Scrapy spider is tested with a real browser and a stand-in for Scrapy itself.
- Two access levels, shared tokens, no user accounts.

## Development

```bash
uv run pytest
uv run ruff check . && uv run mypy
uv run python scripts/build_demo.py     # record the demo history again
uv run python scripts/screenshots.py    # against a freshly started server
```

By Senka Ibrahimpašić, [@sibrahimpa1](https://github.com/sibrahimpa1). [MIT License](LICENSE).
