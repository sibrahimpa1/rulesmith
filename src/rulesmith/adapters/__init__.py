"""Output adapters: translate a rulesmith/v1 RuleSet into another engine's rule format.

Third-party adapters register under the `rulesmith.adapters` entry-point group:

    [project.entry-points."rulesmith.adapters"]
    acme = "acme_rules.adapter:AcmeAdapter"
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Protocol

from rulesmith.rules.models import RuleSet


class Adapter(Protocol):
    name: str
    description: str
    media_type: str
    extension: str

    def export(self, ruleset: RuleSet) -> str: ...


def available() -> dict[str, type]:
    from rulesmith.adapters.crawl4ai import Crawl4AIAdapter
    from rulesmith.adapters.native import NativeAdapter
    from rulesmith.adapters.scrapy import ScrapyAdapter

    found: dict[str, type] = {"native": NativeAdapter, "crawl4ai": Crawl4AIAdapter, "scrapy": ScrapyAdapter}
    for ep in entry_points(group="rulesmith.adapters"):
        if ep.name not in found:
            try:
                found[ep.name] = ep.load()
            except Exception:  # a broken plugin must not break the CLI
                continue
    return found


def get_adapter(name: str) -> Adapter:
    adapters = available()
    if name not in adapters:
        raise KeyError(f"unknown adapter '{name}' (available: {', '.join(adapters)})")
    return adapters[name]()
