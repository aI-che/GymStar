-- Local wall-clock time of an instant (docs/04 K15, K31): Europe/Istanbul, whatever the
-- session TimeZone is. View 1 buckets payments_and_pos.paid_at by local month with it.
-- IMMUTABLE like PostgreSQL's own timezone(text, timestamptz). Do NOT build an expression
-- index on it: a tzdata update would silently invalidate the index (paid_at index stays).
CREATE OR REPLACE FUNCTION fn_to_local(p_ts timestamptz) RETURNS timestamp without time zone
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT p_ts AT TIME ZONE 'Europe/Istanbul' $$;
