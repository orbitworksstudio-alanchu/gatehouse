ALTER TABLE tickets ADD COLUMN transfer_count integer NOT NULL DEFAULT 0
    CHECK (transfer_count BETWEEN 0 AND 3);

ALTER TABLE webhook_subscriptions DROP CONSTRAINT webhook_subscriptions_events_check;
ALTER TABLE webhook_subscriptions ADD CONSTRAINT webhook_subscriptions_events_check CHECK (
    cardinality(events) BETWEEN 1 AND 6 AND array_position(events, NULL) IS NULL
    AND events <@ ARRAY['order.paid', 'order.refunded', 'ticket.checked_in',
                        'waitlist.promoted', 'event.cancelled', 'ticket.transferred']::text[]
);

CREATE OR REPLACE FUNCTION webhook_capture() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.topic NOT IN ('order.paid', 'order.refunded', 'ticket.checked_in',
                         'waitlist.promoted', 'event.cancelled', 'ticket.transferred') THEN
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
