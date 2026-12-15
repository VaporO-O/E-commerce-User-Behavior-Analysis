# 电商用户行为分析

**一个能核对经营数据、解释指标口径、追溯答案来源的电商数据 Agent。** 项目基于 110 万条电商行为记录，用 MySQL 清洗和汇总数据，用 LangGraph 编排七个只读工具，并在同一份数据快照上构建 Power BI 看板、流失模型和 A/B 实验方案。

[快速启动](#快速启动) · [工作流](agent/workflow.py) · [只读 SQL](agent/queries.py) · [评测对照](reports/evaluation/optimized/comparison.md) · [经营分析报告](reports/final_report.md) · [Power BI 项目](dashboard/Commerce/Commerce.pbip)

> **11 月 17 日 GMV 暴涨，能写成活动增长吗？**
>
> 当天 GMV 为 **546,957.47**，但 11 月 15 日购买事件为零，随后两天出现尖峰。Agent 同时查询[日指标](reports/sql_outputs/analysis_metrics_daily.csv)和[质量记录](reports/sql_outputs/analysis_data_quality_daily.csv)，提示先核对订单流水、入库时间和活动排期。现有证据不足以确认活动带来了增长。

![经营诊断工作台，展示核心指标、严格漏斗、异常归因和证据文件](docs/agent-demo.png)

工作台截图回放了[真实模型评测](reports/evaluation/optimized/agent_real_model_eval.json)中第 8 道题的结果。运行后可展开工具调用记录、查询语句和数据版本。

## Agent 表现

同一模型、同一快照、同样的 20 道中文业务题，以相同评分规则对两批回答复核。规则回退按模型路径失败计分，网页预览与计划缓存均不参与评测。

| 指标 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 业务题通过数 | [10/20](reports/evaluation/reviewed/agent_real_model_eval.md) | [19/20](reports/evaluation/optimized/reviewed/agent_real_model_eval.md) |
| 规则回退 | 9 次 | 0 次 |
| 模型请求数 | 39 次 | 22 次 |
| 每题等待模型响应的中位数 | 27.8 秒 | 9.7 秒 |
| 接口报告的 token 用量 | 226,810 | 127,782 |

优化后有 19 题由模型选择工具，程序根据核验后的结果生成报告。另 1 题由模型撰写，误把去重购买会话数解释为购买事件数。修复后[该题单独复测通过](reports/evaluation/optimized/breakdown_retest.json)，整批成绩仍保留 19/20。最慢一题等待 118.4 秒。

[Text-to-SQL 实测](reports/evaluation/agent_sql_real_model_eval.md)通过 5/5，覆盖按日排名、月份筛选、两日比较、品牌排名与分月聚合。两套题都参与过调试，结果只反映固定用例的系统表现。[评测方法](evals/README.md) · [优化前后对照](reports/evaluation/optimized/comparison.md) · [本地 Qwen 评测](reports/evaluation/qwen3_06b/agent_real_model_eval.md)

## 快速启动

在仓库根目录使用 **Python 3.12**。默认规则模式直接读取仓库里的结果快照，无需下载原始数据、启动 MySQL 或配置密钥。

```powershell
python -m pip install -r requirements-agent.txt
python -m agent.app
```

打开 [http://127.0.0.1:8787](http://127.0.0.1:8787)，可以试试下面的问题。

| 问题 | 重点观察 |
| --- | --- |
| 10 月 GMV 最高的前 3 天是哪几天？ | 展开执行过程，核对日期范围、排序和 SQL |
| 为什么严格漏斗与无序总览的购买用户数不同？ | 比较有序路径与全期购买人数的统计口径 |
| 流失高风险名单能证明召回会提高收入吗？ | 区分预测排序与干预效果 |

<details>
<summary>接入兼容 API 或运行本地 Qwen 模型</summary>

**兼容 API**　参照 [.env.example](.env.example)，在本机 `.env` 配置 `AGENT_LLM_URL`、`AGENT_MODEL` 和 `AGENT_API_KEY`，然后重启服务。接口需支持 Chat Completions 工具调用。也可通过 `AGENT_ENV_FILE` 指向已有配置文件。外部模型会收到问题和必要的聚合数据，工具返回的流失名单用户样例会被过滤。请勿提交密钥。

**本地模型**　Windows x64 可用 Qwen3-0.6B Q8_0 和 llama.cpp CPU 版。首次运行以下命令会下载并校验运行文件，保存在 `tmp/agent_runtime`，后续可省略 `--prepare`。

```powershell
python scripts/run_local_agent.py --prepare
```

</details>

## Agent 如何回答问题

1. **规划**　[日期解析与工具路由](agent/app.py)绑定问题的时间范围，模型从 KPI、漏斗、指标定义、RFM、流失优先级、数据质量和 SQL 查询中选择工具。
2. **执行**　[SQLGlot](agent/queries.py) 检查单表 SELECT，SQLite 只读查询经哈希校验的日指标、品牌、RFM 或数据质量汇总表，每次最多返回 50 行。日用户数和会话订单数不能直接跨日相加。
3. **核验**　[LangGraph 工作流](agent/workflow.py)最多执行三轮工具调查。异常归因必须有质量记录。常规问题由[本地报告模块](agent/briefs.py)生成答案，复杂问题继续交给模型分析。校验未通过时显示回退原因。开放式 SQL 的业务含义仍需人工核对。
4. **展示**　网页在等待超过 2 秒后尝试展示本地快照预览。5 分钟内重复提交相同问题可[复用工具计划](agent/plan_cache.py)，每次重新读取并校验数据。

## 数据与分析结果

数据来自 Kaggle 的 [REES46 多品类电商用户行为数据](https://www.kaggle.com/datasets/mkechinov/ecommerce-behavior-data-from-multi-category-store)，覆盖 2019 年 10 月 1 日至 11 月 30 日。按用户抽取 1% 样本，原始数据 1,112,300 行、53,293 名用户，清洗后保留 1,108,050 行、53,280 名用户。[当前分析](reports/current_analysis/index.md) · [独立数据核对](reports/evaluation/data_reconciliation.md) · [SQL 脚本](sql/README.md)

### 行为与留存分析

- **转化漏斗**：浏览 53,274 → 浏览后加购 10,585（19.8690%）→ 加购后购买 5,493（51.8942%），整体浏览→购买 10.3108%。**浏览→加购是主要流失环节**。补算有效路径后，严格漏斗的购买人数从 4,729 修正为 5,493，不能据此推断业务增长。
- **留存**：D1 10.6615%、D7 5.5807%、D30 5.0954%；按观察窗口完整的 cohort 人数加权，各 Dn 的分母分别计算。
- **RFM 分层**：重要价值用户占购买用户 13.99%，贡献 41.71% 消费额；消费额 Top 3 分层占购买用户 36.84%，贡献 80.64% GMV。同分用户按 user_id 固定排序。

| 转化漏斗 | 留存热力图 | RFM 分层 |
| --- | --- | --- |
| ![严格转化漏斗](reports/figures/02_funnel_user.png) | ![分群留存热力图](reports/figures/04_retention_heatmap.png) | ![RFM 用户分层](reports/figures/06_rfm_segments.png) |

### 指标体系与 BI 看板

- **北极星指标 GMV** = 5,172,468.08；付费用户 7,096（13.3183%）、客单价 357.19、ARPPU 728.93、复购率 37.40%。
- 在 Power BI Desktop 中打开 [Commerce.pbip](dashboard/Commerce/Commerce.pbip)。首次打开点击「立即刷新」载入内置快照。可在 Power Query 参数 `ResultsFolder` 填入本地 `reports/sql_outputs` 的绝对路径，再点「刷新」读取外部 CSV。[指标字典](dashboard/metrics_dictionary.md)
- **异常归因**　11 月 15 日至 17 日属于人工复核窗口。15 日购买事件为零，16 日至 17 日购买和转化率冲高，订单补录仍待验证。

| 总体趋势看板 | 转化漏斗看板 |
| --- | --- |
| ![Power BI 总体趋势](dashboard/Commerce/overview.jpg) | ![Power BI 转化漏斗](dashboard/Commerce/funnel.jpg) |

### A/B 测试

- 基线使用重算后的严格漏斗 **19.868979%**。观测数据没有真实分组，实验结果均为模拟。
- 用户级 50/50，MDE +2pp，α=0.05（双侧），power=0.80 → **每组 6,480 人，合计 12,960 人**。
- Notebook 已重跑：闭式功效 0.8000，各 20,000 次模拟的第一类错误率 0.0505、经验功效 0.8016。
- [当前实验规划](reports/current_analysis/ab_design.md) · [完整方案](ab_test/ab_test_design.md) · [模拟 Notebook](ab_test/module3_ab_simulation.ipynb)。上线前需按实验观察窗口重新验证基线。

### 流失预测与召回优先级

- **标签**（非合约式流失）：特征窗 10/01–11/14 → 跳过数据污染窗 15–17 → 标签窗 11/18–30 无活动即流失。
- **独立测试**：训练、校准、测试按用户互斥。8,287 名测试用户上 ROC AUC 为 0.7407、AP 为 0.8703。Platt 校准后 Brier 分数由 0.2057 降至 0.1630。
- **Top-200**：按风险排序命中 188 人（94.0%），按历史消费额 × 风险排序命中 137 人（68.5%）。成本收益按假设触达成本和增量毛利测算。[测试结果与盈亏平衡点](reports/evaluation/churn_evaluation.md)
- **召回名单**：为特征期用户生成折外校准分数，按历史消费额 × 风险选前 200 人。[名单 CSV](reports/sql_outputs/churn_high_risk_users.csv)
- **生存口径复核**：在 11 月 14 日前观察首次完整连续 15 天无活动，24,319 人达到阈值，17,112 人在观察终点右删失。下图是原 Notebook 的模型比较与探索性分析。

| ROC / PR | 流失驱动因素 | KM 生存曲线 |
| --- | --- | --- |
| ![流失模型 ROC 与 PR 曲线](reports/figures/m4_roc_pr.png) | ![流失驱动因素](reports/figures/m4_importance.png) | ![Kaplan-Meier 生存曲线](reports/figures/m4_km_survival.png) |

## 测试与复现

**离线验证**　以下命令不会请求真实模型。业务题和 SQL 题分别核对工具路由、回答数值、数据来源与统计口径。

```powershell
python -m unittest discover -s tests -v
python scripts/evaluate_agent.py
python scripts/evaluate_agent.py --suite sql
```

**完整分析流程**　安装分析依赖后，选择下方一种方式运行。程序会恢复缺少的样本，核对数据、训练并评估流失模型、刷新 Power BI 项目、执行行为与 A/B Notebook，最后运行离线测试。首次恢复样本需要联网。

```powershell
python -m pip install -r requirements-analysis.txt

# 复用已发布的 SQL 快照，跳过 MySQL 重算
python scripts/reproduce.py --from-snapshot

# 或在新 MySQL 数据库中重算 SQL 并完成全流程
python scripts/reproduce.py
```

数据库连接使用 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PWD`。未设置密码时，重算脚本会在终端提示输入。结果表和[版本清单](reports/sql_outputs/manifest.json)保留校验值、生成时间和指标口径版本。

<details>
<summary>分步重算与导出</summary>

```powershell
# 恢复 1% 用户样本
python scripts/download_sample.py

# 从样本重算
python scripts/rebuild_analysis.py --sample data/sample/user_behavior_sample.csv

# 或只读复用已有清洗明细，在新库中计算
python scripts/rebuild_analysis.py --source-database ecommerce_analysis

# 核对数据并刷新报告、图表与 A/B 样本量设计
python scripts/validate_snapshot.py
python scripts/sync_analysis.py
```

[漏斗边界测试](sql/10_funnel_test.sql)预期返回 `PASS`。更多细节见[实施与验证记录](docs/OPTIMIZATION_STATUS.md)。

</details>
