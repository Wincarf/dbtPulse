# Prerequisites — Fiction Retail Dataset Setup

These scripts ingest the Fiction Retail e-commerce dataset into DataHub and add base lineage + metadata. **Run them once before invoking the dbt agent or any of the `examples/` scripts.**

---

## 1. What you need first

| Component | Why | Install |
|---|---|---|
| **DataHub** running locally | The agent writes to DataHub's GraphQL + REST APIs | `datahub docker quickstart` |
| **Fiction Retail SQLite DB** | Source dataset (~96 MB, 10 tables) | Clone [DataHub's official `static-assets` repo](https://github.com/datahub-project/static-assets/tree/main/datasets/fiction-retail) and copy `datasets/fiction-retail/fiction-retail.db` next to `ingest.yaml` (no Kaggle account needed) |
| **Python 3.9+** with `acryl-datahub` | Runs the ingest recipe + the helper scripts | `pip install -r ../requirements.txt` |

---

## 2. Generate a DataHub access token

All three scripts require a Personal Access Token (PAT) to write metadata. Anonymous writes are refused.

```bash
# Option A — CLI (preferred)
datahub tokens create -l 30d

# Option B — DataHub UI
# Settings → Access Tokens & Credentials → Generate Personal Access Token
# Required roles: Edit Insights, Edit Global Metadata, Manage Tests & Assertions
```

Export the token (and the DataHub URL) as environment variables:

```bash
export DATAHUB_GMS_URL=http://localhost:8080
export DATAHUB_GMS_TOKEN=eyJhbGciOiJIUzUxMiJ9...   # paste the token here
```

> Tip: copy `../.env.example` to `../.env`, fill in the values, then `set -a && source ../.env && set +a`.

---

## 3. Run the three setup steps

Run them in this exact order — each step depends on the previous one.

```bash
# Step 1 — ingest the 10 tables into DataHub
datahub ingest -c ingest.yaml

# Step 2 — emit FK-based lineage between tables
python add_lineage.py

# Step 3 — attach tags, glossary terms, ownership
python add_metadata.py
```

### Dry-run (recommended first time)

Each Python script supports `--dry-run` to preview without writing:

```bash
python add_lineage.py --dry-run
python add_metadata.py --dry-run
```

---

## 4. What you should see in DataHub

After all three steps complete:

- **Datasets**: 10 tables under `urn:li:dataPlatform:sqlite,fiction-retail.main.*`
- **Lineage**: orders ← customers + promotions; order_items ← orders + products; etc.
- **Tags**: `pii` on `customers`, `financial` on orders/order_items/returns, `transactional`, `reference_data`
- **Glossary**: 6 terms (Order Status, Customer Segment, Discount %, Reorder Threshold, Return Reason Code, Shipment State)
- **Ownership**: customer_team, commerce_team, catalog_team, logistics_team, marketing_team, finance_team

Open `http://localhost:8080` and search for `fiction-retail` to verify.

---

## 5. Files in this folder

| File | Purpose |
|---|---|
| `ingest.yaml` | DataHub ingestion recipe — loads SQLite tables into the graph |
| `add_lineage.py` | Emits FK-based lineage edges between the 10 tables |
| `add_metadata.py` | Creates tags, glossary terms, and ownership assignments |

---

## 6. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `DATAHUB_GMS_TOKEN env var is not set` | You forgot to export the token. See step 2. |
| `Cannot connect to DataHub` | Check `DATAHUB_GMS_URL` and that `datahub docker quickstart` is running. |
| `No datasets found — run ingestion first` | Run `datahub ingest -c ingest.yaml` before the Python scripts. |
| `upsertCustomAssertion failed` | Assertion API requires DataHub 0.12.0+. Upgrade if running an older version. |
