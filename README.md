# DataMind-Harness

**基于 Harness Engineering 中间件洋葱架构的企业级自愈型智能 BI & 数据科学 Agent**

DataMind-Harness 面向复杂多表企业数仓的 NL2SQL 取数、统计归因分析与交互式可视化场景，在 LangGraph / DeepAgents 之上构建了一套完整的**确定性治理底座（Harness）、自愈闭环（Loop）与离线评测飞轮（Eval Flywheel）**：通过两阶段数仓血缘骨架图（Schema-Map + Qdrant 三路混合召回）、SQL 安全与成本双门禁、Rubric 质检自动返工、Docker 沙箱热替换与熔断、三层长期记忆、多模态图片输入、双流 SSE + HITL 人工审批，以及 5 层解耦 AI Agent Eval 框架，系统性解决大模型在真实数仓场景下“表多连错、枚举值猜错、幻觉瞎编、高危写库失控、改版退化难量化”等工程痛点。

---

## 核心特性

### 1. 两阶段数仓血缘骨架引擎（Two-Phase Schema-Map + Qdrant 向量检索）
借鉴 Aider `RepoMap` 思想并针对企业数仓深度重构（见 `src/agent/clients/schema_map.py` 与 `qdrant_client.py`）：
* **第一阶段（离线 / FastAPI `lifespan` 启动预热 + MD5 指纹 0ms 短路）**：
  * **三层关系发现漏斗**：
    1. **Layer 1（物理外键）**：读取 PostgreSQL `information_schema` 真实主外键与字段注释；
    2. **Layer 2（SQL AST 挖掘）**：用 `sqlglot` 解析历史黄金 SQL 与线上执行成功的 SQL，自动沉淀高频 `JOIN ON` 关系并累加 `verified_count`；
    3. **Layer 3（隐式外键探针 + 语义盖章）**：针对无物理外键、字段异名的孤岛表（如 `fact_quality_claims` 的 `ord_ref_no` / `vendor_code`），通过数据值包含率（Inclusion Ratio ≥ 80%）初筛 + LLM 语义校验自动发现隐藏关联。
  * **离线 LLM 表画像 + 列值枚举采样 + Qdrant 双集合索引**：
    * 自动生成每张表的业务描述与口语同义词（如“赚了多少钱”→`fact_order_items`、“违约金”→`fact_quality_claims`），并对低基数状态/区域/日期列自动采样真实枚举值（如 `paid/pending`、`华东/华南`），杜绝模型瞎猜中英文过滤值；
    * 同步灌入 Qdrant 的 `datamind_table_cards` 与 `datamind_golden_sqls` 双向量集合（同时支持执行成功 SQL 在线自演进回流）。
* **第二阶段（在线查询毫秒级召回）**：
  * **三路混合 Personalized PageRank**：融合「标识符/表画像同义词精确匹配 + Qdrant Table-Card 余弦相似度 + Qdrant Top-K 相似 Golden SQL 表加权」构造个性化向量，在血缘图上游走选出核心表；
  * **多源带权最短路自动补桥 + Kruskal 最大生成树防环分栏**：采用 `(跳数 hops, -累计边权, -枢纽连通度)` 优先队列自动补齐孤岛中间桥表（同跳数确定性优选核心主干表而非边缘工单表），并将关联边拆分为 **「🌲 默认主干连法（无环生成树）」** 与 **「🔄 备选替换连法」**，防止三角形环路 `JOIN` 导致金额翻倍；
  * **SWR 后台异步定时刷新（读路径 0 延迟）**：前台 `load_schema()` 永远优先读 Redis 缓存；FastAPI `lifespan` 启动后台协程 `_schema_map_swr_refresh`（默认每 5 分钟，可配 `SCHEMA_MAP_REFRESH_INTERVAL_SECONDS`），锁外拉取 PG `information_schema` 比对 MD5，表结构未变则仅续期 Redis 跳过对账，检测到 DDL 变更才加锁覆盖缓存并自动触发三步对账（PG 瞬断返回空时保护现有缓存）。
  * **Aider 同款二分查找控预算**：连同内联列采样枚举值在 `token_budget_chars` 内二分寻找最大完整表数 `k`，绝不截断底部的 `JOIN ON` 路径。

