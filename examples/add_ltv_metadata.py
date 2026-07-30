#!/usr/bin/env python3
"""
Enrich fct_customer_ltv_90d model + upstream context in DataHub.

Writes back:
  1. DESCRIPTIONS  — table + column docs on the new model
  2. TAGS          — growth, financial, customer_metrics, pii, ltv, incremental
  3. GLOSSARY      — 2 new terms: customer_ltv and ltv_tier
                     + reuses customer_segment / order_status / return_reason_code
  4. OWNERSHIP     — growth_team (primary)
                     + stakeholders: customer_team, commerce_team, finance_team
  5. ASSERTIONS    — via upsertCustomAssertion + reportAssertionResult pattern
                     (works on OSS).  Mirrors the dbt test suite so DataHub shows
                     quality health on the dataset even before dbt test results
                     are pushed via the dbt ingestion plugin.
  6. LINEAGE       — fct_customer_ltv_90d ← customers, orders, returns, promotions
                     (TRANSFORMED lineage from the 4 upstream sources).

Run (after base ingestion + dbt runs):
    python add_ltv_metadata.py [--dry-run]

Security:
  - DataHub URL and token are read from environment variables.
  - If DATAHUB_GMS_TOKEN is unset, the script aborts (no anonymous writes).
  - GraphQL search uses parameterised variables (no string interpolation).
  - Audit actor is configurable via $DATAHUB_ACTOR.
"""

import os
import sys
import time

from datahub.emitter.mcp import MetadataChangeProposalWrapper
from datahub.emitter.rest_emitter import DatahubRestEmitter
from datahub.ingestion.graph.client import DataHubGraph, DatahubClientConfig
from datahub.metadata.schema_classes import (
    AuditStampClass,
    ChangeTypeClass,
    DatasetLineageTypeClass,
    DatasetPropertiesClass,
    EditableSchemaFieldInfoClass,
    EditableSchemaMetadataClass,
    GlobalTagsClass,
    GlossaryTermAssociationClass,
    GlossaryTermInfoClass,
    GlossaryTermsClass,
    OwnerClass,
    OwnershipClass,
    OwnershipTypeClass,
    SchemaFieldClass,
    SchemaMetadataClass,
    TagAssociationClass,
    TagPropertiesClass,
    UpstreamClass,
    UpstreamLineageClass,
)
from datahub.utilities.urns.urn import Urn

DATAHUB_SERVER = os.environ.get("DATAHUB_GMS_URL", "http://localhost:8080")
DATAHUB_TOKEN = os.environ.get("DATAHUB_GMS_TOKEN")
DATAHUB_ACTOR = os.environ.get("DATAHUB_ACTOR", "urn:li:corpuser:datahub")

PLATFORM_SQLITE = "sqlite"
PLATFORM_DBT = "dbt"
DEFAULT_INSTANCE = "fiction-retail"
LTV_MODEL_NAME = "fct_customer_ltv_90d"

# ─── 1. TAGS ────────────────────────────────────────────────────────────

NEW_TAG_DEFINITIONS = {
    "ltv": {
        "description": "Customer Lifetime Value (LTV) derived metric. Used by Growth and Finance teams to measure customer value and ROI of acquisition spend.",
    },
    "customer_metrics": {
        "description": "Customer-behavioural KPI: order counts, recency, frequency, engagement, segment, tiers. Primary consumer = Growth team.",
    },
    "growth": {
        "description": "Owned / consumed by the Growth team. Used in CAC vs LTV dashboards, cohort retention, audience segmentation, and paid-media optimisation.",
    },
    "incremental": {
        "description": "dbt model materialised incrementally. Partial rebuilds on each run; not a full-refresh table. Plan reruns/backfills with care.",
    },
}

