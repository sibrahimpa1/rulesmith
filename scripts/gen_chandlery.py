"""Data and labels for the Fathom Chandlery demo store (fictional). Run: uv run python scripts/gen_chandlery.py"""

from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "demo_apps"
ROWS = """
Bow shackle 10 mm|Halden|shackle|11.90
Snap shackle, swivel|Norrsken|shackle|46.50
Halyard rope 10 mm, 30 m|Tidewell|rope|89.00
Mooring line 14 mm, 12 m|Tidewell|rope|54.00
Dock line snubber|Osprey Bay|rope|21.75
Single block 40 mm|Norrsken|block|34.90
Double block with becket|Norrsken|block|58.00
Snatch block 60 mm|Halden|block|96.40
Horn cleat 200 mm|Halden|cleat|18.20
Cam cleat, ball bearing|Norrsken|cleat|39.95
Jam cleat 6 to 10 mm|Osprey Bay|cleat|14.60
Bilge pump 1100 GPH|Kelpworks|pump|72.00
Manual bilge pump|Kelpworks|pump|49.50
Fresh water pump 12 V|Kelpworks|pump|118.00
LED anchor light|Lodestar|light|64.00
Tricolor masthead light|Lodestar|light|142.50
Cockpit courtesy light|Lodestar|light|17.90
Danforth anchor 8 kg|Halden|anchor|109.00
Plough anchor 12 kg|Halden|anchor|236.00
Folding grapnel 3 kg|Osprey Bay|anchor|32.40
Cylindrical fender 22 cm|Osprey Bay|fender|38.00
Round fender 45 cm|Osprey Bay|fender|61.50
Teak boat hook 2.1 m|Tidewell|hook|44.80
Telescopic boat hook|Tidewell|hook|27.30
"""


def items() -> list[dict]:
    out = []
    for i, line in enumerate(ROWS.strip().splitlines(), start=1):
        name, brand, kind, price = line.split("|")
        out.append({"sku": f"FC-{2040 + i * 3}", "name": name, "brand": brand, "kind": kind, "base": float(price),
                    "rating": [4.6, 4.2, 4.8, 3.9, 4.4, 4.7][i % 6], "stock": [14, 3, 48, 0, 22, 7, 120][i % 7]})  # fmt: skip
    return out


def price_on(item: dict, i: int, day: int) -> float:
    """Must match priceOn() in chandlery/index.html."""
    p = item["base"]
    for d in range(1, day + 1):
        if (i * 5 + d * 3) % 13 == 0:
            p = math.floor(p * (1.06 if (i + d) % 2 else 0.95) * 20 + 0.5) / 20
    return round(p, 2)


def main() -> None:
    data = items()
    (ROOT / "chandlery" / "items.json").write_text(json.dumps(data, indent=1) + "\n")
    day = 13
    truth = [
        {
            "sku": it["sku"],
            "name": it["name"],
            "brand": it["brand"],
            "price": price_on(it, i, day),
            "stock": max(0, it["stock"] - (day * (i % 3)) % 5),
            "rating": it["rating"],
            "url": f"item.html?sku={it['sku']}",
        }
        for i, it in enumerate(data)
    ]
    (ROOT / "ground_truth" / "chandlery-parts.json").write_text(json.dumps({"parts": truth}, indent=1) + "\n")


if __name__ == "__main__":
    main()
