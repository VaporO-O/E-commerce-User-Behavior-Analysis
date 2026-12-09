# Agent 评测

默认运行完全离线，不会因环境中存在 API Key 自动调用模型：

```powershell
python scripts/evaluate_agent.py
python -m unittest discover -s tests -v
```

结果写入 `reports/evaluation/agent_business_eval.json` 与 `.md`。

`business_questions.json` 固定 20 个业务问题，逐题声明所需工具、日期解析和口径检查。允许调用额外的相关工具；缺少所需工具即路由失败。数字检查独立读取 `reports/sql_outputs/` 的 CSV，比较行数、业务主键和字段数值。没有相应数据时记为 `skip`，不增加数字准确率分子或分母，同时另行检查是否明确返回不可用、是否避免用全期数据冒充单日数据。

报告分别显示三类结果：

- 确定性规则模式的固定问题回归分数。
- 使用模拟提供方响应的协议单测分数，包括无工具调用、非法参数、无证据、网络异常、工具输出回填和调用轮数上限。
- 真实模型评测是否运行。默认明确记录为“未运行”。

口径和归因边界使用结构化检查及关键词规则，不能覆盖自由文本的所有事实。数字一致性也不能替代从原始事件重跑 SQL；报告附带 manifest 的 `data_recomputed`、每个源文件的状态和 SHA-256，便于识别旧快照。

只有显式选择以下模式才会调用外部提供方，并且需要提前配置 `AGENT_LLM_URL`、`AGENT_API_KEY`、可选的 `AGENT_MODEL`：

```powershell
python scripts/evaluate_agent.py --mode llm
```

真实模型结果另存 `agent_real_model_eval.json/.md`，其中的规则回退次数会单列，不能把回退成功当作模型成功。