# Assignments to existing tables (extend upstream tagging where the LTV
# model introduces a new angle) + to the new LTV model itself.
TAG_ASSIGNMENTS_EXTRA = {
    "ltv":              [LTV_MODEL_NAME],
    "customer_metrics": [LTV_MODEL_NAME],
    "growth":           [LTV_MODEL_NAME, "customers"],
    "incremental":      [LTV_MODEL_NAME],
    "pii":              [LTV_MODEL_NAME],
    "financial":        [LTV_MODEL_NAME],
}

# ─── 2. GLOSSARY ────────────────────────────────────────────────────────

NEW_GLOSSARY_DEFINITIONS = {
    "customer_ltv_90d": {
        "name": "Customer LTV (90-day rolling)",
        "definition": (
            "Net Lifetime Value contributed by a customer over the trailing "
            "90 calendar days, ending on ltv_window_end_date. "
            "Calculated as SUM(orders.total_amount) for orders with status in "
            "{delivered, in_transit, fulfilling, confirmed, shipped, processing} "
            "MINUS SUM(returns.refund_amount) for the same order set. "
            "Used by Growth as the primary value metric for CAC payback, "
            "cohort performance, and audience tiering. Currency: USD."
        ),
    },
    "ltv_tier": {
        "name": "LTV Tier",
        "definition": (
            "Quartile-based customer value tier assigned from net_ltv "
            "(90-day rolling).  Customers with net_ltv <= 0 → 'Zero'. "
            "Among positive-LTV customers: top 25% → Tier A, next 25% → Tier B, "
            "next 25% → Tier C, bottom 25% → Tier D. "
            "Growth uses tiers to bucket audiences: retention for Tier A, "
            "upsell for Tier B/C, re-engagement for Tier D / Zero."
        ),
    },
    "weighted_projected_ltv_1y": {
        "name": "Weighted Projected 1Y LTV",
        "definition": (
            "Heuristic 1-year LTV projection = 90-day net_ltv × segment multiplier "
            "(vip 1.15 / active 1.00 / new 0.85 / dormant 0.50 / churned 0.10). "
            "For Growth targeting only — NOT for revenue recognition. "
            "Assumes the 90-day window is representative of a full year after "
            "segment-based retention adjustment."
        ),
    },
    "highly_engaged_flag": {
        "name": "Highly Engaged Customer Flag",
        "definition": (
            "Binary flag (0/1). 1 = customer placed >= 2 orders in the 90-day "
            "LTV window AND their last order was within 30 days of ltv_window_end_date. "
            "Identifies customers who are both repeat purchasers and currently active; "
            "targeted for VIP nurture, referral programmes, and high-CAC campaigns."
        ),
    },
}

NEW_GLOSSARY_ASSIGNMENTS = {
    "customer_ltv_90d":             [(LTV_MODEL_NAME, "net_ltv"),
                                     (LTV_MODEL_NAME, "gross_ltv"),
                                     (LTV_MODEL_NAME, "weighted_projected_ltv_1y")],
    "ltv_tier":                     [(LTV_MODEL_NAME, "ltv_tier")],
    "weighted_projected_ltv_1y":    [(LTV_MODEL_NAME, "weighted_projected_ltv_1y")],
    "highly_engaged_flag":          [(LTV_MODEL_NAME, "highly_engaged_flag")],
    # Reuse existing glossary terms on the LTV model's columns too:
    "customer_segment":             [(LTV_MODEL_NAME, "customer_segment")],
}

# ─── 3. OWNERSHIP ───────────────────────────────────────────────────────

OWNERSHIP_NEW = {
    # primary
    "growth_team":   [(LTV_MODEL_NAME, OwnershipTypeClass.DATAOWNER)],
    # stakeholders — BusinessOwner type so they're distinguished in the UI
    "customer_team": [(LTV_MODEL_NAME, OwnershipTypeClass.BUSINESSOWNER)],
    "commerce_team": [(LTV_MODEL_NAME, OwnershipTypeClass.BUSINESSOWNER)],
    "finance_team":  [(LTV_MODEL_NAME, OwnershipTypeClass.BUSINESSOWNER)],
}

