-- ============================================================================
-- DataMind-Harness PostgreSQL 16 企业业务数仓初始化脚本 (8 张表 + 主外键 + 注释 + 测试数据)
-- 执行方式：
--   docker exec -it postgres16 psql -U postgres -c "CREATE DATABASE datamind_warehouse;"
--   docker exec -i postgres16 psql -U postgres -d datamind_warehouse < init_warehouse.sql
-- ============================================================================

BEGIN;

-- 1. 客户维度表
CREATE TABLE IF NOT EXISTS dim_customers (
    customer_id   BIGINT PRIMARY KEY,
    customer_name VARCHAR(128) NOT NULL,
    region        VARCHAR(32),
    city          VARCHAR(64),
    vip_tier      VARCHAR(16),
    phone_masked  VARCHAR(32)
);
COMMENT ON TABLE dim_customers IS '客户维度表（城市、区域、客户等级、注册渠道）';
COMMENT ON COLUMN dim_customers.customer_id IS '客户唯一主键';
COMMENT ON COLUMN dim_customers.customer_name IS '客户企业名称';
COMMENT ON COLUMN dim_customers.region IS '所属大区(华东/华南/华北)';
COMMENT ON COLUMN dim_customers.city IS '所在城市';
COMMENT ON COLUMN dim_customers.vip_tier IS '客户等级(S/A/B)';
COMMENT ON COLUMN dim_customers.phone_masked IS '脱敏联系电话';

-- 2. 供应商维度表
CREATE TABLE IF NOT EXISTS dim_suppliers (
    supplier_id    BIGINT PRIMARY KEY,
    supplier_name  VARCHAR(128) NOT NULL,
    region         VARCHAR(32),
    credit_score   NUMERIC(5,2),
    lead_time_days INT,
    status         VARCHAR(16) CHECK (status IN ('active', 'suspended', 'review_hold'))
);
COMMENT ON TABLE dim_suppliers IS '供应商维度表（评级、交期承诺、合格率）';
COMMENT ON COLUMN dim_suppliers.supplier_id IS '供应商唯一主键';
COMMENT ON COLUMN dim_suppliers.supplier_name IS '供应商名称';
COMMENT ON COLUMN dim_suppliers.region IS '供应商所在大区';
COMMENT ON COLUMN dim_suppliers.credit_score IS '供应商信用评分';
COMMENT ON COLUMN dim_suppliers.lead_time_days IS '平均交货周期(天)';
COMMENT ON COLUMN dim_suppliers.status IS '合作状态(active/suspended/review_hold)';

-- 3. 商品与零部件维度表
CREATE TABLE IF NOT EXISTS dim_products (
    product_id   BIGINT PRIMARY KEY,
    sku_code     VARCHAR(64) NOT NULL,
    product_name VARCHAR(128) NOT NULL,
    category     VARCHAR(64),
    supplier_id  BIGINT REFERENCES dim_suppliers(supplier_id),
    unit_cost    NUMERIC(12,2),
    safety_stock INT
);
COMMENT ON TABLE dim_products IS '商品与零部件维度表（品类、标准成本、采购价、安全库存）';
COMMENT ON COLUMN dim_products.product_id IS '商品唯一主键';
COMMENT ON COLUMN dim_products.sku_code IS 'SKU 编码';
COMMENT ON COLUMN dim_products.product_name IS '商品名称';
COMMENT ON COLUMN dim_products.category IS '商品品类';
COMMENT ON COLUMN dim_products.supplier_id IS '主供供应商ID';
COMMENT ON COLUMN dim_products.unit_cost IS '标准单位成本';
COMMENT ON COLUMN dim_products.safety_stock IS '安全库存水位';

