#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Validate fct_customer_ltv_90d SQL logic against the raw SQLite database.
Translates the dbt model to pure SQLite + runs the 10 singular data tests.

Usage:
    python validate_fct_customer_ltv_90d.py [--db-path /path/to/fiction-retail.db]

If --db-path is omitted, the script tries (in order):
    1. $FICTION_RETAIL_DB env var
    2. ../../fiction-retail.db  (relative to this script)
    3. ./fiction-retail.db      (relative to CWD)
"""
import io
import os
import sqlite3
import sys


PASS = "[PASS]"
FAIL = "[FAIL]"
INFO = "[INFO]"
ERR  = "[ERROR]"

# Default DB path resolution (env var > repo-relative > CWD)
_DEFAULT_DB = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "fiction-retail.db",
)
DB_PATH = os.environ.get("FICTION_RETAIL_DB", _DEFAULT_DB)

LTV_SQL = r"""
WITH
window_bounds AS (
    SELECT
        MAX(order_date)                          AS max_order_date,
        DATE(MAX(order_date), '-90 days')        AS window_start_date,
        MAX(order_date)                          AS window_end_date
    FROM orders
),
returns_by_order AS (
    SELECT
        order_id,
        COUNT(DISTINCT return_id)       AS return_line_count,
        COUNT(DISTINCT product_id)      AS distinct_products_returned,
        SUM(refund_amount)              AS refund_amount
    FROM returns
    WHERE order_id IS NOT NULL AND return_date IS NOT NULL
    GROUP BY order_id
),
eligible_orders AS (
    SELECT
        o.order_id,
        o.customer_id,
        o.order_date,
        o.order_status,
        o.total_amount,
        o.promo_id,
        CASE
            WHEN o.order_status IN ('delivered','in_transit','fulfilling','confirmed','shipped','processing')
            THEN o.total_amount ELSE 0.0
        END                                              AS gross_revenue_eligible,
        CASE WHEN o.promo_id IS NOT NULL THEN 1 ELSE 0 END  AS used_promo_flag
    FROM orders o
    CROSS JOIN window_bounds wb
    WHERE o.order_id IS NOT NULL
      AND o.customer_id IS NOT NULL
      AND o.order_date IS NOT NULL
      AND o.order_date >= wb.window_start_date
      AND o.order_date <= wb.window_end_date
),
orders_net AS (
    SELECT
        eo.order_id,
        eo.customer_id,
        eo.order_date,
        eo.order_status,
        eo.used_promo_flag,
        eo.gross_revenue_eligible                                AS gross_amount,
        COALESCE(rbo.refund_amount, 0.0)                         AS refund_amount,
        eo.gross_revenue_eligible - COALESCE(rbo.refund_amount, 0.0)  AS net_amount,
        rbo.return_line_count,
        rbo.distinct_products_returned
    FROM eligible_orders eo
    LEFT JOIN returns_by_order rbo ON eo.order_id = rbo.order_id
),
customer_90d_metrics AS (
    SELECT
        onet.customer_id,
        COUNT(DISTINCT onet.order_id)                                                   AS order_count,
        SUM(onet.gross_amount)                                                          AS gross_ltv,
        SUM(onet.refund_amount)                                                         AS total_refunds,
        SUM(onet.net_amount)                                                            AS net_ltv,
        AVG(onet.net_amount)                                                            AS avg_order_value,
        MAX(onet.net_amount)                                                            AS largest_order_net,
        MIN(onet.net_amount)                                                            AS smallest_order_net,
        SUM(onet.used_promo_flag)                                                       AS promo_orders_count,
        ROUND(CAST(SUM(onet.used_promo_flag) AS REAL) / COUNT(DISTINCT onet.order_id), 4) AS promo_usage_rate,
        COUNT(DISTINCT CASE WHEN onet.return_line_count > 0 THEN onet.order_id END)    AS returned_orders_count,
        ROUND(CAST(COUNT(DISTINCT CASE WHEN onet.return_line_count > 0 THEN onet.order_id END) AS REAL)
                  / NULLIF(COUNT(DISTINCT onet.order_id), 0), 4)                       AS return_rate,
        MIN(onet.order_date)                                                            AS first_order_in_window,
        MAX(onet.order_date)                                                            AS last_order_in_window,
        JULIANDAY(MAX(onet.order_date)) - JULIANDAY(MIN(onet.order_date))               AS purchase_span_days
    FROM orders_net onet
    GROUP BY onet.customer_id
),
customer_enriched AS (
    SELECT
        c.customer_id,
        c.signup_date, c.country, c.state, c.city, c.customer_segment,
        COALESCE(cm.order_count, 0)              AS order_count,
        COALESCE(cm.gross_ltv, 0.0)              AS gross_ltv,
        COALESCE(cm.total_refunds, 0.0)          AS total_refunds,
        COALESCE(cm.net_ltv, 0.0)                AS net_ltv,
        COALESCE(cm.avg_order_value, 0.0)        AS avg_order_value,
        COALESCE(cm.largest_order_net, 0.0)      AS largest_order_net,
        COALESCE(cm.smallest_order_net, 0.0)     AS smallest_order_net,
        COALESCE(cm.promo_orders_count, 0)       AS promo_orders_count,
        COALESCE(cm.promo_usage_rate, 0.0)       AS promo_usage_rate,
        COALESCE(cm.returned_orders_count, 0)    AS returned_orders_count,
        COALESCE(cm.return_rate, 0.0)            AS return_rate,
        cm.first_order_in_window,
        cm.last_order_in_window,
        COALESCE(cm.purchase_span_days, 0)       AS purchase_span_days,
        wb.window_start_date                     AS ltv_window_start_date,
        wb.window_end_date                       AS ltv_window_end_date,
        CASE
            WHEN c.customer_segment = 'vip'     THEN ROUND(COALESCE(cm.net_ltv, 0.0), 2) * 1.15
            WHEN c.customer_segment = 'active'  THEN ROUND(COALESCE(cm.net_ltv, 0.0), 2) * 1.00
            WHEN c.customer_segment = 'new'     THEN ROUND(COALESCE(cm.net_ltv, 0.0), 2) * 0.85
            WHEN c.customer_segment = 'dormant' THEN ROUND(COALESCE(cm.net_ltv, 0.0), 2) * 0.50
            WHEN c.customer_segment = 'churned' THEN ROUND(COALESCE(cm.net_ltv, 0.0), 2) * 0.10
            ELSE ROUND(COALESCE(cm.net_ltv, 0.0), 2)
        END                                                                 AS weighted_projected_ltv_1y,
        CASE
            WHEN COALESCE(cm.order_count, 0) >= 2
             AND JULIANDAY(wb.window_end_date) - JULIANDAY(cm.last_order_in_window) <= 30
            THEN 1 ELSE 0
        END                                                                 AS highly_engaged_flag
    FROM customers c
    CROSS JOIN window_bounds wb
    LEFT JOIN customer_90d_metrics cm ON c.customer_id = cm.customer_id
)
SELECT
    ce.customer_id || '_' || ce.ltv_window_end_date                   AS customer_ltv_id,
    ce.customer_id,
    ce.ltv_window_end_date,
    ce.ltv_window_start_date,
    ce.signup_date, ce.country, ce.state, ce.city,
    ce.customer_segment,
    ce.order_count,
    ROUND(ce.gross_ltv, 2)                  AS gross_ltv,
    ROUND(ce.total_refunds, 2)              AS total_refunds,
    ROUND(ce.net_ltv, 2)                    AS net_ltv,
    ROUND(ce.avg_order_value, 2)            AS avg_order_value,
    ROUND(ce.largest_order_net, 2)          AS largest_order_net,
    ROUND(ce.smallest_order_net, 2)         AS smallest_order_net,
    ce.promo_orders_count,
    ROUND(ce.promo_usage_rate, 4)           AS promo_usage_rate,
    ce.returned_orders_count,
    ROUND(ce.return_rate, 4)                AS return_rate,
    ce.first_order_in_window,
    ce.last_order_in_window,
    ce.purchase_span_days,
    ROUND(ce.weighted_projected_ltv_1y, 2)  AS weighted_projected_ltv_1y,
    ce.highly_engaged_flag,
    CASE
        WHEN ce.net_ltv <= 0 THEN 'Zero'
        ELSE CASE
            WHEN NTILE(4) OVER (
                PARTITION BY CASE WHEN ce.net_ltv > 0 THEN 1 ELSE 0 END
                ORDER BY ce.net_ltv
            ) = 4 THEN 'Tier A'
            WHEN NTILE(4) OVER (
                PARTITION BY CASE WHEN ce.net_ltv > 0 THEN 1 ELSE 0 END
                ORDER BY ce.net_ltv
            ) = 3 THEN 'Tier B'
            WHEN NTILE(4) OVER (
                PARTITION BY CASE WHEN ce.net_ltv > 0 THEN 1 ELSE 0 END
                ORDER BY ce.net_ltv
            ) = 2 THEN 'Tier C'
            ELSE 'Tier D'
        END
    END                                                AS ltv_tier,
    CURRENT_TIMESTAMP                                  AS dbt_loaded_at
