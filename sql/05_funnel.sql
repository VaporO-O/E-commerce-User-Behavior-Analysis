-- 模块 1：转化漏斗分析
-- 口径说明：
-- 1. user-level strict funnel：同一用户在样本窗口内按 view -> cart -> purchase 顺序发生。
-- 2. session-level strict funnel：同一会话内按 view -> cart -> purchase 顺序发生。
-- 3. remove_from_cart 不作为主漏斗节点，单独观察“加购流失”。
-- 4. 本脚本会将关键结果落表，表名统一以 analysis_ 开头。

USE ecommerce_analysis;

DROP TABLE IF EXISTS analysis_event_distribution;
DROP TABLE IF EXISTS analysis_funnel_overview;
DROP TABLE IF EXISTS analysis_funnel_user;
DROP TABLE IF EXISTS analysis_funnel_session;
DROP TABLE IF EXISTS analysis_cart_remove_summary;
DROP TABLE IF EXISTS analysis_brand_funnel_top;

-- 1. 行为事件整体分布。
CREATE TABLE analysis_event_distribution AS
SELECT
  event_type,
  COUNT(*) AS events,
  COUNT(DISTINCT user_id) AS users,
  COUNT(DISTINCT user_session) AS sessions
FROM user_behavior_clean
GROUP BY event_type;

ALTER TABLE analysis_event_distribution
  ADD PRIMARY KEY (event_type);

-- 1b. 无序总览漏斗：分别统计“曾浏览 / 曾加购 / 曾购买”的独立用户数，不要求先后顺序。
--     本数据集大量 purchase 没有前置 cart，下面的严格漏斗会低估购买人数，
--     这里给出不要求顺序的口径作为对照，报告里两者并列解读。
CREATE TABLE analysis_funnel_overview AS
WITH user_flags AS (
  SELECT
    user_id,
    MAX(event_type = 'view') AS has_view,
    MAX(event_type = 'cart') AS has_cart,
    MAX(event_type = 'purchase') AS has_purchase
  FROM user_behavior_clean
  GROUP BY user_id
),
flag_counts AS (
  SELECT
    SUM(has_view) AS view_users,
    SUM(has_cart) AS cart_users,
    SUM(has_purchase) AS purchase_users,
    COUNT(*) AS total_users
  FROM user_flags
)
SELECT 1 AS stage_order, 'view' AS stage, view_users AS users,
       ROUND(view_users / NULLIF(total_users, 0), 4) AS share_of_all_users
FROM flag_counts
UNION ALL
SELECT 2 AS stage_order, 'cart' AS stage, cart_users AS users,
       ROUND(cart_users / NULLIF(total_users, 0), 4) AS share_of_all_users
FROM flag_counts
UNION ALL
SELECT 3 AS stage_order, 'purchase' AS stage, purchase_users AS users,
       ROUND(purchase_users / NULLIF(total_users, 0), 4) AS share_of_all_users
FROM flag_counts;

ALTER TABLE analysis_funnel_overview
  ADD PRIMARY KEY (stage_order);

-- 2. 用户级严格漏斗：view -> cart -> purchase。
CREATE TABLE analysis_funnel_user AS
WITH first_view AS (
  SELECT user_id, MIN(event_time_utc) AS first_view_time
  FROM user_behavior_clean
  WHERE event_type = 'view'
  GROUP BY user_id
), first_cart_after_view AS (
  SELECT v.user_id, v.first_view_time,
         MIN(c.event_time_utc) AS first_cart_after_view_time
  FROM first_view AS v
  LEFT JOIN user_behavior_clean AS c
    ON c.user_id = v.user_id
   AND c.event_type = 'cart'
   AND c.event_time_utc >= v.first_view_time
  GROUP BY v.user_id, v.first_view_time
), first_purchase_after_cart AS (
  SELECT c.user_id, c.first_view_time, c.first_cart_after_view_time,
         MIN(p.event_time_utc) AS first_purchase_after_cart_time
  FROM first_cart_after_view AS c
  LEFT JOIN user_behavior_clean AS p
    ON p.user_id = c.user_id
   AND p.event_type = 'purchase'
   AND c.first_cart_after_view_time IS NOT NULL
   AND p.event_time_utc >= c.first_cart_after_view_time
  GROUP BY c.user_id, c.first_view_time, c.first_cart_after_view_time
),
funnel_counts AS (
  SELECT
    COUNT(*) AS view_users,
    SUM(first_cart_after_view_time IS NOT NULL) AS cart_users,
    SUM(first_purchase_after_cart_time IS NOT NULL) AS purchase_users
  FROM first_purchase_after_cart
)
SELECT
  1 AS stage_order,
  'view' AS stage,
  view_users AS users,
  1.0000 AS previous_stage_rate,
  1.0000 AS view_to_stage_rate
FROM funnel_counts
UNION ALL
SELECT
  2 AS stage_order,
  'cart_after_view' AS stage,
  cart_users AS users,
  ROUND(cart_users / NULLIF(view_users, 0), 4) AS previous_stage_rate,
  ROUND(cart_users / NULLIF(view_users, 0), 4) AS view_to_stage_rate
FROM funnel_counts
UNION ALL
SELECT
  3 AS stage_order,
  'purchase_after_cart' AS stage,
  purchase_users AS users,
  ROUND(purchase_users / NULLIF(cart_users, 0), 4) AS previous_stage_rate,
  ROUND(purchase_users / NULLIF(view_users, 0), 4) AS view_to_stage_rate
FROM funnel_counts;

ALTER TABLE analysis_funnel_user
  ADD PRIMARY KEY (stage_order);