### 2. Harness Engineering 中间件治理栈
采用洋葱模型编排全链路控制流（见 `src/agent/main_agent.py`）：
* **混合审查路由 + Rubric 自愈闭环**：
  * `HarnessPhaseMiddleware` + `ReviewPolicy`（规则 + `jev_router` 结构化路由）按需注入评审标准 `rubric`，纯闲聊 `skip` 零质检开销；
  * `ReviewExecutionGate` 实时监控工具异常、取数查询信号（防止误判 `skip` 的数据查询逃逸质检）与写操作写锁（防打回重复写入）；
  * `SafeRubricMiddleware` 在 `after_agent` 阶段拉起独立 Grader 质检模型逐条核验，不达标时带扣分理由自动打回重做，写操作触发后自动切换单次审查防重入。
* **SQL 安全与成本双门禁（`SqlSafetyGateMiddleware`）**：
  * `sqlglot` AST + 词法边界双重拦截只读工具中的一切 DDL/DML 写删语句与分号多语句堆叠注入；
  * 执行前自动运行 `EXPLAIN (FORMAT JSON)` 预估扫描行数，超阈值（默认 500 万行）直接阻断并提示补充过滤条件。
* **HITL 人工审批中断恢复**：
  * 对 `execute_writeback_sql`、`export_sensitive_data`、`trigger_etl_pipeline` 挂载 `interrupt_on`，命中时冻结 LangGraph Checkpoint 并向前端推送审批卡片，批准后通过 `Command(resume=...)` 原位续跑。
* **用户级隔离沙箱 + 热替换 + 三态熔断**：
  * `AgentLoader` 采用全局会话锁 + 用户级构建锁双重检查锁（DCL）隔离多租户 `AgentSession`；
  * `SandboxManager` 维护预热容器池与运行租约，`SandboxBackendProxy` 支持容器故障无缝热替换，`SandboxCircuitBreakerMiddleware` 提供三态熔断保护。

### 3. DuckDB 零拷贝加速、多子图协同与多模态输入
* **DuckDB 零拷贝挂载 PostgreSQL**：服务启动时自动通过 `ATTACH ... AS pg (TYPE POSTGRES, READ_ONLY)` 挂载外部数仓，支持单机列存向量化 OLAP 分析，离线时无缝回退至内置 18 张完整业务演示表（覆盖订单、履约物流、采购应付、营销核销、应收开票、售后工单及 2 张无外键异名孤岛表）；
* **三大专职 SubAgent + 渐进式技能（Skills）**：内置 `schema-engineer`、`python-scientist`、`report-narrator` 三个独立上下文子图，以及 `metric-attribution` 指标波动归因技能；
* **多模态对话输入**：`ChatRequest` 支持携带 `images`（URL / Base64 Data-URI），可一键切换 OpenAI 兼容多模态模型（如 GPT-4o / Qwen-VL / Gemini）完成报表截图解读与取数联动。

### 4. 双流 SSE 协议、Generative UI 与脱敏可观测性
* **三模混合流式引擎**：`stream_mode=["messages", "values", "custom"], subgraphs=True`，输出 `thinking` / `phase` / `todo_update` / `tool_start` / `tool_args` / `tool_result` / `tool_end` / `chart_component` / `review_result` / `interrupt` / `token` / `error` / `done` 13 类 SSE 事件；
* **隐私脱敏可观测性**：基于 `ContextVar` 接入 Langfuse，通过 `SpanTimer` 精确采集包含跨异步迭代 `grader.evaluate` 在内的各阶段耗时，同时将阶段与评审轨迹持久化至 MongoDB `harness_traces`。

### 5. 工业级 5 层解耦 AI Agent Eval 评测与测试体系
项目严格分离 **单元测试（`unit`）**、**真实基础设施集成测试（`integration`）** 与 **AI Agent 离线评测飞轮（`evals`）**：

![DataMind-Harness 工业级 AI Agent Eval 五层解耦架构](./src/test/evals/eval_architecture.png)

