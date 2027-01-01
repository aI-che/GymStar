-- fn_lazy_unfreeze / fn_lazy_expire, version 2 (docs/04 K33 (10), job E-LK): same rules and
-- results as fn_lazy_unfreeze.sql / fn_lazy_expire.sql, but the due rows are first locked
-- in subscription_id order (the MATERIALIZED CTE: Sort, then LockRows), then updated.
-- FOR NO KEY UPDATE is the lock the plain UPDATE took before (status is not a key column),
-- so FK checks holding FOR KEY SHARE on these rows are not waited for.
-- So the daily bulk run (p_member_id NULL) and a per-member call (Trigger 3, the services)
-- take row locks in one global order whatever plan each gets (seq scan = heap order, gist
-- index = index order), and cannot deadlock on two due rows of the same member.
-- A row that another transaction changed while we waited is re-checked (READ COMMITTED)
-- and dropped from the CTE when it is no longer due.
CREATE OR REPLACE FUNCTION fn_lazy_unfreeze(p_member_id bigint) RETURNS integer
LANGUAGE plpgsql VOLATILE
AS $$
DECLARE
    changed integer;
BEGIN
    WITH due AS MATERIALIZED (
        SELECT subscription_id
          FROM member_subscriptions
         WHERE status = 'Frozen'
           AND freeze_end_date <= fn_local_today()
           AND (p_member_id IS NULL OR member_id = p_member_id)
         ORDER BY subscription_id
           FOR NO KEY UPDATE
    )
    UPDATE member_subscriptions s
       SET status = 'Active'
      FROM due
     WHERE s.subscription_id = due.subscription_id;
    GET DIAGNOSTICS changed = ROW_COUNT;
    RETURN changed;
END
$$;

CREATE OR REPLACE FUNCTION fn_lazy_expire(p_member_id bigint) RETURNS integer
LANGUAGE plpgsql VOLATILE
AS $$
DECLARE
    changed integer;
BEGIN
    WITH due AS MATERIALIZED (
        SELECT subscription_id
          FROM member_subscriptions
         WHERE status = 'Active'
           AND end_date < fn_local_today()
           AND (p_member_id IS NULL OR member_id = p_member_id)
         ORDER BY subscription_id
           FOR NO KEY UPDATE
    )
    UPDATE member_subscriptions s
       SET status = 'Expired'
      FROM due
     WHERE s.subscription_id = due.subscription_id;
    GET DIAGNOSTICS changed = ROW_COUNT;
    RETURN changed;
END
$$;
