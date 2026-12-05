-- A08: webhook subscriptions, logical deliveries, attempts and commit-time recipient capture.

-- Explicit API resource objects for webhook bodies. `payload` keeps the D15 contract unchanged.
-- Historical rows receive an empty object and never produce deliveries (see the trigger below).
ALTER TABLE outbox ADD COLUMN resources jsonb NOT NULL DEFAULT '{}'
    CHECK (jsonb_typeof(resources) = 'object');

CREATE TABLE webhook_subscriptions (
    id text COLLATE "C" PRIMARY KEY,
    organization_id text COLLATE "C" NOT NULL REFERENCES organizations (id),
    -- Creator identity survives organization removal; it references the user, not the membership.
    created_by text COLLATE "C" NOT NULL REFERENCES users (id),
    -- Fixed at creation: owners create organization-wide rows, leads create creator-scoped rows.
    scope text NOT NULL CHECK (scope IN ('organization', 'lead')),
    url text NOT NULL CHECK (char_length(url) BETWEEN 1 AND 2048),
    events text[] NOT NULL CHECK (
        cardinality(events) BETWEEN 1 AND 5 AND array_position(events, NULL) IS NULL
        AND events <@ ARRAY['order.paid', 'order.refunded', 'ticket.checked_in',
                            'waitlist.promoted', 'event.cancelled']::text[]
    ),
    -- AES-256-GCM ciphertext (nonce || ciphertext), bound to the subscription ID. Erased on delete.
    secret_ciphertext bytea,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    deleted_at timestamptz,
    CHECK ((deleted_at IS NULL) = (secret_ciphertext IS NOT NULL))
);

CREATE INDEX webhook_subscriptions_page ON webhook_subscriptions (organization_id, created_at, id)
    WHERE deleted_at IS NULL;
CREATE INDEX webhook_subscriptions_creator ON webhook_subscriptions (organization_id, created_by, created_at, id)
    WHERE deleted_at IS NULL;

-- One logical delivery per (logical event, subscription), captured inside the event's transaction.
CREATE TABLE webhook_deliveries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    outbox_id text COLLATE "C" NOT NULL REFERENCES outbox (id),
    subscription_id text COLLATE "C" NOT NULL REFERENCES webhook_subscriptions (id),
    topic text NOT NULL,
    -- The exact body bytes (UTF-8) sent and signed on every attempt.
    body text NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'succeeded', 'failed', 'cancelled')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
    next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_token text COLLATE "C",
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    UNIQUE (outbox_id, subscription_id),
    CHECK ((lease_token IS NULL) = (lease_until IS NULL)),
    CHECK ((status = 'pending') = (completed_at IS NULL))
);

CREATE INDEX webhook_deliveries_due ON webhook_deliveries (next_attempt_at, id) WHERE status = 'pending';
CREATE INDEX webhook_deliveries_subscription ON webhook_deliveries (subscription_id) WHERE status = 'pending';

CREATE TABLE webhook_attempts (
    id text COLLATE "C" PRIMARY KEY,
    delivery_id bigint NOT NULL REFERENCES webhook_deliveries (id),
    subscription_id text COLLATE "C" NOT NULL REFERENCES webhook_subscriptions (id),
    attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 5),
    -- Null when no HTTP response was received.
    status_code integer CHECK (status_code BETWEEN 100 AND 599),
    outcome text NOT NULL DEFAULT 'in_progress' CHECK (outcome IN ('in_progress', 'succeeded', 'failed')),
    error text CHECK (error IN (
        'http_status', 'redirect', 'timeout', 'connection_error', 'tls_error', 'dns_error',
        'forbidden_destination', 'protocol_error', 'interrupted'
    )),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completed_at timestamptz,
    UNIQUE (delivery_id, attempt),
    CHECK ((outcome = 'in_progress') = (completed_at IS NULL)),
    CHECK (outcome <> 'succeeded' OR (status_code BETWEEN 200 AND 299 AND error IS NULL)),
    CHECK (outcome <> 'failed' OR error IS NOT NULL)
);