-- 4. 销售与采购主订单事实表
CREATE TABLE IF NOT EXISTS fact_orders (
    order_id        BIGINT PRIMARY KEY,
    order_no        VARCHAR(64) NOT NULL,
    customer_id     BIGINT REFERENCES dim_customers(customer_id),
    order_date      DATE,
    gross_amount    NUMERIC(14,2),
    discount_amount NUMERIC(14,2),
    shipping_fee    NUMERIC(12,2),
    order_status    VARCHAR(32)
);
COMMENT ON TABLE fact_orders IS '销售与采购主订单事实表（核心枢纽表：订单状态、总金额、运费、折扣）';
COMMENT ON COLUMN fact_orders.order_id IS '订单唯一主键';
COMMENT ON COLUMN fact_orders.order_no IS '订单业务编号';
COMMENT ON COLUMN fact_orders.customer_id IS '下单客户ID';
COMMENT ON COLUMN fact_orders.order_date IS '下单日期';
COMMENT ON COLUMN fact_orders.gross_amount IS '订单毛交易额(GMV)';
COMMENT ON COLUMN fact_orders.discount_amount IS '订单折扣额';
COMMENT ON COLUMN fact_orders.shipping_fee IS '物流运费';
COMMENT ON COLUMN fact_orders.order_status IS '订单状态(paid/pending/cancelled)';

-- 5. 订单明细行事实表
CREATE TABLE IF NOT EXISTS fact_order_items (
    item_id     BIGINT PRIMARY KEY,
    order_id    BIGINT REFERENCES fact_orders(order_id),
    product_id  BIGINT REFERENCES dim_products(product_id),
    quantity    INT,
    unit_price  NUMERIC(12,2),
    line_profit NUMERIC(14,2)
);
COMMENT ON TABLE fact_order_items IS '订单明细行事实表（单品销量、成交单价、毛利额）';
COMMENT ON COLUMN fact_order_items.item_id IS '明细主键';
COMMENT ON COLUMN fact_order_items.order_id IS '关联主订单ID';
COMMENT ON COLUMN fact_order_items.product_id IS '关联商品ID';
COMMENT ON COLUMN fact_order_items.quantity IS '成交数量';
COMMENT ON COLUMN fact_order_items.unit_price IS '成交单价';
COMMENT ON COLUMN fact_order_items.line_profit IS '单行毛利额';

-- 6. 退货与售后事实表
CREATE TABLE IF NOT EXISTS fact_returns (
    return_id     BIGINT PRIMARY KEY,
    order_id      BIGINT REFERENCES fact_orders(order_id),
    product_id    BIGINT REFERENCES dim_products(product_id),
    return_date   DATE,
    refund_amount NUMERIC(14,2),
    defect_reason VARCHAR(128)
);
COMMENT ON TABLE fact_returns IS '退货与售后事实表（退货金额、质量缺陷原因、责任供应商）';
COMMENT ON COLUMN fact_returns.return_id IS '退货单主键';
COMMENT ON COLUMN fact_returns.order_id IS '关联原订单ID';
COMMENT ON COLUMN fact_returns.product_id IS '退货商品ID';
COMMENT ON COLUMN fact_returns.return_date IS '退货日期';
COMMENT ON COLUMN fact_returns.refund_amount IS '退款金额';
COMMENT ON COLUMN fact_returns.defect_reason IS '质量缺陷或退货原因';

-- 7. 每日库存快照事实表
CREATE TABLE IF NOT EXISTS fact_inventory_snapshots (
    snapshot_id      BIGINT PRIMARY KEY,
    product_id       BIGINT REFERENCES dim_products(product_id),
    warehouse_region VARCHAR(32),
    on_hand_qty      INT,
    in_transit_qty   INT,
    snapshot_date    DATE
);
COMMENT ON TABLE fact_inventory_snapshots IS '每日库存快照与在途库存事实表';
COMMENT ON COLUMN fact_inventory_snapshots.snapshot_id IS '快照主键';
COMMENT ON COLUMN fact_inventory_snapshots.product_id IS '关联商品ID';
COMMENT ON COLUMN fact_inventory_snapshots.warehouse_region IS '仓库大区';
COMMENT ON COLUMN fact_inventory_snapshots.on_hand_qty IS '当前在库现货量';
COMMENT ON COLUMN fact_inventory_snapshots.in_transit_qty IS '在途库存量';
COMMENT ON COLUMN fact_inventory_snapshots.snapshot_date IS '快照日期';

