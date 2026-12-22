-- Rollback Migration 023: forgets every connected GitHub account. People stay approved on GitHub's side until they
-- remove Snakie at https://github.com/settings/applications.
BEGIN;
DROP TABLE IF EXISTS github_links;
UPDATE oauth_clients SET scopes = TRIM(REPLACE(' ' || scopes || ' ', ' github ', ' ')) WHERE client_id = 'snakie';
DELETE FROM schema_version WHERE version = 23;
COMMIT;
