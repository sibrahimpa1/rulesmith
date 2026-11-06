"""Generate the deterministic data + labelled ground truth for the bundled demo apps.

Run with `uv run python scripts/gen_demo_data.py`. The output is committed, so this only
needs to run again if the demo data changes.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "demo_apps"
rng = random.Random(42)

CATEGORIES = ["Tents", "Backpacks", "Sleeping bags", "Footwear", "Cookware", "Lighting"]
ADJ = ["Alpine", "Ridgeline", "Summit", "Trailhead", "Cascade", "Boreal", "Granite", "Tundra"]
NOUN = {
    "Tents": ["Dome Tent 2P", "Ultralight Shelter", "Basecamp Tent 4P", "Bivy"],
    "Backpacks": ["Daypack 28L", "Trekking Pack 55L", "Hydration Pack", "Summit Bag 40L"],
    "Sleeping bags": ["Down Bag -5°C", "Synthetic Quilt", "Mummy Bag 0°C", "Liner"],
    "Footwear": ["Trail Runner", "Hiking Boot GTX", "Approach Shoe", "Camp Sandal"],
    "Cookware": ["Titanium Pot 900ml", "Stove Kit", "Mug Set", "Pan & Lid"],
    "Lighting": ["Headlamp 400lm", "Lantern", "Bike Light", "Rechargeable Torch"],
}
BRANDS = ["Ridgeline", "Fjordhaus", "Northwind", "Kestrel", "Polaris"]


def products() -> list[dict]:
    out = []
    for i in range(1, 25):
        cat = CATEGORIES[(i - 1) % len(CATEGORIES)]
        name = f"{rng.choice(ADJ)} {NOUN[cat][(i - 1) // len(CATEGORIES) % 4]}"
        price = round(rng.choice([19, 29, 49, 79, 129, 189, 249, 399, 1299]) + rng.choice([0, 0.5, 0.99]), 2)
        warranty = rng.choice([1, 2, 3, 5])
        out.append(
            {
                "id": i,
                "sku": f"NW-{1000 + i}",
                "name": name,
                "category": cat,
                "price": price,
                "old_price": round(price * 1.2, 2) if i % 5 == 0 else None,
                "rating": round(rng.choice([3.5, 4.0, 4.2, 4.5, 4.7, 4.9]), 1),
                "reviews": rng.randint(3, 2400),
                "in_stock": i % 4 != 0,
                "brand": rng.choice(BRANDS),
                "weight_kg": round(rng.uniform(0.1, 4.5), 2),
                "warranty_years": warranty,
                "description": f"The {name} is built for long days outdoors: tested in the field, "
                f"repairable, and backed by a {warranty}-year warranty.",
            }
        )
    return out


def contacts() -> list[dict]:
    people = [
        ("Amelia Hart", "VP Operations", "Fjord Logistics", "Negotiation", 48500),
        ("Jonas Weber", "Head of IT", "Kestrel Bank", "Qualified", 120000),
        ("Lina Petrović", "Procurement Lead", "Adriatic Foods", "Proposal", 23750),
    ]
    out = []
    for i, (name, title, company, stage, value) in enumerate(people, start=1):
        first = name.split()[0].lower()
        created = date(2026, 3, 14) + timedelta(days=17 * i)
        acts = []
        for j in range(6):
            d = created + timedelta(days=5 * j + 2)
            acts.append(
                {
                    "date": d.isoformat(),
                    "type": ["Call", "Email", "Meeting", "Demo", "Email", "Call"][j],
                    "subject": [
                        "Intro call",
                        "Sent pricing deck",
                        "On-site workshop",
                        "Product demo for ops team",
                        "Follow-up on security review",
                        "Contract terms",
                    ][j],
                    "outcome": ["Positive", "No reply", "Positive", "Positive", "Pending", "Pending"][j],
                }
            )
        out.append(
            {
                "id": i,
                "full_name": name,
                "job_title": title,
                "company": company,
                "email": f"{first}@{company.split()[0].lower()}.example",
                "phone": f"+387 61 {200 + i * 11:03d} {400 + i * 7:03d}",
                "owner": ["Senka I.", "Marko D.", "Senka I."][i - 1],
                "stage": stage,
                "deal_value": value,
                "created_at": created.isoformat(),
                "lead_score": [82, 67, 91][i - 1],
                "activities": acts,
            }
        )
    return out


def orders() -> dict:
    statuses = ["Paid", "Shipped", "Pending", "Refunded", "Delivered"]
    customers = [
        "Mia Novak",
        "Luka Horvat",
        "Ema Kovač",
        "Ivan Babić",
        "Sara Jurić",
        "Noah Berg",
        "Ana Šimić",
    ]
    rows = []
    for i in range(15):
        d = date(2026, 11, 5) - timedelta(days=i // 2)
        rows.append(
            {
                "order_id": f"#{10250 - i}",
                "customer": customers[i % len(customers)],
                "date": d.isoformat(),
                "status": statuses[(i * 3) % len(statuses)],
                "items": 1 + (i * 7) % 5,
                "total": round(35 + ((i * 7919) % 900) + ((i * 13) % 100) / 100, 2),
            }
        )
    kpis = {"revenue": 48210.5, "orders": 1284, "conversion_rate": 3.2, "avg_order_value": 37.55}
    return {"kpis": kpis, "orders": rows}


def main() -> None:
    prods = products()
    crm = contacts()
    ops = orders()
    (ROOT / "shop" / "data").mkdir(parents=True, exist_ok=True)
    (ROOT / "crm" / "data").mkdir(parents=True, exist_ok=True)
    (ROOT / "ops" / "data").mkdir(parents=True, exist_ok=True)
    (ROOT / "shop" / "data" / "products.json").write_text(json.dumps(prods, indent=1, ensure_ascii=False))
    (ROOT / "crm" / "data" / "contacts.json").write_text(json.dumps(crm, indent=1, ensure_ascii=False))
    (ROOT / "ops" / "data" / "dashboard.json").write_text(json.dumps(ops, indent=1, ensure_ascii=False))

    gt = ROOT / "ground_truth"
    gt.mkdir(exist_ok=True)
    catalog = {
        "products": [
            {
                "sku": p["sku"],
                "name": p["name"],
                "category": p["category"],
                "price": p["price"],
                "rating": p["rating"],
                "review_count": p["reviews"],
                "in_stock": p["in_stock"],
                "url": f"product.html?id={p['id']}",
            }
            for p in prods
        ],
    }
    (gt / "shop-catalog.json").write_text(json.dumps(catalog, indent=1, ensure_ascii=False))
    p1 = prods[0]
    detail = {
        "product": {
            "sku": p1["sku"],
            "name": p1["name"],
            "price": p1["price"],
            "brand": p1["brand"],
            "weight_kg": p1["weight_kg"],
            "warranty_years": p1["warranty_years"],
            "description": p1["description"],
        }
    }
    (gt / "shop-product.json").write_text(json.dumps(detail, indent=1, ensure_ascii=False))
    c = crm[0]
    contact = {
        "contact": {k: c[k] for k in c if k not in ("id", "activities")},
        "activities": c["activities"],
    }
    (gt / "crm-contact.json").write_text(json.dumps(contact, indent=1, ensure_ascii=False))
    (gt / "ops-dashboard.json").write_text(json.dumps(ops, indent=1, ensure_ascii=False))
    print("demo data written to", ROOT)


if __name__ == "__main__":
    main()
