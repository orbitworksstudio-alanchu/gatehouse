CREATE TABLE events (
    id text COLLATE "C" PRIMARY KEY,
    organization_id text COLLATE "C" NOT NULL REFERENCES organizations(id),
    title text NOT NULL,
    description text NOT NULL,
    timezone text NOT NULL,
    starts_at_local timestamp NOT NULL,
    ends_at_local timestamp NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL CHECK (ends_at > starts_at),
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'cancelled')),
    cover_url text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX events_organization_page ON events (organization_id, created_at, id);
CREATE INDEX events_public_page ON events (created_at, id) WHERE status = 'published';
CREATE INDEX events_public_org_page ON events (organization_id, created_at, id) WHERE status = 'published';

CREATE TABLE ticket_types (
    id text COLLATE "C" PRIMARY KEY,
    event_id text COLLATE "C" NOT NULL REFERENCES events(id),
    name text NOT NULL,
    price_cents bigint NOT NULL CHECK (price_cents BETWEEN 0 AND 100000000),
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000000),
    max_per_order integer NOT NULL DEFAULT 10 CHECK (max_per_order BETWEEN 1 AND 1000),
    sales_start timestamptz,
    sales_end timestamptz,
    held integer NOT NULL DEFAULT 0,
    sold integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (held BETWEEN 0 AND quantity AND sold BETWEEN 0 AND quantity - held)
);

CREATE INDEX ticket_types_event_lookup ON ticket_types (event_id, created_at, id);
