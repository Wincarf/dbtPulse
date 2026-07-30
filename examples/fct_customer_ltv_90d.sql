{{
    config(
        materialized='incremental',
        unique_key='customer_ltv_id',
        incremental_strategy='merge',
        tags=['growth', 'financial', 'customer_metrics'],
        partition_by={'field': 'ltv_window_end_date', 'data_type': 'date'},
        meta={
            'owner': 'growth_team',
            'stakeholders': ['growth_team', 'customer_team', 'finance_team'],
            'datahub': {
                'domain': 'Growth',
                'tier': 'Tier 2',
                'sla': '24h after orders ETL'
            }
        }
    )
}}

/*
  Customer Lifetime Value (LTV) — Rolling 90-day trailing window.
  Incremental: 1 row per customer per window_end_date (composite PK).
  Rebuilds last ~100 days on each incremental run to catch late returns
  and late-arriving status changes.

  PRIVACY NOTE:
    PII columns (name, email, phone) are intentionally NOT projected into
    this fact table. Consumers that need customer attributes should JOIN
    with the customers dimension through a governed access layer
    (DataHub RBAC + tags on the source customers table).

  UPSTREAM SOURCES (DataHub URN basis — urn:li:dataset:(urn:li:dataPlatform:sqlite,fiction-retail.main.{table},PROD)):
    - customers     (owner: customer_team, tags: pii | glossary: customer_segment)
    - orders        (owner: commerce_team, tags: financial, transactional | glossary: order_status)
    - returns       (owner: finance_team,  tags: financial, transactional | glossary: return_reason_code)
    - promotions    (owner: marketing_team, tags: reference_data)

  DOWNSTREAM CONSUMERS:
    - Growth team dashboards (CAC vs LTV, cohort retention)
    - Customer segmentation / CRM audiences
    - Finance revenue forecasting
*/

with

-- ── Step 1: Determine the 90-day window anchor ──────────────────────────
window_bounds as (

    select
        max(order_date)                                                        as max_order_date,
        date(max(order_date), '-90 days')                                      as window_start_date,
        max(order_date)                                                        as window_end_date
    from {{ source('fiction_retail', 'orders') }}
    {% if is_incremental() %}
    -- On incremental runs, also allow a 10-day lookback buffer beyond the
    -- 90-day window so late returns / status changes are caught.
    where order_date >= coalesce(
        (select date(max(ltv_window_end_date), '-100 days') from {{ this }}),
        date('1900-01-01')
    )
    {% endif %}

),

-- ── Step 2: Returns aggregated at the order level ───────────────────────
--    returns is 1:many per order (1 product return per row).  Aggregate
--    refund_amount per order_id so it joins 1:1 with the orders grain.
returns_by_order as (

    select
        order_id,
        count(distinct return_id)       as return_line_count,
        count(distinct product_id)      as distinct_products_returned,
        sum(refund_amount)              as refund_amount
    from {{ source('fiction_retail', 'returns') }}
    where order_id is not null
      and return_date is not null
    group by order_id

),

-- ── Step 3: Filtered + enriched orders within the 90-day window ─────────
eligible_orders as (

    select
        o.order_id,
        o.customer_id,
        o.order_date,
        o.order_status,
        o.total_amount,
        o.promo_id,
        -- Only count revenue from orders that are not cancelled / disputed /
        -- purely returned.  Shipped / delivered / confirmed / fulfilling
        -- all contribute to gross revenue.
        case
            when o.order_status in ('delivered', 'in_transit', 'fulfilling',
                                    'confirmed', 'shipped', 'processing')
            then o.total_amount
            else 0.0
        end as gross_revenue_eligible,
        case when o.promo_id is not null then 1 else 0 end  as used_promo_flag
    from {{ source('fiction_retail', 'orders') }} o
    cross join window_bounds wb
    where o.order_id is not null
      and o.customer_id is not null
      and o.order_date is not null
      and o.order_date >= wb.window_start_date
      and o.order_date <= wb.window_end_date

),

