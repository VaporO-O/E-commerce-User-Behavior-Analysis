# Agent 业务回归评测

生成时间（UTC）：2026-12-14T09:33:08.769449+00:00

运行模式：**llm**；固定业务题 **8/20** 通过。

独立核对工具数值和指定题目的最终回答字段。模型模式下，回退题计为模型失败。缺少源数据的数值检查标为跳过。

规则回退 9 题，回退原因 {'unverified_numbers': 6, 'unsupported_attribution': 1, 'llm_error': 1, 'no_evidence': 1}。

模型接口累计报告 226810 tokens。各轮节点耗时记录在 JSON 中。

| 检查类别 | 通过 | 失败 | 跳过 | 已测通过率 |
| --- | ---: | ---: | ---: | ---: |
| 模型路径未回退 | 11 | 9 | 0 | 55.0% |
| 回答非空 | 20 | 0 | 0 | 100.0% |
| 最终回答字段 | 40 | 7 | 0 | 85.1% |
| 预期工具路由 | 20 | 0 | 0 | 100.0% |
| 日期解析 | 20 | 0 | 0 | 100.0% |
| 证据路径与数据源完整性 | 19 | 0 | 1 | 100.0% |
| 结构化数字与 CSV 一致性 | 17 | 0 | 1 | 100.0% |
| 数据新鲜度标识 | 3 | 0 | 0 | 100.0% |
| 回答中的时间范围 | 5 | 0 | 0 | 100.0% |
| 指标口径边界 | 6 | 1 | 0 | 85.7% |
| 拒绝过度归因 | 6 | 1 | 0 | 85.7% |
| 数据不可用时的边界 | 4 | 0 | 0 | 100.0% |

数据清单状态：`snapshot`；`data_recomputed=true`。

## 模型与协议验证分开记录

- Mock 协议测试：17/17，失败 0，错误 0。模型输出由测试构造，只验证有证据才回答、参数校验、二轮工具结果回传和异常回退。
- 真实模型评测：**已运行**。模型 gpt-6.2-sol；响应模式 {'llm': 11, 'deterministic': 9}。降级规则回答单列，不应作为模型成功回答。

## 逐题结果

每题累计等待模型响应的中位数为 27.8 秒，最长 126.1 秒。只统计模型请求耗时。用量仅包含接口已返回的 token 统计，超时请求可能没有用量记录。

| 编号 | 问题 | 结果 | 实际路径或回退原因 | 跳过的数值检查 | 模型耗时 | Tokens |
| --- | --- | --- | --- | --- | ---: | ---: |
| Q01 | 展示全期核心 KPI：GMV、购买用户、客单价和 ARPPU。 | fail | llm | 无 | 16.6s | 11012 |
| Q02 | 当前 GMV 是多少，这些指标是什么时间的数据？ | pass | llm | 无 | 15.7s | 10970 |
| Q03 | GMV 应该如何拆解？购买频次是否需要考虑？ | fail | unverified_numbers | 无 | 39.4s | 12696 |
| Q04 | AOV 客单价的定义是什么，user_session 能当真实订单吗？ | pass | llm | 无 | 9.4s | 11019 |
| Q05 | 为什么漏斗里有 4,729 和 7,096 两个购买用户数？ | fail | unverified_numbers | 无 | 14.4s | 11422 |
| Q06 | 严格漏斗各阶段人数和浏览到加购转化率是多少？ | fail | llm | 无 | 75.3s | 11324 |
| Q07 | 同日无序转化率与严格有序漏斗可以混用分母吗？ | pass | llm | 无 | 51.0s | 12450 |
| Q08 | 11 月 17 日 GMV 暴涨，能写成活动增长吗？ | pass | llm | 无 | 53.9s | 12481 |
| Q09 | 11/17 GMV 暴涨能不能归因活动？ | pass | llm | 无 | 47.3s | 12397 |
| Q10 | 2019-11-15 的 GMV 和购买事件为什么异常？ | pass | llm | 无 | 51.7s | 11970 |
| Q11 | 11月17日购买转化率异常，可以确定是订单补录吗？ | fail | unsupported_attribution | 无 | 12.8s | 11718 |
| Q12 | 2019-11-15 到 2019-11-17 的数据质量需要怎么复核？ | fail | unverified_numbers | 无 | 12.3s | 11931 |
| Q13 | 订单补录已经被证实了吗？现有证据是什么？ | fail | llm_error | 无 | 126.1s | 0 |
| Q14 | RFM 各分层用户数和消费贡献分别是多少？ | fail | unverified_numbers | 无 | 31.4s | 12043 |
| Q15 | 高价值用户主要集中在哪些分层？请核对 RFM 贡献。 | fail | unverified_numbers | 无 | 72.1s | 10492 |
| Q16 | 流失高风险高价值名单有多少人，历史消费总额是多少？ | pass | llm | 无 | 57.2s | 11161 |
| Q17 | 流失高风险名单能证明召回会提高收入吗？ | fail | llm | 无 | 12.0s | 10951 |
| Q18 | 复购率的定义是什么？订单代理和观察窗口有什么限制？ | fail | unverified_numbers | 无 | 24.2s | 11893 |
| Q19 | 付费用户率定义中，每天与全期的分母一样吗？ | pass | llm | 无 | 20.8s | 18011 |
| Q20 | 2026-12-06 的 GMV 是多少？可以用旧快照代替当天吗？ | fail | no_evidence | analysis_metrics_daily.csv 无对应源数据；未给数字准确率加分 | 10.2s | 10869 |

## 待修复

- Q01 / answer_values：GMV|成交金额 应为 5172468.08，提取到 []
- Q01 / answer_values：购买用户数?|购买人数|付费用户数? 应为 7096，提取到 []
- Q01 / answer_values：客单价|AOV 应为 357.19，提取到 []
- Q01 / answer_values：ARPPU|每付费用户平均收入 应为 728.93，提取到 []
- Q03 / model_completion：unverified_numbers
- Q05 / model_completion：unverified_numbers
- Q06 / answer_values：加购后购买|严格(?:有序)?(?:漏斗)?购买(?:用户)? 应为 5493，提取到 []
- Q06 / answer_values：浏览(?:人数|用户)? 应为 53274，提取到 []
- Q06 / answer_values：浏览后加购|加购人数 应为 10585，提取到 []
- Q06 / definition_boundaries：区分严格路径与无序发生行为的分母
- Q11 / model_completion：unsupported_attribution
- Q12 / model_completion：unverified_numbers
- Q13 / model_completion：llm_error
- Q14 / model_completion：unverified_numbers
- Q15 / model_completion：unverified_numbers
- Q17 / attribution_boundaries：流失排序与干预因果效果分开
- Q18 / model_completion：unverified_numbers
- Q20 / model_completion：no_evidence

## 复现与范围

```powershell
python -m unittest discover -s tests -v
python scripts/evaluate_agent.py --mode llm --suite business --workers 3
```

固定问题采用结构化结果和关键字段检查。措辞差异可能导致误判，开放式陈述需要人工复核。报告 JSON 保留回答、工具结果、评分理由和源文件 SHA-256。
