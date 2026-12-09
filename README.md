# 电商用户行为分析 · 端到端项目

> **当前数据状态：已于 2026-12-06 完成真实样本恢复、SQL 重算和独立核对。** 原 1% 用户样本为 1,112,300 行、53,293 名用户；清洗后 1,108,050 行、53,280 名用户。严格漏斗更新为 **53,274 → 10,585 → 5,493**。
> 2026-12-09 更新了可编辑 Power BI 看板和流失模型。原始样本独立核对 1,840 项通过，规则模式业务题 20/20 通过，真实模型接口暂缓。[当前分析](reports/current_analysis/index.md) · [数据核对](reports/evaluation/data_reconciliation.md) · [业务评测](reports/evaluation/agent_business_eval.md) · [流失模型评测](reports/evaluation/churn_evaluation.md)

## 本轮优化与运行

在项目根目录使用 Python 3.12。下列入口会依次恢复缺少的样本、在新 MySQL 数据库重算 SQL、独立核对数据、训练和评估流失模型、刷新 Power BI 模型、运行行为与 A/B Notebook，最后执行测试和业务评测。

```powershell
python -m pip install -r requirements-analysis.txt
python scripts/reproduce.py
```

已有发布快照时，`python scripts/reproduce.py --from-snapshot` 可跳过 MySQL，仍从原始样本独立核对结果。首次缺少样本时需要联网下载 2019 年 10、11 月数据。仅演示 Agent 可直接运行 `python -m agent.app`。

```powershell
# 本地演示：默认规则模式，不需要模型密钥
python -m agent.app

# 离线单元测试与 20 道固定业务题（不会调用真实模型）
python -m unittest discover -s tests -v
python scripts/evaluate_agent.py

# 恢复原来的 1% 用户样本；已下载分片可复用
python -m pip install -r requirements-agent.txt
python scripts/download_sample.py

# 在一个新建数据库中重算并校验
python scripts/rebuild_analysis.py --sample data/sample/user_behavior_sample.csv
python scripts/validate_snapshot.py

# 或复用已有清洗明细；源数据库只读，结果在新库里计算
python scripts/rebuild_analysis.py --source-database ecommerce_analysis

# 从已校验 CSV 刷新报告、图和 A/B 样本量设计
python scripts/sync_analysis.py
```

数据库连接使用 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PWD`，未设置密码时会在终端隐藏输入。重算入口拒绝覆盖已有目标数据库，校验通过后才发布 15 张结果表及 `manifest.json`；CSV 带内容校验值、生成时间和口径版本。原结果保存在本地回滚目录。

Agent 支持中文日期、ISO 日期和明确的日期范围。跨日仅汇总可加的 GMV/事件数；跨日用户、订单和相关比率需要明细去重。严格漏斗、RFM 和流失名单当前只有全期结果。真实模型需自行配置兼容接口，再显式运行 `python scripts/evaluate_agent.py --mode llm`；默认报告中的 mock 测试只验证调用协议。

基于多品类电商用户行为数据（千万级，按用户抽样约 110 万行），完成 **数据清洗 → 指标体系 → A/B 实验 → 流失预测** 的端到端分析闭环。

> 数据来源：Kaggle [REES46 *eCommerce behavior data from multi category store*](https://www.kaggle.com/datasets/mkechinov/ecommerce-behavior-data-from-multi-category-store)，时间范围 2019-10 ~ 2019-11。

---

## 分析闭环

```
统一数据底座（user_behavior_clean）
        │
        ▼
[模块1] 行为与留存   ── 漏斗 / 留存 / RFM 分层        ┐ 看清现状
        │                                            │
        ▼                                            │
[模块2] 指标体系与看板 ── 北极星 GMV / BI 大盘        ┘
        │（从数据中发现问题：浏览→加购 19.87%）
        ▼
[模块3] A/B 测试     ── 假设 / 样本量 / 检验          ┐ 推动改变
        │                                            │
        ▼                                            │
[模块4] 流失预测     ── 特征工程 / 模型 / 归因        ┘
        │（高风险用户 → 干预 → 回模块3验证、模块2监控）
        └──────────────► 闭环
