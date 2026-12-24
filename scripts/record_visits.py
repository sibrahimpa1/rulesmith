"""Record demo_data/visits/: the next days of the fictional chandlery, captured with the real browser.

The live demo has no server and cannot open a page, so its "Run now" reads these captures one after another.

  uv run python scripts/record_visits.py
"""

from __future__ import annotations

import os
import shutil

os.environ["RULESMITH_LLM"] = "heuristic"

from rulesmith import service, workbench
from rulesmith.demo_seed import RECORDED_URL, SOURCE
from rulesmith.demo_server import serve_demo
from rulesmith.engine import run_ruleset
from rulesmith.rules.models import RuleSet
from rulesmith.snapshots import Snapshots

APP, PAGE = "fathom-chandlery", "parts"
DAYS = range(14, 18)


def main() -> None:
    base_rules = RuleSet.model_validate_json((SOURCE / "registry" / APP / PAGE / "v0003.json").read_text())
    rules = workbench.apply_edits(
        base_rules,
        [
            workbench.Edit(target="container", entity="parts", selectors=[{"css": "[data-item]"}]),
            workbench.Edit(target="next", entity="parts", selectors=[{"css": '[aria-label="Next page"]'}]),
            workbench.Edit(target="field", entity="parts", field="sku", selectors=[{"xpath": ".", "attr": "data-item"}]),
        ],
    )  # fmt: skip
    shutil.rmtree(SOURCE / "visits", ignore_errors=True)
    out = Snapshots(SOURCE / "visits")
    with serve_demo() as base:
        os.environ["RULESMITH_DEMO_URL"] = base
        os.environ["RULESMITH_ALLOW_HOSTS"] = base.split("/")[2]
        with service.Browser() as b:
            for day in DAYS:
                run = run_ruleset(
                    rules, b, url=f"{base}/chandlery/index.html?day={day}", screenshot="jpeg", max_detail=0
                )
                snap = out.save(APP, PAGE, f"day-{day}", run.shots)
                meta = snap.path / "meta.json"
                meta.write_text(meta.read_text().replace(base, RECORDED_URL))
                print(day, len(run.entities["parts"].records), "records,", len(run.shots[PAGE]), "pages")


if __name__ == "__main__":
    main()