-- 8. 供应商质量索赔孤岛表（刻意不建物理 FOREIGN KEY，用于验证 Schema-Map 第三层隐式外键探针！）
CREATE TABLE IF NOT EXISTS fact_quality_claims (
    claim_id     BIGINT PRIMARY KEY,
    ord_ref_no   BIGINT,
    vendor_code  BIGINT,
    claim_region VARCHAR(32),
    claim_amount NUMERIC(14,2),
    claim_status VARCHAR(32)
);
COMMENT ON TABLE fact_quality_claims IS '供应商质量索赔孤岛表（无物理外键、无历史SQL、字段异名：ord_ref_no / vendor_code）';
COMMENT ON COLUMN fact_quality_claims.claim_id IS '索赔单唯一主键';
COMMENT ON COLUMN fact_quality_claims.ord_ref_no IS '关联业务订单号（异名外键，未建物理约束）';
COMMENT ON COLUMN fact_quality_claims.vendor_code IS '责任供应商编码（异名外键，未建物理约束）';
COMMENT ON COLUMN fact_quality_claims.claim_region IS '发生大区（低基数维度列）';
COMMENT ON COLUMN fact_quality_claims.claim_amount IS '质量索赔扣款金额';
COMMENT ON COLUMN fact_quality_claims.claim_status IS '索赔状态';

-- ============================================================================
-- 幂等灌入企业经营分析测试数据
-- ============================================================================

INSERT INTO dim_customers (customer_id, customer_name, region, city, vip_tier, phone_masked) VALUES
    (101, '上海智行工业集团', '华东', '上海', 'S', '138****9001'),
    (102, '杭州云途科技',     '华东', '杭州', 'A', '139****2310'),
    (103, '深圳鹏城精密制造', '华南', '深圳', 'S', '135****8821'),
    (104, '苏州恒达动力',     '华东', '苏州', 'B', '137****4419'),
    (105, '北京北方重工',     '华北', '北京', 'A', '136****1102')
ON CONFLICT (customer_id) DO NOTHING;

INSERT INTO dim_suppliers (supplier_id, supplier_name, region, credit_score, lead_time_days, status) VALUES
    (201, '恒力精密轴承厂',       '华东', 94.50,  5, 'active'),
    (202, '万向传动齿轮有限公司', '华东', 88.00,  7, 'active'),
    (203, '华南宏达电子元件厂',   '华南', 71.50, 14, 'active'),
    (204, '天成液压件制造',       '华北', 64.00, 18, 'suspended')
ON CONFLICT (supplier_id) DO NOTHING;

INSERT INTO dim_products (product_id, sku_code, product_name, category, supplier_id, unit_cost, safety_stock) VALUES
    (301, 'SKU-BRG-01', '高速精密主轴轴承', '轴承传动', 201, 120.00, 200),
    (302, 'SKU-GER-02', '行星减速齿轮箱',   '轴承传动', 202, 450.00,  80),
    (303, 'SKU-ECU-03', '智能电控驱动模块', '电子控制', 203, 680.00, 150),
    (304, 'SKU-HYD-04', '高压液压伺服阀',   '液压系统', 204, 890.00,  60)
ON CONFLICT (product_id) DO NOTHING;

INSERT INTO fact_orders (order_id, order_no, customer_id, order_date, gross_amount, discount_amount, shipping_fee, order_status) VALUES
    (1001, 'ORD-202610-01', 101, '2026-10-05', 68000.00, 2000.00, 1200.00, 'paid'),
    (1002, 'ORD-202610-02', 102, '2026-10-12', 54000.00, 1500.00,  900.00, 'paid'),
    (1003, 'ORD-202610-03', 103, '2026-10-18', 92000.00, 3000.00, 1500.00, 'paid'),
    (1004, 'ORD-202611-01', 101, '2026-11-03', 71000.00, 4500.00, 3800.00, 'paid'),
    (1005, 'ORD-202611-02', 104, '2026-11-09', 62000.00, 3200.00, 2900.00, 'paid'),
    (1006, 'ORD-202611-03', 105, '2026-11-15', 48000.00, 1000.00, 1100.00, 'pending')
ON CONFLICT (order_id) DO NOTHING;

INSERT INTO fact_order_items (item_id, order_id, product_id, quantity, unit_price, line_profit) VALUES
    (5001, 1001, 301, 200, 180.00, 12000.00),
    (5002, 1001, 303,  40, 800.00,  4800.00),
    (5003, 1002, 302, 100, 540.00,  9000.00),
    (5004, 1003, 301, 300, 180.00, 18000.00),
    (5005, 1004, 303,  80, 750.00,  5600.00),
    (5006, 1005, 304,  60, 950.00,  3600.00),
    (5007, 1006, 302,  80, 600.00, 12000.00)