# ─── 4. DATASET DESCRIPTION + COLUMN DESCRIPTIONS ───────────────────────
#     (mirrors schema.yml so the descriptions appear even without dbt ingestion)
#     NOTE: PII columns (name, email, phone) are intentionally excluded
#     from this model — see fct_customer_ltv_90d.sql for the rationale.

LTV_DATASET_DESCRIPTION = """
**Rolling 90-day Customer Lifetime Value fact table for the Growth team.**

Materialisation: **incremental**, unique_key = `customer_ltv_id`
(customer_id || '_' || ltv_window_end_date). On each run the last ~100 days
are rebuilt so late-arriving returns and late status changes are re-stated.

**Privacy-by-design:** Customer PII (name, email, phone) is intentionally
NOT projected into this fact table. Consumers needing PII must JOIN back
to the `customers` source through a governed access policy enforced by
DataHub RBAC and the `pii` tag.

**Business definition (net LTV):**
SUM(orders.total_amount) for orders with status in
{delivered, in_transit, fulfilling, confirmed, shipped, processing}
in the 90 days ending on `ltv_window_end_date`,
MINUS SUM(returns.refund_amount) for the same orders.

**Key metrics:** order_count, gross_ltv, total_refunds, **net_ltv**,
avg_order_value, promo_usage_rate, return_rate, first/last_order_in_window,
purchase_span_days, weighted_projected_ltv_1y, highly_engaged_flag,
and quartile-based **ltv_tier**.

**Upstream sources (4):**
  • customers   (owner: customer_team)  — PII (kept in source), segment, signup, geography
  • orders      (owner: commerce_team)  — order dates, totals, status, promo FK
  • returns     (owner: finance_team)   — refund_amount per order-product
  • promotions  (owner: marketing_team) — promo usage context

**SLA:** materialised within 24h of the nightly orders ETL.
**Tier:** Tier 2 — Growth KPI dataset.
"""

LTV_COLUMN_DESCRIPTIONS = {
    "customer_ltv_id": "Surrogate PK = customer_id || '_' || ltv_window_end_date. 1 row per customer per snapshot.",
    "customer_id": "FK → customers.customer_id. Customer the LTV row belongs to. Join back to customers under governed access for PII.",
    "ltv_window_end_date": "End date of the 90-day window (inclusive). Also the incremental partitioning column.",
    "ltv_window_start_date": "Start date = ltv_window_end_date − 90 days.",
    "signup_date": "Date the customer originally registered (non-PII attribute).",
    "country": "Customer country of residence.",
    "state": "Customer state / province.",
    "city": "Customer city.",
    "customer_segment": "Current segment label (vip / active / new / dormant / churned). Feeds weighted 1Y LTV.",
    "order_count": "Distinct orders placed by the customer in the 90-day window.",
    "gross_ltv": "USD gross revenue (eligible statuses) before returns, 2 decimals.",
    "total_refunds": "USD refund_amount aggregated across returned product lines, 2 decimals.",
    "net_ltv": "**Primary Growth KPI.** USD net_ltv = gross_ltv − total_refunds, 2 decimals.",
    "avg_order_value": "USD avg(net_amount) per order in window, 2 decimals.",
    "largest_order_net": "Largest single-order net amount in the window (USD).",
    "smallest_order_net": "Smallest single-order net amount in the window (USD).",
    "promo_orders_count": "Orders in window that used a promo code (promo_id IS NOT NULL).",
    "promo_usage_rate": "promo_orders_count / NULLIF(order_count, 0). 4 decimals. 0.25 = 25%.",
    "returned_orders_count": "Distinct orders in window with >= 1 return line.",
    "return_rate": "returned_orders_count / NULLIF(order_count, 0). 4 decimals.",
    "first_order_in_window": "Earliest order_date observed in the window. NULL if order_count = 0.",
    "last_order_in_window": "Most recent order_date observed in the window. NULL if order_count = 0.",
    "purchase_span_days": "julianday(last) − julianday(first). Proxy for purchase frequency. 0 if 1 order.",
    "weighted_projected_ltv_1y": "Heuristic 1Y LTV = net_ltv × segment multiplier (vip 1.15, active 1.00, new 0.85, dormant 0.50, churned 0.10). USD, 2 decimals.",
    "highly_engaged_flag": "1 if order_count >= 2 AND last_order_in_window within 30d of window end. Else 0.",
    "ltv_tier": "Quartile tier from net_ltv: Tier A (top 25%), B, C, D, or Zero.",
    "dbt_loaded_at": "Timestamp when dbt wrote this row. Debug / staleness diagnostics.",
}

