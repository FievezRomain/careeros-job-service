-- migrate:up
ALTER TABLE discovery_search_projections
    ADD COLUMN match_event_position BIGINT NOT NULL DEFAULT 0;

ALTER TABLE discovery_outbox
    ADD COLUMN tenant_id VARCHAR(36),
    ADD COLUMN account_id VARCHAR(36),
    ADD COLUMN position BIGINT;

WITH ordered AS (
    SELECT event_id,
           payload ->> 'tenantId' AS tenant_id,
           payload ->> 'accountId' AS account_id,
           ROW_NUMBER() OVER (
               PARTITION BY payload ->> 'tenantId', payload ->> 'accountId'
               ORDER BY occurred_at, event_id
           ) AS position
    FROM discovery_outbox
)
UPDATE discovery_outbox AS target
SET tenant_id = ordered.tenant_id, account_id = ordered.account_id, position = ordered.position
FROM ordered
WHERE target.event_id = ordered.event_id;

UPDATE discovery_search_projections AS projection
SET match_event_position = latest.position
FROM (
    SELECT tenant_id, account_id, MAX(position) AS position
    FROM discovery_outbox
    GROUP BY tenant_id, account_id
) AS latest
WHERE projection.tenant_id = latest.tenant_id AND projection.account_id = latest.account_id;

ALTER TABLE discovery_outbox
    ALTER COLUMN tenant_id SET NOT NULL,
    ALTER COLUMN account_id SET NOT NULL,
    ALTER COLUMN position SET NOT NULL;
CREATE UNIQUE INDEX ux_discovery_outbox_owner_position
    ON discovery_outbox (tenant_id, account_id, position);

-- migrate:down
DROP INDEX ux_discovery_outbox_owner_position;
ALTER TABLE discovery_outbox
    DROP COLUMN position,
    DROP COLUMN account_id,
    DROP COLUMN tenant_id;
ALTER TABLE discovery_search_projections DROP COLUMN match_event_position;
