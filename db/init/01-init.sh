#!/bin/bash
# Runs automatically on first start of an empty data volume. Idempotent, so the admin can
# also apply it to an existing database (role limits need CREATEROLE, which the app role
# lacks; see docs/05):  docker compose exec -T db bash /docker-entrypoint-initdb.d/01-init.sh
set -euo pipefail
: "${AUDIT_DB_USER:?AUDIT_DB_USER is not set}" "${AUDIT_DB_PASSWORD:?AUDIT_DB_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 -q --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v audit_user="$AUDIT_DB_USER" -v audit_pass="$AUDIT_DB_PASSWORD" <<'SQL'
-- Required by EXCLUDE constraints on class_schedules / member_subscriptions (docs/02, K3–K4)
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- Login role for the autocommit `audit_log` connection (docs/01 §5, docs/05).
-- Column grants on query_logs are added by the Django migration that creates it
-- (apps/audit/migrations/0003). Create or (re)assert the role without echoing the password.
SELECT format('CREATE ROLE %I', :'audit_user')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'audit_user') \gexec
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER CONNECTION LIMIT 20 PASSWORD %L',
              :'audit_user', :'audit_pass') \gexec
-- An audit write must never hold up a business request for long (docs/05).
SELECT format('ALTER ROLE %I SET statement_timeout = %L', :'audit_user', '2s') \gexec
GRANT CONNECT ON DATABASE :"DBNAME" TO :"audit_user";
GRANT USAGE ON SCHEMA public TO :"audit_user";
SQL
