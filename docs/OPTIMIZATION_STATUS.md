# 优化实施与验证记录

更新日期为 2026-12-16。

## 12 月 16 日业务问答优化

模型可选择单轮工具报告或继续分析。新增证据完整性检查、时间范围边界、GMV 拆解口径检查、慢请求预览和短时工具计划复用。网页明确区分预览、计划复用与模型分析。88 项单元测试通过。

新旧真实模型答卷按相同标准离线复核，通过数从 10/20 提高到 19/20。修复唯一漏检的购买频次口径后，单题实测通过。模型等待中位数从 27.8 秒降到 9.7 秒，最长仍有 118.4 秒。[复测记录](../reports/evaluation/optimized/comparison.md)

## 12 月 14 日 Agent 开发

- LangGraph 负责模型规划、工具执行、证据验证和回退。页面可查看各轮耗时、token 用量、SQL 和回退原因。接口支持本地 dotenv 配置，模型和密钥不入库。
- Text-to-SQL 限定在四张已校验汇总表上，使用 SQLGlot 校验及 SQLite 只读执行。已覆盖未知列、超限、多表、非法汇总、纠错重试、额外列和错序等情况。
- 73 项单元测试通过，其中包含 17 项模拟协议测试。规则模式通过 [20 道业务题](../reports/evaluation/agent_business_eval.md) 和 [5 道 SQL 题](../reports/evaluation/agent_sql_eval.md)。
- 本机 Qwen3-0.6B Q8_0 的 [业务答卷](../reports/evaluation/qwen3_06b/agent_real_model_eval.md) 按改进后的规则离线重评通过 8/20，其中 4 题回退，另有 8 题未满足答案或路由要求。复查中发现漏斗分母、观察期和零成交表述存在矛盾，随后补充了运行时拦截及测试。业务答卷保留拦截前的模型原答，未按新拦截逻辑重新推理。
- 同一模型的 [SQL 实测](../reports/evaluation/qwen3_06b/agent_sql_real_model_eval.md) 通过 5/5，零回退。模型生成 SQL，程序核验并展示结果。题目参与过调试，分数仅适用于固定回归题。

### 兼容 API 联调与复核

通过 `.env` 加载 `gpt-6.2-sol`。实测模型能调用工具、读取工具结果并生成答案。单次网络等待上限从 60 秒调为 150 秒。两组共发起 44 次模型请求，接口报告 255,380 tokens。初测和单题重试另计，失败请求可能缺少用量记录。

| 题组 | 首评 | 原答重评 | 规则回退 | 每题模型等待中位数 | 报告用量 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [业务题](../reports/evaluation/agent_real_model_eval.md) | 8/20 | [10/20](../reports/evaluation/reviewed/agent_real_model_eval.md) | 9 | 27.8 秒 | 226,810 |
| [SQL 题](../reports/evaluation/agent_sql_real_model_eval.md) | 5/5 | 未另行评分 | 0 | 7.8 秒 | 28,570 |

业务题用 3 个并发任务，SQL 题用 2 个。耗时按每题各次模型请求的等待时间求和，不包含本地工具。原答重评修正了两处误判。Q01 的数值写在 Markdown 表格中，Q17 用“不能证明召回会提高收入”和对照实验解释了因果边界。原始答卷没有修改。

重评后仍有 10 道业务题未通过。其中 6 道数字校验未通过，1 道触发归因限制，1 道超出数据范围，1 道 HTTP 请求失败，另 1 道漏斗题缺少分母口径说明。被拦截的原始模型文本未保存，无法仅凭回退原因判定是模型错误还是校验误判。Q13 [单独复测](../reports/evaluation/agent_real_model_q13_retry.json) 通过，首轮统计保留失败。Q08 虽通过自动检查，但“活动增长迹象”的措辞仍比现有证据更强，正式报告应仅说明成交尖峰待核查。

## 12 月 9 日续做

