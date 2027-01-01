#!/bin/bash
# Least-privilege login role for the Django `default` connection (docs/06).
# Runs automatically on an empty volume; idempotent, so it can also be applied
# to an existing database:  docker compose exec -T db bash /docker-entrypoint-initdb.d/02-app-role.sh
set -euo pipefail
: "${APP_DB_USER:?APP_DB_USER is not set}" "${APP_DB_PASSWORD:?APP_DB_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 -q --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v app_user="$APP_DB_USER" -v app_pass="$APP_DB_PASSWORD" <<'SQL'
-- Create or (re)assert the role without ever echoing the password.
SELECT format('CREATE ROLE %I', :'app_user')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user') \gexec
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 50 PASSWORD %L',
              :'app_user', :'app_pass') \gexec

-- Nobody connects or creates temp tables unless granted explicitly.
REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
REVOKE ALL ON DATABASE postgres FROM PUBLIC;
REVOKE ALL ON DATABASE template1 FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO :"app_user";

-- Django migrations create the 16 tables, triggers, views and procedures,
-- so the app role owns its objects in `public` (USAGE + CREATE, nothing else).
GRANT USAGE, CREATE ON SCHEMA public TO :"app_user";
SQL

# Future databases (e.g. the pytest test DB) inherit btree_gist from template1.
psql -v ON_ERROR_STOP=1 -q --username "$POSTGRES_USER" --dbname template1 \
     -c 'CREATE EXTENSION IF NOT EXISTS btree_gist;'