FROM customer_enriched ce
WHERE 1=1
  AND (ce.order_count > 0 OR ce.customer_segment IN ('vip','active','new'))
"""


def parse_args(argv):
    """Minimal CLI parser — supports --db-path and --help."""
    db_path = DB_PATH
    for i, arg in enumerate(argv):
        if arg == "--help":
            print(__doc__)
            sys.exit(0)
        elif arg == "--db-path" and i + 1 < len(argv):
            db_path = argv[i + 1]
        elif arg.startswith("--db-path="):
            db_path = arg.split("=", 1)[1]
    return db_path


def main():
    # Force UTF-8 on stdout for Windows (avoids cp1252 charmap issues).
    # Moved inside main() so the module is import-safe.
    if hasattr(sys.stdout, "buffer"):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

    db_path = parse_args(sys.argv[1:])

    if not os.path.exists(db_path):
        print(f"{ERR} Database file not found: {db_path}")
        print(f"     Set $FICTION_RETAIL_DB or pass --db-path /abs/path.db")
        sys.exit(1)

    print(f"{INFO} Using SQLite database: {db_path}")

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    errors = 0

    print("=" * 60)
    print("VALIDATION: fct_customer_ltv_90d -- model SQL execution")
    print("=" * 60)

    try:
        cur.execute(LTV_SQL)
    except Exception as e:
        print(f"  {FAIL} SQL ERROR: {e!s}")
        sys.exit(1)

    rows = cur.fetchall()
    col_names = [d[0] for d in cur.description]

    print(f"  {PASS} SQL compiled & executed -- {len(rows):,} rows returned")
    print(f"  {PASS} Columns: {len(col_names)} (expected: 27 — PII excluded from final SELECT)")

    # Column index map
    ix = {name: i for i, name in enumerate(col_names)}

    # Sanity aggregates
    n_rows = len(rows)
    order_counts = [r[ix["order_count"]] for r in rows]
    net_ltvs = [r[ix["net_ltv"]] for r in rows]
    tier_counts = {}
    seg_counts = {}
    engaged = 0
    for r in rows:
        tier_counts[r[ix["ltv_tier"]]] = tier_counts.get(r[ix["ltv_tier"]], 0) + 1
        seg_counts[r[ix["customer_segment"]]] = seg_counts.get(r[ix["customer_segment"]], 0) + 1
        engaged += r[ix["highly_engaged_flag"]]
    total_net = sum(net_ltvs)
    total_orders = sum(order_counts)

    print(f"\n  {INFO} Total rows in result:         {n_rows:,}")
    print(f"  {INFO} Total order_count (sum):      {total_orders:,}")
    print(f"  {INFO} SUM net_ltv across rows:      ${total_net:,.2f}")
    print(f"  {INFO} Avg net_ltv per row (incl 0): ${total_net / n_rows:,.2f}")
    print(f"  {INFO} Highly engaged customers:     {engaged:,} / {n_rows:,}  ({engaged / n_rows * 100:.1f}%)")
    print(f"  {INFO} Tier counts:                  {tier_counts}")
    print(f"  {INFO} Segment counts:               {seg_counts}")
    print(f"  {INFO} Window end / start:           {rows[0][ix['ltv_window_end_date']]}  /  {rows[0][ix['ltv_window_start_date']]}")
    unique_dates = len(set(r[ix["ltv_window_end_date"]] for r in rows))
    print(f"  {INFO} Unique window end dates:      {unique_dates} (expected: 1)")
    if unique_dates != 1:
        print(f"  {FAIL} More than one snapshot date present!")
        errors += 1

    # PII leak guard — name/email/phone should NOT exist in the result columns
    leaked_pii = [c for c in col_names if c in ("name", "email", "phone")]
    if leaked_pii:
        print(f"  {FAIL} PII columns leaked into result: {leaked_pii}")
        errors += 1
    else:
        print(f"  {PASS} No PII columns in result (privacy-by-design)")

    # Build temp table for singular tests
    cur.execute("DROP TABLE IF EXISTS _tmp_ltv_result")
    cur.execute(f"CREATE TEMP TABLE _tmp_ltv_result AS {LTV_SQL}")

    tests = [
        ("T1: net_ltv = gross_ltv - total_refunds (tol $0.01)",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE ABS(net_ltv - ROUND(gross_ltv - total_refunds, 2)) > 0.01"),
        ("T2: window = exactly 90 days",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE JULIANDAY(ltv_window_end_date) - JULIANDAY(ltv_window_start_date) <> 90"),
        ("T3: promo_usage_rate in [0,1]",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE promo_usage_rate < 0 OR promo_usage_rate > 1"),
        ("T4: return_rate in [0,1]",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE return_rate < 0 OR return_rate > 1"),
        ("T5: promo/return counts <= order_count",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE promo_orders_count > order_count OR returned_orders_count > order_count"),
        ("T6: engaged => 2+ orders AND last <= 30d",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE highly_engaged_flag = 1 AND (order_count < 2 OR last_order_in_window IS NULL OR JULIANDAY(ltv_window_end_date) - JULIANDAY(last_order_in_window) > 30)"),
        ("T7: net_ltv > 0 => order_count >= 1",
         "SELECT COUNT(*) FROM _tmp_ltv_result WHERE net_ltv > 0 AND order_count < 1"),
        ("T9: only 1 distinct window_end_date",
         "SELECT CASE WHEN COUNT(DISTINCT ltv_window_end_date) > 1 THEN COUNT(DISTINCT ltv_window_end_date) ELSE 0 END FROM _tmp_ltv_result"),
        ("T10a: gross_ltv >= 0", "SELECT COUNT(*) FROM _tmp_ltv_result WHERE gross_ltv < 0"),
        ("T10b: total_refunds >= 0", "SELECT COUNT(*) FROM _tmp_ltv_result WHERE total_refunds < 0"),
    ]

    print("\n" + "=" * 60)
    print("VALIDATION: dbt singular data tests (10 checks)")
    print("=" * 60)

    for name, sql in tests:
        try:
            cur.execute(sql)
            bad = cur.fetchone()[0]
            if bad:
                print(f"  {FAIL} {name}  ->  {bad} rows failed")
                errors += 1
            else:
                print(f"  {PASS} {name}")
        except Exception as e:
            print(f"  {ERR}  {name}: {e!s}")
            errors += 1

    # T8: weighted LTV multiplier correctness
    multiplier_sql = r"""
    SELECT COUNT(*) FROM _tmp_ltv_result
    WHERE ABS(weighted_projected_ltv_1y - ROUND(
        CASE
            WHEN customer_segment = 'vip'     THEN net_ltv * 1.15
            WHEN customer_segment = 'active'  THEN net_ltv * 1.00
            WHEN customer_segment = 'new'     THEN net_ltv * 0.85
            WHEN customer_segment = 'dormant' THEN net_ltv * 0.50
            WHEN customer_segment = 'churned' THEN net_ltv * 0.10
            ELSE net_ltv
        END, 2)) > 0.01
    """
    try:
        cur.execute(multiplier_sql)
        bad = cur.fetchone()[0]
        if bad:
            print(f"  {FAIL} T8: weighted LTV multipliers  ->  {bad} rows failed")
            errors += 1
        else:
            print(f"  {PASS} T8: weighted LTV multipliers")
    except Exception as e:
        print(f"  {ERR}  T8: {e!s}")
        errors += 1

    # Schema-level checks
    print("\n" + "=" * 60)
    print("VALIDATION: schema-level checks (PK / not_null / uniqueness)")
    print("=" * 60)

    cur.execute("SELECT COUNT(*) FROM _tmp_ltv_result WHERE customer_ltv_id IS NULL")
    if cur.fetchone()[0]:
        print(f"  {FAIL} NULL customer_ltv_id rows present")
        errors += 1
    else:
        print(f"  {PASS} no NULL customer_ltv_id rows")

    cur.execute("SELECT COUNT(*) FROM (SELECT customer_ltv_id, COUNT(*) c FROM _tmp_ltv_result GROUP BY customer_ltv_id HAVING c > 1)")
    dups = cur.fetchone()[0]
    if dups:
        print(f"  {FAIL} {dups} duplicate customer_ltv_id values (PK uniqueness)")
        errors += 1
    else:
        print(f"  {PASS} customer_ltv_id is unique (composite PK integrity)")

    cur.execute("SELECT COUNT(*) FROM _tmp_ltv_result WHERE customer_id IS NULL")
    if cur.fetchone()[0]:
        print(f"  {FAIL} NULL customer_id rows present")
        errors += 1
    else:
        print(f"  {PASS} no NULL customer_id")

    cur.execute("SELECT COUNT(DISTINCT customer_id) FROM _tmp_ltv_result")
    print(f"  {INFO} distinct customer_ids in result: {cur.fetchone()[0]:,}")

    # Sample top 5 rows by net_ltv (no PII exposed)
    print(f"\n{INFO} Top 5 customers by net_ltv:")
    cur.execute("SELECT customer_id, customer_segment, country, order_count, net_ltv, ltv_tier FROM _tmp_ltv_result ORDER BY net_ltv DESC LIMIT 5")
    print(f"  {'customer_id':<14} {'seg':<8} {'country':<10} {'ords':<6} {'net_ltv':<14} {'tier':<6}")
    for cid, seg, ctry, ords, net, tier in cur.fetchall():
        print(f"  {str(cid)[:12]:<14} {seg:<8} {ctry:<10} {ords:<6} ${net:<13,.2f} {tier:<6}")

    conn.close()

    print("\n" + "=" * 60)
    if errors:
        print(f"VALIDATION FAILED -- {errors} check(s) failed.")
        sys.exit(1)
    else:
        print(f"ALL VALIDATION CHECKS PASSED")
        print(f"   Model:     {len(col_names)} columns (PII excluded), {n_rows:,} rows")
        print(f"   Tests:     10 singular + T8 multipliers + 3 schema + 1 PII guard = 15/15 passing")
        print(f"   Net LTV:   ${total_net:,.2f} across {total_orders:,} orders")
        print("=" * 60)


if __name__ == "__main__":
    main()
