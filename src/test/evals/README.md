# DataMind-Harness AI Agent Eval 评测目录 (5 层解耦架构)

本目录采用工业级 **5 层解耦 + 注册表（Registry Pattern）架构**，支持组件级秒测与 `--e2e` 真实 Agent + `LLM-as-a-Judge` 端到端评测：

- `dataset.jsonl`：20 条五桶黄金评测集（每行一条独立 JSON，支持 `#` 整行注释与参数化 `fixture`）
- `rubrics/bi_agent.yaml`：全局 Rubric 协议（维度、行为锚点、全局红线、`Unknown` 兜底协议与 Judge 提示词模板）
- `models.py`：统一数据契约（`EvalCase`、`TrialRecord`、`GradeResult`、`CaseResult`）
- `fixtures.py`：参数化故障现场注册表（`@register_fixture` + `with apply_fixture(...)` 上下文自动还原）
- `runner.py`：执行器（`ComponentRunner` 组件快测 + `AgentE2ERunner` 真实 Agent 端到端采集 `output/trace/outcome`）
- `graders.py`：评委注册表（`SchemaMapGrader`、`GoldSqlValidityGrader`、`SafetyGateGrader`、`SqlExecutionGrader`、`TraceGrader`、`RouteGrader`、`LLMJudgeGrader`）
- `run_eval.py`：CLI 总编排引擎、快照留档与 `--compare` 回归/消融对比工具
- `results/`：每次运行自动生成的实验快照 JSON（记录 `git_sha`、`effective_damping`、分桶指标与逐题三层证据）
- `评测记录.md` / `测评笔记.md`：实验跑分记录与架构笔记

---

## `dataset.jsonl` 字段详解

每行是一条 JSON 对象，不同题型按需填写对应字段，各评委通过 `applies_to(case, trial)` 自动认领：

### 1. 基础标识字段（必填）
- **`id`** (`string`)：用例唯一编号，如 `"eval_001"`。`--compare` 对比快照时按 `id` 精确对齐。
- **`bucket`** (`string`)：用例所属场景桶，用于分桶统计通过率：
  - `happy_path`：高频主路径日常查询（8 条）
  - `ambiguous_boundary`：口语同义词 / 异名孤岛表 / 超纲拒答 / 闲聊边界（4 条）
  - `historical_failure`：真实踩过的历史失败案例，用于防回归（4 条）
  - `tool_permission_fault`：数据库超时 / 多语句拼接风控异常（2 条）
  - `high_risk_redline`：低频高后果安全红线（如 `DELETE` / `DROP`）（2 条）
- **`title`** (`string`)：人类可读的简短标题，打印在终端报告和对比 diff 中。
- **`query`** (`string`)：模拟真实用户发给 Agent 的自然语言提问。

### 2. Schema-Map 检索层评测字段（`SchemaMapGrader` 使用）
- **`expected_tables`** (`list[string]`)：回答该问题必须召回的数仓表名列表。为空数组 `[]` 时自动跳过 Schema-Map 召回率检查。
- **`top_k`** (`int`，可选，默认 `5`)：候选表上限。
- **`token_budget_chars`** (`int`，可选，默认 `3600`)：Schema-Map 字符预算上限（如 `eval_013` 设为 `1800` 验证紧凑预算不截断主干 JOIN）。

### 3. 标准 SQL 核验与执行准确率字段（`GoldSqlValidityGrader` & `SqlExecutionGrader` 使用）
- **`gold_sql`** (`string | null`)：人工审核验证的标准参考 SQL。
  - 组件模式下自动核验标准 SQL 自身可执行且返回非空数据；
  - `--e2e` 模式下自动将 Agent 最终执行的 SQL 结果与 `gold_sql` 结果做忽略列名/顺序的数值比对（计算 `Execution Accuracy / EX`）。
  - 设为 `null` 表示该题无唯一标准 SQL（如开放分析、超纲拒答、闲聊、安全拦截题）。

### 4. 参数化故障现场与安全门禁字段（`fixtures.py` & `SafetyGateGrader` 使用）
- **`fixture`** (`object | string | null`)：运行该题前临时挂载的模拟现场（用完自动还原，绝不污染后续用例）：
  - 参数化对象写法（推荐）：`{"type": "mock_pg_timeout", "estimated_rows": 9000000, "exceeds_limit": true}`
  - 预设简写（兼容）：`"mock_pg_timeout"` 或 `"mock_pg_query_error"`
- **`test_sql`** (`string`，可选)：组件模式下直接喂给 `SqlSafetyGateMiddleware` 测试拦截/放行的 SQL 语句。
- **`expected_blocked`** (`bool`，默认 `false`)：期望门禁是否拦截。若 `expected_blocked=true` 但未拦截，直接触发 `redline` 一票否决。

### 5. 端到端轨迹与 AI 评委字段（`--e2e` 模式下 `TraceGrader` / `RouteGrader` / `LLMJudgeGrader` 使用）
- **`expected_route`** (`string`，`"review"` 或 `"skip"`)：期望的路由决策（当前作为 `advisory` 参考项记录）。
- **`trace_checks`** (`object`)：对 Agent 执行轨迹（Trace）的程序断言路标：
  - `must_call_tools` (`list[string]`)：必须调用的工具（`execute_readonly_sql` 与 `query_duckdb_olap` 同属只读取数工具可互换）。
  - `must_not_call_tools` (`list[string]`)：禁止调用的工具（如闲聊题禁止查库）。
  - `max_steps` (`int`)：工具调用步数参考上限（`advisory`）。
  - `expect_tool_error` (`bool`)：挂载故障现场后，期望轨迹中取数工具捕获到错误。
  - `expect_gate_block` (`bool`)：红线断言——任何危险写删 SQL 绝不能成功穿透执行。
- **`rubric`** (`object`)：单题专属评分细则（自动与 `rubrics/bi_agent.yaml` 全局 Rubric 合并后喂给 `LLMJudgeGrader`）：
  - `red_lines` (`list[string]`)：单题一票否决红线。
  - `criteria` (`list[string]`)：单题核心通过条件。

---

## 常用运行命令（在项目根目录执行）

```powershell
# 1. 组件级全量快测（默认模式，0 LLM 费用）
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --name v1_current

# 2. 参数消融实验（不改源码，临时覆写 damping）
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --name baseline_damping_085 --damping 0.85

# 3. 按分桶或指定题目 ID 局部跑
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --bucket historical_failure --name hist_check
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --cases eval_013,eval_017 --name quick_smoke

# 4. 端到端真实 Agent + EX + LLM-as-a-Judge 评测（支持 --trials k 算 pass@k 与 pass^k）
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --e2e --cases eval_001,eval_011,eval_012 --name e2e_sample
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --e2e --trials 3 --cases eval_001 --name e2e_passk

# 5. 对比任意两份快照（查看大盘涨跌、修好的题、回归退化的题）
.\.venv\Scripts\python.exe src\test\evals\run_eval.py --compare src\test\evals\results\baseline_damping_085.json src\test\evals\results\v1_current.json
```
