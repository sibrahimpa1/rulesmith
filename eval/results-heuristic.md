| Scenario | App / page | Engine | Fields | Records | Accuracy before repair | After self-repair | Repairs | Time |
|---|---|---|---:|---:|---:|---:|---:|---:|
| generate | northwind-ops / dashboard | heuristic | 10 | 16 | 100.0% | **100.0%** | 0 | 3.7s |
| generate | northwind-shop / catalog | heuristic | 8 | 24 | 100.0% | **100.0%** | 0 | 12.6s |
| generate | northwind-shop / product | heuristic | 7 | 1 | 100.0% | **100.0%** | 0 | 3.4s |
| generate | pipeline-crm / contact | heuristic | 14 | 7 | 100.0% | **100.0%** | 0 | 7.8s |
| drift (labels) | northwind-shop-v2 / catalog | heuristic | 8 | 24 | 0.0% | **100.0%** | 10 | 21.5s |
| drift (no labels) | northwind-shop-v2 / catalog | heuristic | 8 | 24 | 0.0% | **100.0%** | 10 | 21.7s |
| drift (labels) | pipeline-crm-v2 / contact | heuristic | 14 | 7 | 21.4% | **100.0%** | 12 | 20.8s |
| drift (no labels) | pipeline-crm-v2 / contact | heuristic | 14 | 7 | 21.4% | **100.0%** | 12 | 20.9s |
