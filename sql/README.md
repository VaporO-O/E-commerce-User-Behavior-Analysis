# SQL 执行说明

当前 SQL 目标方言为 MySQL。建议先使用 1% 用户级样本：

```text
data/sample/user_behavior_sample.csv
```

## 执行顺序

1. `01_create_table.sql`
   - 创建 `ecommerce_analysis` 数据库。
   - 创建原始表 `user_behavior_raw`。
   - 创建清洗表 `user_behavior_clean`。

2. `02_import_sample.sql`
   - 将 `data/sample/user_behavior_sample.csv` 导入 `user_behavior_raw`。
   - 样本摘要里的目标行数是 `1,112,300`。

3. `03_cleaning.sql`
   - 去重。
   - 解析 UTC 时间字符串。
   - 拆出日期、小时、星期。
   - 过滤异常月份、异常行为类型、`price <= 0`。
   - 将缺失的 `category_code`、`brand`、`user_session` 填为 `unknown`。

4. `04_eda.sql`
   - 查看总体规模、行为类型占比、按天/小时活跃、价格分布、热门品牌和类目。

5. `05_funnel.sql`
   - 计算用户级和会话级转化漏斗。
   - 单独观察 `remove_from_cart` 带来的加购流失。
   - 生成 `analysis_event_distribution`、`analysis_funnel_user`、`analysis_funnel_session`、`analysis_cart_remove_summary`、`analysis_brand_funnel_top`。

6. `06_retention.sql`
   - 计算首次活跃 cohort 的 D1 / D7 / D30 留存。
   - 输出 0-30 天留存明细矩阵。
   - 计算首次购买后的复购留存。
   - 生成 `analysis_retention_cohort_summary`、`analysis_retention_matrix_30d`、`analysis_repurchase_retention`。

7. `07_rfm.sql`
   - 创建 `rfm_user_segments` 表。
   - 输出 RFM 分层规模、价值贡献和高价值用户样本。
   - 生成 `analysis_rfm_segment_summary`、`analysis_rfm_metric_summary`、`analysis_rfm_top_users`。

8. `08_metrics.sql`
   - 生成 `analysis_metrics_daily` 与 `analysis_metrics_overview`，供 BI 和 Agent 查询。

9. `09_data_quality.sql`
   - 为日指标增加 `quality_status` 和人工复核窗口标记，避免把异常尖峰直接当成经营结论。

10. `10_funnel_test.sql`
   - 用“第一次加购早于第一次浏览”的边界样例验证严格漏斗不会漏算后续有效路径，预期返回 `PASS`。

## 命令行执行示例

推荐从项目根目录使用自动入口：

```powershell
python -m pip install -r requirements-agent.txt
python scripts/rebuild_analysis.py --sample data/sample/user_behavior_sample.csv
python scripts/validate_snapshot.py
# 连接非默认端口时增加 --port；密码通过 MYSQL_PWD 或终端隐藏输入。
# 也可以只读复制一个现有清洗表：
python scripts/rebuild_analysis.py --source-database ecommerce_analysis
```

自动入口创建全新目标库，拒绝覆盖已有库；CSV 使用参数化批量导入，不要求启用 `LOCAL INFILE`。运行 05–10 并完成核对后，才导出带版本清单的结果，并刷新报告、图和 A/B 规划。新库名称会打印在终端，BI 可连接此库，或直接读取 `reports/sql_outputs/` 的 CSV。

`validate_snapshot.py` 直接从原始样本独立计算清洗行数、全期/每日指标、按时间推进的用户及会话漏斗、cohort 留存，并核对 RFM 总额和导出文件校验值。验证报告写入 `reports/evaluation/data_reconciliation.md`，失败时退出码为 1；不会修改 SQL 结果。

若在 DBeaver / Navicat 中手动执行，先选择适当的目标数据库，再按上方顺序运行。01 会重建 raw/clean，03 会清空 clean，请仅在分析用数据库中执行。02 的路径由客户端工作目录解析，默认使用项目相对路径 `data/sample/user_behavior_sample.csv`；GUI 工作目录不同可以改成实际绝对路径。

03 在灌数后检查当前库的索引，重复执行和只保留部分索引时均只创建缺少的索引。

仅执行 `export_results.py` 的导出状态保持未验证，完整验证使用 `rebuild_analysis.py`。流失名单由 `analyze_churn.py` 独立生成并登记样本哈希。完整流程见项目根目录的 `scripts/reproduce.py`。
