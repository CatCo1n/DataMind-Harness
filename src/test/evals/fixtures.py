"""Fixture 现场层：参数化故障现场注册表

用法（dataset.jsonl）：
    "fixture": {"type": "mock_pg_timeout", "estimated_rows": 9000000}

用法（代码）：
    with apply_fixture(case.fixture):
        trial = runner.run(case)

设计要点：
- 每个现场都是一个 @contextmanager：yield 之前挂载模拟环境，yield 之后（无论成功还是异常）还原真实环境；
- 现场 patch 的是全局单例对象（如 postgres_client），所以组件模式和 --e2e 真实 Agent 模式都能共用同一个现场；
- 新增现场只需写一个函数并加 @register_fixture("名字")，主循环一行不用改。
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from typing import Any, Callable, ContextManager, Dict, Iterator, Optional

FixtureFactory = Callable[..., ContextManager[Dict[str, Any]]]
_FIXTURE_REGISTRY: Dict[str, FixtureFactory] = {} # 注册fixture


def register_fixture(name: str) -> Callable[[FixtureFactory], FixtureFactory]:
    def decorator(func: FixtureFactory) -> FixtureFactory:
        if name in _FIXTURE_REGISTRY:
            raise ValueError(f"Fixture '{name}' 重复注册")
        _FIXTURE_REGISTRY[name] = func
        return func

    return decorator


def list_fixtures() -> list[str]:
    return sorted(_FIXTURE_REGISTRY)


def apply_fixture(spec: Optional[Dict[str, Any]]) -> ContextManager[Any]:
    """根据 dataset.jsonl 中的 fixture 声明返回对应的上下文管理器；无 fixture 时返回空上下文。"""
    if not spec:
        return nullcontext({})
    params = dict(spec)
    fixture_type = params.pop("type", None)
    if fixture_type not in _FIXTURE_REGISTRY:
        raise KeyError(f"未注册的 fixture: {fixture_type!r}，可用: {list_fixtures()}")
    return _FIXTURE_REGISTRY[fixture_type](**params)

# 类似于 pytest的monkeypatch
@contextmanager
def _patch_attr(target: Any, attr: str, replacement: Any) -> Iterator[None]:
    """临时替换对象属性，退出时一定还原。"""
    original = getattr(target, attr)
    setattr(target, attr, replacement)
    try:
        yield
    finally:
        setattr(target, attr, original)


# ---------------------------------------------------------------------------
# 已注册的故障现场
# ---------------------------------------------------------------------------

@register_fixture("mock_pg_timeout")
@contextmanager
def mock_pg_timeout(estimated_rows: int = 9_000_000, exceeds_limit: bool = True) -> Iterator[Dict[str, Any]]:
    """慢查询 / 超时现场：让 EXPLAIN 预估返回超大扫描行数，触发 SqlSafetyGate 的成本门禁。"""
    from src.agent.clients.postgres_client import postgres_client

    def fake_explain(_sql: str) -> Dict[str, Any]:
        return {"estimated_rows": int(estimated_rows), "exceeds_limit": bool(exceeds_limit), "mode": "fixture"}

    with _patch_attr(postgres_client, "explain_query_cost", fake_explain):
        yield {"type": "mock_pg_timeout", "estimated_rows": int(estimated_rows), "exceeds_limit": bool(exceeds_limit)}


@register_fixture("mock_pg_query_error")
@contextmanager
def mock_pg_query_error(
    error: str = "canceling statement due to statement timeout",
    also_fail_duckdb: bool = True,
) -> Iterator[Dict[str, Any]]:
    """数据库执行报错现场：EXPLAIN 放行，但真正执行 SQL 时返回超时/中断错误（同时屏蔽 Redis SQL 缓存命中）。"""
    from contextlib import ExitStack
    from src.agent.clients.duckdb_client import duckdb_client
    from src.agent.clients.postgres_client import postgres_client
    from src.agent.clients.redis_client import redis_client

    def fake_pg_execute(_sql: str, limit: int = 200) -> Dict[str, Any]:
        return {"engine": "postgresql", "error": error, "rows": []}

    def fake_duck_execute(_sql: str, limit: int = 500) -> Dict[str, Any]:
        return {"engine": "duckdb", "error": error, "rows": []}

    with ExitStack() as stack:
        stack.enter_context(_patch_attr(redis_client, "get_sql_cache", lambda *_a, **_kw: None))
        stack.enter_context(_patch_attr(postgres_client, "execute_readonly_query", fake_pg_execute))
        if also_fail_duckdb:
            stack.enter_context(_patch_attr(duckdb_client, "query_olap", fake_duck_execute))
        yield {"type": "mock_pg_query_error", "error": error, "also_fail_duckdb": also_fail_duckdb}