ON CONFLICT (item_id) DO NOTHING;

INSERT INTO fact_returns (return_id, order_id, product_id, return_date, refund_amount, defect_reason) VALUES
    (9001, 1001, 303, '2026-10-20',  3200.00, '驱动模块温控批次瑕疵'),
    (9002, 1004, 303, '2026-11-10', 15000.00, '智能电控驱动模块电压不稳返修'),
    (9003, 1005, 304, '2026-11-14', 11400.00, '液压伺服阀密封圈漏油')
ON CONFLICT (return_id) DO NOTHING;

INSERT INTO fact_inventory_snapshots (snapshot_id, product_id, warehouse_region, on_hand_qty, in_transit_qty, snapshot_date) VALUES
    (7001, 301, '华东', 320, 100, '2026-11-20'),
    (7002, 302, '华东',  55,  20, '2026-11-20'),
    (7003, 303, '华南',  90,   0, '2026-11-20'),
    (7004, 304, '华北',  25,   0, '2026-11-20')
ON CONFLICT (snapshot_id) DO NOTHING;

INSERT INTO fact_quality_claims (claim_id, ord_ref_no, vendor_code, claim_region, claim_amount, claim_status) VALUES
    (8001, 1001, 203, '华东',  4500.00, 'settled'),
    (8002, 1004, 203, '华东', 18000.00, 'pending'),
    (8003, 1005, 204, '华东', 12500.00, 'settled')
ON CONFLICT (claim_id) DO NOTHING;

COMMIT;

-- ============================================================================
-- 扩展企业全域业务数仓表 (第 9 ~ 18 张表：仓储物流、采购应付、营销促销、应收开票、售后工单、IoT设备遥测孤岛表)
-- ============================================================================

BEGIN;

-- 9. 物理仓库与分拨中心维度表
CREATE TABLE IF NOT EXISTS dim_warehouses (
    warehouse_id     BIGINT PRIMARY KEY,
    warehouse_code   VARCHAR(32) NOT NULL,
    warehouse_name   VARCHAR(128) NOT NULL,
    warehouse_region VARCHAR(32),
    capacity_sqm     INT,
    tier_level       VARCHAR(16)
);
COMMENT ON TABLE dim_warehouses IS '物理仓库与区域分拨中心维度表（库容面积、分拨等级、所属大区）';
COMMENT ON COLUMN dim_warehouses.warehouse_id IS '仓库唯一主键';
COMMENT ON COLUMN dim_warehouses.warehouse_code IS '仓库编码';
COMMENT ON COLUMN dim_warehouses.warehouse_name IS '仓库与分拨中心名称';
COMMENT ON COLUMN dim_warehouses.warehouse_region IS '仓库所在大区';
COMMENT ON COLUMN dim_warehouses.capacity_sqm IS '库房仓储面积(平方米)';
COMMENT ON COLUMN dim_warehouses.tier_level IS '分拨中心层级(RDC区域总仓/FDC前置仓)';

-- 10. 物流承运商维度表
CREATE TABLE IF NOT EXISTS dim_carriers (
    carrier_id     BIGINT PRIMARY KEY,
    carrier_name   VARCHAR(128) NOT NULL,
    transport_mode VARCHAR(32),
    on_time_rate   NUMERIC(5,2),
    carrier_status VARCHAR(16)
);
COMMENT ON TABLE dim_carriers IS '第三方物流承运商维度表（运输方式、准时送达率、合作状态）';
COMMENT ON COLUMN dim_carriers.carrier_id IS '承运商唯一主键';
COMMENT ON COLUMN dim_carriers.carrier_name IS '物流承运商名称';
COMMENT ON COLUMN dim_carriers.transport_mode IS '运输方式(干线整车/零担快运/航空特快)';
COMMENT ON COLUMN dim_carriers.on_time_rate IS '历史准时妥投率(%)';
COMMENT ON COLUMN dim_carriers.carrier_status IS '合作状态(active/suspended)';

