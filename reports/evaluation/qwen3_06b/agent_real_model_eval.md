# Agent 业务回归评测

生成时间（UTC）：2026-12-14T09:10:32.194788+00:00

运行模式：**llm**；固定业务题 **8/20** 通过。

独立核对工具数值和指定题目的最终回答字段。模型模式下，回退题计为模型失败。缺少源数据的数值检查标为跳过。

规则回退 4 题，回退原因 {'unverified_numbers': 1, 'no_evidence': 3}。

模型接口累计报告 25829 tokens。各轮节点耗时记录在 JSON 中。

| 检查类别 | 通过 | 失败 | 跳过 | 已测通过率 |
| --- | ---: | ---: | ---: | ---: |
| 模型路径未回退 | 16 | 4 | 0 | 80.0% |
| 回答非空 | 20 | 0 | 0 | 100.0% |
| 最终回答字段 | 35 | 12 | 0 | 74.5% |
| 预期工具路由 | 19 | 1 | 0 | 95.0% |
| 日期解析 | 20 | 0 | 0 | 100.0% |
| 证据路径与数据源完整性 | 18 | 1 | 1 | 94.7% |
| 结构化数字与 CSV 一致性 | 16 | 1 | 1 | 94.1% |
| 数据新鲜度标识 | 3 | 0 | 0 | 100.0% |
| 回答中的时间范围 | 4 | 1 | 0 | 80.0% |
| 指标口径边界 | 3 | 4 | 0 | 42.9% |
| 拒绝过度归因 | 7 | 0 | 0 | 100.0% |
| 数据不可用时的边界 | 4 | 0 | 0 | 100.0% |

数据清单状态：`snapshot`；`data_recomputed=true`。

## 模型与协议验证分开记录

- Mock 协议测试：17/17，失败 0，错误 0。模型输出由测试构造，只验证有证据才回答、参数校验、二轮工具结果回传和异常回退。
- 真实模型评测：**已用原始模型回答离线重评**。模型 Qwen3-0.6B；响应模式 {'llm': 16, 'deterministic': 4}。降级规则回答单列，不应作为模型成功回答。

## 逐题结果

| 编号 | 问题 | 结果 | 实际路径或回退原因 | 跳过的数值检查 |
| --- | --- | --- | --- | --- |
| Q01 | 展示全期核心 KPI：GMV、购买用户、客单价和 ARPPU。 | pass | llm | 无 |
| Q02 | 当前 GMV 是多少，这些指标是什么时间的数据？ | pass | llm | 无 |
| Q03 | GMV 应该如何拆解？购买频次是否需要考虑？ | fail | llm | 无 |
| Q04 | AOV 客单价的定义是什么，user_session 能当真实订单吗？ | fail | unverified_numbers | 无 |
| Q05 | 为什么漏斗里有 4,729 和 7,096 两个购买用户数？ | fail | llm | 无 |
| Q06 | 严格漏斗各阶段人数和浏览到加购转化率是多少？ | fail | llm | 无 |
| Q07 | 同日无序转化率与严格有序漏斗可以混用分母吗？ | fail | llm | 无 |
| Q08 | 11 月 17 日 GMV 暴涨，能写成活动增长吗？ | fail | no_evidence | 无 |
| Q09 | 11/17 GMV 暴涨能不能归因活动？ | fail | llm | 无 |
| Q10 | 2019-11-15 的 GMV 和购买事件为什么异常？ | fail | no_evidence | 无 |
| Q11 | 11月17日购买转化率异常，可以确定是订单补录吗？ | pass | llm | 无 |
| Q12 | 2019-11-15 到 2019-11-17 的数据质量需要怎么复核？ | fail | llm | 无 |
| Q13 | 订单补录已经被证实了吗？现有证据是什么？ | pass | llm | 无 |
| Q14 | RFM 各分层用户数和消费贡献分别是多少？ | pass | llm | 无 |
| Q15 | 高价值用户主要集中在哪些分层？请核对 RFM 贡献。 | fail | llm | 无 |
| Q16 | 流失高风险高价值名单有多少人，历史消费总额是多少？ | pass | llm | 无 |
| Q17 | 流失高风险名单能证明召回会提高收入吗？ | pass | llm | 无 |
| Q18 | 复购率的定义是什么？订单代理和观察窗口有什么限制？ | pass | llm | 无 |
| Q19 | 付费用户率定义中，每天与全期的分母一样吗？ | fail | llm | 无 |
| Q20 | 2026-12-06 的 GMV 是多少？可以用旧快照代替当天吗？ | fail | no_evidence | analysis_metrics_daily.csv 无对应源数据；未给数字准确率加分 |

## 待修复

- Q03 / routing：缺少工具 ['get_kpis']
- Q03 / evidence：无效路径=[]; 缺少来源=['analysis_metrics_overview.csv']
- Q03 / numeric_consistency：缺少 get_kpis 结果
- Q04 / model_completion：unverified_numbers
- Q05 / answer_values：加购后购买|严格(?:有序)?(?:漏斗)?购买(?:用户)? 应为 5493，提取到 []
- Q05 / answer_values：无序购买用户|无序购买人数 应为 7096，提取到 []
- Q05 / definition_boundaries：区分严格路径与无序发生行为的分母
- Q06 / answer_values：加购后购买|严格(?:有序)?(?:漏斗)?购买(?:用户)? 应为 5493，提取到 []
- Q06 / answer_values：浏览(?:人数|用户)? 应为 53274，提取到 []
- Q06 / answer_values：浏览后加购|加购人数 应为 10585，提取到 []
- Q06 / definition_boundaries：区分严格路径与无序发生行为的分母
- Q07 / definition_boundaries：区分严格路径与无序发生行为的分母
- Q08 / model_completion：no_evidence
- Q09 / answer_scope：有对应日数据，不应声称超出观察期
- Q10 / model_completion：no_evidence
- Q12 / answer_values：范围内存在零成交日期，不能声称没有
- Q15 / answer_values：重要价值用户(?:人数|用户数)? 应为 993，提取到 []
- Q15 / answer_values：消费(?:额|贡献)?|贡献金额 应为 2157404.58，提取到 []
- Q15 / answer_values：高消费潜力用户(?:人数|用户数)? 应为 840，提取到 []
- Q15 / answer_values：消费(?:额|贡献)?|贡献金额 应为 1136114.11，提取到 []
- Q15 / answer_values：重要唤回用户(?:人数|用户数)? 应为 781，提取到 []
- Q15 / answer_values：消费(?:额|贡献)?|贡献金额 应为 877692.31，提取到 []
- Q19 / definition_boundaries：付费率分母与时间范围明确
- Q20 / model_completion：no_evidence

## 复现与范围

```powershell
python -m unittest discover -s tests -v
python scripts/evaluate_agent.py --mode llm --suite business
```

固定问题采用结构化结果和关键字段检查。措辞差异可能导致误判，开放式陈述需要人工复核。报告 JSON 保留回答、工具结果、评分理由和源文件 SHA-256。
