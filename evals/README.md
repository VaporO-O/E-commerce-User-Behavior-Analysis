# Agent 评测

新增 [200 个用例的评测与消融](../docs/benchmark.md)，与下方历史固定题分开计分。运行 `python -m evals.runner` 默认只评 120 个开发用例。

默认运行完全离线，不会因环境中存在 API Key 自动调用模型：

```powershell
python scripts/evaluate_agent.py
python scripts/evaluate_agent.py --suite sql
python -m unittest discover -s tests -v
```

结果分别写入 [规则业务评测](../reports/evaluation/agent_business_eval.md) 和 [规则 SQL 评测](../reports/evaluation/agent_sql_eval.md) 及同名 JSON。

`business_questions.json` 固定 20 个业务问题，逐题声明所需工具、日期解析和口径检查。允许调用额外的相关工具；缺少所需工具即路由失败。数字检查独立读取 `reports/sql_outputs/` 的 CSV，比较行数、业务主键和字段数值。没有相应数据时记为 `skip`，不增加数字准确率分子或分母，同时另行检查是否明确返回不可用、是否避免用全期数据冒充单日数据。

报告分别显示三类结果：

- 确定性规则模式的固定问题回归分数。
- 使用模拟提供方响应的协议单测分数，包括无工具调用、非法参数、无证据、网络异常、工具输出回填和调用轮数上限。
- 真实模型评测是否运行。默认明确记录为“未运行”。

口径和归因边界使用结构化检查及关键词规则，不能覆盖自由文本的所有事实。数字一致性也不能替代从原始事件重跑 SQL；报告附带 manifest 的 `data_recomputed`、每个源文件的状态和 SHA-256，便于识别旧快照。

外部接口使用 Chat Completions 工具调用协议。参照 [配置示例](../.env.example)，在本机 `.env` 中设置 `AGENT_LLM_URL`、`AGENT_API_KEY` 和 `AGENT_MODEL`。也可令 `AGENT_ENV_FILE` 指向已有 dotenv 文件，支持 `OPENAI_BASE_URL`、`OPENAI_API_KEY` 和 `OPENAI_MODEL` 别名。模型评测会实际请求接口，可能产生费用。

```powershell
python scripts/evaluate_agent.py --mode llm
python scripts/evaluate_agent.py --mode llm --suite sql
```

默认串行执行。可用 `--workers 2` 至 `--workers 4` 并行评测不同问题。报告按题号排列。要保留已发布答卷，请使用 `--out-dir` 指定新的报告目录。

真实模型结果另存 `agent_real_model_eval.json/.md` 和 `agent_sql_real_model_eval.json/.md`。本地 Qwen 运行器单独写入 `reports/evaluation/qwen3_06b`。有失败题时程序仍保存报告，并返回退出码 1。

## 如何解读

12 月 16 日起，模型模式按 `answer_source` 区分 `tool_report`（模型选工具、程序生成报告）、`model_text`（模型撰写分析）和 `sql_rows`（模型生成查询、程序展示结果）。历史报告没有该字段。模型调用次数与耗时均来自节点记录，`elapsed_ms` 是完整问答函数耗时。网页预览和计划缓存不参与评测。[优化前后对照和重评步骤](../reports/evaluation/optimized/comparison.md)

- 模型模式下，任何规则回退都计为该题失败。分类表中的数字与证据检查针对最终交付的结果，可能包含规则给出的数值。应结合整题通过数和回退次数解读。
- 业务题会核对指定回答字段、日期、指标口径和归因边界。标签与数值错配、仅有正确工具输出但答案缺项、同一回答同时允许和禁止混用漏斗分母，均有回归用例。规则无法判定所有语义，仍需复阅逐题回答。
- SQL 题覆盖按日排名、时间筛选、两日比较、头部品牌排名和月度汇总。用 Python 直接读取 CSV 计算参考行。模型生成查询，程序选择展示列、检查结果并格式化输出。多选列可以忽略，少选维度、少选指标、行数不符、顺序错误或数值不一致均不能通过。
- 用来调试和复测的是同一组固定题。分数描述已知题目的回归表现，不能外推到未见业务问题。

可离线重评已保存的真实答卷。程序会核对题面和快照指纹，原始推理时间记录为 `inference_at`。重评不执行更新后的工作流。

```powershell
python scripts/evaluate_agent.py --mode llm --replay reports/evaluation/qwen3_06b/agent_real_model_eval.json --out-dir tmp/agent_runtime/recheck
```
