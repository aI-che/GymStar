-- View 1 (docs/02 §3, docs/04 K31): monthly revenue per (local month, stream, method).
-- revenue_month: first day of the Europe/Istanbul month of paid_at (fn_to_local, K15).
-- active_plan_count: distinct plans among this group's subscriptions that are Active NOW
-- (stored status; Frozen is not counted; 0 for POS_Sale/PT_Package). It is not historical:
-- old months drop as subscriptions end. The view does no lazy unfreeze/expiry itself.
-- payments -> subscription -> plan are N:1 LEFT JOINs, so counts and sums are not inflated.
CREATE OR REPLACE VIEW vw_admin_monthly_revenue AS
SELECT date_trunc('month', fn_to_local(p.paid_at))::date AS revenue_month,
       p.transaction_type,
       p.payment_method,
       count(*) AS transaction_count,
       sum(p.amount) AS total_amount,
       count(DISTINCT mp.plan_id) FILTER (WHERE ms.status = 'Active') AS active_plan_count
  FROM payments_and_pos p
  LEFT JOIN member_subscriptions ms ON ms.subscription_id = p.subscription_id
  LEFT JOIN membership_plans mp ON mp.plan_id = ms.plan_id
 GROUP BY 1, 2, 3;
