# Rulesmith

**An AI agent that explores a web application, understands its data, and writes the scraping rules for you, then tests them, repairs them, and keeps them working after the next release.**

Point it at a page and a business schema ("I need products with name, price, rating, stock…").
Rulesmith drives a real browser, finds the data on the page, writes versioned JSON extraction
rules with stable selectors and fallbacks, checks them against the live app, scores each field,
and repairs the fields that fail. When the target app ships a redesign, it notices the drift and
proposes a fixed rule set with a diff.

It runs with or without an API key. With an `ANTHROPIC_API_KEY` it uses a Claude tool-use agent
(`claude-opus-5-5`); without one it uses a heuristic engine built into the project, so the tests,
the demo and CI need no key at all.

![Detected elements highlighted on the page screenshot](docs/screenshots/ui-detected-elements.png)

## Results

`rulesmith eval` runs everything against the bundled demo apps and scores the output against
hand-labelled ground truth. These are the real numbers from the run committed in
[`eval/results-heuristic.md`](eval/results-heuristic.md) (offline engine, no API key):

| Scenario | App / page | Fields | Records | Accuracy before repair | After self-repair | Repairs |
|---|---|---:|---:|---:|---:|---:|
| generate | northwind-ops / dashboard (KPI tiles + ARIA grid) | 10 | 16 | 100.0% | **100.0%** | 0 |
| generate | northwind-shop / catalog (JS-rendered, 3 pages) | 8 | 24 | 100.0% | **100.0%** | 0 |
| generate | northwind-shop / product (detail page) | 7 | 1 | 100.0% | **100.0%** | 0 |
| generate | pipeline-crm / contact (login + lazy tab) | 14 | 7 | 100.0% | **100.0%** | 0 |
| drift, repair with labels | northwind-shop **v2** / catalog | 8 | 24 | 0.0% | **100.0%** | 10 |
| drift, repair **without** labels | northwind-shop **v2** / catalog | 8 | 24 | 0.0% | **100.0%** | 10 |
| drift, repair with labels | pipeline-crm **v2** / contact | 14 | 7 | 21.4% | **100.0%** | 12 |
| drift, repair **without** labels | pipeline-crm **v2** / contact | 14 | 7 | 21.4% | **100.0%** | 12 |

* **generate**: rules generated from scratch for each app. Before repair, they are already at
  100% on these apps, so the repair loop has nothing to fix there.
* **drift**: the v1 rules are run against a breaking release of the same app, then
  self-repaired. *Without labels* means the repair never sees the ground truth. It relies only on
  coverage, type checks and the field profiles saved at generation time. The result is still
  scored against the labels afterwards.
  * `shop-v2` moved to CSS-in-JS: hashed class names, renamed test ids, new wrappers, the
    "Next" button became an icon, "In stock" became "Available", and the rating moved to `data-rating`.
  * `crm-v2` relabelled every field ("Email" became "E-mail address", "Phone" became "Mobile", …),
    replaced the `<dl>` with generic divs, and turned the activity table into a timeline list.

## What it does

1. **Explore.** Playwright opens the app, runs the configured login steps, waits for JS-rendered
   content (network idle + a DOM-stability check), clicks through ARIA tabs to find lazily loaded
   panels, and follows pagination and detail links. Each state is captured as annotated HTML,
   element bounding boxes, an accessibility snapshot and a full-page screenshot. `robots.txt` is
   respected.
2. **Understand.** It classifies the page (list, detail, form, table, dashboard) and finds data
   regions: repeated cards, tables and ARIA grids with their column headers, label/value pairs
   (`dt/dd`, `th/td`, `label[for]`, "Label:" value, KPI tiles), pagination controls and buttons.
   Each region is mapped to the business schema using label tokens, synonyms, value types and
   reusable schema components. With no schema, it infers one and asks for approval.
3. **Generate.** It writes `rulesmith/v1` rules, documented in
   [docs/rule-format.md](docs/rule-format.md) and defined by Pydantic models plus a JSON Schema.
   The rules include containers, up to 3 selectors per field (stable attributes first, then label-
   or header-anchored XPath, never hashed classes), transforms, types, pagination, list→detail
   relations, wait conditions and actions. Every selector is **verified against the captured DOM**
   before it is kept.
4. **Validate and self-correct.** A reference extractor runs the rules in the browser and
   scores each field (accuracy against labels or LLM-read ground truth, coverage, type validity,
   fallback use, confidence). Failing fields are diagnosed (`container_missing`, `no_match`,
   `wrong_value`, `type_error`, `partial`) and repaired: fallbacks are promoted, the field is
   re-anchored on its labelled values (transforms such as boolean mappings are learned too) or
   re-mapped semantically, and the agent is asked for candidates when Claude is enabled. Each
   change is re-tested live, with exponential backoff between iterations.
