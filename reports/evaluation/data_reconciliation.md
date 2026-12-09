# 原始样本与 SQL 结果独立核对

状态：通过；1840 项检查，0 项失败。

生成时间（UTC）：2026-12-09T12:50:07.619874+00:00；快照：`20261206T095050103481Z`。

直接读取原始样本，以 Python 独立清洗并计算金额、人数、逐日指标、留存和漏斗；金额使用整数分，漏斗使用按时间推进的状态机。未复用生产 SQL 或 Agent 计算函数。

核对范围包括清洗行数、全期及每日 KPI、用户/会话有序漏斗、无序人数、各 cohort D1/D7/D30、质量表输入统计、RFM 总人数和总金额、文件校验值。未独立重建 RFM 个体分层、质量分类阈值或流失模型。

| 类别 | 检查数 |
|---|---:|
| provenance | 2 |
| source | 3 |
| checksum | 16 |
| overview | 12 |
| events | 9 |
| analysis_funnel_user | 9 |
| analysis_funnel_session | 9 |
| unordered | 6 |
| daily | 916 |
| quality | 428 |
| retention | 428 |
| rfm | 2 |

复现：`python scripts/validate_snapshot.py`。逐项预期值与实际值见同目录 `data_reconciliation.json`。
