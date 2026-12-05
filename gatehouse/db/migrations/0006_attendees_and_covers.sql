ALTER TABLE tickets ADD COLUMN checked_in_at timestamptz;
ALTER TABLE tickets ADD CHECK (checked_in_at IS NULL OR status IN ('checked_in', 'void'));

ALTER TABLE ledger_entries DROP CONSTRAINT ledger_entries_amount_cents_check;
ALTER TABLE ledger_entries ADD CHECK (amount_cents > 0 OR (type = 'refund' AND amount_cents = 0));

CREATE TABLE event_covers (
    event_id text COLLATE "C" PRIMARY KEY REFERENCES events(id),
    media_type text NOT NULL CHECK (media_type IN ('image/png', 'image/jpeg')),
    content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 5242880)
);
