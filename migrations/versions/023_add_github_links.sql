-- Migration: Connect GitHub to a kevsrobots account
-- Version: 023
-- Description: One GitHub account per kevsrobots account (app/github_link.py). The two token columns
--              are encrypted with GITHUB_LINK_KEY, which is never in the database.
-- Chatter's startup create_all makes the table and seed_clients gives Snakie the new scope, so this is a
-- safety net that also records the version. Safe to run twice.

BEGIN;

CREATE TABLE IF NOT EXISTS github_links (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    github_id BIGINT NOT NULL UNIQUE,
    login VARCHAR(100) NOT NULL,
    access_token_enc VARCHAR NOT NULL,
    refresh_token_enc VARCHAR,
    access_expires_at TIMESTAMP,
    refreshed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    show_on_profile BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_used_at TIMESTAMP
);

COMMENT ON TABLE github_links IS 'The GitHub account someone connected to their kevsrobots account';
COMMENT ON COLUMN github_links.access_token_enc IS 'Encrypted GitHub access token (8 hours)';
COMMENT ON COLUMN github_links.refresh_token_enc IS 'Encrypted GitHub refresh token, never sent to an app';

UPDATE oauth_clients SET scopes = scopes || ' github'
WHERE client_id = 'snakie' AND NOT (' ' || scopes || ' ' LIKE '% github %');

INSERT INTO schema_version (version, description, applied_at)
VALUES (23, 'Add github_links (connect GitHub to a kevsrobots account)', NOW())
ON CONFLICT DO NOTHING;

COMMIT;
