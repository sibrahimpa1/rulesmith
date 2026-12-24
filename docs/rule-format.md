# The `rulesmith/v1` rule format

A **RuleSet** tells a scraping engine how to get business entities out of one web application
flow: which pages to open, which browser steps make the data appear, and how to read every field.
The format is defined by Pydantic models in [`src/rulesmith/rules/models.py`](../src/rulesmith/rules/models.py);
the JSON Schema in [`schemas/ruleset.v1.json`](../schemas/ruleset.v1.json) is generated from them
(`rulesmith schema export`) and CI checks that the two stay in sync.

Complete, generated examples live in [`examples/rules/`](../examples/rules/).

## Structure

```text
RuleSet
├── format: "rulesmith/v1"          # format id (versioned)
├── app, name, version              # registry coordinates; version is bumped by the registry
├── generator {engine, at, repaired, notes}
├── start_page: "<page id>"
└── pages[]  PageRule
    ├── id, url, page_type          # list | detail | form | table | dashboard
    ├── actions[]                   # browser steps before extraction (login, open a tab, …)
    ├── wait_for[]                  # conditions for JS-rendered content
    └── entities[]  EntityRule
        ├── name, kind              # kind: single | list
        ├── container {selectors[]} # the repeated item element (list entities)
        ├── key                     # field that identifies a record (dedupe + alignment)
        ├── pagination              # next_button | url_param | infinite_scroll
        ├── detail                  # follow a link field into another page rule
        └── fields[]  FieldRule
            ├── name, type          # string | integer | number | boolean | date | url | email
            ├── selectors[]         # primary first, then fallbacks (max 3 generated)
            ├── transforms[]        # applied in order, then the value is coerced to `type`
            ├── required, multiple
            ├── confidence          # 0..1, refreshed on every validation
            └── profile             # baseline stats used for drift detection
```

## Selectors

```json
{"css": "[data-testid=\"product-card\"]", "attr": "text", "stability": 1.0, "strategy": "testid"}
{"xpath": "./*[@role=\"gridcell\"][count(ancestor::*[@role=\"grid\"][1]//*[@role=\"row\"][*[@role=\"columnheader\"]][1]/*[@role=\"columnheader\"][normalize-space(.)=\"Total\"]/preceding-sibling::*[@role=\"columnheader\"]) + 1]", "attr": "text", "strategy": "header"}
```

* Exactly one of `css` / `xpath`. Inside a list entity, selectors are **relative to each item**
  (CSS is scoped to the item; XPath starts with `./`; `xpath: "."` is the item itself).
* `attr` is what to read: `text` (normalised text content), `html`, or any attribute
  (`href`, `value`, `data-sku`, `aria-label`, `datetime`, …).
* The extractor tries selectors in order and takes the first that yields a value that also
  survives the transforms, so fallbacks also cover type changes.
* `stability` / `strategy` are generator metadata. Preference order:
  `data-testid` (1.0) › `itemprop`/`name`/`data-*` (0.95) › label- or header-anchored XPath (0.9) ›
  `aria-label` (0.85) › non-generated `#id` (0.85) › semantic class (0.75) › tag (0.55) › structural (0.4).
  Hashed classes (`css-1x2y3z`, `sc-…`, CSS-module hashes) and numeric ids are never used.

Label/header anchoring is what makes rules survive layout changes:

| Pattern | Generated XPath |
|---|---|
| `<dt>Email</dt><dd>…</dd>` | `//dt[normalize-space(.)="Email"]/following-sibling::dd[1]` |
| `<th>Brand</th><td>…</td>` | `//tr[th[normalize-space(.)="Brand"]]/td[1]` |
| `<span class="label">Position</span><span>…</span>` | `//*[normalize-space(text())="Position"]/following-sibling::*[1]` |
| table / ARIA grid column | `./td[count(<header row>/th[normalize-space(.)="Date"]/preceding-sibling::th) + 1]` |

## Transforms

| `op` | Example | Result |
|---|---|---|
| `strip` | `"  Tents \n"` | `"Tents"` |
| `parse_number` | `"$1,299.00"`, `"€48.500,00"`, `"-$45.00"`, `"($45.00)"`, `"Rated 4.5 out of 5"` | `1299.0`, `48500.0`, `-45.0`, `-45.0`, `4.5` |
| | `{"decimal": ","}` on `"1.299 €"` | `1299.0` |
| `parse_int` | `"(1006)"`, `"1,284"`, `"1.284"` | `1006`, `1284`, `1284` |
| `parse_bool` | `{"true_values": ["in stock"]}` on `"Out of stock"` | `false` |
| `parse_date` | `"Nov 3, 2026"`, `{"dayfirst": true}` on `"14 Mar 2026"` | `"2026-11-03"`, `"2026-03-14"` |
| `strip_prefix` | `{"prefix": "mailto:"}` | `"amelia@…"` |
| `regex` | `{"pattern": "#(\\d+)", "group": 1}` | first match / group |
| `replace`, `lowercase`, `absolute_url`, `default` | | |

Rules are written from a whole column: one `48,50 €` sets the decimal comma for every price, and one `13/02/2026` puts
the day first for every date. A date without a year is in this year, one without a day is the first of the month, and a
text without a month ("3 days ago") is not a date.

## Actions and wait conditions

```json
"actions": [
  {"type": "fill", "selector": {"css": "#username"}, "value": "${CRM_USER:-demo}"},
  {"type": "click", "selector": {"css": "button[type=submit]"}},
  {"type": "click", "selector": {"xpath": "//*[@role=\"tab\"][normalize-space(.)=\"Activity\"]"},
   "description": "open the 'Activity' tab"}
],
"wait_for": [{"type": "selector", "selector": {"css": "[data-testid=\"product-card\"]"}, "timeout_ms": 10000}]
```

`${VAR}` / `${VAR:-default}` in `value` is expanded from the environment at run time, so
credentials never live in the rules. Tab actions are discovered automatically during exploration
(ARIA `role=tab` controls whose panels load lazily).

## Pagination and list → detail

```json
"pagination": {"type": "next_button", "next": [{"css": "button[rel=next]"}], "max_pages": 10},
"detail": {"link_field": "url", "page": "product", "max_items": 25}
```

`next_button` clicks until the control is gone/disabled or the content stops changing;
`url_param` sets `?page=N`; `infinite_scroll` scrolls until the height stops growing.
`detail` follows each record's link field and extracts it with another page rule of the same set.

## Profiles (drift baseline)

After validation each field stores a profile, e.g.

```json
"profile": {"records": 24, "coverage": 1.0, "primary_rate": 1.0, "shape": "currency",
            "distinct": 22, "samples": ["19.99", "249.0", "…"], "raw_samples": ["$19.99", "…"]}
```

`rulesmith drift` compares a live run with these numbers (coverage drop, fallback use, type errors,
record count) and the label-free repair uses them to recognise the same field in a new layout.

## Adapters

The client engine does not have to speak `rulesmith/v1`: `rulesmith export APP PAGE --adapter …`

| Adapter | Output |
|---|---|
| `native` | the rule set itself (`rulesmith/v1` JSON) |
| `crawl4ai` | Crawl4AI `JsonCssExtractionStrategy` / `JsonXPathExtractionStrategy` schemas, transforms kept under `x-rulesmith-transforms` |
| `scrapy` | a ready-to-run Scrapy + scrapy-playwright spider that embeds the rules |

Adapters are plain classes with an `export(ruleset) -> str` method, registered through the
`rulesmith.adapters` entry-point group, so a client-specific format is a small plugin package.
