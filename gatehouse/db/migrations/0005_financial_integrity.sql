-- Refunds, ticket-level refund records, ledger linkage, FIFO waitlists and promotion provenance.
ALTER TABLE tickets ADD UNIQUE (id, order_id, unit_price_cents);

ALTER TABLE orders ADD COLUMN source text NOT NULL DEFAULT 'purchase'
    CHECK (source IN ('purchase', 'waitlist'));

CREATE TABLE refunds (
    id text COLLATE "C" PRIMARY KEY,
    organization_id text COLLATE "C" NOT NULL,
    event_id text COLLATE "C" NOT NULL,
    order_id text COLLATE "C" NOT NULL,
    reason text NOT NULL CHECK (reason IN ('refund', 'event_cancelled')),
    amount_cents bigint NOT NULL CHECK (amount_cents >= 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (order_id, organization_id) REFERENCES orders(id, organization_id),
    FOREIGN KEY (order_id, event_id) REFERENCES orders(id, event_id),
    UNIQUE (id, order_id)
);

CREATE INDEX refunds_order_lookup ON refunds (order_id, created_at, id);

-- The primary key admits each ticket into at most one refund, whichever path voids it.
CREATE TABLE refund_tickets (
    ticket_id text COLLATE "C" PRIMARY KEY,
    refund_id text COLLATE "C" NOT NULL,
    order_id text COLLATE "C" NOT NULL,
    unit_price_cents bigint NOT NULL CHECK (unit_price_cents >= 0),
    FOREIGN KEY (refund_id, order_id) REFERENCES refunds(id, order_id),
    FOREIGN KEY (ticket_id, order_id, unit_price_cents) REFERENCES tickets(id, order_id, unit_price_cents)
);

CREATE INDEX refund_tickets_refund ON refund_tickets (refund_id);

ALTER TABLE ledger_entries ADD COLUMN refund_id text COLLATE "C" REFERENCES refunds(id);
ALTER TABLE ledger_entries ADD CHECK ((type = 'refund') = (refund_id IS NOT NULL));
CREATE UNIQUE INDEX ledger_one_refund_entry ON ledger_entries (refund_id) WHERE refund_id IS NOT NULL;
CREATE INDEX ledger_org_totals ON ledger_entries (organization_id, type) INCLUDE (amount_cents);

CREATE TRIGGER refunds_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON refunds
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER refund_tickets_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON refund_tickets
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();

-- Identity values are assigned under the event lock, so they follow commit order per ticket type.
CREATE TABLE waitlist_entries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id text COLLATE "C" NOT NULL,
    ticket_type_id text COLLATE "C" NOT NULL,
    user_id text COLLATE "C" NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (ticket_type_id, event_id) REFERENCES ticket_types(id, event_id),
    UNIQUE (ticket_type_id, user_id)
);

CREATE INDEX waitlist_fifo ON waitlist_entries (ticket_type_id, id);
CREATE INDEX waitlist_event ON waitlist_entries (event_id);
CREATE INDEX tickets_event_status ON tickets (event_id, status);
CREATE INDEX orders_event_status ON orders (event_id, status, id);
