# 优化实施与验证记录

更新日期：2026-12-09。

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
