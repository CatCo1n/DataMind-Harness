"""
DataMind-Harness FastAPI 应用入口
CORS 配置、路由注册、沙箱预热池维护与生命周期管理
"""
import sys
import os
import asyncio
from pathlib import Path
from contextlib import asynccontextmanager, suppress

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from .api.chat import router as chat_router
from .api.history import router as history_router
from .api.memories import router as memories_router
from .web_config import close_mongo_client
from ..agent.log_utils import web_logger
from ..agent.backends.sandbox_manager import sandbox_manager
from ..agent.clients.duckdb_client import duckdb_client
from ..agent.clients.schema_map import schema_map_engine
from ..agent.config import (
    SANDBOX_MAINTENANCE_INTERVAL_SECONDS,
    SCHEMA_MAP_REFRESH_INTERVAL_SECONDS,
)


async def _sandbox_maintenance(stop_event: asyncio.Event) -> None:
    """后台补齐预热池、回收空闲容器。"""
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(sandbox_manager.cleanup_idle_sandboxes)
            await asyncio.to_thread(sandbox_manager.ensure_warm_pool)
        except Exception as exc:
            web_logger.warning(f"Sandbox maintenance iteration failed: {exc}")

        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=SANDBOX_MAINTENANCE_INTERVAL_SECONDS
            )
        except TimeoutError:
            pass


async def _schema_map_swr_refresh(stop_event: asyncio.Event) -> None:
    """SWR 后台定时刷新：每隔固定周期拉取 PG 元数据算 MD5，有变才覆盖 Redis 并触发对账。"""
    interval = max(10, int(SCHEMA_MAP_REFRESH_INTERVAL_SECONDS))
    while not stop_event.is_set():
        # 启动阶段已做过一次预热，先等待一个周期再巡检
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except TimeoutError:
            pass

        try:
            changed = await asyncio.to_thread(schema_map_engine.refresh_schema_if_changed)
            if changed:
                web_logger.info("Schema-Map SWR background refresh applied schema changes.")
        except Exception as exc:
            web_logger.warning(f"Schema-Map SWR background refresh failed: {exc}")


async def _startup_warmup() -> None:
    """后台非阻塞启动预热：不卡住 Uvicorn 监听 8000 端口。"""
    try:
        schema = await asyncio.to_thread(schema_map_engine.load_schema)
        web_logger.info(
            f"Schema-Map Phase 1 warmed up: {len(schema)} tables, "
            f"{len(schema_map_engine._relationships)} lineage relationships."
        )
    except Exception as exc:
        web_logger.warning(f"Schema-Map startup warmup skipped due to error: {exc}")

    try:
        pg_attached = await asyncio.to_thread(duckdb_client.attach_postgres)
        web_logger.info(f"DuckDB OLAP ready (pg_attached={pg_attached})")
    except Exception as exc:
        web_logger.warning(f"DuckDB PostgreSQL attach skipped: {exc}")

    try:
        await asyncio.to_thread(sandbox_manager.ensure_warm_pool)
    except Exception as exc:
        web_logger.warning(f"Sandbox warm pool warmup skipped: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    web_logger.info("Starting DataMind-Harness Web Server...")
    stop_event = asyncio.Event()
    warmup_task = asyncio.create_task(_startup_warmup(), name="startup-warmup")
    maintenance_task = asyncio.create_task(
        _sandbox_maintenance(stop_event), name="sandbox-maintenance"
    )
    schema_refresh_task = asyncio.create_task(
        _schema_map_swr_refresh(stop_event), name="schema-map-swr-refresh"
    )
    try:
        yield
    finally:
        web_logger.info("Shutting down DataMind-Harness Web Server...")
        stop_event.set()
        for task in (warmup_task, maintenance_task, schema_refresh_task):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await close_mongo_client()
        from ..agent.observability import shutdown
        await shutdown()


app = FastAPI(
    title="DataMind-Harness 智能 BI 与数据科学 Agent",
    description="基于 Harness Engineering 控制流治理架构的自愈型智能 BI、NL2SQL 与生成式可视化 API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_router)
app.include_router(history_router)
app.include_router(memories_router)

DOWNLOAD_DIR = Path(__file__).resolve().parent.parent / "download"
DOWNLOAD_DIR.mkdir(exist_ok=True)


@app.get("/api/download/{filename}")
async def download_file(filename: str):
    """提供沙箱生成文件（图表、导出数据、分析报告）的 HTTP 下载"""
    file_path = DOWNLOAD_DIR / filename
    if not file_path.exists() or not file_path.is_file():
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail=f"文件不存在: {filename}")
    return FileResponse(
        path=str(file_path),
        filename=filename,
        media_type="application/octet-stream",
    )


@app.get("/api/schema/overview")
async def get_schema_overview():
    """返回当前数仓表清单、字段数、中文描述与血缘边统计，供前端数仓血缘抽屉展示"""
    schema = await asyncio.to_thread(schema_map_engine.load_schema)
    profiles = schema_map_engine._table_profiles or {}
    tables = []
    for table_name in sorted(schema.keys()):
        meta = schema[table_name] or {}
        prof = profiles.get(table_name) or {}
        cols = meta.get("columns", []) or []
        tables.append({
            "name": table_name,
            "description": prof.get("business_description") or meta.get("description") or "",
            "column_count": len(cols),
            "columns": [c.get("name", "") for c in cols[:12]],
            "synonyms": (prof.get("synonyms") or [])[:6],
        })
    edges = [
        {
            "left_table": rel.get("left_table", ""),
            "left_col": rel.get("left_col", ""),
            "right_table": rel.get("right_table", ""),
            "right_col": rel.get("right_col", ""),
            "source": rel.get("source", "physical_fk"),
            "verified_count": rel.get("verified_count", 1),
        }
        for rel in (schema_map_engine._relationships or {}).values()
    ]
    return {
        "table_count": len(tables),
        "edge_count": len(edges),
        "tables": tables,
        "edges": edges,
    }


@app.get("/")
async def root():
    return {"message": "DataMind-Harness 智能 BI 与数据科学 Agent API", "version": "1.0.0"}


@app.get("/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
