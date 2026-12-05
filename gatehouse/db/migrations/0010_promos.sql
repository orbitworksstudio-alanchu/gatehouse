CREATE TABLE promo_codes (
    id text COLLATE "C" PRIMARY KEY,
    event_id text COLLATE "C" NOT NULL REFERENCES events(id),
    code text COLLATE "C" NOT NULL CHECK (code ~ '^[A-Z0-9-]{4,32}$'),
    discount_type text NOT NULL CHECK (discount_type IN ('percent', 'amount')),
    discount_value numeric NOT NULL CHECK (
        discount_value >= 1 AND discount_value = trunc(discount_value)
        AND (discount_type = 'amount' OR discount_value <= 100)
    ),
    max_redemptions numeric CHECK (max_redemptions >= 1 AND max_redemptions = trunc(max_redemptions)),
    starts_at timestamptz,
    ends_at timestamptz,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (starts_at IS NULL OR ends_at IS NULL OR ends_at > starts_at),
    UNIQUE (event_id, code),
    UNIQUE (id, event_id)
);
CREATE INDEX promo_codes_page ON promo_codes (event_id, created_at, id);

CREATE TABLE promo_ticket_types (
    promo_id text COLLATE "C" NOT NULL,
    event_id text COLLATE "C" NOT NULL,
    ticket_type_id text COLLATE "C" NOT NULL,
    PRIMARY KEY (promo_id, ticket_type_id),
    FOREIGN KEY (promo_id, event_id) REFERENCES promo_codes(id, event_id),
    FOREIGN KEY (ticket_type_id, event_id) REFERENCES ticket_types(id, event_id)
);

ALTER TABLE orders ADD UNIQUE (id, event_id, user_id);
CREATE TABLE promo_redemptions (
    order_id text COLLATE "C" PRIMARY KEY,
    promo_id text COLLATE "C" NOT NULL,
    event_id text COLLATE "C" NOT NULL,
    user_id text COLLATE "C" NOT NULL,
    UNIQUE (promo_id, user_id),
    FOREIGN KEY (promo_id, event_id) REFERENCES promo_codes(id, event_id),
    FOREIGN KEY (order_id, event_id, user_id) REFERENCES orders(id, event_id, user_id)
);