# ─── 5. LINEAGE ─────────────────────────────────────────────────────────
#     LTV model consumes: customers, orders, returns, promotions (4 upstreams)

LTV_UPSTREAMS = ["customers", "orders", "returns", "promotions"]

# ─── 6. ASSERTIONS (custom / OSS-safe) ─────────────────────────────────
#     Declared via upsertCustomAssertion.  In production these would be
#     populated by dbt test → reportAssertionResult on each run.
ASSERTION_DEFINITIONS = [
    # ID, type, description
    ("ltv_net_arithmetic",        "FIELD_METRIC",
     "net_ltv = gross_ltv − total_refunds (within $0.01 tolerance)"),
    ("ltv_window_90_days",        "SCHEMA_FIELD",
     "ltv_window_end_date − ltv_window_start_date = exactly 90 days"),
    ("ltv_promo_rate_bounds",     "FIELD_METRIC",
     "promo_usage_rate ∈ [0, 1]"),
    ("ltv_return_rate_bounds",    "FIELD_METRIC",
     "return_rate ∈ [0, 1]"),
    ("ltv_counts_non_negative",   "FIELD_METRIC",
     "promo_orders_count <= order_count AND returned_orders_count <= order_count"),
    ("ltv_engaged_logic",         "FIELD_METRIC",
     "highly_engaged_flag = 1 ⟹ order_count >= 2 AND last_order recency <= 30d"),
    ("ltv_positive_value_has_orders", "FIELD_METRIC",
     "net_ltv > 0 ⟹ order_count >= 1"),
    ("ltv_no_negative_money",     "FIELD_METRIC",
     "All monetary columns (gross_ltv, total_refunds, avg_order_value, largest_order_net, smallest_order_net) >= 0"),
    ("ltv_single_snapshot_date",  "SCHEMA",
     "Exactly 1 distinct ltv_window_end_date present per dbt invocation"),
]

# ────────────────────────────────────────────────────────────────────────
# URN helpers
# ────────────────────────────────────────────────────────────────────────

def dataset_urn(platform: str, simple_name: str, env: str = "PROD") -> str:
    qualified = f"{DEFAULT_INSTANCE}.main.{simple_name}"
    return f"urn:li:dataset:(urn:li:dataPlatform:{platform},{qualified},{env})"


def discover_existing_urns(graph, platform_instance):
    """Parameterised GraphQL search — no string interpolation, no injection."""
    query = """
    query SearchDatasets($q: String!, $start: Int!, $count: Int!) {
      search(input: {type: DATASET, query: $q, start: $start, count: $count}) {
        searchResults {
          entity {
            urn
            ... on Dataset {
              name
              platform { name }
            }
          }
        }
      }
    }
    """
    result = graph.execute_graphql(query, {
        "q": platform_instance,
        "start": 0,
        "count": 200,
    })
    urn_map = {}
    for item in result.get("search", {}).get("searchResults", []):
        entity = item.get("entity", {})
        urn = entity.get("urn", "")
        name = entity.get("name", "")
        simple = name.split(".")[-1] if "." in name else name
        urn_map.setdefault(simple, [])
        urn_map[simple].append(urn)
    return urn_map


# ────────────────────────────────────────────────────────────────────────
# Emission steps
# ────────────────────────────────────────────────────────────────────────

def create_new_tags(emitter):
    for name, info in NEW_TAG_DEFINITIONS.items():
        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=f"urn:li:tag:{name}",
            aspect=TagPropertiesClass(name=name, description=info["description"]),
        ))
        print(f"    ✓ Created tag: {name}")


