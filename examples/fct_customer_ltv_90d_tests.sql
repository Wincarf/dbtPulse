-- fct_customer_ltv_90d — singular data tests
-- Run with: dbt test --select fct_customer_ltv_90d
--
-- These tests complement the schema tests (unique/not_null/accepted_values
-- / relationships) declared in fct_customer_ltv_90d_schema.yml.

-- ────────────────────────────────────────────────────────────────────────
-- Test 1: Net LTV arithmetic sanity (gross - refunds = net, tolerance 0.01)
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    customer_id,
    ltv_window_end_date,
    gross_ltv,
    total_refunds,
    net_ltv,
    round(gross_ltv - total_refunds, 2) as expected_net_ltv
from {{ ref('fct_customer_ltv_90d') }}
where abs(net_ltv - round(gross_ltv - total_refunds, 2)) > 0.01

-- ────────────────────────────────────────────────────────────────────────
-- Test 2: Window bounds — start_date is exactly 90 days before end_date
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    customer_id,
    ltv_window_start_date,
    ltv_window_end_date
from {{ ref('fct_customer_ltv_90d') }}
where julianday(ltv_window_end_date) - julianday(ltv_window_start_date) <> 90

-- ────────────────────────────────────────────────────────────────────────
-- Test 3: Promo usage rate ∈ [0, 1] even when order_count is zero
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    promo_usage_rate,
    promo_orders_count,
    order_count
from {{ ref('fct_customer_ltv_90d') }}
where promo_usage_rate < 0
   or promo_usage_rate > 1

-- ────────────────────────────────────────────────────────────────────────
-- Test 4: Return rate ∈ [0, 1]
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    return_rate,
    returned_orders_count,
    order_count
from {{ ref('fct_customer_ltv_90d') }}
where return_rate < 0
   or return_rate > 1

-- ────────────────────────────────────────────────────────────────────────
-- Test 5: Promo / return counts cannot exceed order count
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    order_count,
    promo_orders_count,
    returned_orders_count
from {{ ref('fct_customer_ltv_90d') }}
where promo_orders_count > order_count
   or returned_orders_count > order_count

-- ────────────────────────────────────────────────────────────────────────
-- Test 6: Highly engaged → order_count >= 2 AND recency <= 30 days
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    highly_engaged_flag,
    order_count,
    last_order_in_window,
    ltv_window_end_date,
    julianday(ltv_window_end_date) - julianday(last_order_in_window) as days_since_last_order
from {{ ref('fct_customer_ltv_90d') }}
where highly_engaged_flag = 1
  and (
      order_count < 2
      or julianday(ltv_window_end_date) - julianday(last_order_in_window) > 30
      or last_order_in_window is null
  )

-- ────────────────────────────────────────────────────────────────────────
-- Test 7: Customers with net_ltv > 0 must have order_count >= 1
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    net_ltv,
    order_count
from {{ ref('fct_customer_ltv_90d') }}
where net_ltv > 0 and order_count < 1

-- ────────────────────────────────────────────────────────────────────────
-- Test 8: Weighted 1y LTV must be <= net_ltv for churned/dormant/new
-- (churned × 0.10, dormant × 0.50, new × 0.85)
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    customer_segment,
    net_ltv,
    weighted_projected_ltv_1y,
    case
        when customer_segment = 'churned' then net_ltv * 0.10
        when customer_segment = 'dormant' then net_ltv * 0.50
        when customer_segment = 'new'     then net_ltv * 0.85
        when customer_segment = 'active'  then net_ltv * 1.00
        when customer_segment = 'vip'     then net_ltv * 1.15
        else net_ltv
    end as expected_weighted
from {{ ref('fct_customer_ltv_90d') }}
where abs(weighted_projected_ltv_1y - round(
    case
        when customer_segment = 'churned' then net_ltv * 0.10
        when customer_segment = 'dormant' then net_ltv * 0.50
        when customer_segment = 'new'     then net_ltv * 0.85
        when customer_segment = 'active'  then net_ltv * 1.00
        when customer_segment = 'vip'     then net_ltv * 1.15
        else net_ltv
    end, 2)) > 0.01

-- ────────────────────────────────────────────────────────────────────────
-- Test 9: Exactly ONE snapshot date per run (all rows share the same
-- ltv_window_end_date for a given dbt invocation)
-- ────────────────────────────────────────────────────────────────────────
with distinct_dates as (
    select count(distinct ltv_window_end_date) as n_distinct_dates
    from {{ ref('fct_customer_ltv_90d') }}
)
select n_distinct_dates
from distinct_dates
where n_distinct_dates > 1

-- ────────────────────────────────────────────────────────────────────────
-- Test 10: No negative monetary values anywhere
-- ────────────────────────────────────────────────────────────────────────
select
    customer_ltv_id,
    'gross_ltv'            as metric, gross_ltv            as value from {{ ref('fct_customer_ltv_90d') }} where gross_ltv            < 0
union all
select
    customer_ltv_id,
    'total_refunds'        as metric, total_refunds        as value from {{ ref('fct_customer_ltv_90d') }} where total_refunds        < 0
union all
select
    customer_ltv_id,
    'avg_order_value'      as metric, avg_order_value      as value from {{ ref('fct_customer_ltv_90d') }} where avg_order_value      < 0
union all
select
    customer_ltv_id,
    'largest_order_net'    as metric, largest_order_net    as value from {{ ref('fct_customer_ltv_90d') }} where largest_order_net    < 0
union all
select
    customer_ltv_id,
    'smallest_order_net'   as metric, smallest_order_net   as value from {{ ref('fct_customer_ltv_90d') }} where smallest_order_net   < 0