CREATE INDEX webhook_attempts_page ON webhook_attempts (subscription_id, created_at, id);

-- Users who lead a team: leads of the team itself or of any ancestor. Shared by the Python
-- `teams.access.event_leads` primitive and the capture trigger so there is one definition.
CREATE FUNCTION gatehouse_team_leads(team text) RETURNS TABLE (user_id text)
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE up (id, parent) AS (
        SELECT id, parent_team_id FROM teams WHERE id = team
        UNION ALL
        SELECT t.id, t.parent_team_id FROM teams t JOIN up ON t.id = up.parent
    )
    SELECT DISTINCT tm.user_id FROM team_memberships tm JOIN up ON up.id = tm.team_id
    WHERE tm.role = 'lead'
$$;

-- Eligibility fence: one advisory key per organization in the two-int4 key space
-- (separate from the bigint event keys and from the migration key 1195463749/1).
-- Writers that change who is eligible take it EXCLUSIVE; capture takes it SHARED at commit.
CREATE FUNCTION webhook_eligibility_fence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM pg_advisory_xact_lock(1195463750, hashtext(OLD.organization_id));
        RETURN OLD;
    END IF;
    PERFORM pg_advisory_xact_lock(1195463750, hashtext(NEW.organization_id));
    RETURN NEW;
END
$$;

CREATE TRIGGER team_memberships_webhook_fence BEFORE INSERT OR UPDATE OR DELETE ON team_memberships
    FOR EACH ROW EXECUTE FUNCTION webhook_eligibility_fence();
CREATE TRIGGER teams_webhook_fence BEFORE UPDATE OF parent_team_id OR DELETE ON teams
    FOR EACH ROW EXECUTE FUNCTION webhook_eligibility_fence();
CREATE TRIGGER memberships_webhook_fence BEFORE DELETE ON memberships
    FOR EACH ROW EXECUTE FUNCTION webhook_eligibility_fence();
CREATE TRIGGER webhook_subscriptions_fence BEFORE INSERT OR UPDATE ON webhook_subscriptions
    FOR EACH ROW EXECUTE FUNCTION webhook_eligibility_fence();

-- Commit-time recipient capture. The deferred trigger runs after every statement of the
-- producing transaction, takes the fence SHARED (no further locks follow it) and then inserts
-- every eligible delivery in one statement, so subscriptions, membership, team ancestry and
-- event assignment are read from one snapshot that no eligibility writer can change before commit.
CREATE FUNCTION webhook_capture() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.topic NOT IN ('order.paid', 'order.refunded', 'ticket.checked_in',
                         'waitlist.promoted', 'event.cancelled') THEN
        RETURN NULL;
    END IF;
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'webhook recipient capture requires READ COMMITTED';
    END IF;
    PERFORM pg_advisory_xact_lock_shared(1195463750, hashtext(NEW.organization_id));
    INSERT INTO webhook_deliveries (outbox_id, subscription_id, topic, body)
    SELECT NEW.id, s.id, NEW.topic, jsonb_build_object(
        'id', NEW.id,
        'type', NEW.topic,
        'created_at', to_char(NEW.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'data', NEW.payload || NEW.resources
    )::text
    FROM webhook_subscriptions s
    WHERE s.organization_id = NEW.organization_id AND s.deleted_at IS NULL
      AND NEW.topic = ANY (s.events)
      AND (s.scope = 'organization' OR s.created_by IN (
          SELECT leads.user_id FROM events e CROSS JOIN LATERAL gatehouse_team_leads(e.team_id) leads
          WHERE e.id = NEW.payload->>'event_id' AND e.organization_id = NEW.organization_id
      ))
    ON CONFLICT (outbox_id, subscription_id) DO NOTHING;
    RETURN NULL;
END
$$;

CREATE CONSTRAINT TRIGGER outbox_webhook_capture AFTER INSERT ON outbox
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION webhook_capture();