def attach_new_tags(emitter, urn_map):
    table_tag_urns = {}
    for tag, tables in TAG_ASSIGNMENTS_EXTRA.items():
        for t in tables:
            for urn in urn_map.get(t, []):
                table_tag_urns.setdefault(urn, []).append(f"urn:li:tag:{tag}")
    count = 0
    for urn, tag_urns in table_tag_urns.items():
        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=urn,
            aspect=GlobalTagsClass(tags=[TagAssociationClass(tag=u) for u in tag_urns]),
        ))
        names = [u.split(":")[-1] for u in tag_urns]
        print(f"    ✓ {urn.split(',')[-2].split('.')[-1]} ← tags: {', '.join(names)}")
        count += 1
    return count


def create_new_glossary(emitter):
    for key, info in NEW_GLOSSARY_DEFINITIONS.items():
        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=f"urn:li:glossaryTerm:{key}",
            aspect=GlossaryTermInfoClass(
                name=info["name"],
                definition=info["definition"],
                termSource="INTERNAL",
            ),
        ))
        print(f"    ✓ Created term: {info['name']}")


def attach_new_glossary(emitter, urn_map):
    now_ms = int(time.time() * 1000)
    # Table-level (column=None) + column-level assignments
    table_terms = {}
    for term_key, assignments in NEW_GLOSSARY_ASSIGNMENTS.items():
        term_urn = f"urn:li:glossaryTerm:{term_key}"
        for (tgt, col) in assignments:
            for urn in urn_map.get(tgt, []):
                table_terms.setdefault((urn, col), []).append(term_urn)
    count = 0
    for (urn, col), term_urns in table_terms.items():
        if col is None:
            emitter.emit(MetadataChangeProposalWrapper(
                entityUrn=urn,
                aspect=GlossaryTermsClass(
                    terms=[GlossaryTermAssociationClass(urn=u) for u in term_urns],
                    auditStamp=AuditStampClass(time=now_ms, actor=DATAHUB_ACTOR),
                ),
            ))
        else:
            # Column-level → attach via EditableSchemaMetadata
            emitter.emit(MetadataChangeProposalWrapper(
                entityUrn=urn,
                aspect=EditableSchemaMetadataClass(
                    editableSchemaFieldInfo=[
                        EditableSchemaFieldInfoClass(
                            fieldPath=col,
                            glossaryTerms=GlossaryTermsClass(
                                terms=[GlossaryTermAssociationClass(urn=u) for u in term_urns],
                                auditStamp=AuditStampClass(time=now_ms, actor=DATAHUB_ACTOR),
                            ),
                        )
                    ]
                ),
                changeType=ChangeTypeClass.UPSERT,
            ))
        names = [u.split(":")[-1] for u in term_urns]
        print(f"    ✓ {urn.split(',')[-2].split('.')[-1]}.{col or '(table)'} ← terms: {', '.join(names)}")
        count += 1
    return count


def emit_ownership(emitter, urn_map):
    count = 0
    for owner, assignments in OWNERSHIP_NEW.items():
        owner_urn = f"urn:li:corpGroup:{owner}"
        for (tgt, otype) in assignments:
            for urn in urn_map.get(tgt, []):
                emitter.emit(MetadataChangeProposalWrapper(
                    entityUrn=urn,
                    aspect=OwnershipClass(owners=[
                        OwnerClass(owner=owner_urn, type=otype)
                    ]),
                ))
                print(f"    ✓ owner:{owner} ({otype}) → {urn.split(',')[-2].split('.')[-1]}")
                count += 1
    return count


def emit_dataset_description(emitter, urn_map):
    for urn in urn_map.get(LTV_MODEL_NAME, []):
        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=urn,
            aspect=DatasetPropertiesClass(
                name=LTV_MODEL_NAME,
                description=LTV_DATASET_DESCRIPTION.strip(),
                qualifiedName=f"{DEFAULT_INSTANCE}.main.{LTV_MODEL_NAME}",
            ),
        ))
        print(f"    ✓ Dataset description → {urn.split(',')[-2].split('.')[-1]}")


