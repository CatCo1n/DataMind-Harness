"""三层记忆白盒管理 API（语义记忆 / 程序记忆 / 情节记忆 CRUD + 软失效）。"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..agent_loader import agent_loader
from ...agent.memory.config import DEFAULT_MEMORY_CONFIG
from ...agent.memory.extractor import extract_preferences
from ...agent.memory.keeper import MemoryKeeper, STABLE_PREFERENCE_KEYS
from ...agent.memory.types import EPISODIC, PROCEDURAL, SEMANTIC, MemoryItem
from ...agent.tools.memory_tools import _contains_memory_injection

router = APIRouter(prefix="/api/memories", tags=["memories"])


class MemoryCreateRequest(BaseModel):
    user_id: str = Field(default="default_user")
    memory_type: Literal["semantic", "procedural"] = Field(default="semantic")
    content: str = Field(..., min_length=1, max_length=1000)
    trigger: str = Field(default="", max_length=120)


class MemoryUpdateRequest(BaseModel):
    user_id: str = Field(default="default_user")
    content: str = Field(..., min_length=1, max_length=1000)
    trigger: str = Field(default="", max_length=120)


def _serialize_item(item: MemoryItem, now: datetime) -> dict:
    return {
        "id": item.id,
        "type": item.type,
        "key": item.key,
        "content": item.content,
        "summary": item.summary,
        "tier": item.tier(DEFAULT_MEMORY_CONFIG.warm_episode_days, now),
        "confidence": item.confidence,
        "access_count": item.access_count,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "is_stable_preference": item.type == SEMANTIC and item.key in STABLE_PREFERENCE_KEYS,
    }


async def _get_keeper(user_id: str) -> MemoryKeeper:
    await agent_loader._ensure_resources()
    store = agent_loader._store
    if store is None:
        raise HTTPException(status_code=503, detail="持久化记忆 Store 未就绪")
    return MemoryKeeper(store, user_id or "default_user", DEFAULT_MEMORY_CONFIG)


@router.get("")
async def list_memories(user_id: str = Query(default="default_user")):
    """列出当前用户的有效三类记忆（语义 / 程序 / 情节）。"""
    keeper = await _get_keeper(user_id)

    def _load() -> dict:
        now = datetime.now()
        grouped = {}
        for mtype in (SEMANTIC, PROCEDURAL, EPISODIC):
            items = [i for i in keeper.list_items(mtype) if i.is_valid(now)]
            items.sort(key=lambda i: (i.updated_at or i.created_at), reverse=True)
            grouped[mtype] = [_serialize_item(i, now) for i in items]
        return {
            "user_id": keeper.user_id,
            "semantic": grouped[SEMANTIC],
            "procedural": grouped[PROCEDURAL],
            "episodic": grouped[EPISODIC],
        }

    return await asyncio.to_thread(_load)


@router.post("")
async def create_memory(req: MemoryCreateRequest):
    """手动添加语义记忆或程序记忆（自动防投毒 + 固定偏好收口 + Mem0 冲突消解）。"""
    content = req.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="记忆内容不能为空")
    if _contains_memory_injection(content):
        raise HTTPException(
            status_code=400,
            detail="安全拦截：禁止写入试图绕过审批、门禁或系统指令的内容",
        )

    keeper = await _get_keeper(req.user_id)

    def _create() -> dict:
        if req.memory_type == PROCEDURAL:
            trigger = req.trigger.strip()
            item = keeper.upsert_procedural(
                key=trigger or content[:40],
                content=content,
                summary=trigger or content[:120],
                confidence=0.95,
                source={"via": "ui_manual"},
            )
            if item is None:
                raise HTTPException(status_code=500, detail="程序记忆写入失败")
            return {"action": "ADD", "item": _serialize_item(item, datetime.now())}

        # 语义记忆：先检查是否命中 4 大固定偏好，收口到标准 key 避免与正则管线重复
        extracted = extract_preferences(
            [SimpleNamespace(role="user", content=content)],
            DEFAULT_MEMORY_CONFIG,
        )
        stable_updates = {
            k: extracted[k] for k in STABLE_PREFERENCE_KEYS if k in extracted
        }
        if stable_updates:
            keeper.merge_preferences(stable_updates, source={"via": "ui_manual"})
            first_key = next(iter(stable_updates))
            saved = keeper.active_semantic(first_key)
            return {
                "action": "UPDATE",
                "item": _serialize_item(saved, datetime.now()) if saved else None,
            }

        item, action = keeper.resolve_and_upsert_semantic(
            content=content,
            confidence=0.95,
            evidence="用户在记忆管理面板手动添加",
            source={"via": "ui_manual"},
        )
        if item is None:
            raise HTTPException(status_code=500, detail="语义记忆写入失败")
        return {"action": action, "item": _serialize_item(item, datetime.now())}

    return await asyncio.to_thread(_create)


@router.put("/{memory_type}/{item_id}")
async def update_memory(
    memory_type: Literal["semantic", "procedural"],
    item_id: str,
    req: MemoryUpdateRequest,
):
    """编辑已有语义记忆（双时态软失效旧版并创建新版）或程序记忆。"""
    content = req.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="记忆内容不能为空")
    if _contains_memory_injection(content):
        raise HTTPException(
            status_code=400,
            detail="安全拦截：禁止写入试图绕过审批、门禁或系统指令的内容",
        )

    keeper = await _get_keeper(req.user_id)

    def _update() -> dict:
        existing = keeper.get(memory_type, item_id)
        if existing is None or existing.is_invalidated():
            raise HTTPException(status_code=404, detail="目标记忆不存在或已失效")

        if memory_type == SEMANTIC:
            if existing.key in STABLE_PREFERENCE_KEYS:
                keeper.merge_preferences(
                    {existing.key: content}, source={"via": "ui_edit"}
                )
                updated = keeper.active_semantic(existing.key)
            else:
                updated = keeper.upsert_semantic(
                    existing.key or content[:40],
                    content,
                    confidence=0.95,
                    evidence="用户在记忆管理面板手动编辑",
                    source={"via": "ui_edit"},
                )
            if updated is None:
                raise HTTPException(status_code=500, detail="更新语义记忆失败")
            return {"item": _serialize_item(updated, datetime.now())}

        # procedural 直接原地更新触发场景与操作步骤
        trigger = req.trigger.strip()
        existing.content = content
        if trigger:
            existing.key = trigger
            existing.summary = trigger
        else:
            existing.summary = existing.summary or content[:120]
        saved = keeper.put(existing)
        if saved is None:
            raise HTTPException(status_code=500, detail="更新程序记忆失败")
        return {"item": _serialize_item(saved, datetime.now())}

    return await asyncio.to_thread(_update)


@router.delete("/{memory_type}/{item_id}")
async def delete_memory(
    memory_type: Literal["semantic", "procedural", "episodic"],
    item_id: str,
    user_id: str = Query(default="default_user"),
):
    """软失效一条记忆（打上 invalidated_at，不再进入 WARM 提示词与常规检索）。"""
    keeper = await _get_keeper(user_id)

    def _delete() -> dict:
        invalidated = keeper.invalidate_by_id(
            memory_type, item_id, by="user_ui_delete"
        )
        if invalidated is None:
            raise HTTPException(status_code=404, detail="目标记忆不存在或已失效")

        # 若删除的是固定偏好，同步清理旧扁平偏好字典，防止下次 merge 残留
        if memory_type == SEMANTIC and invalidated.key in STABLE_PREFERENCE_KEYS:
            prefs = keeper.load_preferences()
            if invalidated.key in prefs:
                prefs.pop(invalidated.key, None)
                keeper.save_preferences(prefs)

        return {"status": "ok", "id": invalidated.id, "type": memory_type}

    return await asyncio.to_thread(_delete)
