# 工作台部署、评测与性能复测

## Docker Compose

在仓库根目录使用带 Compose 的 Docker，启动 Linux 容器。前端构建结果随仓库提供。

```powershell
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
Invoke-RestMethod http://127.0.0.1:18787/api/health
```

打开 [工作台](http://127.0.0.1:18787)，可直接体验内置数据、上传快照和离线评测。通过 `WORKBENCH_PORT` 更改宿主机端口。服务仅绑定本机，容器内以 UID 10001 运行，应用目录只读。会话和导入快照保存在 `sessions` 命名卷，临时文件在内存文件系统。执行 `docker compose down` 停止服务并保留卷。宿主机 Python 进程使用另一份会话库。

[构建白名单](../.dockerignore)只包含应用代码、前端产物、内置结果、题库、知识来源与指定历史报告。宿主机的模型密钥、聊天数据库、原始行为数据和上传文件不打包。内置结果仍包含电商样本和高风险用户名单，仅用于本地演示。切勿公开部署此单用户服务。

如需在容器使用模型，将环境变量单独放入已被 Git 忽略的 `.env.docker`，使用不带引号的 `KEY=value` 格式。该文件由 Compose 在运行时注入。设置 `AGENT_LLM_URL` 时填入完整的 Chat Completions 端点，另设 `AGENT_MODEL` 和 `AGENT_API_KEY`。仅在需要时配置。修改后重新执行启动命令。宿主机的 `.env` 仍由本地 Python 服务按原逻辑加载。

## 评测口径

- `GET /api/evaluations` 返回历史模型评测、最近的离线回归和本浏览器的运行摘要。历史逐题耗时缺失时显示空值，未从其他批次推断。
- `POST /api/evaluations/offline` 需请求头 `X-Evaluate: offline`。执行[固定业务题和 SQL 评分](../evals/business.py)以及[知识检索测试](../scripts/evaluate_knowledge.py)，不向模型发请求。每道题独立执行。计时包含本地回答与图表生成，排除评分。单进程同一时间只运行一轮，重复请求返回 409。
- [监控](../agent/observability.py)只对进入 `/api/ask` 处理函数的请求计时，不含请求解析、响应传输、预览和评测。各步骤可能嵌套，不能把步骤耗时相加。P50 使用中位数，P95 使用最邻近秩。Token 数只加总接口报告的用量，未报告时不估算。
- 本地内存保留整个服务进程最近 500 次问答，按浏览器 Cookie 隔离，仅展示其中最近 25 条链路。删除会话会清除相应的本地监控条目。重启会清空监控与离线成绩，保留 SQLite 会话及其 Trace ID。模型调用次数、回退次数和计划复用次数分别统计，复用计划后仍重新查询数据。
- 查看[自动化测试](../tests/test_agent_operations.py)和[浏览器验证](../scripts/check_workbench.py)。固定题参与过开发，分数不代表开放问答的泛化表现。

## 可选的 Langfuse

默认关闭。按照 [Langfuse 的 OTLP 接入说明](https://langfuse.com/integrations/native/opentelemetry)使用支持 Bearer 与项目 ID 的实例。以下四个变量通过进程环境或容器的 `.env.docker` 设置，本地模型用的 `.env` 仅加载模型字段。

| 变量 | 含义 |
| --- | --- |
| `LANGFUSE_ENABLED` | 显式设为 `1` 才启用 |
| `LANGFUSE_BASE_URL` | 对应项目所在区域或自托管实例的 HTTPS 根地址，不附加 API 路径。仅回环地址允许 HTTP |
| `LANGFUSE_PROJECT_ID` | 项目 ID |
| `LANGFUSE_SECRET_KEY` | 通过本机环境安全注入的项目密钥 |

重启后发送一次问题。在「问答监控」刷新并核对服务级送达、失败和丢弃计数，在 Langfuse 按相同 Trace ID 查询 `commerce.ask`。配置不完整时退回本地观测。启用后通过 OTLP/HTTP JSON 向 `/api/public/otel/v1/traces` 上报随机 ID、阶段名称、模式、状态、耗时、调用和 token 统计。追踪载荷不含问题、回答、SQL、参数、表名、样例数据、Cookie 或会话 ID。模型服务请求受单独的模型配置控制。

后台单线程发送，最多 32 条待处理链路。超时、非成功响应或部分拒收会记为失败，队列已满直接丢弃，不阻塞问答。服务级统计跨浏览器共享。已发送至外部的记录按接收端保留策略管理，删除本地会话不会删除外部副本。

## 本地性能复测

执行 `python -m scripts.benchmark_workbench`。脚本对比同一版代码启用与绕过解析缓存两条路径，先预热再各运行 40 次，检查两组输出和每轮结果相同。以下是一次本机 Python 3.12 运行，单位为毫秒。

| 场景 | 未缓存 P50 | 启用缓存 P50 | 未缓存 P95 | 启用缓存 P95 |
| --- | ---: | ---: | ---: | ---: |
| 经营概览 | 5.755 | 3.844 | 9.386 | 4.704 |
| 11 月增长诊断 | 27.587 | 19.275 | 40.119 | 23.750 |

缓存只用于不超过 512 KiB 的内置 CSV，按完整文件字节匹配，最多 24 项。每次都重新读取文件和 manifest，并按清单核验摘要。解析与校验使用同一份字节，各次调用返回独立行字典。导入快照、模型回答和会话内容不进入此缓存。数据只反映本地函数耗时，不包含模型、网络和浏览器渲染。