* **5 层解耦评测架构（`src/test/evals/`，原生接入 LangSmith `Datasets & Experiments`）**：
  1. **声明式配置层**：`dataset.jsonl`（30 条八桶黄金集：覆盖高频主路径、模糊反问边界、历史真坑、工具/慢查询异常、高危安全红线、高管简报语气、开放归因分析与 HITL 审批中断）+ `rubrics/bi_agent.yaml`（全局维度、行为锚点、红线、`Unknown` 协议）；
  2. **参数化 Fixture 现场层（`fixtures.py`）**：`@register_fixture` + `with apply_fixture(...)` 上下文自动注入慢查询/执行超时等故障现场并 100% 还原；
  3. **执行器层（`runner.py`）**：支持 `ComponentRunner`（零 LLM 成本秒级快测）与 `AgentE2ERunner`（独立内存 Checkpointer/Store 真实驱动 Agent，采集 `output / trace / outcome` 三层证据）；支持外部数仓休眠时 1.2s 自动降级本地内存引擎；
  4. **插件化评委层（`graders.py`）**：7 类算法评委（Schema-Map 召回与连通、Gold SQL 实库核验、安全门禁、`SqlExecutionGrader` 数值 `EX`、`TraceGrader`、`HitlGrader`、`RouteGrader`）+ 结构化二分类 `LLMJudgeGrader`；
  5. **快照与回归对比层（`run_eval.py`）**：自动同步 LangSmith Experiment 看板并落盘本地 JSON（含 `git_sha`、`effective_damping`、`pass@k` 与 `pass^k`），支持 `--compare` 一键输出消融涨跌与回归告警。
* **18 表企业数仓 × 30 题实测消融飞轮（`Top-5 / 18 表 = 27.8%` 严格筛选率）**：
  * `baseline_damping_085`（`damping=0.85` + 无权补桥）：有效通过率 **`72.0%`**（全表命中率 **`69.6%`**）；
  * `v1_current`（`damping=0.65` + 无权补桥）：有效通过率 **`92.0% (+20.0%)`**（全表命中率 **`91.3%`**）；
  * `v2_weighted_bridge`（`damping=0.65` + 多源带权补桥 + 细粒度词根对齐）：有效通过率 **`100.0% (25/25, 较基线 +28.0%)`**，Schema 全表命中率 **`100.0% (+30.4%)`**，修复全部 7 道多跳跨域与严苛预算 Bad Case，**0 回归退化**。

### 6. Next.js 交互式智能 BI 前端工作台（`src/frontend/`）
基于 **Next.js 16 + React 19 + Tailwind CSS v4 + ECharts** 构建的现代 SaaS 风格 BI 工作台：
* **Generative UI 交互式 ECharts 图表**：实时消费后端 `chart_component` 事件，支持缩放、悬停明细、导出图片与**点击数据点/「一键下钻」发起二次归因追问**；图表与质检结果持久化至 MongoDB `display_messages`，切换历史会话无缝还原；
* **Harness 全链路可视化控制面**：顶部实时阶段进度条（`思考 → 规划 → 执行 → 审查 → 完成`）、右上角悬浮任务规划面板（`TodoListPanel`）、可折叠工具调用明细（含 SQL/参数/结果）与 **Harness 独立质检报告卡（`ReviewResultCard`）**；
* **数仓血缘图谱抽屉（`SchemaDrawer`）**：对接 `GET /api/schema/overview`，支持实时检索 18 张业务表、字段与 27 条血缘边，点击「分析此表」一键提问；
* **HITL 人工审批与多租户隔离切换**：高危 SQL 写回/敏感导出自动弹出带 SQL 预览的审批卡片（`ApprovalCard`），支持批准/拒绝原位续跑；侧边栏底部内置多用户切换器，支持演示不同 `user_id` 独立会话、独立记忆与独立 Agent 实例。

---

## 存储与数据架构

| 组件 | 定位与职责 | 本地自动降级策略 |
| :--- | :--- | :--- |
| **MongoDB** | Agent 控制面：`checkpoints`（多轮状态与 HITL 中断现场）、`langgraph_store`（三层记忆与自定义技能）、`display_messages`、`conversations`、`harness_traces` | E2E 离线评测自动切换 `InMemorySaver` + `InMemoryStore` |
| **PostgreSQL 16** | 企业业务数仓源库（18 张表，含 2 张无外键异名孤岛表，脚本见 `src/agent/clients/init_warehouse.sql`） | 离线时自动无缝降级至 DuckDB 内置 18 张业务表 |
| **Qdrant** | 向量检索引擎：`datamind_table_cards`（表画像名片）与 `datamind_golden_sqls`（黄金 SQL 样本） | 未配置远程地址或离线时自动切换 `Qdrant(:memory:)` / 内置余弦引擎 |
| **DuckDB** | 进程内向量化 OLAP 引擎，支持 `ATTACH` 零拷贝直查 PG | 无 `duckdb` 包时降级至内存 SQLite |
| **Redis 7** | SQL SHA256 结果缓存、Schema 拓扑缓存、重任务异步队列 | 离线时自动降级至线程安全内存 TTL 缓存 |
| **Docker Sandbox** | 用户级隔离代码执行与技能运行容器池 | 无 Docker 时自动降级至 `LocalShellBackend` |

