-- Trigger 3 (docs/02 §3; PDF Trigger 3; docs/04 K17, K33 (4)-(5)): decide a check-in.
-- BEFORE INSERT ON attendance_checkins FOR EACH ROW. Never raises: the rejected row and the
-- lazy expiry are committed together. NEW.checkin_status is always overwritten; checkin_time
-- is left as given. "Today" is the local business day (fn_local_today(), K15).
--
-- Lock order (K33 (8)): the member's users row first (FOR NO KEY UPDATE, like SP 1), then
-- the lazy functions lock the member's subscription rows.
-- Decision: inactive member → Rejected_No_Sub (R6); an Active row covering today → Approved;
-- a Frozen row covering today → Rejected_Frozen (EXCLUDE: at most one such row); otherwise
-- the latest-started non-Pending row (start_date <= today; tie: higher subscription_id):
-- Cancelled → Rejected_Cancelled, Expired → Rejected_Expired, none → Rejected_No_Sub.
-- A NULL or unknown member_id gets Rejected_No_Sub without the lazy functions; the NOT NULL
-- constraint and the member FK reject that row.
CREATE OR REPLACE FUNCTION fn_validate_checkin_membership() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_active boolean;
    v_today  date;
    v_latest text;
BEGIN
    NEW.checkin_status := 'Rejected_No_Sub';
    IF NEW.member_id IS NULL THEN
        RETURN NEW;  -- NULL would mean "every member" to the lazy functions
    END IF;

    SELECT is_active INTO v_active FROM users WHERE user_id = NEW.member_id FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    PERFORM fn_lazy_unfreeze(NEW.member_id);
    PERFORM fn_lazy_expire(NEW.member_id);

    IF NOT v_active THEN
        RETURN NEW;
    END IF;

    v_today := fn_local_today();
    IF EXISTS (SELECT 1 FROM member_subscriptions
                WHERE member_id = NEW.member_id AND status = 'Active'
                  AND start_date <= v_today AND end_date >= v_today) THEN
        NEW.checkin_status := 'Approved';
    ELSIF EXISTS (SELECT 1 FROM member_subscriptions
                   WHERE member_id = NEW.member_id AND status = 'Frozen'
                     AND start_date <= v_today AND end_date >= v_today) THEN
        NEW.checkin_status := 'Rejected_Frozen';
    ELSE
        SELECT status INTO v_latest
          FROM member_subscriptions
         WHERE member_id = NEW.member_id AND status <> 'Pending' AND start_date <= v_today
         ORDER BY start_date DESC, subscription_id DESC
         LIMIT 1;
        NEW.checkin_status := CASE v_latest
                                  WHEN 'Cancelled' THEN 'Rejected_Cancelled'
                                  WHEN 'Expired' THEN 'Rejected_Expired'
                                  ELSE 'Rejected_No_Sub'
                              END;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER trg_validate_checkin_membership
BEFORE INSERT ON attendance_checkins
FOR EACH ROW EXECUTE FUNCTION fn_validate_checkin_membership();