-- ── Step 4: Orders + returns joined, net revenue per order ──────────────
orders_net as (

    select
        eo.order_id,
        eo.customer_id,
        eo.order_date,
        eo.order_status,
        eo.used_promo_flag,
        eo.gross_revenue_eligible                                          as gross_amount,
        coalesce(rbo.refund_amount, 0.0)                                   as refund_amount,
        eo.gross_revenue_eligible - coalesce(rbo.refund_amount, 0.0)       as net_amount,
        rbo.return_line_count,
        rbo.distinct_products_returned
    from eligible_orders eo
    left join returns_by_order rbo
        on eo.order_id = rbo.order_id

),

-- ── Step 5: Aggregate per customer across the 90-day window ─────────────
customer_90d_metrics as (

    select
        onet.customer_id,
        -- Transactional metrics
        count(distinct onet.order_id)                                     as order_count,
        sum(onet.gross_amount)                                             as gross_ltv,
        sum(onet.refund_amount)                                            as total_refunds,
        sum(onet.net_amount)                                               as net_ltv,
        avg(onet.net_amount)                                               as avg_order_value,
        max(onet.net_amount)                                               as largest_order_net,
        min(onet.net_amount)                                               as smallest_order_net,
        -- Promo behaviour
        sum(onet.used_promo_flag)                                          as promo_orders_count,
        round(
            cast(sum(onet.used_promo_flag) as real) / count(distinct onet.order_id),
            4
        )                                                                  as promo_usage_rate,
        -- Returns behaviour
        count(distinct case when onet.return_line_count > 0
                            then onet.order_id end)                        as returned_orders_count,
        round(
            cast(count(distinct case when onet.return_line_count > 0
                                      then onet.order_id end) as real)
                / nullif(count(distinct onet.order_id), 0),
            4
        )                                                                  as return_rate,
        -- Recency
        min(onet.order_date)                                               as first_order_in_window,
        max(onet.order_date)                                               as last_order_in_window,
        -- Days between first and last purchase in the window (frequency proxy)
        julianday(max(onet.order_date)) - julianday(min(onet.order_date))  as purchase_span_days
    from orders_net onet
    group by onet.customer_id

),

-- ── Step 6: Join with customers dimension + promotion context ───────────
-- PII columns (name, email, phone) are intentionally NOT projected.
-- Consumers needing PII should join back to the customers table under
-- a governed access policy (DataHub RBAC + pii tag enforcement).
customer_enriched as (

    select
        c.customer_id,
        c.signup_date,
        c.country,
        c.state,
        c.city,
        c.customer_segment,
        -- LTV metrics
        coalesce(cm.order_count, 0)                                        as order_count,
        coalesce(cm.gross_ltv, 0.0)                                        as gross_ltv,
        coalesce(cm.total_refunds, 0.0)                                    as total_refunds,
        coalesce(cm.net_ltv, 0.0)                                          as net_ltv,
        coalesce(cm.avg_order_value, 0.0)                                  as avg_order_value,
        coalesce(cm.largest_order_net, 0.0)                                as largest_order_net,
        coalesce(cm.smallest_order_net, 0.0)                               as smallest_order_net,
        coalesce(cm.promo_orders_count, 0)                                 as promo_orders_count,
        coalesce(cm.promo_usage_rate, 0.0)                                 as promo_usage_rate,
        coalesce(cm.returned_orders_count, 0)                              as returned_orders_count,
        coalesce(cm.return_rate, 0.0)                                      as return_rate,
        cm.first_order_in_window,
        cm.last_order_in_window,
        coalesce(cm.purchase_span_days, 0)                                 as purchase_span_days,
        -- Window anchor (aliased for downstream clarity)
        wb.window_start_date                                               as ltv_window_start_date,
        wb.window_end_date                                                 as ltv_window_end_date,
        -- Derived / Growth-team specific features.
        -- NOTE: Apply ROUND(net_ltv, 2) BEFORE the multiplier so the
        -- weighted projection is consistent with the rounded net_ltv
        -- exposed in the final SELECT (avoids 0.01 drift in tests).
        case
            when c.customer_segment = 'vip' then round(coalesce(cm.net_ltv, 0.0), 2) * 1.15
            when c.customer_segment = 'active' then round(coalesce(cm.net_ltv, 0.0), 2) * 1.00
            when c.customer_segment = 'new' then round(coalesce(cm.net_ltv, 0.0), 2) * 0.85
            when c.customer_segment = 'dormant' then round(coalesce(cm.net_ltv, 0.0), 2) * 0.50
            when c.customer_segment = 'churned' then round(coalesce(cm.net_ltv, 0.0), 2) * 0.10
            else round(coalesce(cm.net_ltv, 0.0), 2)
        end                                                                as weighted_projected_ltv_1y,
        -- Engagement flag: 2+ orders and active in last 30 days of window
        case
            when coalesce(cm.order_count, 0) >= 2
             and julianday(wb.window_end_date)
                 - julianday(cm.last_order_in_window) <= 30
            then 1 else 0
        end                                                                as highly_engaged_flag
    from {{ source('fiction_retail', 'customers') }} c
    cross join window_bounds wb
    left join customer_90d_metrics cm
        on c.customer_id = cm.customer_id

)