5. **Maintain.** `rulesmith drift` compares a live run with each field's baseline profile,
   proposes a repaired version (status `proposed`), and shows a semantic change list and a
   unified diff. You review it, then promote it.
6. **Multi-app.** Each app has its own config (`apps/*.yaml`) with URLs, login steps, schema and
   labels. Schema components are reusable (`component: money`), rules live in a versioned
   registry, and output adapters are pluggable.

## Architecture

```mermaid
flowchart LR
  subgraph Inputs
    CFG[apps/*.yaml<br/>URL, login steps, labels]
    SCH[Business schema<br/>+ reusable components]
  end
  subgraph Explore
    PW[Playwright Chromium<br/>actions · waits · tabs · pagination]
    CAP[Capture<br/>annotated HTML · boxes · ARIA · screenshot]
  end
  subgraph Understand & Generate
    H[Heuristic analyzer<br/>regions · slots · page type]
    AG[Claude agent<br/>tool use: query_selector · preview_rules · submit_rules]
    MAP[Schema mapping]
    SEL[Selector generator<br/>stability-ranked + DOM-verified]
  end
  subgraph Validate & Repair
    EX[Reference extractor<br/>parsel CSS/XPath + transforms]
    SC[Scorer<br/>labels / LLM truth / consistency]
    RP[Repair loop<br/>promote · value anchor · semantic · LLM]
  end
  REG[(Registry<br/>versions · reports · screenshots)]
  AD[Adapters<br/>native · crawl4ai · scrapy · plugins]
  OUT[CLI · FastAPI · Web UI]

  CFG --> PW --> CAP --> H --> MAP --> SEL
  SCH --> MAP
  CAP --> AG --> SEL
  SEL --> EX --> SC --> RP --> EX
  SC --> REG --> AD
  REG --> OUT
  REG -- drift check --> EX
```

| Module | Responsibility |
|---|---|
| `browser.py` | Playwright session, actions, soft/hard waits, pagination, tab discovery, robots.txt |
| `analyze/heuristic.py` | regions, slots, label tokens, page classification |
| `analyze/mapping.py` | schema ↔ slot assignment, schema inference |
| `analyze/selectors.py` | candidate generation, hashed-class detection, verification |
| `analyze/generator.py` | builds `EntityRule` / `PageRule` from matches |
| `llm/agent.py`, `llm/client.py` | Claude tool-use agent (generate, repair, LLM-read truth), record/replay |
| `engine.py` | reference extractor (pure HTML extraction + browser run with detail pages) |
| `scoring.py`, `repair.py`, `maintain.py` | per-field metrics, repair loop, drift detection and diffs |
| `registry.py`, `adapters/` | versioned storage, output formats |
| `cli.py`, `api.py`, `web/` | interfaces |

## Quick start

```bash
git clone https://github.com/sibrahimpa1/rulesmith && cd rulesmith
uv sync
uv run playwright install chromium
```

```bash
uv run rulesmith eval
```

The eval starts the demo apps on a free port, generates, validates and repairs everything, and
writes `eval/results-heuristic.md`.

Generate rules for a configured app. The demo apps start automatically on `127.0.0.1:8640`:

```bash
uv run rulesmith generate --app northwind-shop --page catalog
```

Simulate a release and let the agent detect the drift and propose a fix:

```bash
uv run rulesmith drift northwind-shop catalog --url http://127.0.0.1:8640/demo/shop-v2/index.html
```

```bash
uv run rulesmith registry promote northwind-shop catalog 2
```

Any URL plus your own schema (or none, in which case it infers one and asks for approval):

```bash
uv run rulesmith generate https://example.com/products --schema schemas/my_products.yaml --app shop --page products
```

Other commands:

```bash
uv run rulesmith validate pipeline-crm contact --data
uv run rulesmith repair northwind-ops dashboard
uv run rulesmith export northwind-shop catalog --adapter crawl4ai
uv run rulesmith schema export
```

### Web UI and API

```bash
uv run rulesmith serve
```

Then open <http://127.0.0.1:8640>. The demo apps are served by the same process under `/demo/`,
and the OpenAPI docs are at `/docs`.

The UI shows the page screenshot with every detected field highlighted (hover a box to see its
value), the generated JSON through any adapter, per-field accuracy with the selector chain, and
the repair log with the diff of a proposed version.

| | |
|---|---|
| ![Per-field accuracy](docs/screenshots/ui-accuracy.png) | ![Drift repair](docs/screenshots/ui-drift-repair.png) |
| ![Rules JSON](docs/screenshots/ui-rules-json.png) | ![Dashboard page](docs/screenshots/ui-dashboard.png) |

