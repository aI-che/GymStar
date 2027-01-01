#!/bin/bash
# Least-privilege role for pytest-django (docs/06). It may create and drop its own
# throwaway test database, but cannot connect to the real `gymmng` database.
# Idempotent:  docker compose exec -T db bash /docker-entrypoint-initdb.d/03-test-role.sh
set -euo pipefail
: "${TEST_DB_USER:?TEST_DB_USER is not set}" "${TEST_DB_PASSWORD:?TEST_DB_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 -q --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v test_user="$TEST_DB_USER" -v test_pass="$TEST_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I', :'test_user')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'test_user') \gexec
-- CREATEDB is the only elevated attribute: pytest-django creates/drops test_<db>.
SELECT format('ALTER ROLE %I LOGIN NOSUPERUSER CREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 10 PASSWORD %L',
              :'test_user', :'test_pass') \gexec
-- Django opens its "no-db" connection to `postgres` to run CREATE/DROP DATABASE.
GRANT CONNECT ON DATABASE postgres TO :"test_user";
-- Deliberately NO grant on the real database:
REVOKE ALL ON DATABASE :"DBNAME" FROM :"test_user";
SQL
