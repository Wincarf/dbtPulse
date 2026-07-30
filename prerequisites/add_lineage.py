#!/usr/bin/env python3
"""
Add lineage for the fiction-retail dataset in DataHub.

Run AFTER ingestion:
    datahub ingest -c ingest.yaml
    python add_lineage.py

Supports: --dry-run

Security:
  - DataHub URL and token are read from environment variables.
  - If DATAHUB_GMS_TOKEN is unset, the script aborts (no anonymous writes).
  - GraphQL search uses parameterised variables (no string interpolation).

This dataset has no ETL pipeline stages. Lineage here reflects the natural
data relationships in a retail operation — which tables depend on which
reference/dimension tables to be meaningful.
"""

import os
import sys

from datahub.emitter.mcp import MetadataChangeProposalWrapper
from datahub.emitter.rest_emitter import DatahubRestEmitter
from datahub.ingestion.graph.client import DataHubGraph, DatahubClientConfig
from datahub.metadata.schema_classes import (
    DatasetLineageTypeClass,
    UpstreamClass,
    UpstreamLineageClass,
)

DATAHUB_SERVER = os.environ.get("DATAHUB_GMS_URL", "http://localhost:8080")
DATAHUB_TOKEN = os.environ.get("DATAHUB_GMS_TOKEN")

PLATFORM = "sqlite"
DEFAULT_INSTANCE = "fiction-retail"

# Lineage: downstream → [upstreams]
TABLE_LINEAGE = {
    "orders": ["customers", "promotions"],
    "order_items": ["orders", "products"],
    "products": ["suppliers"],
    "inventory": ["products", "warehouses"],
    "shipments": ["orders", "warehouses"],
    "returns": ["orders", "products"],
}


def discover_urns(graph, platform_instance):
    """Search DataHub datasets using parameterised GraphQL (no injection)."""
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
        "count": 100,
    })
    urn_map = {}
    for item in result.get("search", {}).get("searchResults", []):
        entity = item.get("entity", {})
        if entity.get("platform", {}).get("name", "") != PLATFORM:
            continue
        if f",{platform_instance}." not in entity.get("urn", ""):
            continue
        name = entity.get("name", "")
        simple = name.split(".")[-1] if "." in name else name
        urn_map[simple] = entity["urn"]
    return urn_map


def emit_lineage(emitter, urn_map, dry_run=False):
    count = 0
    for downstream, upstream_names in TABLE_LINEAGE.items():
        if downstream not in urn_map:
            print(f"    ✗ {downstream}: not found in DataHub (run ingestion first)")
            continue

        upstreams = [urn_map[t] for t in upstream_names if t in urn_map]
        missing = [t for t in upstream_names if t not in urn_map]
        if missing:
            print(f"    ⚠ {downstream}: upstream(s) not found — {', '.join(missing)}")
        if not upstreams:
            continue

        if dry_run:
            print(f"    → {downstream} ← {', '.join(upstream_names)}")
            count += 1
            continue

        emitter.emit(MetadataChangeProposalWrapper(
            entityUrn=urn_map[downstream],
            aspect=UpstreamLineageClass(
                upstreams=[
                    UpstreamClass(dataset=u, type=DatasetLineageTypeClass.TRANSFORMED)
                    for u in upstreams
                ]
            ),
        ))
        print(f"    ✓ {downstream} ← {', '.join(upstream_names)}")
        count += 1

    return count


def main():
    dry_run = False

    for arg in sys.argv[1:]:
        if arg == "--dry-run":
            dry_run = True
        elif arg == "--help":
            print("Usage: python add_lineage.py [--dry-run]")
            return
        else:
            print(f"Unknown flag: {arg}")
            sys.exit(1)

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

    print(f"\n  Instance: {DEFAULT_INSTANCE}")
    urn_map = discover_urns(graph, DEFAULT_INSTANCE)
    if not urn_map:
        print("  No datasets found — run ingestion first.")
        sys.exit(1)

    print(f"  Found {len(urn_map)} datasets: {', '.join(sorted(urn_map))}")
    count = emit_lineage(emitter, urn_map, dry_run=dry_run)

    print(f"\n{'='*50}")
    if dry_run:
        print(f"DRY RUN — {count} lineage edges would be created")
    else:
        print(f"✅ Lineage added: {count} relationships")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
