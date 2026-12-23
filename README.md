# Commerce Data Agent · 用自然语言查数据、分析增长

**“11 月销售额比 10 月涨了 23.80%，能说明活动有效吗？”**

这是我做这个 Data Agent 时想解决的问题。查出销售额涨了多少很容易，难的是弄清楚哪些数据影响了判断。你可以直接用中文提问，Agent 会拆解问题、执行 SQL，发现异常后再追查明细。每一步用的指标、查询和结果都能在工作台里查看。

拿项目里的 **110 万条电商行为记录** 来看，10 月和 11 月天数不同，Agent 先按日均销售额比较，算出增幅为 **27.92%**。它又查到 [11 月 15–17 日的数据有异常标记](reports/sql_outputs/analysis_data_quality_daily.csv)，试着去掉这三天重算，[日均增幅](reports/sql_outputs/analysis_metrics_daily.csv)只剩 **3.60%**。这三天对结果影响很大。要判断活动有没有用，还得核对订单流水、入库日志和活动排期。

你也可以上传自己的 CSV、Excel、SQLite 文件，或接入 MySQL、PostgreSQL。如果表里有地区和销售额两列，可以先问“按地区汇总销售额”，再追问“只看前 5 名”。

[快速启动](#快速启动) · [六项核心能力](#六项核心能力) · [评测中心](#评测中心与链路追踪) · [模型实测](#agent-表现) · [部署与监控](docs/workbench-operations.md) · [经营分析报告](reports/final_report.md) · [Power BI](dashboard/Commerce/Commerce.pbip)

![工作台展示每日 GMV、三个待复核日期和推荐分析入口](docs/agent-workbench.png)

[查看增长诊断](docs/agent-growth.png) · [查看销售表分析](docs/agent-import.png) · [下载后离线打开示例报告](docs/agent-growth-report.html) · [查看消融实验与错题复盘](docs/benchmark.md)

## 快速启动

内置案例和离线评测无需模型密钥、原始数据或 MySQL。仓库已包含编译好的前端。以下两种方式任选其一。

**Docker Compose**

```sh
docker compose up -d --build --wait
```

打开 [Docker 工作台](http://127.0.0.1:18787)。容器默认使用本地规则，数据保存在独立命名卷。[部署说明](docs/workbench-operations.md)介绍了端口、模型配置和会话存储。

**Python 3.12**

在仓库根目录的虚拟环境中执行以下命令。

```sh
python -m pip install -r requirements-agent.txt
python -m agent.app
```

打开 [本地工作台](http://127.0.0.1:8787)。如果 Windows 报 `WinError 10013` 或 8787 已占用，先在 PowerShell 设置 `$env:AGENT_PORT='17878'`，再执行 `python -m agent.app` 并打开 [17878 端口](http://127.0.0.1:17878)。

**第一次体验**

1. 点击首页的「增长诊断」，展开 7 项任务，查看为什么追加两项复核。
2. 追问「剔除异常后呢？」，对照日均增幅和每日 GMV。点击「会话报告」下载含图表和 SQL 的 HTML。
3. 打开「评测中心 → 实验与错题」，展开 S023，看看为什么 SQL 跑通了，答案却算错了。

## 六项核心能力

| 能力 | 在工作台中可以验证的行为 | 实现入口 |
| --- | --- | --- |
| [多轮会话与澄清](#多轮问答) | 追问「换成前 5」时保留月份和排序。遇到含义不明的转化率先确认分母 | [FastAPI 会话](agent/api.py) · [上下文解析](agent/dialogue.py) |
| [指标语义层与 RAG](#业务知识库与-rag) | 检索指标公式、业务术语、文档和 SQL 示例，回看引用来源及版本 | [知识检索](agent/knowledge.py) · [指标目录](agent/catalog/metrics.json) |
| [多数据源与 Text-to-SQL](#接入自己的数据) | 解析 CSV、Excel、SQLite 和数据库快照的表结构，按字段生成参数化只读查询 | [连接器](agent/connectors.py) · [动态查询](agent/dynamic.py) |
| [多步分析与纠错](#多步分析如何工作) | LangGraph 按依赖调度任务，发现异常后追加复核，关键证据冲突时停止计算 | [任务调度](agent/planner.py) · [增长诊断](agent/growth.py) |
| [图表与分析报告](#可视化工作台与报告) | Vue 3 工作台根据聚合结果选择 ECharts 图表，支持明细、图片和离线报告 | [图表规则](agent/visuals.py) · [报告导出](frontend/report.ts) |
| [评测、追踪与部署](#评测中心与链路追踪) | 回看失败题、耗时和模型回退，支持可选 Langfuse 上报及 Docker Compose 部署 | [评测与消融](evals/runner.py) · [链路追踪](agent/observability.py) · [部署](compose.yaml) |

## 评测中心与链路追踪

在左侧打开 **评测中心**，可以用同一组业务问题分别查看历史模型结果和当前规则表现。先发起一次「增长诊断」，再打开问答监控，即可对照本轮执行过程里的 Trace ID 查看检索、工具和模型耗时。

| 页面 | 数据来源与范围 |
| --- | --- |
| [问答监控](docs/agent-traces.png) | 当前浏览器的服务端耗时、中位数、P95、已报告 token、计划复用、回退、暂停和错误。仅统计进入问答处理的请求，预览和评测不计入。 |
| 离线回归 | 点击「运行离线评测」执行 20 道业务题、5 道 SQL 题和 33 道检索题。无需配置模型，不使用会话历史。保留进程内最近一轮结果。 |
| [历史模型评测](docs/agent-evaluation.png) | 读取归档的真实模型评测，可筛选失败项。比如 Q03 曾混淆购买事件与去重购买会话，单题复测不覆盖原批次。 |
| [实验与错题](docs/agent-benchmark.png) | 查看新增 200 个用例、五组消融和真实模型抽测。按错误类型筛选，展开查看标准答案、实际回答、工具与 SQL。页面只读归档。 |

### SQL 跑通了，答案就对了吗？

我让模型“按城市汇总利润不低于 0 的订单金额”。它筛对了订单，却把利润加了起来。北京两笔订单的金额合计是 **830**，模型给出的却是利润合计 **81**。这道题是 10 道真实模型 SQL 抽测里唯一的错题。

我给 Agent 加了一步检查，执行前先把筛选条件和要汇总的字段分开核对。回放这 10 份计划时，检查拦下了这份错误计划，另外 9 份正常通过。原始模型成绩仍按 **9/10** 记录。

我还把“换个说法就查不到指标”“追问前几名时忘了上轮条件”等问题做成了回归测试。补充字段别名、改进指标识别和上下文处理后，同一批开发与验证用例从 **130/160** 提升到 **158/160**，另留的 40 题离线通过了 **36 题**。这批合成题仍待人工复核。[查看题库、五组消融实验和复现命令](docs/benchmark.md)

<details>
<summary>查看历史评测中 Q03 的口径错误</summary>

![评测中心筛选历史失败题目](docs/agent-evaluation.png)

</details>

本地规则回归通过 **20/20** 道业务题和 **5/5** 道 SQL 题，知识检索首位命中 **27/29**，无关问题 **4/4** 正确返回空结果。模型成绩见下表。详见[运行与观测说明](docs/workbench-operations.md)，包含 Docker 启动、Langfuse 可选接入、接口口径和性能复测。

## Agent 表现

下表为引入多轮会话与知识检索前的模型基线。同一模型、同一快照、同样的 20 道中文业务题，以相同评分规则对两批回答复核。规则回退按模型路径失败计分，网页预览与计划缓存均不参与评测。

| 指标 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 业务题通过数 | [10/20](reports/evaluation/reviewed/agent_real_model_eval.md) | [19/20](reports/evaluation/optimized/reviewed/agent_real_model_eval.md) |
| 规则回退 | 9 次 | 0 次 |
| 模型请求数 | 39 次 | 22 次 |
| 每题等待模型响应的中位数 | 27.8 秒 | 9.7 秒 |
| 接口报告的 token 用量 | 226,810 | 127,782 |

优化后有 19 题由模型选择工具，程序根据核验后的结果生成报告。另 1 题由模型撰写，误把去重购买会话数解释为购买事件数。修复后[该题单独复测通过](reports/evaluation/optimized/breakdown_retest.json)，整批成绩仍保留 19/20。最慢一题等待 118.4 秒。

[Text-to-SQL 实测](reports/evaluation/agent_sql_real_model_eval.md)通过 5/5，覆盖按日排名、月份筛选、两日比较、品牌排名与分月聚合。两套题都参与过调试，结果只反映固定用例的系统表现。[评测方法](evals/README.md) · [优化前后对照](reports/evaluation/optimized/comparison.md) · [本地 Qwen 评测](reports/evaluation/qwen3_06b/agent_real_model_eval.md)

## 工作台使用指南

### 可视化工作台与报告

[Vue 3 + TypeScript 前端](frontend/App.vue)由 FastAPI 提供，运行时无需 Node.js 或外部 CDN。首页可切换 61 天 GMV、严格转化漏斗和 RFM 构成。点击图表右上角的图标可查看明细、切换图形或下载 PNG。

| 演示路径 | 核对内容 |
| --- | --- |
| 首页 → 每日 GMV → 日历热力图 | 对照 11 月 15–17 日的金额和质量标记 |
| 增长诊断 → 切换分析指标 | 对照日均增幅、每日趋势和月度汇总，区分敏感性分析与真实增长 |
| 数据源管理 → 载入示例销售表 → 按地区汇总金额并计算占比 | [地区构成图](docs/agent-import.png)中的华东占比为 53.61%。追问前两名时保留总分母，不把两名的合计画成全量构成 |
| 追问「按月汇总金额并分析环比」 → 会话报告 | 预览两轮结论、图表和 SQL。下载的 HTML 可以离线打开，也可以用浏览器打印为 PDF |

[图表规则](agent/visuals.py)只读取已校验的工具字段。适合绘图的分组、排序和时间序列会随回答保存。单个数值、待澄清问题、缺失数据和中止的分析不生成图表。旧会话仍可读，升级前没有保存的图表不会自动补算。[报告](frontend/report.ts)在浏览器中按原回答组装，不额外请求模型。导出文件可能包含问题、分组名称、查询参数和 SQL，分享前请检查内容。

<details>
<summary>重新构建前端及运行离线测试</summary>

在仓库根目录执行。前端使用 Node.js 24 构建，源码位于 `frontend/`，构建结果位于 `agent/static/`。

```powershell
npm --prefix frontend ci
npm --prefix frontend run build
python -m unittest discover -s tests -p test_agent_visuals.py
```

可选的[浏览器测试](scripts/check_workbench.py)启动临时服务和空白会话库，验证历史恢复、图表、报告下载、示例数据与窄屏布局。已安装 Chrome 时可通过 `WORKBENCH_CHROME` 指向浏览器可执行文件，跳过 Chromium 安装。

```powershell
python -m pip install playwright
python -m playwright install chromium
python scripts/check_workbench.py
```

</details>

### 多步分析如何工作

[任务调度器](agent/planner.py)按依赖关系安排执行。每个步骤完成后检查结果，按需追加任务。单次计划最多 10 项任务，只有明确可修复的问题允许纠错一次。循环依赖、日期缺失、快照版本或金额不一致都会停止后续计算。每轮的 `analysis` 字段记录状态、任务、依赖、追加原因、耗时和重试次数，可在历史会话中查看。

| 场景 | 执行与复核 |
| --- | --- |
| [内置 GMV 增长诊断](agent/growth.py) | 本地规则将指定月份与前月、指定日期与前一天比较。交叉检查 SQL 和日指标，结合活跃与购买人天分解变化。若日指标 SQL 被拒绝，可改查质量表同口径金额。 |
| 质量记录标记异常 | 追加查询购买事件和金额，分别剔除两期标记日后重算日均变化。若基期为零或剔除后没有可用日期，说明无法计算。 |
| [外部快照多目标分析](agent/source_analysis.py) | 组合汇总、计数和均值查询。计算占比时单独查询相同筛选条件下的全部总计。月环比检查月份连续性和分母。 |
| 可选模型辅助 | 对本地无法处理的外部问题，模型一次最多提交 3 个结构化查询计划。字段错误、计划重复或遗漏可识别的显式筛选条件时，用校验提示请求一次修正。网络错误不会自动重试。 |

内置增长诊断使用日汇总表。同一个人活跃两天贡献两个活跃人天，购买人天占比与月度去重付费用户率口径不同。剔除异常日是敏感性分析，无法据此还原真实交易或确认活动效果。当前多步执行覆盖上述分析类型，复杂开放问题仍需人工复核。

运行 `python -m unittest discover -s tests -p test_agent_planner.py` 可复现[异常复核、模拟 SQL 拒绝、证据冲突和模型计划纠错测试](tests/test_agent_planner.py)。模型调用使用测试替身。

### 接入自己的数据

点击 **数据源管理 → 载入示例销售表**，即可用 5 条模拟销售记录试验动态 Text-to-SQL。示例和内置电商快照彼此独立。

| 输入 | 核对结果 |
| --- | --- |
| 按地区汇总金额 | 华东 1,040、华南 640、华北 260 |
| 换成前 2 名 | 保留分组与排序，重新执行 LIMIT 2 |
| 那按类别呢 | 换成类别分组，数码 1,180、办公 760 |
| 按月汇总金额 | 2025 年 1 月 900、2 月 1,040 |
| 地区="华东"的金额合计 | 1,040，展开执行过程可查看 SQL 和绑定参数 |
| 按地区汇总金额前 2 名并计算占比 | 华东 53.61%、华南 32.99%，分母包含未入榜的华北 |
| 按月汇总金额并分析环比 | 2 月比 1 月增长 15.56% |
| 按地区汇总金额，同时统计记录数和平均值 | 查询三项指标，分别保留 SQL |

![示例销售表按地区汇总金额并展示占比](docs/agent-import.png)

**导入文件**。CSV 支持 UTF-8 和 GB18030，第一行为列名。XLSX 每个可见工作表转为一张表，请先将公式粘贴为值。SQLite 只读取普通表，建议上传已完成写入且包含全部数据的独立备份文件。单文件上限 10 MiB，每个快照最多 20 张表、50 万个单元格，每表最多 5 万行、100 列。超限时请缩小数据范围。

**同步数据库**。在服务端复制并修改[配置样例](docs/source-profiles.example.json)，仅保留需要的连接。通过进程环境变量 `AGENT_SOURCES_FILE` 指向配置文件，`password_env` 填写存放密码的环境变量名称。连接参数由服务进程读取，请使用只读账号。重启服务后，在「数据源管理」中选择连接并同步。每次同步生成独立快照，原会话继续查询原版本。远程连接可在 MySQL 配置 `ssl_ca`，在 PostgreSQL 配置 `sslmode`。

<details>
<summary>表结构、模型使用和查询边界</summary>

- [导入模块](agent/sources.py)和[数据库连接器](agent/connectors.py)按实际数据推断整数、实数、文本和 ISO 日期，读取数据库声明的主外键。页面显示分析快照中的类型。只有空值的列按文本处理。浮点聚合用于分析展示，金额精确对账需回原库核验。
- [动态查询模块](agent/dynamic.py)将问题转换为受约束的查询计划，再按当前表结构生成参数化 SQLite SELECT。支持单指标求和、平均、计数、去重计数、最值和单维度分组、时间分桶、排序。自动选表时，可沿一条指向单列主键的外键跨表分组。多张表均匹配时请选表。无法解析的条件会提示补充。
- 外部数据源默认在本地解析。勾选「允许发送问题与表结构给模型」后，遇到本地规则无法处理的问题，可以将当前问题和表结构发给已配置的兼容 API。模型只提供结构化计划，不接收原始行或结果集。纠错时会附带校验提示，单次提问最多发起两次模型请求。模型可能误解口径，请核对实际 SQL。
- 每次查询在单独的只读 SQLite 连接上执行，最多展示 50 行。外部数据不套用电商指标库、固定年份或原有工具缓存。快照和问答保存在本地会话数据库，按浏览器 Cookie 隔离。删除快照后无法再查询，已有问答中展示过的结果仍保留，需单独删除对应会话。
- 工作台面向本机单用户。所有可以访问此服务的用户都可发起已配置数据库的同步，浏览器隔离不提供数据库访问授权。仅配置允许本机使用的分析表，不要直接开放到公网。
- `POST /api/sources` 接收 multipart 文件字段 `file`。`GET /api/sources` 返回快照结构与版本。`DELETE /api/sources/{id}` 删除本地副本。`GET /api/source-profiles` 列出连接名。`POST /api/sources/sync?profile=...` 需附带 `X-Source-Sync: 1` 请求头。首次问答传 `source_id`，可选 `table` 和 `use_model`，同一会话后续请求沿用快照。接口调用须复用 Cookie。
- 运行 `python -m unittest discover -s tests -p test_agent_sources.py` 验证导入、查询编译、跨表关联和会话隔离。离线单元测试使用临时文件与模拟模型调用。

</details>

### 业务知识库与 RAG

点击工作台的 **业务知识库**，可按类型检索、打开来源文件、将示例填入输入框。每轮回答的「参考知识」显示相关条目和版本。「执行过程与 SQL」显示实际执行语句，「证据与快照版本」用于核对业务数字。

| 试着提问 | 会用到什么 |
| --- | --- |
| 11 月 17 日大盘怎么样？ | 将“大盘”展开为同一天的活跃、购买、订单与金额指标 |
| 每单均价和买家人均消费有什么区别？ | 比较 AOV 与 ARPPU 的分母 |
| 高净值客户有多少？ | 先确认是否采用 RFM 重要价值分层，避免擅自指定金额阈值 |
| A/B 实验的护栏指标是什么？ | 返回项目实验方案中的相关段落和行号 |
| 10 月销售额最高的前 5 天是哪几天？ | 选取 GMV 排名示例，按本次日期和条数执行只读 SQL |

<details>
<summary>检索实现、维护方式与离线评测</summary>

[查看 SQL 示例检索截图（早期界面）](docs/agent-knowledge.png)

| 类型 | 当前数量 | 维护入口 |
| --- | ---: | --- |
| 指标语义层 | 16 | [指标目录](agent/catalog/metrics.json)统一定义别名、公式、粒度、适用窗口、工具和来源 |
| 业务术语 | 8 | [术语库](agent/catalog/terms.json)记录业务含义、适用限制和可选澄清项 |
| 文档片段 | 7 | [检索模块](agent/knowledge.py)仅读取指定 SQL 注释、分析报告和实验方案中的选定段落 |
| 只读 SQL 示例 | 9 | [问题与 SQL 对](agent/catalog/examples.json)通过 SQLGlot 校验，[查询模块](agent/queries.py)按意图选择模板并绑定参数 |

网页提供只读检索。维护者修改仓库内的文件、执行回归测试并重启服务即可更新内存索引。新增可直接执行的查询还需在 `example_id` 中声明适用条件。检索相似度本身不能触发 SQL 执行。原始数据、密钥和用户会话不在索引内。

检索采用中文二元组与英文标识符分词，融合 BM25、加入业务别名特征的 TF-IDF 稀疏向量余弦相似度和精确短语匹配。结果按类型限额，模型每轮规划最多参考 4 条，片段预算为 1,100 个字符。检索在本地完成，无需向量服务或额外模型接口。当前规模适合内存扫描，未引入稠密向量模型。

接口示例 [按类型检索 SQL](http://127.0.0.1:8787/api/knowledge?kind=sql&q=GMV&limit=3)。`GET /api/knowledge` 支持 `q`、`kind`（metric、term、document、sql）和 `limit`。检索分用于排序。问答接口的 `knowledge` 保存条目与版本，`evidence` 保留证据链接。

```powershell
python scripts/evaluate_knowledge.py
python -m unittest discover -s tests -p test_agent_knowledge.py
```

[检索回归集](evals/knowledge.json)含 29 个有答案的问题和 4 个无关问题。当前本地索引首位命中 27/29，宏平均 Recall@3 为 100%，4 个无关问题都没有返回结果。宏平均按每题前 3 条覆盖的目标条目比例取平均。该小样本用于开发回归，未测量真实模型回答准确率或线上泛化效果。

</details>

### 多轮问答

在同一个会话内依次发送每行的三个问题。

| 首问 | 追问 | 继续追问 | 核对结果 |
| --- | --- | --- | --- |
| 11 月 17 日 GMV 是多少？ | 那前一天呢？ | 和 15 号比增长了多少？ | 16 日为 228,894.47，15 日为 0，增长率不可计算，提示检查质量记录 |
| 10 月 GMV 最高的前 3 天是哪几天？ | 改成 11 月 | 换成前 5 | 复用排序和月份，重新执行只读 SQL |
| 转化率是多少？ | 严格浏览到购买 | 11 月 17 日的转化率呢？ | 全期严格口径为 10.31%，单日需另选同日无序人数比或付费用户率 |

[上下文解析](agent/dialogue.py)用规则记录已核验的指标、日期和排名条件，并保留待确认的问题。界面显示补全后的查询。模型只接收当前问题及本轮所需数据。多轮能力覆盖上表这类追问，切换到其他分析主题时建议写明条件。

<details>
<summary>FastAPI 会话接口与本地存储</summary>

运行后访问 [接口文档](http://127.0.0.1:8787/docs)。以下示例沿用同一个客户端的 Cookie，便于复现网页的连续问答。

```python
import httpx

with httpx.Client(base_url="http://127.0.0.1:8787", timeout=180) as client:
    session = client.post("/api/sessions").raise_for_status().json()
    for question in ["转化率是多少？", "严格浏览到购买"]:
        body = {"session_id": session["id"], "revision": session["revision"], "question": question}
        turn = client.post("/api/ask", json=body).raise_for_status().json()
        session["revision"] = turn["revision"]
        print(turn["answer"], turn.get("choices", []))
```

- `GET /api/sessions` 列出当前浏览器的会话。`GET /api/sessions/{id}` 恢复历史和上下文。`DELETE /api/sessions/{id}` 删除会话及全部轮次。
- `POST /api/ask` 仅传 `question` 时仍为单次问答。传入 `session_id` 启用多轮，建议附上最近的 `revision`，遇到 409 请重新获取会话再提问。`POST /api/preview` 使用同一请求格式，只读预览，不调用模型。
- [会话库](agent/sessions.py)默认保存在 `tmp/agent_runtime/chats.sqlite3`，可用进程环境变量 `AGENT_DB_PATH` 更改。问答文本、执行记录、图表分组和聚合值、证据链接明文保存到主动删除会话为止。删除数据源快照会保留这些历史记录。完整工具返回值不写入历史。会话库与业务查询使用的只读 SQLite 分开。
- 默认只监听本机。浏览器 Cookie 用于隔离历史，有效期一年。清除 Cookie 会失去访问历史的入口，磁盘记录仍在。共享部署前需增加用户认证和数据访问控制。

执行 `python -m unittest discover -s tests -p test_agent_sessions.py` 可离线验证[会话行为及既有题库](tests/test_agent_sessions.py)。

</details>

<details>
<summary>接入兼容 API 或运行本地 Qwen 模型</summary>

**兼容 API**　参照 [.env.example](.env.example)，在本机 `.env` 配置 `AGENT_LLM_URL`、`AGENT_MODEL` 和 `AGENT_API_KEY`，然后重启服务。接口需支持 Chat Completions 工具调用。也可通过 `AGENT_ENV_FILE` 指向已有配置文件。调用外部模型时会发送当前问题、选中的知识片段及必要的聚合数据，工具返回的流失名单用户样例会被过滤。请勿提交密钥。

**本地模型**　Windows x64 可用 Qwen3-0.6B Q8_0 和 llama.cpp CPU 版。首次运行以下命令会下载并校验运行文件，保存在 `tmp/agent_runtime`，后续可省略 `--prepare`。

```powershell
python scripts/run_local_agent.py --prepare
```

</details>

## Agent 如何回答问题

以下流程适用于启用兼容模型的内置电商问答。[模型工具调用示例](docs/agent-demo.png)与[完整评测记录](reports/evaluation/optimized/agent_real_model_eval.json)可用于核对工具选择和调用开销。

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

**离线验证**　[Python 测试](tests)覆盖工具路由、口径、数值、模型计划校验和开发集回归。[工作台浏览器测试](scripts/check_workbench.py)检查桌面和移动端交互。以下命令不会请求真实模型。

```powershell
python -m unittest discover -s tests -v
python scripts/evaluate_agent.py
python scripts/evaluate_agent.py --suite sql
python -m scripts.benchmark_workbench
python -m evals.runner --split development --experiment all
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
