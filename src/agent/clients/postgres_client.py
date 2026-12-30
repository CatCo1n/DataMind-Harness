"""
PostgreSQL 企业数仓客户端 (OLTP / 源业务库)

核心职责：
1. 从 information_schema 提取表结构、主外键血缘约束（支撑 Schema-Map PageRank 与最短 JOIN 路径计算）
2. 执行 EXPLAIN (FORMAT JSON) 成本预估（支撑 SqlSafetyGateMiddleware 拦截全表扫描慢查询）
3. 执行只读分析 SQL 与受控写回 SQL（写回必须经过 HITL 人工审批）
4. 当本地未启动 PostgreSQL 实例时，自动退化为内置的企业数仓演示元数据，确保框架开箱即跑
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from ..config import POSTGRES_URI, POSTGRES_MAX_SCAN_ROWS
from ..log_utils import agent_logger


# 内置的企业级数仓标准 Schema 元数据（当本地未启动 PostgreSQL 容器时自动兜底，支撑 Table-Rank 图谱计算）
DEFAULT_WAREHOUSE_SCHEMA: Dict[str, Dict[str, Any]] = {
    "dim_customers": {
        "description": "客户维度表（城市、区域、客户等级、注册渠道）",
        "primary_key": "customer_id",
        "columns": [
            {"name": "customer_id", "type": "BIGINT", "comment": "客户唯一主键"},
            {"name": "customer_name", "type": "VARCHAR(128)", "comment": "客户/企业名称"},
            {"name": "region", "type": "VARCHAR(32)", "comment": "所属大区（华东/华南/华北/西南）"},
            {"name": "city", "type": "VARCHAR(64)", "comment": "城市名称"},
            {"name": "vip_tier", "type": "VARCHAR(16)", "comment": "客户等级 (S/A/B/C)"},
            {"name": "phone_masked", "type": "VARCHAR(32)", "comment": "脱敏手机号 (PII敏感字段)"},
        ],
        "foreign_keys": [],
    },
    "dim_suppliers": {
        "description": "供应商维度表（评级、交期承诺、合格率）",
        "primary_key": "supplier_id",
        "columns": [
            {"name": "supplier_id", "type": "BIGINT", "comment": "供应商主键"},
            {"name": "supplier_name", "type": "VARCHAR(128)", "comment": "供应商名称"},
            {"name": "region", "type": "VARCHAR(32)", "comment": "所在区域"},
            {"name": "credit_score", "type": "NUMERIC(5,2)", "comment": "信用评分 (0-100)"},
            {"name": "lead_time_days", "type": "INT", "comment": "标准交期天数"},
            {"name": "status", "type": "VARCHAR(16)", "comment": "合作状态 (active/suspended/review_hold)"},
        ],
        "foreign_keys": [],
    },
    "dim_products": {
        "description": "商品与零部件维度表（品类、标准成本、采购价、安全库存）",
        "primary_key": "product_id",
        "columns": [
            {"name": "product_id", "type": "BIGINT", "comment": "商品/零件主键"},
            {"name": "sku_code", "type": "VARCHAR(64)", "comment": "SKU 编码"},
            {"name": "product_name", "type": "VARCHAR(128)", "comment": "商品名称"},
            {"name": "category", "type": "VARCHAR(64)", "comment": "所属品类"},
            {"name": "supplier_id", "type": "BIGINT", "comment": "主供应商ID"},
            {"name": "unit_cost", "type": "NUMERIC(12,2)", "comment": "标准单位成本"},
            {"name": "safety_stock", "type": "INT", "comment": "安全库存水位"},
        ],
        "foreign_keys": [
            {"column": "supplier_id", "ref_table": "dim_suppliers", "ref_column": "supplier_id"}
        ],
    },
    "fact_orders": {
        "description": "销售与采购主订单事实表（核心枢纽表：订单状态、总金额、运费、折扣）",
        "primary_key": "order_id",
        "columns": [
            {"name": "order_id", "type": "BIGINT", "comment": "订单唯一主键"},
            {"name": "order_no", "type": "VARCHAR(64)", "comment": "业务订单编号"},
            {"name": "customer_id", "type": "BIGINT", "comment": "关联客户ID"},
            {"name": "order_date", "type": "DATE", "comment": "下单日期"},
            {"name": "gross_amount", "type": "NUMERIC(14,2)", "comment": "订单毛销售额"},
            {"name": "discount_amount", "type": "NUMERIC(14,2)", "comment": "优惠券与折扣金额"},
            {"name": "shipping_fee", "type": "NUMERIC(12,2)", "comment": "物流运费"},
            {"name": "order_status", "type": "VARCHAR(32)", "comment": "状态 (pending/paid/shipped/review_hold)"},
        ],
        "foreign_keys": [
            {"column": "customer_id", "ref_table": "dim_customers", "ref_column": "customer_id"}
        ],
    },
    "fact_order_items": {
        "description": "订单明细行事实表（单品销量、成交单价、毛利额）",
        "primary_key": "item_id",
        "columns": [
            {"name": "item_id", "type": "BIGINT", "comment": "明细行主键"},
            {"name": "order_id", "type": "BIGINT", "comment": "关联主订单ID"},
            {"name": "product_id", "type": "BIGINT", "comment": "关联商品ID"},
            {"name": "quantity", "type": "INT", "comment": "购买数量"},
            {"name": "unit_price", "type": "NUMERIC(12,2)", "comment": "实际成交单价"},
            {"name": "line_profit", "type": "NUMERIC(14,2)", "comment": "明细毛利额"},
        ],
        "foreign_keys": [
            {"column": "order_id", "ref_table": "fact_orders", "ref_column": "order_id"},
            {"column": "product_id", "ref_table": "dim_products", "ref_column": "product_id"},
        ],
    },
    "fact_returns": {
        "description": "退货与售后事实表（退货金额、质量缺陷原因、责任供应商）",
        "primary_key": "return_id",
        "columns": [
            {"name": "return_id", "type": "BIGINT", "comment": "退货单主键"},
            {"name": "order_id", "type": "BIGINT", "comment": "关联原订单ID"},
            {"name": "product_id", "type": "BIGINT", "comment": "退货商品ID"},
            {"name": "return_date", "type": "DATE", "comment": "退货日期"},
            {"name": "refund_amount", "type": "NUMERIC(14,2)", "comment": "实际退款金额"},
            {"name": "defect_reason", "type": "VARCHAR(128)", "comment": "退货原因（质量瑕疵/交期延误/包装破损）"},
        ],
        "foreign_keys": [
            {"column": "order_id", "ref_table": "fact_orders", "ref_column": "order_id"},
            {"column": "product_id", "ref_table": "dim_products", "ref_column": "product_id"},
        ],
    },
    "fact_inventory_snapshots": {
        "description": "每日库存快照与在途库存事实表",
        "primary_key": "snapshot_id",
        "columns": [
            {"name": "snapshot_id", "type": "BIGINT", "comment": "快照主键"},
            {"name": "product_id", "type": "BIGINT", "comment": "关联商品ID"},
            {"name": "warehouse_region", "type": "VARCHAR(32)", "comment": "仓库所在大区"},
            {"name": "on_hand_qty", "type": "INT", "comment": "现有可用库存"},
            {"name": "in_transit_qty", "type": "INT", "comment": "在途未入库数量"},
            {"name": "snapshot_date", "type": "DATE", "comment": "快照日期"},
        ],
        "foreign_keys": [
            {"column": "product_id", "ref_table": "dim_products", "ref_column": "product_id"},
        ],
    },
    "fact_quality_claims": {
        "description": "供应商质量索赔孤岛表（无物理外键、无历史SQL、字段异名：ord_ref_no / vendor_code）",
        "primary_key": "claim_id",
        "columns": [
            {"name": "claim_id", "type": "BIGINT", "comment": "索赔单唯一主键"},
            {"name": "ord_ref_no", "type": "BIGINT", "comment": "关联业务订单号（异名外键，未建物理约束）"},
            {"name": "vendor_code", "type": "BIGINT", "comment": "责任供应商编码（异名外键，未建物理约束）"},
            {"name": "claim_region", "type": "VARCHAR(32)", "comment": "发生大区（低基数维度列）"},
            {"name": "claim_amount", "type": "NUMERIC(14,2)", "comment": "质量索赔扣款金额"},
            {"name": "claim_status", "type": "VARCHAR(32)", "comment": "索赔状态"},
        ],
        "foreign_keys": [],  # 无物理外键，由第一阶段第 3 层（数据值包含率 + 大模型语义盖章）自动探查发现！
    },
    "dim_warehouses": {
        "description": "物理仓库与区域分拨中心维度表（库容面积、分拨等级、所属大区）",
        "primary_key": "warehouse_id",
        "columns": [
            {"name": "warehouse_id", "type": "BIGINT", "comment": "仓库唯一主键"},
            {"name": "warehouse_code", "type": "VARCHAR(32)", "comment": "仓库编码"},
            {"name": "warehouse_name", "type": "VARCHAR(128)", "comment": "仓库与分拨中心名称"},
            {"name": "warehouse_region", "type": "VARCHAR(32)", "comment": "仓库所在大区"},
            {"name": "capacity_sqm", "type": "INT", "comment": "库房仓储面积(平方米)"},
            {"name": "tier_level", "type": "VARCHAR(16)", "comment": "分拨中心层级(RDC区域总仓/FDC前置仓)"},
        ],
        "foreign_keys": [],
    },
    "dim_carriers": {
        "description": "第三方物流承运商维度表（运输方式、准时送达率、合作状态）",
        "primary_key": "carrier_id",
        "columns": [
            {"name": "carrier_id", "type": "BIGINT", "comment": "承运商唯一主键"},
            {"name": "carrier_name", "type": "VARCHAR(128)", "comment": "物流承运商名称"},
            {"name": "transport_mode", "type": "VARCHAR(32)", "comment": "运输方式(干线整车/零担快运/航空特快)"},
            {"name": "on_time_rate", "type": "NUMERIC(5,2)", "comment": "历史准时妥投率(%)"},
            {"name": "carrier_status", "type": "VARCHAR(16)", "comment": "合作状态(active/suspended)"},
        ],
        "foreign_keys": [],
    },
    "fact_shipments": {
        "description": "物流发运与妥投履约事实表（发货仓库、承运商、运输时效天数、实际运费、延误状态）",
        "primary_key": "shipment_id",
        "columns": [
            {"name": "shipment_id", "type": "BIGINT", "comment": "运单唯一主键"},
            {"name": "order_id", "type": "BIGINT", "comment": "关联销售订单ID"},
            {"name": "warehouse_id", "type": "BIGINT", "comment": "发货仓库ID"},
            {"name": "carrier_id", "type": "BIGINT", "comment": "承运商ID"},
            {"name": "ship_date", "type": "DATE", "comment": "出库发运日期"},
            {"name": "delivery_days", "type": "INT", "comment": "实际在途妥投天数"},
            {"name": "actual_freight", "type": "NUMERIC(12,2)", "comment": "结算实际物流干线费"},
            {"name": "shipment_status", "type": "VARCHAR(32)", "comment": "履约状态(delivered/in_transit/delayed)"},
        ],
        "foreign_keys": [
            {"column": "order_id", "ref_table": "fact_orders", "ref_column": "order_id"},
            {"column": "warehouse_id", "ref_table": "dim_warehouses", "ref_column": "warehouse_id"},
            {"column": "carrier_id", "ref_table": "dim_carriers", "ref_column": "carrier_id"},
        ],
    },
    "fact_purchase_orders": {
        "description": "供应链采购补货单事实表（向供应商下达的零部件补货数量、采购合同额、入库状态）",
        "primary_key": "po_id",
        "columns": [
            {"name": "po_id", "type": "BIGINT", "comment": "采购单主键"},
            {"name": "po_no", "type": "VARCHAR(64)", "comment": "采购合同编号"},
            {"name": "supplier_id", "type": "BIGINT", "comment": "供货供应商ID"},
            {"name": "product_id", "type": "BIGINT", "comment": "采购商品零部件ID"},
            {"name": "warehouse_id", "type": "BIGINT", "comment": "收货目标仓库ID"},
            {"name": "po_date", "type": "DATE", "comment": "采购下单日期"},
            {"name": "ordered_qty", "type": "INT", "comment": "采购补货数量"},
            {"name": "po_amount", "type": "NUMERIC(14,2)", "comment": "采购总金额"},
            {"name": "po_status", "type": "VARCHAR(32)", "comment": "采购单状态(received/in_production/cancelled)"},
        ],
        "foreign_keys": [
            {"column": "supplier_id", "ref_table": "dim_suppliers", "ref_column": "supplier_id"},
            {"column": "product_id", "ref_table": "dim_products", "ref_column": "product_id"},
            {"column": "warehouse_id", "ref_table": "dim_warehouses", "ref_column": "warehouse_id"},
        ],
    },
    "fact_ap_settlements": {
        "description": "财务应付账款(AP)供应商货款结算事实表（实付货款、质检扣款抵扣、结算审核状态）",
        "primary_key": "settlement_id",
        "columns": [
            {"name": "settlement_id", "type": "BIGINT", "comment": "应付结算单主键"},
            {"name": "po_id", "type": "BIGINT", "comment": "关联采购单ID"},
            {"name": "supplier_id", "type": "BIGINT", "comment": "收款供应商ID"},
            {"name": "settle_date", "type": "DATE", "comment": "财务结算日期"},
            {"name": "settled_amount", "type": "NUMERIC(14,2)", "comment": "实际打款结算金额"},
            {"name": "deduction_amount", "type": "NUMERIC(14,2)", "comment": "账期质检扣减抵扣额"},
            {"name": "settle_status", "type": "VARCHAR(32)", "comment": "结算状态(completed/pending_audit)"},
        ],
        "foreign_keys": [
            {"column": "po_id", "ref_table": "fact_purchase_orders", "ref_column": "po_id"},
            {"column": "supplier_id", "ref_table": "dim_suppliers", "ref_column": "supplier_id"},
        ],
    },
    "dim_campaigns": {
        "description": "市场营销与大客户促销活动维度表（投放渠道、活动预算、起止周期）",
        "primary_key": "campaign_id",
        "columns": [
            {"name": "campaign_id", "type": "BIGINT", "comment": "营销活动主键"},
            {"name": "campaign_name", "type": "VARCHAR(128)", "comment": "营销活动名称"},
            {"name": "channel", "type": "VARCHAR(64)", "comment": "获客投放渠道"},
            {"name": "budget_amount", "type": "NUMERIC(14,2)", "comment": "活动总预算金额"},
            {"name": "start_date", "type": "DATE", "comment": "活动开始日期"},
            {"name": "end_date", "type": "DATE", "comment": "活动结束日期"},
        ],
        "foreign_keys": [],
    },
    "fact_order_promotions": {
        "description": "订单营销活动归因与优惠券补贴核销事实表",
        "primary_key": "promo_id",
        "columns": [
            {"name": "promo_id", "type": "BIGINT", "comment": "核销记录主键"},
            {"name": "order_id", "type": "BIGINT", "comment": "关联订单ID"},
            {"name": "campaign_id", "type": "BIGINT", "comment": "归因营销活动ID"},
            {"name": "coupon_code", "type": "VARCHAR(64)", "comment": "核销优惠券批次码"},
            {"name": "subsidy_amount", "type": "NUMERIC(12,2)", "comment": "活动立减补贴金额"},
        ],
        "foreign_keys": [
            {"column": "order_id", "ref_table": "fact_orders", "ref_column": "order_id"},
            {"column": "campaign_id", "ref_table": "dim_campaigns", "ref_column": "campaign_id"},
        ],
    },
    "fact_ar_invoices": {
        "description": "财务应收账款(AR)增值税开票与客户回款账期事实表（开票额、已回款额、逾期欠款状态）",
        "primary_key": "invoice_id",
        "columns": [
            {"name": "invoice_id", "type": "BIGINT", "comment": "发票唯一主键"},
            {"name": "invoice_no", "type": "VARCHAR(64)", "comment": "增值税发票号码"},
            {"name": "order_id", "type": "BIGINT", "comment": "关联订单ID"},
            {"name": "customer_id", "type": "BIGINT", "comment": "开票客户ID"},
            {"name": "billing_date", "type": "DATE", "comment": "开票日期"},
            {"name": "billed_amount", "type": "NUMERIC(14,2)", "comment": "发票应收含税总额"},
            {"name": "paid_amount", "type": "NUMERIC(14,2)", "comment": "客户已回款实收金额"},
            {"name": "invoice_status", "type": "VARCHAR(32)", "comment": "回款状态(paid/overdue/partial)"},
        ],
        "foreign_keys": [
            {"column": "order_id", "ref_table": "fact_orders", "ref_column": "order_id"},
            {"column": "customer_id", "ref_table": "dim_customers", "ref_column": "customer_id"},
        ],
    },
    "fact_service_tickets": {
        "description": "售后技术支持工单与现场工程师派工维保事实表（故障等级、SLA响应时长、现场维修工时费）",
        "primary_key": "ticket_id",
        "columns": [
            {"name": "ticket_id", "type": "BIGINT", "comment": "售后工单主键"},
            {"name": "return_id", "type": "BIGINT", "comment": "关联退货返修单ID"},
            {"name": "customer_id", "type": "BIGINT", "comment": "报修客户ID"},
            {"name": "severity", "type": "VARCHAR(16)", "comment": "故障严重等级(P1/P2/P3)"},
            {"name": "sla_hours", "type": "INT", "comment": "SLA闭环耗时(小时)"},
            {"name": "repair_cost", "type": "NUMERIC(12,2)", "comment": "现场人工与备件维保费用"},
            {"name": "ticket_status", "type": "VARCHAR(32)", "comment": "工单状态(closed/open)"},
        ],
        "foreign_keys": [
            {"column": "return_id", "ref_table": "fact_returns", "ref_column": "return_id"},
            {"column": "customer_id", "ref_table": "dim_customers", "ref_column": "customer_id"},
        ],
    },
    "fact_equipment_telemetry": {
        "description": "工业设备IoT传感器遥测异常告警孤岛表（无物理外键，异名字段 part_ref_id / client_code，记录过热与振动异常）",
        "primary_key": "telemetry_id",
        "columns": [
            {"name": "telemetry_id", "type": "BIGINT", "comment": "遥测告警流水主键"},
            {"name": "part_ref_id", "type": "BIGINT", "comment": "异名关联零部件编号（对应 dim_products.product_id，未建物理外键）"},
            {"name": "client_code", "type": "BIGINT", "comment": "异名关联部署客户编码（对应 dim_customers.customer_id，未建物理外键）"},
            {"name": "alarm_type", "type": "VARCHAR(64)", "comment": "传感器告警类型(过热预警/高频谐振/油压跌落)"},
            {"name": "peak_temp_c", "type": "NUMERIC(6,2)", "comment": "峰值工作温度(摄氏度)"},
            {"name": "vibration_mm_s", "type": "NUMERIC(6,2)", "comment": "振动速度有效值(mm/s)"},
            {"name": "alarm_date", "type": "DATE", "comment": "告警触发日期"},
        ],
        "foreign_keys": [],
    },
}


class PostgresClient:
    """PostgreSQL 业务数仓客户端（支持连接池、Schema 自省、EXPLAIN 成本审计与只读查询）"""

    def __init__(self, uri: str = POSTGRES_URI):
        self.uri = uri
        self._driver_available = False
        self._conn = None
        self._try_load_driver()

    def _try_load_driver(self) -> None:
        for mod_name in ("psycopg2", "psycopg"):
            try:
                __import__(mod_name)
                self._driver_available = True
                return
            except ImportError:
                continue

    def _get_connection(self):
        """惰性建立 PostgreSQL 连接；如果本地未启动服务则返回 None"""
        if not self._driver_available:
            return None
        try:
            import psycopg2
            conn = psycopg2.connect(self.uri, connect_timeout=3)
            return conn
        except Exception:
            try:
                import psycopg
                conn = psycopg.connect(self.uri, connect_timeout=3)
                return conn
            except Exception as exc:
                agent_logger.debug(f"PostgreSQL live connection unavailable ({exc}), using mock/DuckDB fallback")
                return None

    def fetch_schema_metadata(self) -> Dict[str, Dict[str, Any]]:
        """获取全库表结构与主外键血缘关系，用于构建 Schema-Map (Table-Rank)"""
        conn = self._get_connection()
        if conn is None:
            return dict(DEFAULT_WAREHOUSE_SCHEMA)

        try:
            schema_map: Dict[str, Dict[str, Any]] = {}
            with conn.cursor() as cur:
                # 1. 查询所有 public 下的表、字段、数据类型以及底层真实表注释/列注释
                cur.execute(
                    """
                    SELECT
                        c.table_name,
                        c.column_name,
                        c.data_type,
                        COALESCE(pgd.description, '') AS column_comment,
                        COALESCE(obj_description(pgc.oid, 'pg_class'), '') AS table_comment
                    FROM information_schema.columns AS c
                    LEFT JOIN pg_catalog.pg_class AS pgc
                      ON pgc.relname = c.table_name
                    LEFT JOIN pg_catalog.pg_namespace AS pgn
                      ON pgn.oid = pgc.relnamespace AND pgn.nspname = c.table_schema
                    LEFT JOIN pg_catalog.pg_description AS pgd
                      ON pgd.objoid = pgc.oid AND pgd.objsubid = c.ordinal_position
                    WHERE c.table_schema = 'public'
                    ORDER BY c.table_name, c.ordinal_position
                    """
                )
                for table_name, col_name, data_type, col_comment, table_comment in cur.fetchall():
                    t_entry = schema_map.setdefault(
                        table_name,
                        {
                            "description": table_comment or f"业务表 {table_name}",
                            "primary_key": "",
                            "columns": [],
                            "foreign_keys": [],
                        },
                    )
                    if table_comment and t_entry["description"] == f"业务表 {table_name}":
                        t_entry["description"] = table_comment
                    t_entry["columns"].append(
                        {"name": col_name, "type": str(data_type).upper(), "comment": col_comment or ""}
                    )

                # 2. 从底层 information_schema 查询真实主键 (PRIMARY KEY)
                cur.execute(
                    """
                    SELECT
                        tc.table_name,
                        kcu.column_name
                    FROM information_schema.table_constraints AS tc
                    JOIN information_schema.key_column_usage AS kcu
                      ON tc.constraint_name = kcu.constraint_name
                      AND tc.table_schema = kcu.table_schema
                    WHERE tc.constraint_type = 'PRIMARY KEY'
                      AND tc.table_schema = 'public'
                    ORDER BY tc.table_name, kcu.ordinal_position
                    """
                )
                for t_name, pk_col in cur.fetchall():
                    if t_name in schema_map and not schema_map[t_name]["primary_key"]:
                        schema_map[t_name]["primary_key"] = pk_col

                # 若某张无约束野表未声明 PRIMARY KEY，用其第一列兜底（绝不塞假冒的 "id"）
                for t_name, t_entry in schema_map.items():
                    if not t_entry["primary_key"] and t_entry["columns"]:
                        t_entry["primary_key"] = t_entry["columns"][0]["name"]

                # 3. 查询外键关系 (Foreign Keys)
                cur.execute(
                    """
                    SELECT
                        tc.table_name,
                        kcu.column_name,
                        ccu.table_name AS foreign_table_name,
                        ccu.column_name AS foreign_column_name
                    FROM information_schema.table_constraints AS tc
                    JOIN information_schema.key_column_usage AS kcu
                      ON tc.constraint_name = kcu.constraint_name
                      AND tc.table_schema = kcu.table_schema
                    JOIN information_schema.constraint_column_usage AS ccu
                      ON ccu.constraint_name = tc.constraint_name
                      AND ccu.table_schema = tc.table_schema
                    WHERE tc.constraint_type = 'FOREIGN KEY'
                      AND tc.table_schema = 'public'
                    """
                )
                for t_name, col_name, ref_table, ref_col in cur.fetchall():
                    if t_name in schema_map:
                        schema_map[t_name]["foreign_keys"].append(
                            {"column": col_name, "ref_table": ref_table, "ref_column": ref_col}
                        )

                # 4. 查询数据库权威枚举约束：原生 PG ENUM 类型 (pg_enum) + CHECK 约束 (pg_constraint)
                col_allowed: Dict[tuple[str, str], List[str]] = {}
                try:
                    # 4.1 原生 PG ENUM 类型
                    cur.execute(
                        """
                        SELECT c.relname, a.attname, e.enumlabel
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        JOIN pg_attribute a ON a.attrelid = c.oid
                        JOIN pg_enum e ON e.enumtypid = a.atttypid
                        WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped
                        ORDER BY c.relname, a.attname, e.enumsortorder
                        """
                    )
                    for t_name, c_name, label in cur.fetchall():
                        col_allowed.setdefault((t_name, c_name), []).append(str(label))

                    # 4.2 CHECK 约束（通过 pg_constraint.conkey 精确绑定到对应列，不靠猜）
                    import re
                    cur.execute(
                        """
                        SELECT t.relname, a.attname, pg_get_constraintdef(c.oid)
                        FROM pg_constraint c
                        JOIN pg_class t ON t.oid = c.conrelid
                        JOIN pg_namespace n ON n.oid = t.relnamespace
                        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
                        WHERE n.nspname = 'public' AND c.contype = 'c' AND array_length(c.conkey, 1) = 1
                        """
                    )
                    for t_name, c_name, cdef in cur.fetchall():
                        vals = re.findall(r"'([^']+)'", str(cdef))
                        if vals:
                            bucket = col_allowed.setdefault((t_name, c_name), [])
                            for v in vals:
                                if v not in bucket:
                                    bucket.append(v)
                except Exception as exc:
                    agent_logger.debug(f"Introspect PG enum/check constraints skipped: {exc}")

                for t_name, t_entry in schema_map.items():
                    for col in t_entry.get("columns", []):
                        allowed = col_allowed.get((t_name, col["name"]))
                        if allowed:
                            col["allowed_values"] = allowed
            conn.close()
            return schema_map or dict(DEFAULT_WAREHOUSE_SCHEMA)
        except Exception as exc:
            agent_logger.warning(f"Failed to introspect PostgreSQL schema ({exc}), fallback to default warehouse schema")
            try:
                conn.close()
            except Exception:
                pass
            return dict(DEFAULT_WAREHOUSE_SCHEMA)

    def explain_query_cost(self, sql: str) -> Dict[str, Any]:
        """执行 EXPLAIN (FORMAT JSON) 预估查询扫描行数与成本"""
        conn = self._get_connection()
        if conn is None:
            return {"estimated_rows": 500, "total_cost": 12.5, "exceeds_limit": False, "mode": "fallback"}

        try:
            with conn.cursor() as cur:
                cur.execute(f"EXPLAIN (FORMAT JSON) {sql}")
                row = cur.fetchone()
                plan_data = row[0] if row else []
                if isinstance(plan_data, str):
                    plan_data = json.loads(plan_data)
                root_plan = plan_data[0].get("Plan", {}) if plan_data else {}
                plan_rows = int(root_plan.get("Plan Rows", 0))
                total_cost = float(root_plan.get("Total Cost", 0.0))
            conn.close()
            return {
                "estimated_rows": plan_rows,
                "total_cost": total_cost,
                "exceeds_limit": plan_rows > POSTGRES_MAX_SCAN_ROWS,
                "max_allowed_rows": POSTGRES_MAX_SCAN_ROWS,
                "mode": "live_postgres",
            }
        except Exception as exc:
            try:
                conn.close()
            except Exception:
                pass
            return {"estimated_rows": 0, "total_cost": 0.0, "exceeds_limit": False, "error": str(exc)}

    def execute_readonly_query(self, sql: str, limit: int = 200) -> Dict[str, Any]:
        """在只读事务中执行 SQL 查询；若本地未起 PG 则自动转发给 DuckDB 内置演示数仓执行"""
        conn = self._get_connection()
        if conn is None:
            from .duckdb_client import duckdb_client
            return duckdb_client.query_olap(sql, limit=limit)

        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY;")
                cur.execute(sql)
                columns = [desc[0] for desc in cur.description] if cur.description else []
                rows = cur.fetchmany(limit)
                records = [dict(zip(columns, r)) for r in rows]
            conn.close()
            return {
                "engine": "postgresql",
                "columns": columns,
                "row_count": len(records),
                "rows": records,
            }
        except Exception as exc:
            try:
                conn.close()
            except Exception:
                pass
            return {"engine": "postgresql", "error": str(exc), "rows": []}

    def execute_writeback_update(
        self,
        table_name: str,
        record_key: str,
        updates: Dict[str, Any],
    ) -> Dict[str, Any]:
        """受控业务库写回（已通过 HITL 人工审批）：校验表名/列名白名单 + 参数化 UPDATE 落盘"""
        import re

        ident_re = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
        tbl = (table_name or "").strip()
        if not ident_re.match(tbl):
            return {"status": "error", "error": f"非法表名: {table_name}"}
        if not isinstance(updates, dict) or not updates:
            return {"status": "error", "error": "updates 必须为非空 JSON 对象"}

        # 解析 record_key（支持 "supplier_id=203" 或 "order_id=1004 AND status='pending'"）
        cond_parts = [p.strip() for p in re.split(r"\s+AND\s+", (record_key or "").strip(), flags=re.I) if p.strip()]
        if not cond_parts:
            return {"status": "error", "error": "record_key 不能为空（必须指定 WHERE 主键条件）"}

        where_clauses: List[str] = []
        where_params: List[Any] = []
        for part in cond_parts:
            m = re.fullmatch(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(.+)", part)
            if not m:
                return {"status": "error", "error": f"record_key 格式非法，请使用 '列名=值': {part}"}
            col, raw_val = m.group(1), m.group(2).strip()
            if (raw_val.startswith("'") and raw_val.endswith("'")) or (raw_val.startswith('"') and raw_val.endswith('"')):
                val: Any = raw_val[1:-1]
            else:
                try:
                    val = int(raw_val)
                except ValueError:
                    try:
                        val = float(raw_val)
                    except ValueError:
                        val = raw_val
            where_clauses.append(f'"{col}" = %s')
            where_params.append(val)

        # 白名单校验：表与所有涉及列必须真实存在
        schema = self.fetch_schema_metadata()
        if tbl not in schema:
            return {"status": "error", "error": f"表不存在: {tbl}"}
        col_meta_map = {c["name"]: c for c in schema[tbl].get("columns", [])}
        valid_cols = set(col_meta_map.keys())

        set_clauses: List[str] = []
        set_params: List[Any] = []
        for col, val in updates.items():
            if not ident_re.match(col) or col not in valid_cols:
                return {"status": "error", "error": f"表 {tbl} 中不存在列: {col}"}
            # 仅依据数据库权威约束（PG ENUM / CHECK 约束）做硬校验，不靠正则猜注释
            allowed_vals = col_meta_map[col].get("allowed_values") or []
            if allowed_vals and str(val) not in allowed_vals:
                return {
                    "status": "error",
                    "requires_user_clarification": True,
                    "error": (
                        f"字段 {tbl}.{col} 的值 '{val}' 不在数据库约束允许范围 {allowed_vals} 内，已拒绝写入。"
                        f"严禁自行编造或替用户拍板替换状态，请向用户列出合法枚举 {allowed_vals} 并反问确认后再执行写回。"
                    ),
                    "allowed_values": allowed_vals,
                }
            set_clauses.append(f'"{col}" = %s')
            set_params.append(val)

        for part in cond_parts:
            col = part.split("=", 1)[0].strip()
            if col not in valid_cols:
                return {"status": "error", "error": f"WHERE 条件列 {col} 不存在于表 {tbl}"}

        conn = self._get_connection()
        if conn is None:
            return {"status": "error", "error": "PostgreSQL 当前不可连接，无法执行写回落盘"}

        sql = f'UPDATE "{tbl}" SET {", ".join(set_clauses)} WHERE {" AND ".join(where_clauses)} RETURNING *'
        try:
            with conn.cursor() as cur:
                cur.execute(sql, set_params + where_params)
                affected = cur.rowcount
                columns = [desc[0] for desc in cur.description] if cur.description else []
                rows = [dict(zip(columns, r)) for r in cur.fetchall()]
            conn.commit()
            conn.close()
            return {
                "status": "success",
                "engine": "postgresql",
                "table_name": tbl,
                "record_key": record_key,
                "affected_rows": affected,
                "updated_rows": rows,
            }
        except Exception as exc:
            try:
                conn.rollback()
                conn.close()
            except Exception:
                pass
            return {"status": "error", "engine": "postgresql", "error": str(exc)}


# 全局单例
postgres_client = PostgresClient()
