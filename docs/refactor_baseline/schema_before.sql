CREATE TABLE accounts (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	code VARCHAR(10) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	type VARCHAR(10) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, code), 
	CONSTRAINT uq_accounts_tenant_id UNIQUE (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_accounts_tenant_id ON accounts (tenant_id);

CREATE TABLE audit_log (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	entity VARCHAR(30) NOT NULL, 
	entity_id INTEGER NOT NULL, 
	action VARCHAR(30) NOT NULL, 
	detail JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_audit_entity ON audit_log (tenant_id, entity, entity_id);

CREATE INDEX ix_audit_log_tenant_id ON audit_log (tenant_id);

CREATE TABLE bom_lines (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	bom_id INTEGER NOT NULL, 
	component_id INTEGER NOT NULL, 
	qty NUMERIC(18, 4) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT fk_bom_lines_bom_id FOREIGN KEY(tenant_id, bom_id) REFERENCES boms (tenant_id, id), 
	CONSTRAINT fk_bom_lines_component_id FOREIGN KEY(tenant_id, component_id) REFERENCES items (tenant_id, id)
);

CREATE INDEX ix_bom_lines_bom ON bom_lines (bom_id);

CREATE TABLE boms (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	item_id INTEGER NOT NULL, 
	output_qty NUMERIC(18, 4) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, item_id), 
	CONSTRAINT uq_boms_tenant_id UNIQUE (tenant_id, id), 
	CONSTRAINT fk_boms_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES items (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_boms_tenant_id ON boms (tenant_id);

CREATE TABLE doc_counters (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	prefix VARCHAR(10) NOT NULL, 
	last INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, prefix), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE TABLE idempotency_keys (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	scope VARCHAR(60) NOT NULL, 
	key VARCHAR(100) NOT NULL, 
	user_id INTEGER NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	response JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, scope, key)
);

CREATE INDEX ix_idempotency_keys_created_at ON idempotency_keys (created_at);

CREATE TABLE items (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	sku VARCHAR(50) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	uom VARCHAR(10) NOT NULL, 
	reorder_level NUMERIC(18, 4) NOT NULL, 
	sale_price NUMERIC(18, 2) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, sku), 
	CONSTRAINT uq_items_tenant_id UNIQUE (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_items_tenant_id ON items (tenant_id);

CREATE TABLE journal_entries (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	ref_type VARCHAR(20) NOT NULL, 
	ref_id INTEGER NOT NULL, 
	memo VARCHAR(200) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_journal_entries_tenant_id UNIQUE (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_journal_entries_tenant_id ON journal_entries (tenant_id);

CREATE INDEX ix_journal_ref ON journal_entries (tenant_id, ref_type, ref_id);

CREATE TABLE journal_lines (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	entry_id INTEGER NOT NULL, 
	account_id INTEGER NOT NULL, 
	debit NUMERIC(18, 2) NOT NULL, 
	credit NUMERIC(18, 2) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_journal_non_negative CHECK (debit >= 0 AND credit >= 0), 
	CONSTRAINT fk_journal_lines_entry_id FOREIGN KEY(tenant_id, entry_id) REFERENCES journal_entries (tenant_id, id), 
	CONSTRAINT fk_journal_lines_account_id FOREIGN KEY(tenant_id, account_id) REFERENCES accounts (tenant_id, id)
);

CREATE INDEX ix_journal_lines_account ON journal_lines (account_id);

CREATE INDEX ix_journal_lines_entry ON journal_lines (entry_id);

CREATE TABLE partners (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	gstin VARCHAR(20), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_partners_tenant_id UNIQUE (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_partners_tenant_id ON partners (tenant_id);

CREATE INDEX ix_partners_tenant_kind ON partners (tenant_id, kind);

CREATE TABLE po_lines (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	po_id INTEGER NOT NULL, 
	item_id INTEGER NOT NULL, 
	qty NUMERIC(18, 4) NOT NULL, 
	unit_price NUMERIC(18, 2) NOT NULL, 
	received_qty NUMERIC(18, 4) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_po_qty CHECK (qty > 0), 
	CONSTRAINT ck_po_price CHECK (unit_price >= 0), 
	CONSTRAINT fk_po_lines_po_id FOREIGN KEY(tenant_id, po_id) REFERENCES purchase_orders (tenant_id, id), 
	CONSTRAINT fk_po_lines_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES items (tenant_id, id)
);

CREATE INDEX ix_po_lines_po ON po_lines (po_id);

CREATE TABLE production_orders (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	number VARCHAR(30) NOT NULL, 
	item_id INTEGER NOT NULL, 
	warehouse_id INTEGER NOT NULL, 
	qty NUMERIC(18, 4) NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	cost NUMERIC(18, 2) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, number), 
	CONSTRAINT fk_production_orders_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES items (tenant_id, id), 
	CONSTRAINT fk_production_orders_warehouse_id FOREIGN KEY(tenant_id, warehouse_id) REFERENCES warehouses (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_mo_tenant_status ON production_orders (tenant_id, status);

CREATE INDEX ix_production_orders_tenant_id ON production_orders (tenant_id);

CREATE TABLE purchase_orders (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	number VARCHAR(30) NOT NULL, 
	vendor_id INTEGER NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	total NUMERIC(18, 2) NOT NULL, 
	paid NUMERIC(18, 2) DEFAULT '0' NOT NULL, 
	created_by INTEGER NOT NULL, 
	approved_by INTEGER, 
	approved_at TIMESTAMP WITH TIME ZONE, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, number), 
	CONSTRAINT uq_purchase_orders_tenant_id UNIQUE (tenant_id, id), 
	CONSTRAINT fk_purchase_orders_vendor_id FOREIGN KEY(tenant_id, vendor_id) REFERENCES partners (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_po_tenant_status ON purchase_orders (tenant_id, status);

CREATE INDEX ix_po_vendor_approved ON purchase_orders (tenant_id, vendor_id, approved_at);

CREATE INDEX ix_purchase_orders_tenant_id ON purchase_orders (tenant_id);

CREATE TABLE sales_orders (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	number VARCHAR(30) NOT NULL, 
	customer_id INTEGER NOT NULL, 
	warehouse_id INTEGER NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	net_total NUMERIC(18, 2) NOT NULL, 
	tax_total NUMERIC(18, 2) NOT NULL, 
	paid NUMERIC(18, 2) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, number), 
	CONSTRAINT uq_sales_orders_tenant_id UNIQUE (tenant_id, id), 
	CONSTRAINT fk_sales_orders_customer_id FOREIGN KEY(tenant_id, customer_id) REFERENCES partners (tenant_id, id), 
	CONSTRAINT fk_sales_orders_warehouse_id FOREIGN KEY(tenant_id, warehouse_id) REFERENCES warehouses (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_sales_orders_tenant_id ON sales_orders (tenant_id);

CREATE INDEX ix_so_tenant_status ON sales_orders (tenant_id, status);

CREATE TABLE so_lines (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	so_id INTEGER NOT NULL, 
	item_id INTEGER NOT NULL, 
	qty NUMERIC(18, 4) NOT NULL, 
	unit_price NUMERIC(18, 2) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_so_qty CHECK (qty > 0), 
	CONSTRAINT fk_so_lines_so_id FOREIGN KEY(tenant_id, so_id) REFERENCES sales_orders (tenant_id, id), 
	CONSTRAINT fk_so_lines_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES items (tenant_id, id)
);

CREATE INDEX ix_so_lines_so ON so_lines (so_id);

CREATE TABLE stock_balances (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	item_id INTEGER NOT NULL, 
	warehouse_id INTEGER NOT NULL, 
	qty NUMERIC(18, 4) NOT NULL, 
	value NUMERIC(18, 2) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, item_id, warehouse_id), 
	CONSTRAINT ck_stock_non_negative CHECK (qty >= 0), 
	CONSTRAINT fk_stock_balances_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES items (tenant_id, id), 
	CONSTRAINT fk_stock_balances_warehouse_id FOREIGN KEY(tenant_id, warehouse_id) REFERENCES warehouses (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_stock_balances_tenant_id ON stock_balances (tenant_id);

CREATE TABLE stock_ledger (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	item_id INTEGER NOT NULL, 
	warehouse_id INTEGER NOT NULL, 
	qty_delta NUMERIC(18, 4) NOT NULL, 
	value_delta NUMERIC(18, 2) NOT NULL, 
	ref_type VARCHAR(20) NOT NULL, 
	ref_id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT fk_stock_ledger_item_id FOREIGN KEY(tenant_id, item_id) REFERENCES items (tenant_id, id), 
	CONSTRAINT fk_stock_ledger_warehouse_id FOREIGN KEY(tenant_id, warehouse_id) REFERENCES warehouses (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_ledger_item ON stock_ledger (tenant_id, item_id, warehouse_id);

CREATE INDEX ix_ledger_ref ON stock_ledger (tenant_id, ref_type, ref_id);

CREATE TABLE tenants (
	id SERIAL NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	po_approval_threshold NUMERIC(18, 2) NOT NULL, 
	gst_rate NUMERIC(5, 2) NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE users (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	email VARCHAR(200) NOT NULL, 
	password_hash VARCHAR(100) NOT NULL, 
	role VARCHAR(20) NOT NULL, 
	active BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id), 
	UNIQUE (email)
);

CREATE INDEX ix_users_tenant_id ON users (tenant_id);

CREATE TABLE warehouses (
	id SERIAL NOT NULL, 
	tenant_id INTEGER NOT NULL, 
	code VARCHAR(20) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (tenant_id, code), 
	CONSTRAINT uq_warehouses_tenant_id UNIQUE (tenant_id, id), 
	FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);

CREATE INDEX ix_warehouses_tenant_id ON warehouses (tenant_id);
