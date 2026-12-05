ALTER TABLE ticket_types ADD COLUMN seated boolean NOT NULL DEFAULT false;
ALTER TABLE ticket_types ADD CHECK (NOT seated OR quantity <= 5000);

CREATE TABLE seats (
    id text COLLATE "C" PRIMARY KEY,
    event_id text COLLATE "C" NOT NULL,
    ticket_type_id text COLLATE "C" NOT NULL,
    label text COLLATE "C" NOT NULL CHECK (label ~ '^[A-Za-z0-9-]{1,10}$'),
    label_key text COLLATE "C" GENERATED ALWAYS AS (upper(label)) STORED,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 5000),
    status text NOT NULL DEFAULT 'available' CHECK (status IN ('available', 'held', 'sold')),
    order_id text COLLATE "C",
    FOREIGN KEY (ticket_type_id, event_id) REFERENCES ticket_types(id, event_id),
    FOREIGN KEY (order_id, ticket_type_id) REFERENCES order_items(order_id, ticket_type_id),
    UNIQUE (ticket_type_id, label),
    UNIQUE (ticket_type_id, label_key),
    UNIQUE (ticket_type_id, ordinal),
    CHECK ((status = 'available') = (order_id IS NULL))
);
CREATE INDEX seats_order ON seats (order_id) WHERE order_id IS NOT NULL;

ALTER TABLE order_items ADD COLUMN seat_labels text[] NOT NULL DEFAULT '{}'
    CHECK (cardinality(seat_labels) IN (0, quantity));
ALTER TABLE tickets ADD COLUMN seat text COLLATE "C",
    ADD FOREIGN KEY (ticket_type_id, seat) REFERENCES seats(ticket_type_id, label),
    ADD CHECK (order_id IS NOT NULL OR seat IS NULL);
CREATE UNIQUE INDEX tickets_active_seat ON tickets (ticket_type_id, seat)
    WHERE seat IS NOT NULL AND status <> 'void';

CREATE TRIGGER tickets_seat_immutable BEFORE UPDATE OF seat ON tickets
    FOR EACH ROW WHEN (OLD.seat IS DISTINCT FROM NEW.seat)
    EXECUTE FUNCTION reject_history_change();