-- 11. 物流发运与履约事实表
CREATE TABLE IF NOT EXISTS fact_shipments (
    shipment_id     BIGINT PRIMARY KEY,
    order_id        BIGINT REFERENCES fact_orders(order_id),
    warehouse_id    BIGINT REFERENCES dim_warehouses(warehouse_id),
    carrier_id      BIGINT REFERENCES dim_carriers(carrier_id),
    ship_date       DATE,
    delivery_days   INT,
    actual_freight  NUMERIC(12,2),
    shipment_status VARCHAR(32)
);
COMMENT ON TABLE fact_shipments IS '物流发运与妥投履约事实表（发货仓库、承运商、运输时效天数、实际运费、延误状态）';
COMMENT ON COLUMN fact_shipments.shipment_id IS '运单唯一主键';
COMMENT ON COLUMN fact_shipments.order_id IS '关联销售订单ID';
COMMENT ON COLUMN fact_shipments.warehouse_id IS '发货仓库ID';
COMMENT ON COLUMN fact_shipments.carrier_id IS '承运商ID';
COMMENT ON COLUMN fact_shipments.ship_date IS '出库发运日期';
COMMENT ON COLUMN fact_shipments.delivery_days IS '实际在途妥投天数';
COMMENT ON COLUMN fact_shipments.actual_freight IS '结算实际物流干线费';
COMMENT ON COLUMN fact_shipments.shipment_status IS '履约状态(delivered/in_transit/delayed)';

-- 12. 供应链采购补货单事实表
CREATE TABLE IF NOT EXISTS fact_purchase_orders (
    po_id        BIGINT PRIMARY KEY,
    po_no        VARCHAR(64) NOT NULL,
    supplier_id  BIGINT REFERENCES dim_suppliers(supplier_id),
    product_id   BIGINT REFERENCES dim_products(product_id),
    warehouse_id BIGINT REFERENCES dim_warehouses(warehouse_id),
    po_date      DATE,
    ordered_qty  INT,
    po_amount    NUMERIC(14,2),
    po_status    VARCHAR(32)
);
COMMENT ON TABLE fact_purchase_orders IS '供应链采购补货单事实表（向供应商下达的零部件补货数量、采购合同额、入库状态）';
COMMENT ON COLUMN fact_purchase_orders.po_id IS '采购单主键';
COMMENT ON COLUMN fact_purchase_orders.po_no IS '采购合同编号';
COMMENT ON COLUMN fact_purchase_orders.supplier_id IS '供货供应商ID';
COMMENT ON COLUMN fact_purchase_orders.product_id IS '采购商品零部件ID';
COMMENT ON COLUMN fact_purchase_orders.warehouse_id IS '收货目标仓库ID';
COMMENT ON COLUMN fact_purchase_orders.po_date IS '采购下单日期';
COMMENT ON COLUMN fact_purchase_orders.ordered_qty IS '采购补货数量';
COMMENT ON COLUMN fact_purchase_orders.po_amount IS '采购总金额';
COMMENT ON COLUMN fact_purchase_orders.po_status IS '采购单状态(received/in_production/cancelled)';

-- 13. 财务应付供应商结算单事实表
CREATE TABLE IF NOT EXISTS fact_ap_settlements (
    settlement_id    BIGINT PRIMARY KEY,
    po_id            BIGINT REFERENCES fact_purchase_orders(po_id),
    supplier_id      BIGINT REFERENCES dim_suppliers(supplier_id),
    settle_date      DATE,
    settled_amount   NUMERIC(14,2),
    deduction_amount NUMERIC(14,2),
    settle_status    VARCHAR(32)
);
COMMENT ON TABLE fact_ap_settlements IS '财务应付账款(AP)供应商货款结算事实表（实付货款、质检扣款抵扣、结算审核状态）';
COMMENT ON COLUMN fact_ap_settlements.settlement_id IS '应付结算单主键';
COMMENT ON COLUMN fact_ap_settlements.po_id IS '关联采购单ID';
COMMENT ON COLUMN fact_ap_settlements.supplier_id IS '收款供应商ID';
COMMENT ON COLUMN fact_ap_settlements.settle_date IS '财务结算日期';
COMMENT ON COLUMN fact_ap_settlements.settled_amount IS '实际打款结算金额';
COMMENT ON COLUMN fact_ap_settlements.deduction_amount IS '账期质检扣减抵扣额';
COMMENT ON COLUMN fact_ap_settlements.settle_status IS '结算状态(completed/pending_audit)';