-- 3. 会话级严格漏斗：同一个 user_session 内 view -> cart -> purchase。
CREATE TABLE analysis_funnel_session AS
WITH first_view AS (
  SELECT user_session, MIN(event_time_utc) AS first_view_time
  FROM user_behavior_clean
  WHERE user_session <> 'unknown' AND event_type = 'view'
  GROUP BY user_session
), first_cart_after_view AS (
  SELECT v.user_session, v.first_view_time,
         MIN(c.event_time_utc) AS first_cart_after_view_time
  FROM first_view AS v
  LEFT JOIN user_behavior_clean AS c
    ON c.user_session = v.user_session
   AND c.event_type = 'cart'
   AND c.event_time_utc >= v.first_view_time
  GROUP BY v.user_session, v.first_view_time
), first_purchase_after_cart AS (
  SELECT c.user_session, c.first_view_time, c.first_cart_after_view_time,
         MIN(p.event_time_utc) AS first_purchase_after_cart_time
  FROM first_cart_after_view AS c
  LEFT JOIN user_behavior_clean AS p
    ON p.user_session = c.user_session
   AND p.event_type = 'purchase'
   AND c.first_cart_after_view_time IS NOT NULL
   AND p.event_time_utc >= c.first_cart_after_view_time
  GROUP BY c.user_session, c.first_view_time, c.first_cart_after_view_time
),
funnel_counts AS (
  SELECT
    COUNT(*) AS view_sessions,
    SUM(first_cart_after_view_time IS NOT NULL) AS cart_sessions,
    SUM(first_purchase_after_cart_time IS NOT NULL) AS purchase_sessions
  FROM first_purchase_after_cart
)
SELECT
  1 AS stage_order,
  'view' AS stage,
  view_sessions AS sessions,
  1.0000 AS previous_stage_rate,
  1.0000 AS view_to_stage_rate
FROM funnel_counts
UNION ALL
SELECT
  2 AS stage_order,
  'cart_after_view' AS stage,
  cart_sessions AS sessions,
  ROUND(cart_sessions / NULLIF(view_sessions, 0), 4) AS previous_stage_rate,
  ROUND(cart_sessions / NULLIF(view_sessions, 0), 4) AS view_to_stage_rate
FROM funnel_counts
UNION ALL
SELECT
  3 AS stage_order,
  'purchase_after_cart' AS stage,
  purchase_sessions AS sessions,
  ROUND(purchase_sessions / NULLIF(cart_sessions, 0), 4) AS previous_stage_rate,
  ROUND(purchase_sessions / NULLIF(view_sessions, 0), 4) AS view_to_stage_rate
FROM funnel_counts;

ALTER TABLE analysis_funnel_session
  ADD PRIMARY KEY (stage_order);

-- 4. 加购流失辅助观察：发生过 cart 的用户中，有多少也发生 remove_from_cart。
CREATE TABLE analysis_cart_remove_summary AS
WITH user_flags AS (
  SELECT
    user_id,
    MAX(event_type = 'cart') AS has_cart,
    MAX(event_type = 'remove_from_cart') AS has_remove_from_cart,
    MAX(event_type = 'purchase') AS has_purchase
  FROM user_behavior_clean
  GROUP BY user_id
)
SELECT
  SUM(has_cart) AS cart_users,
  SUM(has_cart AND has_remove_from_cart) AS cart_users_with_remove,
  ROUND(SUM(has_cart AND has_remove_from_cart) / NULLIF(SUM(has_cart), 0), 4) AS remove_among_cart_users_rate,
  SUM(has_cart AND has_remove_from_cart AND has_purchase) AS removed_but_purchased_users
FROM user_flags;

-- 5. 品牌维度漏斗：用于找出“流量大但转化弱”的品牌。
CREATE TABLE analysis_brand_funnel_top AS
WITH user_brand_flags AS (
  SELECT
    brand,
    user_id,
    MAX(event_type = 'view') AS has_view,
    MAX(event_type = 'cart') AS has_cart,
    MAX(event_type = 'purchase') AS has_purchase
  FROM user_behavior_clean
  WHERE brand <> 'unknown'
  GROUP BY brand, user_id
),
brand_funnel AS (
  -- 嵌套口径：cart_users 限定“看过且加购过”，purchase_users 限定“看过、加购过且购买过”，
  -- 保证 purchase ⊆ cart ⊆ view，三个转化率恒 <= 1，与主漏斗口径一致。
  SELECT
    brand,
    SUM(has_view) AS view_users,
    SUM(has_view AND has_cart) AS cart_users,
    SUM(has_view AND has_cart AND has_purchase) AS purchase_users
  FROM user_brand_flags
  GROUP BY brand
)
SELECT
  brand,
  view_users,
  cart_users,
  purchase_users,
  ROUND(cart_users / NULLIF(view_users, 0), 4) AS view_to_cart_rate,
  ROUND(purchase_users / NULLIF(cart_users, 0), 4) AS cart_to_purchase_rate,
  ROUND(purchase_users / NULLIF(view_users, 0), 4) AS view_to_purchase_rate
FROM brand_funnel
WHERE view_users >= 100
ORDER BY view_users DESC
LIMIT 30;

ALTER TABLE analysis_brand_funnel_top
  ADD PRIMARY KEY (brand);

-- 执行后查看结果。
SELECT * FROM analysis_event_distribution ORDER BY events DESC;
SELECT * FROM analysis_funnel_overview ORDER BY stage_order;
SELECT * FROM analysis_funnel_user ORDER BY stage_order;
SELECT * FROM analysis_funnel_session ORDER BY stage_order;
SELECT * FROM analysis_cart_remove_summary;
SELECT * FROM analysis_brand_funnel_top ORDER BY view_users DESC;

