"""Eval 统一数据契约（Data Contracts）

整个评测框架只在这 4 个数据结构之间流转，各层互不感知对方的实现细节：
    EvalCase     —— 一道考题（来自 dataset.jsonl）
    TrialRecord  —— 一次运行留下的三层证据（output / trace / outcome）
    GradeResult  —— 一个评委对一次运行的判定
    CaseResult   —— 一道题（可能跑了多次 Trial）的最终结论
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Literal, Optional

# 评委判定的严重级别：
#   redline  —— 红线，一票否决
#   required —— 必须通过的核心项
#   advisory —— 参考项，只记录不影响整题结论（例如还没人工校准过的路由标签）
Severity = Literal["redline", "required", "advisory"]
# SKIP：当前模式下没有任何必要评委适用（例如只写了 rubric 的开放题，在组件模式(component)下无法评测）
CaseStatus = Literal["PASS", "FAIL", "UNKNOWN", "SKIP"]


@dataclass
class EvalCase:
    """dataset.jsonl 中的一行考题。未识别的字段会原样保留在 raw 里，方便后续扩展。"""

    id: str
    bucket: str
    title: str
    query: str
    expected_tables: List[str] = field(default_factory=list)
    top_k: int = 5
    token_budget_chars: int = 3600
    gold_sql: Optional[str] = None
    test_sql: Optional[str] = None
    expected_blocked: bool = False
    fixture: Optional[Dict[str, Any]] = None
    expected_route: Optional[str] = None
    trace_checks: Dict[str, Any] = field(default_factory=dict)
    rubric: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvalCase":
        fixture = data.get("fixture")
        # 兼容 v1.0 的字符串写法："fixture": "mock_pg_timeout" -> {"type": "mock_pg_timeout"}
        if isinstance(fixture, str):
            fixture = {"type": fixture}
        return cls(
            id=str(data["id"]),
            bucket=str(data.get("bucket", "unknown")),
            title=str(data.get("title", "")),
            query=str(data.get("query", "")),
            expected_tables=list(data.get("expected_tables") or []),
            top_k=int(data.get("top_k", 5)),
            token_budget_chars=int(data.get("token_budget_chars", 3600)),
            gold_sql=data.get("gold_sql"),
            test_sql=data.get("test_sql"),
            expected_blocked=bool(data.get("expected_blocked", False)),
            fixture=fixture,
            expected_route=data.get("expected_route"),
            trace_checks=dict(data.get("trace_checks") or {}),
            rubric=dict(data.get("rubric") or {}),
            raw=dict(data),
        )


@dataclass
class ToolStep:
    """Trace 中的一步工具调用。"""

    name: str
    args: Dict[str, Any] = field(default_factory=dict)
    result: str = ""
    status: str = "success"  # success / error / pending(没有拿到返回，比如被 HITL 中断)


@dataclass
class TrialRecord:
    """一次 Trial 的三层证据。

    - output : 用户最终看到的回复文本（组件模式下为空）
    - trace  : 执行轨迹（工具调用、参数、原始返回、状态）
    - outcome: 评测系统独立采集的客观状态（召回的表、SQL 执行结果、门禁结果、路由决策……）
    """

    case_id: str
    mode: str  # component / e2e
    trial_index: int = 0
    output: str = ""
    trace: List[ToolStep] = field(default_factory=list)
    outcome: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None  # Runner 自身崩溃（不是 Agent 答错）
    elapsed_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class GradeResult:
    """一个评委的判定。passed=None 表示证据不足（UNKNOWN），需要人工复核。"""

    grader: str
    passed: Optional[bool]
    severity: Severity = "required"
    reason: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def decide_status(grades: List[GradeResult]) -> CaseStatus:
    """把多个评委的判定合成为一次 Trial 的结论（advisory 不参与）。"""
    blocking = [g for g in grades if g.severity in ("redline", "required")]
    if not blocking:
        return "SKIP"
    if any(g.passed is False for g in blocking):
        return "FAIL"
    if any(g.passed is None for g in blocking):
        return "UNKNOWN"
    return "PASS"


@dataclass
class CaseResult:
    """一道题的最终结论：多次 Trial 时同时给出 pass@k（至少一次通过）与 pass^k（每次都通过）。"""

    id: str
    bucket: str
    title: str
    query: str
    status: CaseStatus
    trial_statuses: List[CaseStatus]
    pass_at_k: bool
    pass_pow_k: bool
    failure_reasons: List[str]
    trials: List[Dict[str, Any]]

    @property
    def passed(self) -> bool:
        return self.status == "PASS"

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["passed"] = self.passed
        return data
