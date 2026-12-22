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
    status         VARCHAR(16)
);
COMMENT ON TABLE dim_suppliers IS '供应商维度表（评级、交期承诺、合格率）';
COMMENT ON COLUMN dim_suppliers.supplier_id IS '供应商唯一主键';
COMMENT ON COLUMN dim_suppliers.supplier_name IS '供应商名称';
COMMENT ON COLUMN dim_suppliers.region IS '供应商所在大区';
COMMENT ON COLUMN dim_suppliers.credit_score IS '供应商信用评分';
COMMENT ON COLUMN dim_suppliers.lead_time_days IS '平均交货周期(天)';
COMMENT ON COLUMN dim_suppliers.status IS '合作状态(active/suspended)';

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