---

## 目录结构

```text
DataMind-Harness/
├── README.md
├── requirements.txt
├── pytest.ini                                 # pytest 分层标记配置 (unit / integration / eval / schema / security / concurrency)
├── .env.example
└── src/
    ├── agent/
    │   ├── config.py                          # 全局配置（支持 DeepSeek 思考模型与 OpenAI 兼容多模态模型）
    │   ├── main_agent.py                      # 主 Agent 装配与 14+ 层洋葱中间件编排
    │   ├── harness.py                         # HarnessPhaseState & HarnessPhaseMiddleware 状态机
    │   ├── review_policy.py                   # 混合审查路由器与动态 Rubric 拼装
    │   ├── jev_router.py                      # 结构化审查意图分类器
    │   ├── observability.py                   # Langfuse 脱敏链路追踪（ContextVar / SpanTimer）
    │   ├── clients/
    │   │   ├── schema_map.py                  # 两阶段 Schema-Map 血缘骨架引擎（含表画像与列采样）
    │   │   ├── qdrant_client.py               # Qdrant 双集合向量检索与离线哈希/Embedding 编码器
    │   │   ├── schema_lineage.yaml            # 自演进数仓语义层血缘、表画像与 Golden SQL 契约
    │   │   ├── init_warehouse.sql             # PostgreSQL 16 企业数仓 18 表建表与种子数据脚本
    │   │   ├── postgres_client.py             # PostgreSQL 元数据内省、EXPLAIN 与只读查询客户端
    │   │   ├── duckdb_client.py               # DuckDB 向量化 OLAP 引擎（支持 PG 零拷贝 ATTACH）
    │   │   └── redis_client.py                # Redis 缓存与异步队列客户端
    │   ├── middlewares/
    │   │   ├── sql_safety_gate.py             # SQL AST 安全审计与 EXPLAIN 扫描成本门禁
    │   │   ├── review_gate.py                 # ReviewExecutionGate & SafeRubricMiddleware
    │   │   ├── sandbox_health.py              # 沙箱健康巡检与热替换重建
    │   │   ├── sandbox_breaker.py             # 沙箱三态熔断器
    │   │   └── ...                            # 上下文注入、技能同步、工具摘要、三层记忆中间件等
    │   ├── backends/                          # SandboxManager / Proxy / Holder / Bootstrap
    │   ├── memory/                            # 三层记忆系统（HOT / WARM / COLD）
    │   ├── tools/                             # BI 核心工具集（Schema-Map / SQL / OLAP / ECharts / 写回）
    │   └── subagents/configs/                 # schema_engineer / python_scientist / report_narrator
    ├── api_view/
    │   ├── web_main.py                        # FastAPI 入口（lifespan 预热、SWR 后台定时刷新、PG 挂载与 /api/schema/overview）
    │   ├── agent_loader.py                    # 多租户 AgentSession 双检锁缓存与会话持久化
    │   ├── mongodb_store.py                   # 基于 MongoDB 的 LangGraph BaseStore 实现
    │   └── api/
    │       ├── chat.py                        # 三模 SSE 流式对话、多模态输入、图表/质检持久化与 HITL 中断恢复接口
    │       └── history.py                     # 会话列表与历史管理接口
    ├── frontend/                              # Next.js 16 + React 19 + Tailwind v4 + ECharts 智能 BI 工作台
    │   └── src/
    │       ├── app/                           # 主工作台入口与全局样式
    │       ├── components/chat/               # ChatArea / HarnessPhaseBar / TodoListPanel / InteractiveChartCard / ReviewResultCard / ToolCallDisplay
    │       ├── components/schema/             # SchemaDrawer（18 表与血缘边可视化检索抽屉）
    │       ├── components/interrupt/          # ApprovalCard / SupplementForm（HITL 人工审批交互）
    │       ├── components/sidebar/            # Sidebar（历史会话搜索、数仓入口、多租户身份切换器）
    │       ├── hooks/                         # useChat / useSSE / useHistory
    │       └── lib/                           # api.ts / sse-parser.ts / approval-view.ts / types.ts
    ├── mcp_server/                            # MCP Server 工具服务
    ├── skills/analytics/metric-attribution/   # 核心指标波动拆解与归因分析 Skill
    └── test/
        ├── conftest.py                        # 全局 pytest 懒加载 Fixture
        ├── unit/                              # 纯逻辑单元测试（19 项，0 外部依赖：并发双检锁 / SQL 门禁 / Schema-Map 带权选桥与 SWR / Eval 契约）
        ├── integration/                       # 真实 PG16 + Redis + Qdrant 基础设施集成测试
        └── evals/                             # 工业级 5 层解耦 AI Agent Eval 评测体系（对接 LangSmith Experiments）
            ├── dataset.jsonl                  # 30 条八桶黄金评测集
            ├── rubrics/bi_agent.yaml          # 全局 Rubric 与红线协议
            ├── models.py                      # EvalCase / TrialRecord / GradeResult / CaseResult
            ├── fixtures.py                    # 参数化故障现场注册表
            ├── runner.py                      # ComponentRunner & AgentE2ERunner
            ├── graders.py                     # 7 类算法评委 + LLMJudgeGrader
            ├── run_eval.py                    # CLI 评测总入口、LangSmith 同步、快照落盘与 --compare 对比
            └── results/                       # 实验快照 JSON 归档目录
```