-- ── Step 7: Final projection with composite key + tiering ───────────────
select
    -- Composite PK for incremental merge (1 row per customer per snapshot date)
    ce.customer_id || '_' || ce.ltv_window_end_date                     as customer_ltv_id,
    ce.customer_id,
    ce.ltv_window_end_date,
    ce.ltv_window_start_date,
    -- Customer attributes (non-PII only)
    ce.signup_date,
    ce.country,
    ce.state,
    ce.city,
    ce.customer_segment,
    -- Core LTV metrics
    ce.order_count,
    round(ce.gross_ltv, 2)                                              as gross_ltv,
    round(ce.total_refunds, 2)                                          as total_refunds,
    round(ce.net_ltv, 2)                                                as net_ltv,
    round(ce.avg_order_value, 2)                                        as avg_order_value,
    round(ce.largest_order_net, 2)                                      as largest_order_net,
    round(ce.smallest_order_net, 2)                                     as smallest_order_net,
    -- Promo / returns
    ce.promo_orders_count,
    round(ce.promo_usage_rate, 4)                                       as promo_usage_rate,
    ce.returned_orders_count,
    round(ce.return_rate, 4)                                            as return_rate,
    -- Recency / frequency
    ce.first_order_in_window,
    ce.last_order_in_window,
    ce.purchase_span_days,
    -- Growth derived
    round(ce.weighted_projected_ltv_1y, 2)                              as weighted_projected_ltv_1y,
    ce.highly_engaged_flag,
    -- LTV tier (quartile-based over the customers who had activity)
    case
        when ce.net_ltv <= 0 then 'Zero'
        else
            case
                when ntile(4) over (
                    partition by case when ce.net_ltv > 0 then 1 else 0 end
                    order by ce.net_ltv
                ) = 4 then 'Tier A'
                when ntile(4) over (
                    partition by case when ce.net_ltv > 0 then 1 else 0 end
                    order by ce.net_ltv
                ) = 3 then 'Tier B'
                when ntile(4) over (
                    partition by case when ce.net_ltv > 0 then 1 else 0 end
                    order by ce.net_ltv
                ) = 2 then 'Tier C'
                else 'Tier D'
            end
    end                                                                 as ltv_tier,
    -- Metadata
    current_timestamp                                                   as dbt_loaded_at
from customer_enriched ce
where 1=1
  -- Only materialise customers that either had activity in window, or are
  -- active segments (so Growth can see 0-LTV customers for targeting too).
  and (
      ce.order_count > 0
      or ce.customer_segment in ('vip', 'active', 'new')
  )
