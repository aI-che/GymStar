-- Local business day and wall-clock time (docs/04 K15). Django opens every session in UTC,
-- so SQL objects never compare business dates with bare CURRENT_DATE / now(). The time
-- zone name is written only here. Both are STABLE: constant within one statement.
CREATE OR REPLACE FUNCTION fn_local_today() RETURNS date
LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT (now() AT TIME ZONE 'Europe/Istanbul')::date $$;

CREATE OR REPLACE FUNCTION fn_local_now() RETURNS timestamp without time zone
LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT now() AT TIME ZONE 'Europe/Istanbul' $$;
