# dbtPulse

> **Metadata-aware dbt model generation that ships on the first try — because the agent reads DataHub before writing a single line of SQL.**

**Hackathon:** [Build with DataHub: The Agent Hackathon](https://datahub.devpost.com/) · **Challenge 2:** Metadata-Aware Code Generation & Development · **License:** Apache 2.0

`dbtPulse` is an AI agent that turns a plain-English business question into a **production-grade dbt model** — complete with schema tests, singular data tests, standalone validation, an impact report, and full metadata write-back to DataHub. Every artifact it produces is grounded in the real schema, lineage, ownership, and glossary terms already living in DataHub, so the output works on the first merge instead of failing review.

The reference delivery — `fct_customer_ltv_90d`, a 90-day rolling Customer Lifetime Value fact table for a Growth team — demonstrates the full loop end to end: 27 columns, 48 schema tests, 10 singular tests, 15/15 standalone validation checks passing, and 6 categories of metadata written back to the DataHub graph.

🎬 **Demo video:** [https://youtu.be/PLACEHOLDER-replace-with-your-demo](https://youtu.be/PLACEHOLDER-replace-with-your-demo)

---

## 1. The Challenge

Data teams waste hours every week writing dbt models that fail review for reasons a metadata platform already knew: a column was deprecated, an upstream owner changed, a status field gained a new enum, a PII tag was missed. The information exists in DataHub — the agent just needs to consult it before generating code.

Challenge 2 of the DataHub Agent Hackathon asks for agents that **generate production data code that works on the first try because they read DataHub for the real schemas, lineage, and rules first. The artifact lives in a Git repo, goes into a PR, and your data team would actually merge it.**

`dbtPulse` is our answer. It does not invent columns. It does not guess at ownership. It does not propagate PII into derived tables by accident. Every modelling decision is grounded in DataHub, and every artifact it produces is something a real data team would merge.

---

## 2. The Deliverable

The reference artifact is **`fct_customer_ltv_90d`** — a 90-day rolling Customer Lifetime Value fact table for a Growth team, built on the [Fiction Retail e-commerce dataset](https://github.com/datahub-project/static-assets/tree/main/datasets/fiction-retail) — the official sample dataset shipped by the DataHub project under `datahub-project/static-assets` (upstream source: [Kaggle / nasalakshay](https://www.kaggle.com/datasets/nasalakshay/fiction-retail-e-commerce-dataset), CC0).

| Aspect | Value |
|---|---|
| Model grain | 1 row per customer per 90-day window snapshot |
| Materialisation | Incremental, `unique_key = customer_ltv_id`, merge strategy |
| CTE pipeline | 7 stages (window_bounds → returns_by_order → eligible_orders → orders_net → customer_90d_metrics → customer_enriched → final SELECT) |
| Columns | 27 (PII intentionally excluded — see §4) |
| Upstream sources | 4 (`customers`, `orders`, `returns`, `promotions`) — all verified in DataHub first |
| Schema tests | 48 (`unique`, `not_null`, `accepted_values`, `relationships`, `dbt_utils.expression_is_true`) |
| Singular data tests | 10 (arithmetic, window bounds, flag logic, multiplier correctness, monetary non-negativity) |
| Standalone validation | 15 checks passing (10 singular + 3 schema + 1 PII guard + 1 column count) |
| Custom assertions in DataHub | 9 (mirrors the dbt singular suite, registered on both dbt + sqlite sibling URNs → 18 assertion edges) |
| Risk classification | Medium (read-only derived fact, KPI used for paid-media spend decisions) |
| Rollback plan | 100% safe, <15 min, zero upstream mutations |

**Business definition (Net LTV):**

```
Net LTV = SUM(orders.total_amount)
            WHERE orders.order_status IN
              {delivered, in_transit, fulfilling, confirmed, shipped, processing}
            AND orders.order_date IN [MAX(order_date) − 90d, MAX(order_date)]
         MINUS
           SUM(returns.refund_amount) for the same order_ids
```

The six files that compose the deliverable live in [`examples/`](examples/). The agent's prompt lives in [`prompts/dbt-generator.md`](prompts/dbt-generator.md).

---

## 3. How the Agent Uses DataHub

`dbtPulse` is a six-step closed loop. Steps 1–4 read from DataHub; step 5 generates the artifact; step 6 writes back to DataHub so the next agent or human inherits the knowledge.

```
                ┌─────────────────────────────────────────────┐
                │       DataHub Context Graph                 │
                │  (schemas · lineage · ownership · tags ·    │
                │   glossary · assertions · documentation)    │
                └────────────┬─────────────────────┬───────────┘
                             │ read                │ write-back
                             ▼                     │
   1. SEARCH datasets ────► 2. READ schema  ────►  │
   (GraphQL, parameterised) (columns, types, docs) │
                             │                     │
                             ▼                     │
   3. INSPECT lineage ─────► 4. CHECK ownership,   │
   (upstream + downstream)    tags, glossary       │
                             │                     │
                             ▼                     │
                5. GENERATE  ────────────────────► │
                   • <model>.sql                   │
                   • <model>_schema.yml            │
                   • <model>_tests.sql             │
                   • validate_<model>.py           │
                   • add_<model>_metadata.py       │
                   • IMPACT_REPORT_<model>.md      │
                             │                     │
                             ▼                     │
                6. WRITE BACK ────────────────────►┘
                   • tags (4 new)
                   • glossary terms (4 new, column-level)
                   • ownership (1 primary + 3 stakeholders)
                   • dataset + 27 column descriptions
                   • 4 TRANSFORMED lineage edges
                   • 9 custom assertions (×2 URNs = 18)
```

**Step 1 — Search.** The agent uses DataHub's GraphQL `search` endpoint to find candidate source tables for the business question. Queries use parameterised variables (`$q`, `$start`, `$count`) — never f-string interpolation — so the search is injection-safe.

**Step 2 — Read schema.** For each candidate, the agent reads the real `schemaMetadata` aspect: column names, types, descriptions, native constraints. It does not infer or hallucinate columns.

**Step 3 — Inspect lineage.** The agent checks `upstreamLineage` and the reverse edge to pick the right grain. For `fct_customer_ltv_90d`, lineage confirmed that `returns` is 1:many per `order` — so the model aggregates `returns` per `order_id` first (CTE `returns_by_order`) to keep the orders grain 1:1.

**Step 4 — Check ownership, tags, glossary.** The agent reads `ownership`, `globalTags`, and `glossaryTerms` aspects. When it sees the `pii` tag on `customers`, it knows to NOT propagate `name`, `email`, `phone` into the derived fact table (see §4). When it sees the `customer_segment` glossary term, it knows the segment values are constrained to `{vip, active, new, dormant, churned}` and emits an `accepted_values` test.

**Step 5 — Generate.** The agent produces six files in `examples/`:
- The Jinja SQL model with a 7-CTE pipeline, incremental config, and inline metadata (`domain`, `tier`, `sla`) for DataHub's dbt ingestion plugin.
- A `schema.yml` with 48 tests, 27 column descriptions, 4 documented sources.
- A `_tests.sql` with 10 singular data tests for cross-column logic.
- A standalone `validate_*.py` that runs the pure SQL on SQLite with no dbt dependency.
- A `add_*_metadata.py` that writes 6 categories of metadata back to DataHub.
- An `IMPACT_REPORT_*.md` with 7 risks, 4 affected owners, mitigations, and a rollback plan.

**Step 6 — Write back.** The agent closes the loop by writing back to DataHub via `MetadataChangeProposalWrapper` and GraphQL mutations: new tags, new glossary terms, ownership, dataset + column descriptions, lineage edges, and custom assertions. The next agent or human that queries DataHub inherits this knowledge — exactly as the challenge asks.

---

## 4. Privacy by Design

When the agent sees the `pii` tag on `customers` (set by `prerequisites/add_metadata.py`), it intentionally does NOT project `name`, `email`, or `phone` into `fct_customer_ltv_90d`. Only non-PII attributes (`signup_date`, `country`, `state`, `city`, `customer_segment`) make it into the fact table.

**Rationale:** fact tables are typically wide-open within a team's dashboards. PII should remain in the governed `customers` source table, where DataHub RBAC + the `pii` tag can enforce column-level access. Consumers needing PII must `JOIN` back to `customers` through a controlled access layer.

**Enforcement:** the standalone validator (`examples/validate_fct_customer_ltv_90d.py`) includes an explicit PII guard that asserts `name`, `email`, and `phone` are not present in the result set. If a future model revision accidentally re-introduces them, the validator fails the build.

This is the difference between tagging PII after the fact and engineering it out of the derived model from the start.

---

## 5. Closed-Loop Contribution to DataHub

The challenge's "Use of DataHub" criterion explicitly rewards submissions that "go beyond reading metadata and contribute back to the graph where appropriate." `dbtPulse` writes back six categories:

| Category | What's written | Count |
|---|---|---|
| **Tags** | `ltv`, `customer_metrics`, `growth`, `incremental` (new) + reuses `pii`, `financial` | 4 new + 2 reused |
| **Glossary terms** | `Customer LTV (90-day rolling)`, `LTV Tier`, `Weighted Projected 1Y LTV`, `Highly Engaged Customer Flag` — bound at column level | 4 new + 1 reused |
| **Ownership** | `growth_team` (DATAOWNER, primary) + `customer_team`, `commerce_team`, `finance_team` (BUSINESSOWNER, stakeholders) | 4 edges |
| **Documentation** | 1 dataset description (DatasetProperties) + 27 column descriptions (EditableSchemaMetadata) — pushed to both dbt and sqlite sibling URNs | 1 + 27 |
| **Lineage** | 4 `TRANSFORMED` upstream edges: `fct_customer_ltv_90d ← {customers, orders, returns, promotions}` | 4 edges |
| **Custom assertions** | 9 assertions mirroring the dbt singular suite, registered via `upsertCustomAssertion` on both sibling URNs | 9 × 2 = 18 edges |

The next agent that asks "what does `fct_customer_ltv_90d` depend on?" gets the answer directly from DataHub — no re-derivation needed.

---

## 6. Security Model

| Concern | How `dbtPulse` handles it |
|---|---|
| **DataHub authentication** | All scripts require `DATAHUB_GMS_TOKEN` env var. Anonymous writes are refused with a clear error and a `datahub tokens create` hint. |
| **Secrets management** | `.env` is gitignored. `.env.example` is the only template committed. |
| **GraphQL injection** | All GraphQL queries use parameterised variables (`$q`, `$urn`, `$aid`). No f-string interpolation anywhere. |
| **PII handling** | See §4. PII is engineered out of the derived model, not merely tagged. |
| **Auditability** | `AuditStampClass.actor` is configurable via `$DATAHUB_ACTOR` (defaults to `urn:li:corpuser:datahub`). |
| **Reproducible builds** | `requirements.txt` pins all Python dependencies to minor-version ranges. |
| **HTTPS** | `DATAHUB_GMS_URL` accepts `https://` for non-local environments. The default `http://localhost:8080` is for local dev only. |

---

## 7. Quick Start (5 minutes)

### Prerequisites

- Python 3.9+
- Docker (for DataHub)
- A Kaggle account (to download the source dataset, free)

### Step 1 — Clone & install

```bash
pip install -r requirements.txt
```

### Step 2 — Start DataHub locally

```bash
datahub docker quickstart
# DataHub UI: http://localhost:8080
```

### Step 3 — Generate a DataHub access token

```bash
datahub tokens create -l 30d
# Save the printed token
```

### Step 4 — Get the source dataset

The Fiction Retail dataset is shipped by DataHub's official sample-assets repository. Clone it (no Kaggle account needed):

```bash
cd prerequisites
git clone --depth 1 https://github.com/datahub-project/static-assets.git /tmp/static-assets
cp /tmp/static-assets/datasets/fiction-retail/fiction-retail.db .
rm -rf /tmp/static-assets
```

Alternatively, download the `fiction-retail.db` file directly from [GitHub](https://github.com/datahub-project/static-assets/tree/main/datasets/fiction-retail).

### Step 5 — Configure environment

```bash
cp .env.example .env
# Edit .env: paste your DATAHUB_GMS_TOKEN
set -a && source .env && set +a
```

### Step 6 — Ingest the source dataset into DataHub

```bash
cd prerequisites
datahub ingest -c ingest.yaml
python add_lineage.py
python add_metadata.py
cd ..
```

### Step 7 — Run the agent

Open your AI tool of choice (Cursor, Claude Code, etc.), load the prompt from [`prompts/dbt-generator.md`](prompts/dbt-generator.md), and ask:

> *"Create a dbt model showing 90-day rolling Customer Lifetime Value per customer, with quartile-based tiering for the Growth team."*

The agent will produce the six files in `examples/` — exactly the artifacts already committed as the reference delivery.

### Step 8 — Materialise, test, and write back to DataHub

```bash
dbt run --select fct_customer_ltv_90d
dbt test --select fct_customer_ltv_90d
python examples/validate_fct_customer_ltv_90d.py
python examples/add_ltv_metadata.py --dry-run   # preview first
python examples/add_ltv_metadata.py             # final write
```

Full step-by-step instructions are in [`prerequisites/README.md`](prerequisites/README.md) and [`examples/README.md`](examples/README.md).

---

## 8. Repository Structure

```
dbtPulse/
├── README.md                          ← you are here
├── LICENSE                            ← Apache 2.0
├── requirements.txt                   ← Python deps (DataHub CLI + dbt + dbt-utils)
├── .env.example                       ← template for secrets (never commit .env)
├── .gitignore
│
├── prompts/
│   └── dbt-generator.md               ← the agent's system prompt
│
├── prerequisites/                     ← one-time DataHub setup
│   ├── README.md                      ← "run these first" guide
│   ├── ingest.yaml                    ← DataHub ingestion recipe (token-aware)
│   ├── add_lineage.py                 ← FK-based lineage edges (auth + parameterised GraphQL)
│   └── add_metadata.py                ← tags, glossary, ownership (auth + parameterised GraphQL)
│
└── examples/                          ← the reference deliverable
    ├── README.md                      ← delivery manifesto (10 sections)
    ├── fct_customer_ltv_90d.sql       ← 7-CTE incremental dbt model (PII excluded)
    ├── fct_customer_ltv_90d_schema.yml ← 48 schema tests + 27-col docs + 4 source docs
    ├── fct_customer_ltv_90d_tests.sql ← 10 singular data tests
    ├── validate_fct_customer_ltv_90d.py ← standalone validator (15 checks, no dbt)
    ├── add_ltv_metadata.py            ← writes 6 graph mutation types back to DataHub
    ├── fct_orders_by_region_month.sql ← second example model (simpler)
    ├── fct_orders_by_region_month_schema.yml
    └── IMPACT_REPORT_fct_customer_ltv_90d.md ← 7 risks + 4 owners + rollback plan
```

---

## 9. Validation Results

The standalone validator runs the model SQL directly against `fiction-retail.db` (no dbt) and executes 15 independent checks. All pass:

```
============================================================
VALIDATION: fct_customer_ltv_90d -- model SQL execution
============================================================
  [PASS] SQL compiled & executed -- 39,455 rows returned
  [PASS] Columns: 27 (expected: 27 — PII excluded from final SELECT)
  [PASS] No PII columns in result (privacy-by-design)

============================================================
VALIDATION: dbt singular data tests (10 checks)
============================================================
  [PASS] T1: net_ltv = gross_ltv - total_refunds (tol $0.01)
  [PASS] T2: window = exactly 90 days
  [PASS] T3: promo_usage_rate in [0,1]
  [PASS] T4: return_rate in [0,1]
  [PASS] T5: promo/return counts <= order_count
  [PASS] T6: engaged => 2+ orders AND last <= 30d
  [PASS] T7: net_ltv > 0 => order_count >= 1
  [PASS] T9: only 1 distinct window_end_date
  [PASS] T10a: gross_ltv >= 0
  [PASS] T10b: total_refunds >= 0
  [PASS] T8: weighted LTV multipliers

============================================================
VALIDATION: schema-level checks (PK / not_null / uniqueness)
============================================================
  [PASS] no NULL customer_ltv_id rows
  [PASS] customer_ltv_id is unique (composite PK integrity)
  [PASS] no NULL customer_id

============================================================
ALL VALIDATION CHECKS PASSED
   Model:     27 columns (PII excluded), 39,455 rows
   Tests:     10 singular + T8 multipliers + 3 schema + 1 PII guard = 15/15 passing
   Net LTV:   $59,469,400.93 across 52,505 orders
============================================================
```

---

## 10. Demo Video

🎬 **[https://youtu.be/PLACEHOLDER-replace-with-your-demo](https://youtu.be/PLACEHOLDER-replace-with-your-demo)**

The demo walks through:
1. Asking the agent to build a 90-day LTV model in plain English
2. The agent searching DataHub, reading schemas, checking lineage and tags
3. The agent generating the six files in `examples/`
4. Running `dbt run` + `dbt test` + the standalone validator (15/15 passing)
5. Writing metadata back to DataHub (tags, glossary, ownership, lineage, assertions)
6. Browsing the resulting graph in the DataHub UI

---

## 11. Tech Stack

- **DataHub** (OSS, 0.12.1+) — context graph, search, lineage, glossary, assertions
- **dbt-core** + **dbt-sqlite** (1.7+) — model materialisation and testing
- **dbt-utils** (1.1+) — `expression_is_true` test macro
- **Python 3.9+** — agent tooling and DataHub SDK
- **SQLite** — Fiction Retail source dataset (CC0)

---

## 12. DataHub Ecosystem Mapping

The hackathon judges explicitly reward projects that meaningfully use DataHub's stack — context graph, MCP Server, Agent Context Kit, DataHub Skills, or Analytics Agent. Here is exactly where `dbtPulse` lands, with no ambiguity:

| DataHub Technology | Used by dbtPulse? | How |
|---|---|---|
| **Context Graph** | ✅ Yes — primary interface | All read/write operations go through GraphQL (`search`, `schemaMetadata`, `upstreamLineage`, `globalTags`, `glossaryTerms`, `ownership`) and REST (`MetadataChangeProposalWrapper`, `upsertCustomAssertion`). |
| **DataHub Skills** | ✅ Yes — via the agent prompt | [`prompts/dbt-generator.md`](prompts/dbt-generator.md) instructs the agent to use `datahub-search`, `datahub-lineage`, `datahub-enrich`, `datahub-quality` skills from [`datahub-project/datahub-skills`](https://github.com/datahub-project/datahub-skills). The `prerequisites/` scripts codify the same patterns as standalone Python. |
| **MCP Server** | ❌ Not directly | The agent uses the underlying DataHub Python SDK. A future enhancement could expose the same operations as MCP tools for cross-LLM portability (Claude Desktop, Cursor, etc.). See §Roadmap. |
| **Agent Context Kit** | ❌ Not directly | Future enhancement for agent-to-agent context passing when chaining multiple specialised agents (e.g. dbt-generator → test-writer → impact-reporter). |
| **Analytics Agent** | ❌ N/A | Separate use case (adoption analytics); we drew design-pattern inspiration from [`datahub-project/analytics-agent`](https://github.com/datahub-project/analytics-agent). |

**Why this matters:** Challenge 2 emphasises *reading DataHub for the real schemas, lineage, and rules before generating anything* and *writing results back so the next person or agent inherits the knowledge*. `dbtPulse` does both end-to-end through the Context Graph, with the agent prompt explicitly wired to DataHub Skills. MCP and Agent Context Kit are additive — they extend portability and chaining, but are not required to satisfy Challenge 2.

---

## 13. License

Apache License 2.0 — see [`LICENSE`](LICENSE). Required by the hackathon rules and detected at the top of the repository.

---

## Acknowledgements

- **Fiction Retail dataset** — shipped by the [DataHub project](https://github.com/datahub-project/static-assets/tree/main/datasets/fiction-retail) under `datahub-project/static-assets` (upstream: [Kaggle / nasalakshay](https://www.kaggle.com/datasets/nasalakshay/fiction-retail-e-commerce-dataset), CC0 1.0 Public Domain)
- **DataHub** — [datahubproject.io](https://datahubproject.io)
- **dbt** — [getdbt.com](https://www.getdbt.com)
- **DataHub Skills** — [`datahub-project/datahub-skills`](https://github.com/datahub-project/datahub-skills)
- **Analytics Agent** (inspiration for agent design patterns) — [`datahub-project/analytics-agent`](https://github.com/datahub-project/analytics-agent)

---

## 14. References & Ecosystem

**Official DataHub resources:**

- 📖 [DataHub Quickstart](https://docs.datahub.com/docs/quickstart) — get DataHub running locally in 5 minutes
- 🔌 [MCP Server guide](https://docs.datahub.com/docs/features/feature-guides/mcp) — Model Context Protocol integration
- 🤝 [Agent Context Kit](https://docs.datahub.com/docs/dev-guides/agent-context/agent-context) — context passing between agents
- 🛠️ [DataHub Skills](https://github.com/datahub-project/datahub-skills) — the official skills repository
- 🤖 [Analytics Agent](https://github.com/datahub-project/analytics-agent) — open-source agent built by the DataHub team (worth studying for design patterns)
- 📂 [Sample datasets](https://github.com/datahub-project/static-assets/tree/main/datasets) — including the Fiction Retail dataset used by this project

**Hackathon & community:**

- 🏆 [Hackathon on Devpost](https://datahub.devpost.com/) — official challenge page
- 💬 [Community Slack `#agent-hackathon`](https://datahub.com/slack) — join the conversation

---

*Built for the [Build with DataHub: The Agent Hackathon](https://datahub.devpost.com/). Challenge 2 — Metadata-Aware Code Generation & Development.*