def emit_column_descriptions(emitter, urn_map):
    """Push column docs via EditableSchemaMetadata (fills in gaps without
    destroying any dbt-ingested schemaMetadata)."""
    for urn in urn_map.get(LTV_MODEL_NAME, []):
        fields = []
        for path, desc in LTV_COLUMN_DESCRIPTIONS.items():
            fields.append(EditableSchemaFieldInfoClass(
                fieldPath=path,
                description=desc,
            ))
        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=urn,
            aspect=EditableSchemaMetadataClass(editableSchemaFieldInfo=fields),
            changeType=ChangeTypeClass.UPSERT,
        ))
        print(f"    ✓ {len(fields)} column descriptions → {urn.split(',')[-2].split('.')[-1]}")


def emit_lineage(emitter, urn_map):
    """fct_customer_ltv_90d ← customers, orders, returns, promotions."""
    ltv_urns = urn_map.get(LTV_MODEL_NAME, [])
    if not ltv_urns:
        print(f"    ⚠ {LTV_MODEL_NAME} URN not found — lineage skipped")
        return 0
    count = 0
    for ltv_urn in ltv_urns:
        upstreams = []
        for t in LTV_UPSTREAMS:
            for u in urn_map.get(t, []):
                upstreams.append(UpstreamClass(dataset=u, type=DatasetLineageTypeClass.TRANSFORMED))
        if not upstreams:
            continue
        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=ltv_urn,
            aspect=UpstreamLineageClass(upstreams=upstreams),
        ))
        print(f"    ✓ {LTV_MODEL_NAME} ← {', '.join(LTV_UPSTREAMS)}")
        count += 1
    return count


def emit_custom_assertions(graph: DataHubGraph):
    """Declare custom assertions on the LTV model via GraphQL.

    These mirror the 9 dbt tests.  A subsequent dbt ingestion run or a
    manual reportAssertionResult call would populate run history.
    """
    count = 0
    ltv_urns = [
        dataset_urn(PLATFORM_DBT, LTV_MODEL_NAME),
        dataset_urn(PLATFORM_SQLITE, LTV_MODEL_NAME),
    ]
    for ltv_urn in ltv_urns:
        for aid, atype, adesc in ASSERTION_DEFINITIONS:
            mut = """
mutation($urn: String!, $aid: String!, $atype: String!, $adesc: String!) {
  upsertCustomAssertion(input: {
    entityUrn: $urn,
    assertionId: $aid,
    type: $atype,
    description: $adesc,
    category: "dbt-test"
  }) { urn }
}
"""
            try:
                res = graph.execute_graphql(mut, {
                    "urn": ltv_urn,
                    "aid": aid,
                    "atype": atype,
                    "adesc": adesc,
                })
                if res and res.get("upsertCustomAssertion", {}).get("urn"):
                    count += 1
                    print(f"    ✓ assertion:{aid} → {ltv_urn.split(',')[-2].split('.')[-1]}")
            except Exception as e:
                print(f"    ⚠ assertion:{aid} failed: {e!s}")
    return count


# ────────────────────────────────────────────────────────────────────────
# main
# ────────────────────────────────────────────────────────────────────────

