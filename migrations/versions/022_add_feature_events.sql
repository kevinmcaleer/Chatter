-- Migration: Add feature_events for feature usage across the kevsrobots suite
-- Version: 022
-- Description: One row per thing someone did in Learn, Projects, BetterCAD or Snakie
--              (POST /analytics/events). No IP address is kept; internal marks
--              events sent from an address in excluded_ips.
-- Chatter's startup create_all also makes this table, so this is a safety net that
-- adds the composite indexes the summary uses.

BEGIN;

CREATE TABLE IF NOT EXISTS feature_events (
    id SERIAL PRIMARY KEY,
    occurred_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    app VARCHAR NOT NULL,
    event VARCHAR NOT NULL,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    visitor_id VARCHAR,
    session_id VARCHAR,
    path VARCHAR,
    props JSONB,
    internal BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS ix_feature_events_occurred_at ON feature_events(occurred_at);
CREATE INDEX IF NOT EXISTS ix_feature_events_app ON feature_events(app);
CREATE INDEX IF NOT EXISTS ix_feature_events_event ON feature_events(event);
CREATE INDEX IF NOT EXISTS ix_feature_events_user_id ON feature_events(user_id);
CREATE INDEX IF NOT EXISTS ix_feature_events_visitor_id ON feature_events(visitor_id);
-- "this app, these days": the per-app summary and daily counts.
CREATE INDEX IF NOT EXISTS ix_feature_events_app_occurred_at ON feature_events(app, occurred_at);

COMMENT ON TABLE feature_events IS 'Feature usage events from the kevsrobots suite apps';
COMMENT ON COLUMN feature_events.app IS 'learn, projects, bettercad or snakie';
COMMENT ON COLUMN feature_events.event IS 'Dotted event name, e.g. project.created, code.run';
COMMENT ON COLUMN feature_events.visitor_id IS 'Random id kept in the browser, for counting people who are not signed in';
COMMENT ON COLUMN feature_events.internal IS 'Sent from an address in excluded_ips; left out of the summary by default';

INSERT INTO schema_version (version, description, applied_at)
VALUES (22, 'Add feature_events (feature usage tracking)', NOW())
ON CONFLICT DO NOTHING;

COMMIT;