```

## 技术栈

- **SQL（MySQL）**：建表、清洗、漏斗 / 留存 / RFM、指标宽表
- **Python**：pandas / numpy、scikit-learn、XGBoost、lifelines、scipy、matplotlib / seaborn
- **BI**：Power BI Desktop，使用经校验的 SQL 快照，支持外部 CSV 刷新

## 目录结构

```
├── sql/                 # 01-10：建表、清洗、漏斗、留存、RFM、指标与质量验证
├── notebooks/           # 模块1 行为分析、模块4 流失预测
├── ab_test/             # 模块3 实验方案 + 模拟检验
├── dashboard/           # 指标字典、可编辑 Power BI 项目及预览
├── reports/
│   ├── figures/         # 全部分析图
│   ├── sql_outputs/     # 结果表 CSV + 高风险用户名单
│   ├── current_analysis/ # 当前结果、图表与 A/B 规划
│   ├── evaluation/      # 原始样本独立核对、业务题及协议评测
│   └── final_report.md  # 整合分析报告
├── scripts/             # 下载、抽样、重算、独立核对与评测
└── agent/               # 本地经营诊断 Agent：工具调用、证据链、演示页
```

---

## 模块成果

### 模块 1 · 行为与留存分析

- **转化漏斗**：浏览 53,274 → 浏览后加购 10,585（19.8690%）→ 加购后购买 5,493（51.8942%），整体浏览→购买 10.3108%。**浏览→加购是主要流失环节**。旧购买路径数 4,729 改为 5,493，差异来自有效路径补算，不是业务增长。
- **留存**：D1 10.6615%、D7 5.5807%、D30 5.0954%；按观察窗口完整的 cohort 人数加权，各 Dn 的分母分别计算。
- **RFM 分层**：重要价值用户占购买用户 13.99%，贡献 41.71% 消费额；消费额 Top 3 分层占购买用户 36.84%，贡献 80.64% GMV。同分用户按 user_id 固定排序。

| 转化漏斗 | 留存热力图 | RFM 分层 |
| --- | --- | --- |
| ![](reports/figures/02_funnel_user.png) | ![](reports/figures/04_retention_heatmap.png) | ![](reports/figures/06_rfm_segments.png) |

### 模块 2 · 指标体系与 BI 看板

- **北极星指标 GMV** = 5,172,468.08；付费用户 7,096（13.3183%）、客单价 357.19、ARPPU 728.93、复购率 37.40%。
- 在 Power BI Desktop 中打开 [Commerce.pbip](dashboard/Commerce/Commerce.pbip)。首次打开点击「立即刷新」载入内置快照。可在 Power Query 参数 `ResultsFolder` 填入本地 `reports/sql_outputs` 的绝对路径，再点「刷新」读取外部 CSV。[指标字典](dashboard/metrics_dictionary.md)
- **异常归因**：11/15–17 标记为**数据质量人工复核窗口**——11/15 购买事件为 0，16–17 日购买和转化率冲高；“订单补录”目前只是待验证假设，不直接写成已证实事实。

| 总体趋势看板 | 转化漏斗看板 |
| --- | --- |
| ![](dashboard/Commerce/overview.jpg) | ![](dashboard/Commerce/funnel.jpg) |

### 模块 3 · A/B 测试

- 基线使用重算后的严格漏斗 **19.868979%**。观测数据没有真实分组，实验结果均为模拟。
- 用户级 50/50，MDE +2pp，α=0.05（双侧），power=0.80 → **每组 6,480 人，合计 12,960 人**。
- Notebook 已重跑：闭式功效 0.8000，各 20,000 次模拟的第一类错误率 0.0505、经验功效 0.8016。
- [当前实验规划](reports/current_analysis/ab_design.md) · [完整方案](ab_test/ab_test_design.md) · [模拟 Notebook](ab_test/module3_ab_simulation.ipynb)。上线前需按实验观察窗口重新验证基线。

### 模块 4 · 流失预测与召回优先级

- **标签**（非合约式流失）：特征窗 10/01–11/14 → 跳过数据污染窗 15–17 → 标签窗 11/18–30 无活动即流失。
- **独立测试**：训练、校准、测试按用户互斥。8,287 名测试用户上 ROC AUC 为 0.7407、AP 为 0.8703。Platt 校准后 Brier 分数由 0.2057 降至 0.1630。
- **Top-200**：按风险排序命中 188 人（94.0%），按历史消费额 × 风险排序命中 137 人（68.5%）。成本收益按假设触达成本和增量毛利测算。[测试结果与盈亏平衡点](reports/evaluation/churn_evaluation.md)
- **召回名单**：为特征期用户生成折外校准分数，按历史消费额 × 风险选前 200 人。[名单 CSV](reports/sql_outputs/churn_high_risk_users.csv)
- **生存口径复核**：在 11 月 14 日前观察首次完整连续 15 天无活动，24,319 人达到阈值，17,112 人在观察终点右删失。下图是原 Notebook 的模型比较与探索性分析。

| ROC / PR | 流失驱动因素 | KM 生存曲线 |
| --- | --- | --- |
| ![](reports/figures/m4_roc_pr.png) | ![](reports/figures/m4_importance.png) | ![](reports/figures/m4_km_survival.png) |

---

## 复现

```bash
# 1. 环境
conda create -n sqleco python=3.10 pandas numpy matplotlib seaborn scikit-learn scipy ipykernel pymysql sqlalchemy
conda activate sqleco
conda install -c conda-forge xgboost lifelines shap

# 2. 抽样（原始 CSV 放 data/raw/）
python scripts/sample_by_user.py --rate 0.01

# 3. SQL：按顺序执行 01 → 02 → 03 → 05 → 06 → 07 → 08 → 09 → 10（04 为 EDA，可选）
# 推荐使用上面的 rebuild_analysis.py 自动重算及校验

# 4. 单独导出只拷贝已有表，不证明这些表已经用新 SQL 重算
python scripts/export_results.py --user root --password <pwd>
#   notebooks/module1_behavior.ipynb、notebooks/module4_churn.ipynb（内核选 sqleco）
```

完整分析报告见 [reports/final_report.md](reports/final_report.md)。

## 模块 5 · 可追溯经营诊断 Agent

项目新增一个不依赖 API Key 的本地 Agent 演示：

```bash
python -m agent.app
# 浏览器打开 http://127.0.0.1:8787
```

Agent 目前包含 6 个只读工具：KPI 查询、漏斗口径对比、指标定义、RFM 分层、流失优先级和数据质量诊断。默认使用确定性工具路由；如需接入兼容模型，可设置 `AGENT_LLM_URL`、`AGENT_API_KEY` 和 `AGENT_MODEL`。模型必须调用工具并获得与问题范围相符的证据；不调用、参数错误、缺少数据或请求失败时明确回退。最多进行 3 轮工具调查。

建议现场演示：

- “为什么严格漏斗与无序总览的购买用户数不同？”
- “11 月 17 日 GMV 暴涨，能直接写成活动增长吗？”
- “GMV 应该怎么拆解？当前客单价的订单口径是什么？”

边界测试：执行 `sql/10_funnel_test.sql`，预期返回 `PASS`；Agent 单元测试可运行 `python -m unittest discover -s tests -v`。
