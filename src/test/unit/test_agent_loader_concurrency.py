"""AgentLoader 异步并发与双检锁安全单元测试"""
from __future__ import annotations

import asyncio
import threading
import time
import pytest


@pytest.mark.concurrency
@pytest.mark.unit
class TestAgentLoaderConcurrency:
    def test_same_user_concurrent_get_session_builds_once(
        self, isolated_agent_loader, monkeypatch
    ):
        """同一 user_id 200 并发雪崩请求 get_session：无死锁，且底层构建只执行 1 次"""
        build_count = 0
        count_lock = threading.Lock()

        async def fake_ensure_resources():
            return None

        def fake_build_agent(user_id: str, username: str):
            # 声明变量来自外层函数
            nonlocal build_count
            time.sleep(0.05)  # 模拟耗时的 Docker/Agent 构建
            with count_lock:
                build_count += 1
            return f"fake-agent-{user_id}"
        # 专门用来在测试期间安全、临时地修改代码中的函数、属性、字典、环境变量或系统路径，并在测试结束后自动还原，不会污染其他测试。
        # monkeypatch.setattr(目标对象, "要替换的属性或方法名", 假函数)
        monkeypatch.setattr(isolated_agent_loader, "_ensure_resources", fake_ensure_resources)
        monkeypatch.setattr(isolated_agent_loader, "_build_agent_for_user", fake_build_agent)

        async def run():
            # 200 个同用户并发协程同时抢锁，外层加 5 秒超时防死锁卡死
            return await asyncio.wait_for(
                asyncio.gather(
                    *(isolated_agent_loader.get_session("user_a", "张三") for _ in range(200))
                ),
                timeout=5.0,
            )

        sessions = asyncio.run(run())
        # 如果已经创建session,会把session返回
        assert len(sessions) == 200
        assert all(s is sessions[0] for s in sessions)
        assert build_count == 1

    def test_different_users_get_isolated_sessions(
        self, isolated_agent_loader, monkeypatch
    ):
        """100 个不同用户 × 每人 5 并发 = 500 混合并发：无死锁、每人仅构建 1 次、Session 与 run_lock 严格隔离"""
        num_users = 100
        per_user_concurrency = 5
        build_counts: dict[str, int] = {}
        count_lock = threading.Lock()

        async def fake_ensure_resources():
            return None

        def fake_build_agent(user_id: str, username: str):
            time.sleep(0.01)  # 模拟构建耗时，制造跨用户与同用户并发交错
            with count_lock:
                build_counts[user_id] = build_counts.get(user_id, 0) + 1
            return f"fake-agent-{user_id}"

        monkeypatch.setattr(isolated_agent_loader, "_ensure_resources", fake_ensure_resources)
        monkeypatch.setattr(isolated_agent_loader, "_build_agent_for_user", fake_build_agent)

        async def run():
            tasks = [
                isolated_agent_loader.get_session(f"user_{u}", f"用户{u}")
                for _ in range(per_user_concurrency)
                for u in range(num_users)
            ]
            return await asyncio.wait_for(asyncio.gather(*tasks), timeout=10.0)

        sessions = asyncio.run(run())
        assert len(sessions) == num_users * per_user_concurrency

        # 1. 每个用户都恰好只构建了 1 次（总计 100 次）
        assert len(build_counts) == num_users
        assert all(cnt == 1 for cnt in build_counts.values())

        # 2. 同用户的 5 次并发拿到同一个对象；不同用户的 Session 和 run_lock 互不相同
        by_user: dict[str, list] = {}
        for s in sessions:
            by_user.setdefault(s.user_id, []).append(s)

        assert len(by_user) == num_users
        unique_sessions = set()
        unique_locks = set()
        for uid, user_sessions in by_user.items():
            assert len(user_sessions) == per_user_concurrency
            assert all(s is user_sessions[0] for s in user_sessions)
            assert user_sessions[0].agent == f"fake-agent-{uid}"
            unique_sessions.add(id(user_sessions[0]))
            unique_locks.add(id(user_sessions[0].run_lock))

        assert len(unique_sessions) == num_users
        assert len(unique_locks) == num_users