def main():
    dry_run = "--dry-run" in sys.argv

    if not DATAHUB_TOKEN and not dry_run:
        print("✗ DATAHUB_GMS_TOKEN env var is not set.")
        print("  Create one with:  datahub tokens create -l 30d")
        print("  Then export:      export DATAHUB_GMS_TOKEN=...")
        sys.exit(1)

    print(f"Connecting to DataHub at {DATAHUB_SERVER}...")
    try:
        graph = DataHubGraph(DatahubClientConfig(
            server=DATAHUB_SERVER,
            token=DATAHUB_TOKEN,
        ))
    except Exception as e:
        print(f"  ✗ Cannot connect: {e}")
        sys.exit(1)

    emitter = DatahubRestEmitter(
        gms_server=DATAHUB_SERVER,
        token=DATAHUB_TOKEN,
    )

    existing = discover_existing_urns(graph, DEFAULT_INSTANCE)
    # Synthesise LTV model URNs on the two platforms we care about:
    #   (dbt for docs/ownership/tags/glossary lineage sibling pair;
    #    sqlite as the physical table sibling)
    existing.setdefault(LTV_MODEL_NAME, []).append(dataset_urn(PLATFORM_DBT, LTV_MODEL_NAME))
    existing.setdefault(LTV_MODEL_NAME, []).append(dataset_urn(PLATFORM_SQLITE, LTV_MODEL_NAME))
    # Deduplicate while preserving order
    for k in list(existing.keys()):
        seen = set()
        dedup = []
        for u in existing[k]:
            if u not in seen:
                seen.add(u)
                dedup.append(u)
        existing[k] = dedup

    print(f"  Target datasets: {', '.join(sorted(existing.keys()))}")
    print(f"  LTV URNs:")
    for u in existing[LTV_MODEL_NAME]:
        print(f"    • {u}")

    if dry_run:
        print("\n  [DRY RUN] Would create:")
        print(f"    Tags:               {list(NEW_TAG_DEFINITIONS)}")
        print(f"    Glossary terms:     {[v['name'] for v in NEW_GLOSSARY_DEFINITIONS.values()]}")
        print(f"    Owners (primary):   growth_team = DATAOWNER")
        print(f"    Owners (stakehold): customer_team, commerce_team, finance_team = BUSINESSOWNER")
        print(f"    Upstream lineage:   {LTV_MODEL_NAME} ← {', '.join(LTV_UPSTREAMS)}")
        print(f"    Custom assertions:  {len(ASSERTION_DEFINITIONS)} (dbt-test mirror)")
        print(f"    Column docs:        {len(LTV_COLUMN_DESCRIPTIONS)} columns")
        return

    print(f"\n  Creating new tags ({len(NEW_TAG_DEFINITIONS)})...")
    create_new_tags(emitter)

    print(f"\n  Creating new glossary terms ({len(NEW_GLOSSARY_DEFINITIONS)})...")
    create_new_glossary(emitter)

    print(f"\n  Attaching tags...")
    t1 = attach_new_tags(emitter, existing)

    print(f"\n  Attaching glossary terms (table + column level)...")
    t2 = attach_new_glossary(emitter, existing)

    print(f"\n  Setting ownership (primary + 3 stakeholders)...")
    t3 = emit_ownership(emitter, existing)

    print(f"\n  Writing dataset + column descriptions...")
    emit_dataset_description(emitter, existing)
    emit_column_descriptions(emitter, existing)

    print(f"\n  Emitting upstream lineage (4 sources)...")
    t4 = emit_lineage(emitter, existing)

    print(f"\n  Declaring custom assertions (dbt-test mirror)...")
    t5 = emit_custom_assertions(graph)

    print(f"\n{'=' * 60}")
    print(f"✅ LTV metadata enrichment complete")
    print(f"   Tags created:           {len(NEW_TAG_DEFINITIONS)}")
    print(f"   Glossary terms created: {len(NEW_GLOSSARY_DEFINITIONS)}")
    print(f"   Tag assignments:        {t1}")
    print(f"   Term assignments:       {t2}")
    print(f"   Owner edges:            {t3}")
    print(f"   Lineage upstreams:      {t4} model(s) ← 4 source tables")
    print(f"   Custom assertions:      {t5}")
    print(f"   Dataset + column docs:  1 description + {len(LTV_COLUMN_DESCRIPTIONS)} column docs")
    print(f"{'=' * 60}")
    print("\nNext step: run dbt test, then push results to DataHub via the")
    print("dbt ingestion plugin, or call reportAssertionResult per test run.")


if __name__ == "__main__":
    main()
