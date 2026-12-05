-- Composite keys enforce ownership of every event-scoped child.
ALTER TABLE events ADD UNIQUE (id, organization_id);
ALTER TABLE ticket_types ADD UNIQUE (id, event_id);

CREATE TABLE orders (
    id text COLLATE "C" PRIMARY KEY,
    user_id text COLLATE "C" NOT NULL REFERENCES users(id),
    organization_id text COLLATE "C" NOT NULL,
    event_id text COLLATE "C" NOT NULL,
    total_cents bigint NOT NULL CHECK (total_cents >= 0),
    idempotency_key text COLLATE "C" CHECK (idempotency_key ~ '^[ -~]{1,255}$'),
    status text NOT NULL CHECK (status IN (
        'pending', 'paid', 'cancelled', 'expired', 'partially_refunded', 'refunded'
    )),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (event_id, organization_id) REFERENCES events(id, organization_id),
    UNIQUE (id, event_id),
    UNIQUE (id, organization_id),
    CHECK (status <> 'pending' OR expires_at IS NOT NULL)
);

CREATE INDEX orders_buyer_page ON orders (user_id, created_at, id);
CREATE INDEX orders_org_page ON orders (organization_id, created_at, id);
CREATE INDEX orders_event_lookup ON orders (event_id, id);
CREATE INDEX orders_pending_expiry ON orders (expires_at, id) INCLUDE (event_id, organization_id)
    WHERE status = 'pending';
CREATE INDEX orders_event_pending_expiry ON orders (event_id, expires_at, id)
    WHERE status = 'pending';

CREATE TABLE order_items (
    order_id text COLLATE "C" NOT NULL,
    event_id text COLLATE "C" NOT NULL,
    ticket_type_id text COLLATE "C" NOT NULL,
    quantity integer NOT NULL CHECK (quantity > 0),
    unit_price_cents bigint NOT NULL CHECK (unit_price_cents >= 0),
    PRIMARY KEY (order_id, ticket_type_id),
    UNIQUE (order_id, ticket_type_id, unit_price_cents),
    FOREIGN KEY (order_id, event_id) REFERENCES orders(id, event_id),
    FOREIGN KEY (ticket_type_id, event_id) REFERENCES ticket_types(id, event_id)
);

CREATE TABLE tickets (
    id text COLLATE "C" PRIMARY KEY,
    event_id text COLLATE "C" NOT NULL,
    order_id text COLLATE "C",
    ticket_type_id text COLLATE "C" NOT NULL,
    holder_email text COLLATE "C" NOT NULL CHECK (holder_email <> '' AND holder_email = lower(holder_email)),
    holder_name text NOT NULL,
    code text COLLATE "C" NOT NULL UNIQUE,
    status text NOT NULL DEFAULT 'valid' CHECK (status IN ('valid', 'void', 'checked_in')),
    unit_price_cents bigint NOT NULL CHECK (unit_price_cents >= 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (ticket_type_id, event_id) REFERENCES ticket_types(id, event_id),
    FOREIGN KEY (order_id, event_id) REFERENCES orders(id, event_id),
    FOREIGN KEY (order_id, ticket_type_id, unit_price_cents)
        REFERENCES order_items(order_id, ticket_type_id, unit_price_cents),
    CHECK (order_id IS NOT NULL OR unit_price_cents = 0)
);

CREATE INDEX tickets_holder_page ON tickets (holder_email, created_at, id);
CREATE INDEX tickets_order_lookup ON tickets (order_id, created_at, id);
CREATE INDEX tickets_event_page ON tickets (event_id, created_at, id);

CREATE TABLE idempotency_records (
    user_id text COLLATE "C" NOT NULL REFERENCES users(id),
    operation text COLLATE "C" NOT NULL CHECK (operation <> ''),
    key text COLLATE "C" NOT NULL CHECK (key ~ '^[ -~]{1,255}$'),
    request_digest bytea NOT NULL CHECK (octet_length(request_digest) = 32),
    response_status smallint NOT NULL CHECK (response_status BETWEEN 200 AND 299),
    response_body json NOT NULL CHECK (json_typeof(response_body) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, operation, key)
);

CREATE TABLE ledger_entries (
    id text COLLATE "C" PRIMARY KEY,
    organization_id text COLLATE "C" NOT NULL,
    order_id text COLLATE "C" NOT NULL,
    type text NOT NULL CHECK (type IN ('payment', 'refund')),
    amount_cents bigint NOT NULL CHECK (amount_cents > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (order_id, organization_id) REFERENCES orders(id, organization_id)
);

CREATE UNIQUE INDEX ledger_one_payment ON ledger_entries (order_id) WHERE type = 'payment';
CREATE INDEX ledger_org_page ON ledger_entries (organization_id, created_at, id);
CREATE INDEX ledger_order_lookup ON ledger_entries (order_id, created_at, id);

CREATE FUNCTION reject_history_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Historical rows are immutable' USING ERRCODE = '55000';
END;
$$;

CREATE TRIGGER ledger_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger_entries
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER order_items_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON order_items
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();

CREATE TRIGGER orders_total_immutable BEFORE UPDATE OF total_cents ON orders
    FOR EACH ROW WHEN (OLD.total_cents IS DISTINCT FROM NEW.total_cents)
    EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER tickets_price_immutable BEFORE UPDATE OF unit_price_cents ON tickets
    FOR EACH ROW WHEN (OLD.unit_price_cents IS DISTINCT FROM NEW.unit_price_cents)
    EXECUTE FUNCTION reject_history_change();
