-- 模块 5：漏斗边界测试（MySQL 8+）
-- 验证 view -> cart -> purchase 是按“前一步之后的最早事件”推进，
-- 不会因为用户第一次 cart 早于第一次 view 而漏算后续有效路径。

WITH test_events(user_id, event_time_utc, event_type) AS (
  SELECT 1, '2020-01-01 09:00:00', 'cart' UNION ALL
  SELECT 1, '2020-01-01 10:00:00', 'view' UNION ALL
  SELECT 1, '2020-01-01 11:00:00', 'cart' UNION ALL
  SELECT 1, '2020-01-01 12:00:00', 'purchase'
), first_view AS (
  SELECT user_id, MIN(event_time_utc) AS first_view_time
  FROM test_events WHERE event_type = 'view' GROUP BY user_id
), first_cart_after_view AS (
  SELECT v.user_id, MIN(c.event_time_utc) AS first_cart_after_view_time
  FROM first_view v JOIN test_events c
    ON c.user_id = v.user_id AND c.event_type = 'cart'
   AND c.event_time_utc >= v.first_view_time
  GROUP BY v.user_id
), first_purchase_after_cart AS (
  SELECT c.user_id, MIN(p.event_time_utc) AS first_purchase_after_cart_time
  FROM first_cart_after_view c JOIN test_events p
    ON p.user_id = c.user_id AND p.event_type = 'purchase'
   AND p.event_time_utc >= c.first_cart_after_view_time
  GROUP BY c.user_id
)
SELECT
  (SELECT COUNT(*) FROM first_view) AS view_users,
  (SELECT COUNT(*) FROM first_cart_after_view) AS cart_users,
  (SELECT COUNT(*) FROM first_purchase_after_cart) AS purchase_users,
  CASE WHEN (SELECT COUNT(*) FROM first_purchase_after_cart) = 1 THEN 'PASS' ELSE 'FAIL' END AS test_status;