---

## 快速开始

### 1. 安装依赖与配置环境变量
推荐使用 Python 3.11+，复制 `.env.example` 为 `.env` 并按需填写：

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
```

（若使用外部 PostgreSQL 16 数仓，可执行 `src/agent/clients/init_warehouse.sql` 初始化 18 张业务表；未启动外部 PG / Redis / Qdrant / Docker 时均可自动降级本地运行。）

### 2. 启动 FastAPI 后端服务（8000 端口）
```powershell
.\.venv\Scripts\python.exe -m uvicorn src.api_view.web_main:app --host 0.0.0.0 --port 8000 --reload
```
服务启动时，`lifespan` 会自动完成 **Schema-Map 第一阶段预热（含 Qdrant 向量同步）**、**SWR 后台定时刷新协程启动**、**DuckDB 零拷贝挂载 PG** 与 **沙箱预热池初始化**。

### 3. 启动 Next.js BI 前端工作台（3000 端口）
```powershell
cd src/frontend
npm install
npm run dev
```
浏览器打开 `http://localhost:3000` 即可使用（本地开发自动直连后端 SSE 端口保证实时流式刷新，其余 API 自动代理至 `http://localhost:8000`）。

### 4. 运行测试与 AI Agent 评测

```powershell
# 1. 运行全量纯逻辑单元测试（0 外部依赖）
.\.venv\Scripts\pytest src/test/unit -v

# 2. 运行真实数据库与向量库集成测试（需启动 PG / Redis / Qdrant）
.\.venv\Scripts\pytest src/test/integration -v

# 3. 运行组件级 AI Eval 快测与消融对比（0 LLM 费用，自动同步 LangSmith Experiments）
.\.venv\Scripts\python.exe src/test/evals/run_eval.py --name baseline_damping_085 --damping 0.85
.\.venv\Scripts\python.exe src/test/evals/run_eval.py --name v2_weighted_bridge
.\.venv\Scripts\python.exe src/test/evals/run_eval.py --compare src/test/evals/results/baseline_damping_085.json src/test/evals/results/v2_weighted_bridge.json

# 4. 运行端到端真实 Agent + SQL EX + LLM-as-a-Judge 评测（需在 .env 配置 LLM_API_KEY）
.\.venv\Scripts\python.exe src/test/evals/run_eval.py --e2e --cases eval_001,eval_011,eval_017 --name e2e_smoke
```

### 5. 核心 HTTP 接口
* `POST /api/chat/stream`：SSE 流式对话接口（支持纯文本与 `images` 多模态输入，返回 `text/event-stream`）
* `POST /api/chat/{thread_id}/resume`：HITL 人工审批中断恢复接口
* `GET /api/chat/{thread_id}/state`：查询会话当前是否处于审批中断状态
* `GET /api/chat/{thread_id}/history`：拉取会话展示历史消息（含图表与质检结果）
* `GET /api/schema/overview`：获取当前数仓 18 张业务表、字段及血缘边概览
* `GET /api/download/{filename}`：下载沙箱生成的分析报告或数据产物
