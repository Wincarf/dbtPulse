# `examples/` — Reference Deliverable

This folder contains the **complete artifact set** produced by the `dbtPulse` agent for the reference business question:

> *"Create a dbt model showing 90-day rolling Customer Lifetime Value per customer, with quartile-based tiering for the Growth team."*

For the full narrative — challenge framing, how the agent uses DataHub, privacy-by-design, closed-loop contributions, security model, and demo video — see the **[project root README](../README.md)**.

---

## The Six Files

| # | File | What it proves |
|---|---|---|
| 1 | [`fct_customer_ltv_90d.sql`](fct_customer_ltv_90d.sql) | The agent writes production-grade dbt SQL — 7-CTE pipeline, incremental materialisation, inline DataHub metadata, **PII excluded from final SELECT**. |
| 2 | [`fct_customer_ltv_90d_schema.yml`](fct_customer_ltv_90d_schema.yml) | The agent enforces data quality + documentation — 48 schema tests, 27 column descriptions, 4 documented sources. |
| 3 | [`fct_customer_ltv_90d_tests.sql`](fct_customer_ltv_90d_tests.sql) | The agent goes beyond schema tests for cross-column logic — 10 singular data tests covering arithmetic, window bounds, flag logic, multiplier correctness. |
| 4 | [`validate_fct_customer_ltv_90d.py`](validate_fct_customer_ltv_90d.py) | The agent provides independent verification — runs pure SQL on SQLite (no dbt) and executes **15 checks**, including a PII leak guard. |
| 5 | [`add_ltv_metadata.py`](add_ltv_metadata.py) | The agent closes the loop by writing back to DataHub — 6 graph mutation types (tags, glossary, ownership, documentation, lineage, assertions). |
| 6 | [`IMPACT_REPORT_fct_customer_ltv_90d.md`](IMPACT_REPORT_fct_customer_ltv_90d.md) | The agent communicates trade-offs to stakeholders — 7 risks, 4 affected owners, mitigations, rollback plan. |

A second, simpler example is also included:

| File | What it proves |
|---|---|
| [`fct_orders_by_region_month.sql`](fct_orders_by_region_month.sql) | The agent handles simpler business questions too — monthly order volume and revenue by shipping region, single-CTE, materialised as a table. |
| [`fct_orders_by_region_month_schema.yml`](fct_orders_by_region_month_schema.yml) | Schema + tests for the above. |

---

## How to Run

See **§7 Quick Start** in the [project root README](../README.md). The short version, after `prerequisites/` has run:

```bash
set -a && source ../.env && set +a

dbt run --select fct_customer_ltv_90d
dbt test --select fct_customer_ltv_90d

python validate_fct_customer_ltv_90d.py
python add_ltv_metadata.py --dry-run    # preview
python add_ltv_metadata.py              # final write to DataHub
```

---

## At-a-Glance Numbers

| Metric | Value |
|---|---|
| Model columns | 27 (PII excluded) |
| CTEs | 7 |
| Schema tests | 48 |
| Singular data tests | 10 |
| Standalone validation checks | 15/15 passing |
| Custom assertions in DataHub | 9 (×2 URNs = 18 edges) |
| Risks documented | 7 |
| Affected owners | 4 teams |
| Rollback time | <15 minutes |
