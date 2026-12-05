ALTER TABLE events ADD COLUMN tax_rate_bps integer NOT NULL DEFAULT 0
    CHECK (tax_rate_bps BETWEEN 0 AND 2500);
ALTER TABLE ticket_types ADD COLUMN fee_cents bigint NOT NULL DEFAULT 0
    CHECK (fee_cents BETWEEN 0 AND 100000000);

ALTER TABLE orders
    ADD COLUMN subtotal_cents bigint NOT NULL DEFAULT 0 CHECK (subtotal_cents >= 0),
    ADD COLUMN discount_cents bigint NOT NULL DEFAULT 0 CHECK (discount_cents BETWEEN 0 AND subtotal_cents),
    ADD COLUMN fees_cents bigint NOT NULL DEFAULT 0 CHECK (fees_cents >= 0),
    ADD COLUMN tax_cents bigint NOT NULL DEFAULT 0 CHECK (tax_cents >= 0);
UPDATE orders SET subtotal_cents = total_cents;
ALTER TABLE orders ADD CHECK (total_cents = subtotal_cents - discount_cents + fees_cents + tax_cents);
CREATE TRIGGER orders_pricing_immutable
    BEFORE UPDATE OF subtotal_cents, discount_cents, fees_cents, tax_cents ON orders
    FOR EACH ROW WHEN (
        (OLD.subtotal_cents, OLD.discount_cents, OLD.fees_cents, OLD.tax_cents)
        IS DISTINCT FROM (NEW.subtotal_cents, NEW.discount_cents, NEW.fees_cents, NEW.tax_cents)
    ) EXECUTE FUNCTION reject_history_change();

ALTER TABLE order_items
    ADD COLUMN price_paid_cents bigint NOT NULL DEFAULT 0 CHECK (price_paid_cents BETWEEN 0 AND unit_price_cents),
    ADD COLUMN fee_cents bigint NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
    ADD COLUMN tax_cents bigint NOT NULL DEFAULT 0 CHECK (tax_cents >= 0);
-- The historical snapshots are backfilled exactly once, then protected by the same trigger.
ALTER TABLE order_items DISABLE TRIGGER order_items_immutable;
UPDATE order_items SET price_paid_cents = unit_price_cents;
ALTER TABLE order_items ENABLE TRIGGER order_items_immutable;

ALTER TABLE tickets
    ADD COLUMN price_paid_cents bigint NOT NULL DEFAULT 0 CHECK (price_paid_cents BETWEEN 0 AND unit_price_cents),
    ADD COLUMN fee_cents bigint NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
    ADD COLUMN tax_cents bigint NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
    ADD COLUMN refunded_cents bigint NOT NULL DEFAULT 0 CHECK (refunded_cents >= 0);
UPDATE tickets SET price_paid_cents = unit_price_cents;
UPDATE tickets AS t SET refunded_cents = r.unit_price_cents
    FROM refund_tickets AS r WHERE r.ticket_id = t.id;
ALTER TABLE tickets
    ADD CHECK (order_id IS NOT NULL OR fee_cents + tax_cents = 0),
    ADD CHECK (refunded_cents <= price_paid_cents + fee_cents + tax_cents),
    ADD CHECK (status = 'void' OR refunded_cents = 0);
CREATE TRIGGER tickets_pricing_immutable
    BEFORE UPDATE OF price_paid_cents, fee_cents, tax_cents ON tickets
    FOR EACH ROW WHEN (
        (OLD.price_paid_cents, OLD.fee_cents, OLD.tax_cents)
        IS DISTINCT FROM (NEW.price_paid_cents, NEW.fee_cents, NEW.tax_cents)
    ) EXECUTE FUNCTION reject_history_change();
