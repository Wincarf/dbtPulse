{{
    config(
        materialized='table',
        tags=['financial', 'transactional', 'commerce']
    )
}}

/*
  Monthly order volume and revenue by shipping region.

  Source: fiction-retail.main.orders (DataHub URN:
  urn:li:dataset:(urn:li:dataPlatform:sqlite,fiction-retail.main.orders,PROD))

  Modeled columns verified via DataHub schemaMetadata:
    - order_id, order_date, total_amount, shipping_country
*/

with orders as (

    select
        order_id,
        order_date,
        total_amount,
        shipping_country
    from {{ source('fiction_retail', 'orders') }}
    where order_id is not null
      and order_date is not null
      and shipping_country is not null

),

orders_enriched as (

    select
        order_id,
        shipping_country as region,
        strftime('%Y-%m', order_date) as order_month,
        total_amount
    from orders

)

select
    region || '-' || order_month as region_month_key,
    region,
    order_month,
    count(distinct order_id) as total_orders,
    sum(total_amount) as total_revenue
from orders_enriched
group by
    region,
    order_month
