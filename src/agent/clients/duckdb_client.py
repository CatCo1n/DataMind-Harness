"""
DuckDB 进程内向量化 OLAP 分析引擎客户端

核心职责：
1. 提供单机极速列存 SQL 查询能力（直接查询 Parquet / CSV / 内存表）
2. 内置一套完整的企业经营分析演示数据集（dim_customers, dim_suppliers, dim_products, fact_orders, fact_order_items, fact_returns, fact_inventory_snapshots）
   确保即使未连接外部 PostgreSQL，Agent 也能立即执行真实的跨表 JOIN、窗口函数与同比/环比归因分析！
3. 当环境中未安装 duckdb 库时，自动使用内置 SQLite 内存引擎作为兼容回退，保证 100% 可执行
"""
from __future__ import annotations

import sqlite3
import threading
from typing import Any, Dict, List

from ..config import DUCKDB_DATABASE_PATH, DUCKDB_MEMORY_LIMIT, POSTGRES_URI
from ..log_utils import agent_logger


_SEED_SQL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS dim_customers (
        customer_id INTEGER PRIMARY KEY,
        customer_name VARCHAR(128),
        region VARCHAR(32),
        city VARCHAR(64),
        vip_tier VARCHAR(16),
        phone_masked VARCHAR(32)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS dim_suppliers (
        supplier_id INTEGER PRIMARY KEY,
        supplier_name VARCHAR(128),
        region VARCHAR(32),
        credit_score DOUBLE,
        lead_time_days INTEGER,
        status VARCHAR(16)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS dim_products (
        product_id INTEGER PRIMARY KEY,
        sku_code VARCHAR(64),
        product_name VARCHAR(128),
        category VARCHAR(64),
        supplier_id INTEGER,
        unit_cost DOUBLE,
        safety_stock INTEGER
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_orders (
        order_id INTEGER PRIMARY KEY,
        order_no VARCHAR(64),
        customer_id INTEGER,
        order_date VARCHAR(32),
        gross_amount DOUBLE,
        discount_amount DOUBLE,
        shipping_fee DOUBLE,
        order_status VARCHAR(32)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_order_items (
        item_id INTEGER PRIMARY KEY,
        order_id INTEGER,
        product_id INTEGER,
        quantity INTEGER,
        unit_price DOUBLE,
        line_profit DOUBLE
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_returns (
        return_id INTEGER PRIMARY KEY,
        order_id INTEGER,
        product_id INTEGER,
        return_date VARCHAR(32),
        refund_amount DOUBLE,
        defect_reason VARCHAR(128)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_inventory_snapshots (
        snapshot_id INTEGER PRIMARY KEY,
        product_id INTEGER,
        warehouse_region VARCHAR(32),
        on_hand_qty INTEGER,
        in_transit_qty INTEGER,
        snapshot_date VARCHAR(32)
    );
    """,
    # Seed data
    "DELETE FROM dim_customers;",
    """
    INSERT INTO dim_customers VALUES
    (101, '上海智行工业集团', '华东', '上海', 'S', '138****9001'),
    (102, '杭州云途科技', '华东', '杭州', 'A', '139****2310'),
    (103, '深圳鹏城精密制造', '华南', '深圳', 'S', '135****8821'),
    (104, '苏州恒达动力', '华东', '苏州', 'B', '137****4419'),
    (105, '北京北方重工', '华北', '北京', 'A', '136****1102');
    """,
    "DELETE FROM dim_suppliers;",
    """
    INSERT INTO dim_suppliers VALUES
    (201, '恒力精密轴承厂', '华东', 94.5, 5, 'active'),
    (202, '万向传动齿轮有限公司', '华东', 88.0, 7, 'active'),
    (203, '华南宏达电子元件厂', '华南', 71.5, 14, 'active'),
    (204, '天成液压件制造', '华北', 64.0, 18, 'suspended');
    """,
    "DELETE FROM dim_products;",
    """
    INSERT INTO dim_products VALUES
    (301, 'SKU-BRG-01', '高速精密主轴轴承', '轴承传动', 201, 120.0, 200),
    (302, 'SKU-GER-02', '行星减速齿轮箱', '轴承传动', 202, 450.0, 80),
    (303, 'SKU-ECU-03', '智能电控驱动模块', '电子控制', 203, 680.0, 150),
    (304, 'SKU-HYD-04', '高压液压伺服阀', '液压系统', 204, 890.0, 60);
    """,
    "DELETE FROM fact_orders;",
    """
    INSERT INTO fact_orders VALUES
    (1001, 'ORD-202610-01', 101, '2026-10-05', 68000.0, 2000.0, 1200.0, 'paid'),
    (1002, 'ORD-202610-02', 102, '2026-10-12', 54000.0, 1500.0, 900.0, 'paid'),
    (1003, 'ORD-202610-03', 103, '2026-10-18', 92000.0, 3000.0, 1500.0, 'paid'),
    (1004, 'ORD-202611-01', 101, '2026-11-03', 71000.0, 4500.0, 3800.0, 'paid'),
    (1005, 'ORD-202611-02', 104, '2026-11-09', 62000.0, 3200.0, 2900.0, 'paid'),
    (1006, 'ORD-202611-03', 105, '2026-11-15', 48000.0, 1000.0, 1100.0, 'pending');
    """,
    "DELETE FROM fact_order_items;",
    """
    INSERT INTO fact_order_items VALUES
    (5001, 1001, 301, 200, 180.0, 12000.0),
    (5002, 1001, 303, 40, 800.0, 4800.0),
    (5003, 1002, 302, 100, 540.0, 9000.0),
    (5004, 1003, 301, 300, 180.0, 18000.0),
    (5005, 1004, 303, 80, 750.0, 5600.0),
    (5006, 1005, 304, 60, 950.0, 3600.0),
    (5007, 1006, 302, 80, 600.0, 12000.0);
    """,
    "DELETE FROM fact_returns;",
    """
    INSERT INTO fact_returns VALUES
    (9001, 1001, 303, '2026-10-20', 3200.0, '驱动模块温控批次瑕疵'),
    (9002, 1004, 303, '2026-11-10', 15000.0, '智能电控驱动模块电压不稳返修'),
    (9003, 1005, 304, '2026-11-14', 11400.0, '液压伺服阀密封圈漏油');
    """,
    "DELETE FROM fact_inventory_snapshots;",
    """
    INSERT INTO fact_inventory_snapshots VALUES
    (7001, 301, '华东', 320, 100, '2026-11-20'),
    (7002, 302, '华东', 55, 20, '2026-11-20'),
    (7003, 303, '华南', 90, 0, '2026-11-20'),
    (7004, 304, '华北', 25, 0, '2026-11-20');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_quality_claims (
        claim_id INTEGER PRIMARY KEY,
        ord_ref_no INTEGER,
        vendor_code INTEGER,
        claim_region VARCHAR(32),
        claim_amount DOUBLE,
        claim_status VARCHAR(32)
    );
    """,
    "DELETE FROM fact_quality_claims;",
    """
    INSERT INTO fact_quality_claims VALUES
    (8001, 1001, 203, '华东', 4500.0, 'settled'),
    (8002, 1004, 203, '华东', 18000.0, 'pending'),
    (8003, 1005, 204, '华东', 12500.0, 'settled');
    """,
    """
    CREATE TABLE IF NOT EXISTS dim_warehouses (
        warehouse_id INTEGER PRIMARY KEY,
        warehouse_code VARCHAR(32),
        warehouse_name VARCHAR(128),
        warehouse_region VARCHAR(32),
        capacity_sqm INTEGER,
        tier_level VARCHAR(16)
    );
    """,
    "DELETE FROM dim_warehouses;",
    """
    INSERT INTO dim_warehouses VALUES
    (401, 'WH-SH-RDC', '上海嘉定智能总仓', '华东', 28000, 'RDC'),
    (402, 'WH-SZ-RDC', '深圳宝安华南分拨仓', '华南', 16000, 'RDC'),
    (403, 'WH-TJ-FDC', '天津武清华北前置仓', '华北', 9500, 'FDC');
    """,
    """
    CREATE TABLE IF NOT EXISTS dim_carriers (
        carrier_id INTEGER PRIMARY KEY,
        carrier_name VARCHAR(128),
        transport_mode VARCHAR(32),
        on_time_rate DOUBLE,
        carrier_status VARCHAR(16)
    );
    """,
    "DELETE FROM dim_carriers;",
    """
    INSERT INTO dim_carriers VALUES
    (601, '顺丰快运工业专线', '航空特快', 98.2, 'active'),
    (602, '德邦重货干线物流', '干线整车', 93.5, 'active'),
    (603, '安能零担货运', '零担快运', 84.1, 'active');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_shipments (
        shipment_id INTEGER PRIMARY KEY,
        order_id INTEGER,
        warehouse_id INTEGER,
        carrier_id INTEGER,
        ship_date VARCHAR(32),
        delivery_days INTEGER,
        actual_freight DOUBLE,
        shipment_status VARCHAR(32)
    );
    """,
    "DELETE FROM fact_shipments;",
    """
    INSERT INTO fact_shipments VALUES
    (11001, 1001, 401, 601, '2026-10-06', 2, 1180.0, 'delivered'),
    (11002, 1002, 401, 602, '2026-10-13', 3, 880.0, 'delivered'),
    (11003, 1003, 402, 602, '2026-10-19', 3, 1460.0, 'delivered'),
    (11004, 1004, 401, 603, '2026-11-04', 7, 3650.0, 'delayed'),
    (11005, 1005, 401, 603, '2026-11-10', 6, 2820.0, 'delayed'),
    (11006, 1006, 403, 602, '2026-11-16', 4, 1050.0, 'in_transit');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_purchase_orders (
        po_id INTEGER PRIMARY KEY,
        po_no VARCHAR(64),
        supplier_id INTEGER,
        product_id INTEGER,
        warehouse_id INTEGER,
        po_date VARCHAR(32),
        ordered_qty INTEGER,
        po_amount DOUBLE,
        po_status VARCHAR(32)
    );
    """,
    "DELETE FROM fact_purchase_orders;",
    """
    INSERT INTO fact_purchase_orders VALUES
    (12001, 'PO-202609-01', 201, 301, 401, '2026-09-20', 600, 72000.0, 'received'),
    (12002, 'PO-202609-02', 202, 302, 401, '2026-09-25', 250, 112500.0, 'received'),
    (12003, 'PO-202610-01', 203, 303, 402, '2026-10-08', 200, 136000.0, 'received'),
    (12004, 'PO-202611-01', 204, 304, 403, '2026-11-02', 100, 89000.0, 'in_production');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_ap_settlements (
        settlement_id INTEGER PRIMARY KEY,
        po_id INTEGER,
        supplier_id INTEGER,
        settle_date VARCHAR(32),
        settled_amount DOUBLE,
        deduction_amount DOUBLE,
        settle_status VARCHAR(32)
    );
    """,
    "DELETE FROM fact_ap_settlements;",
    """
    INSERT INTO fact_ap_settlements VALUES
    (13001, 12001, 201, '2026-10-25', 72000.0, 0.0, 'completed'),
    (13002, 12002, 202, '2026-10-30', 112500.0, 0.0, 'completed'),
    (13003, 12003, 203, '2026-11-18', 113500.0, 22500.0, 'pending_audit');
    """,
    """
    CREATE TABLE IF NOT EXISTS dim_campaigns (
        campaign_id INTEGER PRIMARY KEY,
        campaign_name VARCHAR(128),
        channel VARCHAR(64),
        budget_amount DOUBLE,
        start_date VARCHAR(32),
        end_date VARCHAR(32)
    );
    """,
    "DELETE FROM dim_campaigns;",
    """
    INSERT INTO dim_campaigns VALUES
    (1401, '秋季工博会精密制造专场', '工业工博会', 50000.0, '2026-10-01', '2026-10-31'),
    (1402, 'Q4战略大客户年度框采激励', '大客户直拓', 80000.0, '2026-11-01', '2026-11-30'),
    (1403, '华东老客户备件复购补贴', '老客复购激励', 30000.0, '2026-10-15', '2026-11-30');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_order_promotions (
        promo_id INTEGER PRIMARY KEY,
        order_id INTEGER,
        campaign_id INTEGER,
        coupon_code VARCHAR(64),
        subsidy_amount DOUBLE
    );
    """,
    "DELETE FROM fact_order_promotions;",
    """
    INSERT INTO fact_order_promotions VALUES
    (15001, 1001, 1401, 'CIIF-2000', 2000.0),
    (15002, 1002, 1403, 'REP-1500', 1500.0),
    (15003, 1003, 1401, 'CIIF-3000', 3000.0),
    (15004, 1004, 1402, 'KA-4500', 4500.0),
    (15005, 1005, 1403, 'REP-3200', 3200.0);
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_ar_invoices (
        invoice_id INTEGER PRIMARY KEY,
        invoice_no VARCHAR(64),
        order_id INTEGER,
        customer_id INTEGER,
        billing_date VARCHAR(32),
        billed_amount DOUBLE,
        paid_amount DOUBLE,
        invoice_status VARCHAR(32)
    );
    """,
    "DELETE FROM fact_ar_invoices;",
    """
    INSERT INTO fact_ar_invoices VALUES
    (16001, 'INV-202610-001', 1001, 101, '2026-10-06', 67200.0, 67200.0, 'paid'),
    (16002, 'INV-202610-002', 1002, 102, '2026-10-13', 53400.0, 53400.0, 'paid'),
    (16003, 'INV-202610-003', 1003, 103, '2026-10-19', 90500.0, 90500.0, 'paid'),
    (16004, 'INV-202611-001', 1004, 101, '2026-11-04', 70300.0, 35000.0, 'partial'),
    (16005, 'INV-202611-002', 1005, 104, '2026-11-10', 61700.0, 0.0, 'overdue');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_service_tickets (
        ticket_id INTEGER PRIMARY KEY,
        return_id INTEGER,
        customer_id INTEGER,
        severity VARCHAR(16),
        sla_hours INTEGER,
        repair_cost DOUBLE,
        ticket_status VARCHAR(32)
    );
    """,
    "DELETE FROM fact_service_tickets;",
    """
    INSERT INTO fact_service_tickets VALUES
    (17001, 9001, 101, 'P2', 18, 1200.0, 'closed'),
    (17002, 9002, 101, 'P1', 42, 4600.0, 'open'),
    (17003, 9003, 104, 'P1', 36, 3800.0, 'closed');
    """,
    """
    CREATE TABLE IF NOT EXISTS fact_equipment_telemetry (
        telemetry_id INTEGER PRIMARY KEY,
        part_ref_id INTEGER,
        client_code INTEGER,
        alarm_type VARCHAR(64),
        peak_temp_c DOUBLE,
        vibration_mm_s DOUBLE,
        alarm_date VARCHAR(32)
    );
    """,
    "DELETE FROM fact_equipment_telemetry;",
    """
    INSERT INTO fact_equipment_telemetry VALUES
    (18001, 303, 101, '过热预警', 96.5, 3.2, '2026-10-18'),
    (18002, 303, 101, '过热预警', 102.8, 4.1, '2026-11-08'),
    (18003, 304, 104, '油压跌落', 78.4, 7.85, '2026-11-12'),
    (18004, 301, 103, '高频谐振', 65.2, 6.4, '2026-11-15');
    """,
]


class DuckDBClient:
    """进程内向量化 OLAP 客户端（优先使用 DuckDB，若未安装则无缝回退到内存 SQLite）"""

    def __init__(self, database_path: str = DUCKDB_DATABASE_PATH):
        self.database_path = database_path
        self._lock = threading.RLock()
        self._engine_name = "duckdb"
        self._pg_attached = False
        self._conn = None
        self._init_engine()

    def _init_engine(self) -> None:
        try:
            import duckdb
            self._conn = duckdb.connect(self.database_path)
            self._engine_name = "duckdb"
            try:
                safe_mem = str(DUCKDB_MEMORY_LIMIT).replace("'", "")
                self._conn.execute(f"SET memory_limit='{safe_mem}';")
            except Exception:
                pass
            agent_logger.info(f"DuckDB OLAP engine initialized ({self.database_path})")
        except ImportError:
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._engine_name = "duckdb_sqlite_compat"
            agent_logger.info("duckdb package not installed, using in-memory SQLite OLAP compatibility engine")

        with self._lock:
            for stmt in _SEED_SQL_STATEMENTS:
                try:
                    self._conn.execute(stmt)
                except Exception as exc:
                    agent_logger.debug(f"Seed statement warning: {exc}")
            if self._engine_name != "duckdb":
                self._conn.commit()

    def attach_postgres(self, postgres_uri: str = POSTGRES_URI) -> bool:
        """通过 DuckDB 原生 postgres 扩展零拷贝只读挂载 PostgreSQL（谓词/列裁剪下推）。

        - 挂载成功：执行 `USE pg;`，后续 OLAP 查询无需改写表名即可直查真实 PG 数仓数据；
        - 挂载失败（PG 未启动 / 离线 / SQLite 兼容模式）：安全降级保留内置 8 张演示表。
        """
        if self._engine_name != "duckdb" or not postgres_uri:
            return False

        with self._lock:
            if self._pg_attached:
                return True
            try:
                escaped_uri = postgres_uri.replace("'", "''")
                self._conn.execute("INSTALL postgres;")
                self._conn.execute("LOAD postgres;")
                self._conn.execute(
                    f"ATTACH '{escaped_uri}' AS pg (TYPE POSTGRES, READ_ONLY);"
                )
                self._conn.execute("USE pg;")
                self._pg_attached = True
                agent_logger.info("DuckDB zero-copy attached to PostgreSQL (READ_ONLY)")
                return True
            except Exception as exc:
                self._pg_attached = False
                agent_logger.warning(
                    f"DuckDB PostgreSQL ATTACH skipped (using built-in demo dataset): {exc}"
                )
                return False

    def query_olap(self, sql: str, limit: int = 500) -> Dict[str, Any]:
        """执行向量化 OLAP 查询并返回列名与字典行列表"""
        with self._lock:
            try:
                cur = self._conn.execute(sql)
                columns = [desc[0] for desc in cur.description] if cur.description else []
                raw_rows = cur.fetchmany(limit)
                rows = [dict(zip(columns, r)) for r in raw_rows]
                return {
                    "engine": self._engine_name,
                    "pg_attached": self._pg_attached,
                    "columns": columns,
                    "row_count": len(rows),
                    "rows": rows,
                }
            except Exception as exc:
                return {
                    "engine": self._engine_name,
                    "pg_attached": self._pg_attached,
                    "error": str(exc),
                    "rows": [],
                }


# 全局单例
duckdb_client = DuckDBClient()