- 基于原始样本重训逻辑回归，按用户划分训练、Platt 校准和独立测试集，补齐两种排序的 Top-K、干预收益情景、生存事件及右删失复核。200 人名单使用折外分数并登记独立版本。[流失模型评测](../reports/evaluation/churn_evaluation.md)
- 重建本地可编辑 Power BI 项目。经营趋势和严格漏斗读取同一 SQL 快照，支持通过 ResultsFolder 参数刷新 CSV。[Power BI 项目](../dashboard/Commerce/Commerce.pbip)
- 真实 MySQL 测试覆盖首次清洗、已有全部索引、只保留一个索引三种情况。结果均为 30 条测试记录与两条预期索引。合成样本完整通过建库、重算、边界校验和导出。
- 已运行 `python scripts/reproduce.py --from-snapshot`。真实快照通过 1,840 项独立核对，两份 Notebook、58 项单元测试、20 道规则业务题与 17 项模拟协议验证通过。真实模型联调继续暂缓。
- 从 Git 暂存内容导出全新目录，只补入原始样本，重复运行同一入口并全部通过。召回名单、结构化流失评测和 Power BI 模型文件在两次运行中字节一致。Power BI Desktop 实际刷新两页后核对购买用户 7,096、客单价 357.19 以及严格漏斗 53,274 → 10,585 → 5,493。

## 12 月 6 日已完成

1. 恢复 REES46 2019 年 10 月和 11 月压缩原始数据；两个月 gzip CRC、大小、内容哈希和行数校验通过。使用原 seed `stage-0-sampling` 按用户哈希抽样 1%，复现 1,112,300 行、53,293 名用户。
2. 在新数据库 `codex_ecommerce_20261206_091154` 完成真实明细导入和 SQL 重算。清洗后 1,108,050 行、53,280 名用户，发布 15 张 CSV、生成时间、口径与哈希清单；历史结果保留在本地 `reports/snapshot_history/20261206T095050103481Z`。
3. 独立 Python 直接从原始样本核对 1,840 项，全部通过；涵盖金额/人数、逐日指标、用户/会话漏斗、各 cohort 留存、RFM 汇总和文件校验。详情见 [数据核对](../reports/evaluation/data_reconciliation.md)。
4. Agent 已支持日期/范围、结构化取数、证据校验、最多三轮工具调查与失败回退。本轮真实结果下规则业务题 20/20 通过，Mock 协议 17/17 通过。56 项单元测试通过。
5. 行为分析与 A/B 模拟 Notebook 已实际执行，图表、动态结论、README、整合报告及 A/B 参数同步。留存汇总按观察期完整的 cohort 人数加权；热力图将已观察但无人留存的单元格标为 0，将尚未观察完整的单元格留空。
6. 网页实测通过：新 KPI/漏斗显示、异常日期归因、超出观察期时拒绝用旧数据代答、证据文件可打开。已检查 8 张更新图，两个 Notebook 共 18 个代码单元执行成功；真实快照下重新运行的 56 项测试全部通过。

## 关键结果

- 严格用户漏斗：53,274 → 10,585 → 5,493；旧快照的加购/购买为 10,575/4,729。新增路径来自计算修复，不是业务增长。
- 全期购买用户 7,096，GMV 5,172,468.08，AOV 357.19，ARPPU 728.93。
- A/B 观察期基线 19.868979%；MDE +2 个百分点时每组规划 6,480 人。全部实验结果为模拟。

## 复现

```powershell
python -m pip install -r requirements-agent.txt
python scripts/download_sample.py
python scripts/rebuild_analysis.py --sample data/sample/user_behavior_sample.csv
python scripts/validate_snapshot.py
python -m unittest discover -s tests -v
python scripts/evaluate_agent.py
python -m agent.app
```

重算使用 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PWD` 或命令行地址参数；密码也可在终端隐藏输入。入口拒绝覆盖已有目标库。下载支持已完成分片复用，`--sample-only` 可仅从校验后的本地 gzip 抽样。样本和原始数据位于本机 `data/` 下，按仓库规则不纳入 Git。

本轮复用了项目临时 MySQL：`127.0.0.1:13316`，数据目录 `tmp/mysql_validation/data`；库名见上文。该临时进程重启或退出后需恢复服务，正式复现可以改用自己的 MySQL。网页演示位于本机 `127.0.0.1:8787`，读取 CSV 不依赖数据库持续运行。

## 12 月 6 日验证边界

- 用户已要求暂不处理真实模型接口；本轮没有调用真实模型，业务题通过率不代表模型能力。
- 独立核对验证了 RFM 总人数和总金额，未独立重建每个用户的分位分层或质量分类阈值。
- 流失模型、生存分析和高风险名单未重新训练，版本清单保留历史标识。
- Power BI 截图仍为历史展示，网页、CSV 和重新执行的分析图已更新；Power BI 可连接新库或导出 CSV。
- 实验观察期与历史全期必须对齐后才能采用该基线；模拟不是上线效果。
