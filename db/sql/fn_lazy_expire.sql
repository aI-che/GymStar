-- Lazy expiry (docs/04 K32 (5), K17 step 2, PDF Trigger 3): an Active subscription whose
-- inclusive end_date (K16) is before the local today is Expired. Status only; Pending and
-- Frozen rows are never touched (a freeze always ends before end_date and is unfrozen first).
-- Called by Trigger 3 (check-in, card E) and `manage.py subscriptions_expire`.
-- p_member_id NULL = every member (the daily command). Returns the number of rows changed.
CREATE OR REPLACE FUNCTION fn_lazy_expire(p_member_id bigint) RETURNS integer
LANGUAGE plpgsql VOLATILE
AS $$
DECLARE
    changed integer;
BEGIN
    UPDATE member_subscriptions
       SET status = 'Expired'
     WHERE status = 'Active'
       AND end_date < fn_local_today()
       AND (p_member_id IS NULL OR member_id = p_member_id);
    GET DIAGNOSTICS changed = ROW_COUNT;
    RETURN changed;
END
$$;
