-- Lazy end of a freeze (docs/04 K11, docs/02 §3): a Frozen subscription whose real end
-- (freeze_end_date) has come is Active again from that day on. Called by Trigger 1
-- (booking, card G), Trigger 3 (check-in, card E) and `manage.py subscriptions_unfreeze`.
-- p_member_id NULL = every member (the daily command). Returns the number of rows changed.
CREATE OR REPLACE FUNCTION fn_lazy_unfreeze(p_member_id bigint) RETURNS integer
LANGUAGE plpgsql VOLATILE
AS $$
DECLARE
    changed integer;
BEGIN
    UPDATE member_subscriptions
       SET status = 'Active'
     WHERE status = 'Frozen'
       AND freeze_end_date <= fn_local_today()
       AND (p_member_id IS NULL OR member_id = p_member_id);
    GET DIAGNOSTICS changed = ROW_COUNT;
    RETURN changed;
END
$$;