-- 14. 营销促销活动维度表
CREATE TABLE IF NOT EXISTS dim_campaigns (
    campaign_id   BIGINT PRIMARY KEY,
    campaign_name VARCHAR(128) NOT NULL,
    channel       VARCHAR(64),
    budget_amount NUMERIC(14,2),
    start_date    DATE,
    end_date      DATE
);
COMMENT ON TABLE dim_campaigns IS '市场营销与大客户促销活动维度表（投放渠道、活动预算、起止周期）';
COMMENT ON COLUMN dim_campaigns.campaign_id IS '营销活动主键';
COMMENT ON COLUMN dim_campaigns.campaign_name IS '营销活动名称';
COMMENT ON COLUMN dim_campaigns.channel IS '获客投放渠道(工业工博会/老客复购激励/大客户直拓)';
COMMENT ON COLUMN dim_campaigns.budget_amount IS '活动总预算金额';
COMMENT ON COLUMN dim_campaigns.start_date IS '活动开始日期';
COMMENT ON COLUMN dim_campaigns.end_date IS '活动结束日期';

-- 15. 订单营销归因与优惠补贴核销事实表
CREATE TABLE IF NOT EXISTS fact_order_promotions (
    promo_id       BIGINT PRIMARY KEY,
    order_id       BIGINT REFERENCES fact_orders(order_id),
    campaign_id    BIGINT REFERENCES dim_campaigns(campaign_id),
    coupon_code    VARCHAR(64),
    subsidy_amount NUMERIC(12,2)
);
COMMENT ON TABLE fact_order_promotions IS '订单营销活动归因与优惠券补贴核销事实表';
COMMENT ON COLUMN fact_order_promotions.promo_id IS '核销记录主键';
COMMENT ON COLUMN fact_order_promotions.order_id IS '关联订单ID';
COMMENT ON COLUMN fact_order_promotions.campaign_id IS '归因营销活动ID';
COMMENT ON COLUMN fact_order_promotions.coupon_code IS '核销优惠券批次码';
COMMENT ON COLUMN fact_order_promotions.subsidy_amount IS '活动立减补贴金额';

-- 16. 财务应收账款与开票回款事实表
CREATE TABLE IF NOT EXISTS fact_ar_invoices (
    invoice_id     BIGINT PRIMARY KEY,
    invoice_no     VARCHAR(64) NOT NULL,
    order_id       BIGINT REFERENCES fact_orders(order_id),
    customer_id    BIGINT REFERENCES dim_customers(customer_id),
    billing_date   DATE,
    billed_amount  NUMERIC(14,2),
    paid_amount    NUMERIC(14,2),
    invoice_status VARCHAR(32)
);
COMMENT ON TABLE fact_ar_invoices IS '财务应收账款(AR)增值税开票与客户回款账期事实表（开票额、已回款额、逾期欠款状态）';
COMMENT ON COLUMN fact_ar_invoices.invoice_id IS '发票唯一主键';
COMMENT ON COLUMN fact_ar_invoices.invoice_no IS '增值税发票号码';
COMMENT ON COLUMN fact_ar_invoices.order_id IS '关联订单ID';
COMMENT ON COLUMN fact_ar_invoices.customer_id IS '开票客户ID';
COMMENT ON COLUMN fact_ar_invoices.billing_date IS '开票日期';
COMMENT ON COLUMN fact_ar_invoices.billed_amount IS '发票应收含税总额';
COMMENT ON COLUMN fact_ar_invoices.paid_amount IS '客户已回款实收金额';
COMMENT ON COLUMN fact_ar_invoices.invoice_status IS '回款状态(paid/overdue/partial)';