API: `POST /api/jobs` with `{"op": "generate|validate|repair|drift", "app": "...", "page": "...", "url": null}`,
poll `GET /api/jobs/{id}`, then read results under `/api/registry/{app}/{page}`, and export with
`/api/registry/{app}/{page}/v/{n}/export?adapter=crawl4ai`.

### Docker

```bash
docker build -t rulesmith .
docker run -p 8640:8640 -v rulesmith-data:/data -e RULESMITH_TOKEN="$(openssl rand -hex 24)" rulesmith
```

The container runs as an unprivileged user and refuses to start without a token.

## Security

* **Where the crawler may go.** All browser and robots.txt traffic passes a small built-in proxy that resolves
  each name once, refuses private, loopback and link-local addresses, and connects to the address it checked.
  Redirects, iframes and `fetch()` calls inside a crawled page go the same way. Private hosts need
  `RULESMITH_ALLOW_HOSTS`.
* **Logins.** `${VAR}` expands only if that app's own steps name it, and is typed only into that app's origin.
  When Claude writes the rules, the browser steps it may add are limited to clicks, scrolls and waits.
* **Access.** `RULESMITH_TOKEN` gives full access, `RULESMITH_VIEW_TOKEN` read only. Without a token the server
  binds to loopback only and checks the Host and Origin headers.
* **Politeness.** Page loads are spaced per host, `Crawl-delay` is honoured, robots.txt that answers 5xx means
  stop, 429 and 503 end the run, and each run has a page, time and download limit.
* **Jobs.** Stored in SQLite with a lease. A job whose worker died is run again once, and saving a version is
  idempotent per job.

## Using Claude

Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`. `RULESMITH_LLM=auto` (the default)
then switches to the Claude engine:

* Exploration results go to a **tool-use agent** (`claude-opus-5-5`, adaptive thinking,
  streaming). The agent receives the screenshot, the accessibility snapshot, the cleaned HTML and
  the heuristic pre-analysis. It inspects the real DOM with `query_selector` and `get_html`, dry-runs
  drafts with `preview_rules`, and submits a `PageRule`. That rule is validated by the same
  Pydantic models and scorer as the heuristic output, so a bad answer comes back to the model as a
  tool error. The agent never sees the labels.
* During repair, the agent proposes selectors for failing fields with `test_field` and
  `submit_field`. Its candidates compete with the heuristic ones under the same scoring.
* `rulesmith validate APP PAGE --truth llm` has Claude read the expected values from the page
  (structured JSON output). This gives an accuracy score for apps that have no labelled fixture.
* Requests use the API's server-side refusal fallback (`fallbacks: "default"`), SDK retries plus
  tenacity backoff, and they fall back to the heuristic engine if the API is unavailable.
* `RULESMITH_RECORD=1` saves every response to `recordings/`. `RULESMITH_LLM=replay` then replays
  them without network access, so a Claude run can be reproduced in CI.

The Claude path is covered by tests that use a scripted client and record/replay. The numbers
above come from the offline engine. Run `uv run rulesmith eval --engine claude` with a key to get
the Claude numbers.

## Adding an app

```yaml
# apps/acme-portal.yaml
name: acme-portal
base_url: https://portal.acme.example
pages:
  - id: invoices
    url: "{base_url}/invoices"
    schema: ../schemas/acme_invoices.yaml        # fields reuse `component: money`, `date`, `email`, …
    ground_truth: ../labels/acme-invoices.json   # optional, enables labelled accuracy
    steps:
      - {type: fill, selector: {css: "#email"}, value: "${ACME_USER}"}
      - {type: fill, selector: {css: "#password"}, value: "${ACME_PASSWORD}"}
      - {type: click, selector: {css: "button[type=submit]"}}
```

Only point Rulesmith at sites you are allowed to scrape. It honours `robots.txt` and has no
CAPTCHA or anti-bot bypassing.

## Development

```bash
uv run pytest
uv run ruff check src tests scripts
uv run mypy
uv run python scripts/capture_fixtures.py
uv run python scripts/gen_demo_data.py
```

`pytest` runs offline tests plus end-to-end tests in a real Chromium. `capture_fixtures.py`
refreshes the HTML fixtures used by the offline tests, and `gen_demo_data.py` regenerates the demo
data and labels.

CI (GitHub Actions) runs lint, format check, mypy, all tests in a real Chromium, the full eval
(uploaded as an artifact), and a Docker build with a smoke test.

## Author

**Senka Ibrahimpašić**
GitHub [@sibrahimpa1](https://github.com/sibrahimpa1)

Licensed under the [MIT License](LICENSE).
