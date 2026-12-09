-- 模块 5：数据质量与口径守护
-- 用法：在 08_metrics.sql 之后执行。结果表用于看板和 Agent 的证据层。

USE ecommerce_analysis;

DROP TABLE IF EXISTS analysis_data_quality_daily;

CREATE TABLE analysis_data_quality_daily AS
WITH daily AS (
  SELECT
    event_date_utc AS dt,
    COUNT(*) AS events,
    COUNT(DISTINCT user_id) AS active_users,
    SUM(event_type = 'purchase') AS purchase_events,
    COUNT(DISTINCT CASE WHEN event_type = 'purchase' THEN user_id END) AS purchase_users,
    ROUND(SUM(CASE WHEN event_type = 'purchase' THEN price ELSE 0 END), 2) AS gmv,
    COUNT(DISTINCT CASE WHEN event_type = 'purchase' THEN user_session END) AS orders
  FROM user_behavior_clean
  GROUP BY event_date_utc
), baseline AS (
  SELECT
    AVG(events) AS avg_events,
    AVG(NULLIF(purchase_events, 0)) AS avg_purchase_events,
    AVG(NULLIF(gmv, 0)) AS avg_gmv
  FROM daily
  WHERE dt NOT BETWEEN '2019-11-15' AND '2019-11-17'
)
SELECT
  d.dt, d.events, d.active_users, d.purchase_events, d.purchase_users, d.gmv, d.orders,
  ROUND(d.gmv / NULLIF(d.orders, 0), 2) AS aov,
  CASE
    WHEN d.purchase_events = 0 AND d.events > b.avg_events * 1.5 THEN 'purchase_events_missing_suspected'
    WHEN d.gmv > b.avg_gmv * 2.5 OR d.purchase_events > b.avg_purchase_events * 2.5 THEN 'purchase_spike_suspected'
    ELSE 'normal'
  END AS quality_status,
  CASE
    WHEN d.dt BETWEEN '2019-11-15' AND '2019-11-17'
      THEN 'polluted_window_manual_review'
    ELSE 'not_flagged'
  END AS review_window
FROM daily AS d
CROSS JOIN baseline AS b
ORDER BY d.dt;

ALTER TABLE analysis_data_quality_daily ADD PRIMARY KEY (dt);

-- 守护校验：同一用户的严格漏斗必须满足 purchase <= cart <= view。
SELECT
  SUM(stage = 'purchase_after_cart' AND users > (
    SELECT users FROM analysis_funnel_user WHERE stage = 'cart_after_view'
  )) AS invalid_purchase_le_cart,
  SUM(stage = 'cart_after_view' AND users > (
    SELECT users FROM analysis_funnel_user WHERE stage = 'view'
  )) AS invalid_cart_le_view
FROM analysis_funnel_user;