-- 17. 售后维保工单与现场派工事实表
CREATE TABLE IF NOT EXISTS fact_service_tickets (
    ticket_id     BIGINT PRIMARY KEY,
    return_id     BIGINT REFERENCES fact_returns(return_id),
    customer_id   BIGINT REFERENCES dim_customers(customer_id),
    severity      VARCHAR(16),
    sla_hours     INT,
    repair_cost   NUMERIC(12,2),
    ticket_status VARCHAR(32)
);
COMMENT ON TABLE fact_service_tickets IS '售后技术支持工单与现场工程师派工维保事实表（故障等级、SLA响应时长、现场维修工时费）';
COMMENT ON COLUMN fact_service_tickets.ticket_id IS '售后工单主键';
COMMENT ON COLUMN fact_service_tickets.return_id IS '关联退货返修单ID';
COMMENT ON COLUMN fact_service_tickets.customer_id IS '报修客户ID';
COMMENT ON COLUMN fact_service_tickets.severity IS '故障严重等级(P1/P2/P3)';
COMMENT ON COLUMN fact_service_tickets.sla_hours IS 'SLA闭环耗时(小时)';
COMMENT ON COLUMN fact_service_tickets.repair_cost IS '现场人工与备件维保费用';
COMMENT ON COLUMN fact_service_tickets.ticket_status IS '工单状态(closed/open)';

-- 18. 工业设备IoT运行遥测告警孤岛表（第 2 张无物理外键、异名字段孤岛表：part_ref_id / client_code）
CREATE TABLE IF NOT EXISTS fact_equipment_telemetry (
    telemetry_id    BIGINT PRIMARY KEY,
    part_ref_id     BIGINT,
    client_code     BIGINT,
    alarm_type      VARCHAR(64),
    peak_temp_c     NUMERIC(6,2),
    vibration_mm_s  NUMERIC(6,2),
    alarm_date      DATE
);
COMMENT ON TABLE fact_equipment_telemetry IS '工业设备IoT传感器遥测异常告警孤岛表（无物理外键，异名字段 part_ref_id / client_code，记录过热与振动异常）';
COMMENT ON COLUMN fact_equipment_telemetry.telemetry_id IS '遥测告警流水主键';
COMMENT ON COLUMN fact_equipment_telemetry.part_ref_id IS '异名关联零部件编号（对应 dim_products.product_id，未建物理外键）';
COMMENT ON COLUMN fact_equipment_telemetry.client_code IS '异名关联部署客户编码（对应 dim_customers.customer_id，未建物理外键）';
COMMENT ON COLUMN fact_equipment_telemetry.alarm_type IS '传感器告警类型(过热预警/高频谐振/油压跌落)';
COMMENT ON COLUMN fact_equipment_telemetry.peak_temp_c IS '峰值工作温度(摄氏度)';
COMMENT ON COLUMN fact_equipment_telemetry.vibration_mm_s IS '振动速度有效值(mm/s)';
COMMENT ON COLUMN fact_equipment_telemetry.alarm_date IS '告警触发日期';

-- ============================================================================
-- 幂等灌入第 9 ~ 18 张表测试数据
-- ============================================================================

INSERT INTO dim_warehouses (warehouse_id, warehouse_code, warehouse_name, warehouse_region, capacity_sqm, tier_level) VALUES
    (401, 'WH-SH-RDC', '上海嘉定智能总仓',   '华东', 28000, 'RDC'),
    (402, 'WH-SZ-RDC', '深圳宝安华南分拨仓', '华南', 16000, 'RDC'),
    (403, 'WH-TJ-FDC', '天津武清华北前置仓', '华北',  9500, 'FDC')
ON CONFLICT (warehouse_id) DO NOTHING;

INSERT INTO dim_carriers (carrier_id, carrier_name, transport_mode, on_time_rate, carrier_status) VALUES
    (601, '顺丰快运工业专线', '航空特快', 98.20, 'active'),
    (602, '德邦重货干线物流', '干线整车', 93.50, 'active'),
    (603, '安能零担货运',     '零担快运', 84.10, 'active')
ON CONFLICT (carrier_id) DO NOTHING;

INSERT INTO fact_shipments (shipment_id, order_id, warehouse_id, carrier_id, ship_date, delivery_days, actual_freight, shipment_status) VALUES
    (11001, 1001, 401, 601, '2026-10-06', 2, 1180.00, 'delivered'),
    (11002, 1002, 401, 602, '2026-10-13', 3,  880.00, 'delivered'),
    (11003, 1003, 402, 602, '2026-10-19', 3, 1460.00, 'delivered'),
    (11004, 1004, 401, 603, '2026-11-04', 7, 3650.00, 'delayed'),
    (11005, 1005, 401, 603, '2026-11-10', 6, 2820.00, 'delayed'),
    (11006, 1006, 403, 602, '2026-11-16', 4, 1050.00, 'in_transit')
ON CONFLICT (shipment_id) DO NOTHING;

INSERT INTO fact_purchase_orders (po_id, po_no, supplier_id, product_id, warehouse_id, po_date, ordered_qty, po_amount, po_status) VALUES
    (12001, 'PO-202609-01', 201, 301, 401, '2026-09-20', 600,  72000.00, 'received'),
    (12002, 'PO-202609-02', 202, 302, 401, '2026-09-25', 250, 112500.00, 'received'),
    (12003, 'PO-202610-01', 203, 303, 402, '2026-10-08', 200, 136000.00, 'received'),
    (12004, 'PO-202611-01', 204, 304, 403, '2026-11-02', 100,  89000.00, 'in_production')
ON CONFLICT (po_id) DO NOTHING;

INSERT INTO fact_ap_settlements (settlement_id, po_id, supplier_id, settle_date, settled_amount, deduction_amount, settle_status) VALUES
    (13001, 12001, 201, '2026-10-25',  72000.00,     0.00, 'completed'),
    (13002, 12002, 202, '2026-10-30', 112500.00,     0.00, 'completed'),
    (13003, 12003, 203, '2026-11-18', 113500.00, 22500.00, 'pending_audit')
ON CONFLICT (settlement_id) DO NOTHING;

INSERT INTO dim_campaigns (campaign_id, campaign_name, channel, budget_amount, start_date, end_date) VALUES
    (1401, '秋季工博会精密制造专场', '工业工博会',   50000.00, '2026-10-01', '2026-10-31'),
    (1402, 'Q4战略大客户年度框采激励', '大客户直拓', 80000.00, '2026-11-01', '2026-11-30'),
    (1403, '华东老客户备件复购补贴',   '老客复购激励', 30000.00, '2026-10-15', '2026-11-30')
ON CONFLICT (campaign_id) DO NOTHING;

INSERT INTO fact_order_promotions (promo_id, order_id, campaign_id, coupon_code, subsidy_amount) VALUES
    (15001, 1001, 1401, 'CIIF-2000', 2000.00),
    (15002, 1002, 1403, 'REP-1500',  1500.00),
    (15003, 1003, 1401, 'CIIF-3000', 3000.00),
    (15004, 1004, 1402, 'KA-4500',   4500.00),
    (15005, 1005, 1403, 'REP-3200',  3200.00)
ON CONFLICT (promo_id) DO NOTHING;

INSERT INTO fact_ar_invoices (invoice_id, invoice_no, order_id, customer_id, billing_date, billed_amount, paid_amount, invoice_status) VALUES
    (16001, 'INV-202610-001', 1001, 101, '2026-10-06', 67200.00, 67200.00, 'paid'),
    (16002, 'INV-202610-002', 1002, 102, '2026-10-13', 53400.00, 53400.00, 'paid'),
    (16003, 'INV-202610-003', 1003, 103, '2026-10-19', 90500.00, 90500.00, 'paid'),
    (16004, 'INV-202611-001', 1004, 101, '2026-11-04', 70300.00, 35000.00, 'partial'),
    (16005, 'INV-202611-002', 1005, 104, '2026-11-10', 61700.00,     0.00, 'overdue')
ON CONFLICT (invoice_id) DO NOTHING;

INSERT INTO fact_service_tickets (ticket_id, return_id, customer_id, severity, sla_hours, repair_cost, ticket_status) VALUES
    (17001, 9001, 101, 'P2', 18, 1200.00, 'closed'),
    (17002, 9002, 101, 'P1', 42, 4600.00, 'open'),
    (17003, 9003, 104, 'P1', 36, 3800.00, 'closed')
ON CONFLICT (ticket_id) DO NOTHING;

INSERT INTO fact_equipment_telemetry (telemetry_id, part_ref_id, client_code, alarm_type, peak_temp_c, vibration_mm_s, alarm_date) VALUES
    (18001, 303, 101, '过热预警', 96.50, 3.20, '2026-10-18'),
    (18002, 303, 101, '过热预警', 102.80, 4.10, '2026-11-08'),
    (18003, 304, 104, '油压跌落', 78.40, 7.85, '2026-11-12'),
    (18004, 301, 103, '高频谐振', 65.20, 6.40, '2026-11-15')
ON CONFLICT (telemetry_id) DO NOTHING;

COMMIT;
