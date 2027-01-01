-- SP 1 (docs/02 §3; PDF signature, C3; docs/04 K16, K18, K30, K32): subscription + receipt in
-- one atomic step. The caller's transaction (audited_atomic) owns COMMIT/ROLLBACK; nothing
-- here commits, so a failure anywhere leaves neither row behind.
--
-- Lock order: the member's users row (FOR NO KEY UPDATE) first, so calls for the same member
-- queue instead of deadlocking; then the member's current subscription (FOR UPDATE). The plan
-- is read once and not locked; the staff row is not locked.
-- New period: start = today, or max(current end_date + 1, today) when the member has an
-- Active/Frozen subscription (end_date inclusive, K16); end = start + duration_days (PDF).
-- The row is opened Pending; the Membership receipt fires Trigger 4, which makes it Active.
-- Refusals: SQLSTATE GM001 with a bare code as MESSAGE (K32 (1)); no values in the message.
-- An input p_subscription_id is ignored and overwritten (INOUT carries the new id back).
CREATE OR REPLACE PROCEDURE sp_enroll_or_renew_member(
    p_member_id BIGINT,
    p_plan_id BIGINT,
    p_payment_method VARCHAR,
    p_staff_id BIGINT,
    INOUT p_subscription_id BIGINT DEFAULT NULL
)
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_member_active boolean;
    v_member_role   text;
    v_plan          membership_plans%ROWTYPE;
    v_today         date := fn_local_today();
    v_current_end   date;
    v_start         date;
BEGIN
    p_subscription_id := NULL;

    SELECT u.is_active, r.role_name INTO v_member_active, v_member_role
      FROM users u JOIN roles r ON r.role_id = u.role_id
     WHERE u.user_id = p_member_id
       FOR NO KEY UPDATE OF u;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'member_not_found';
    END IF;
    IF NOT v_member_active OR v_member_role <> 'Member' THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'member_not_eligible';
    END IF;

    SELECT * INTO v_plan FROM membership_plans WHERE plan_id = p_plan_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'plan_not_found';
    END IF;
    IF NOT v_plan.is_active THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'plan_inactive';
    END IF;

    IF p_staff_id IS NOT NULL THEN
        PERFORM 1
           FROM users u JOIN roles r ON r.role_id = u.role_id
          WHERE u.user_id = p_staff_id AND u.is_active
            AND r.role_name IN ('Owner', 'Manager', 'Receptionist');
        IF NOT FOUND THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'staff_not_allowed';
        END IF;
    ELSIF p_payment_method = 'Cash' THEN  -- online purchase (K18): card or transfer only
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'online_cash_not_allowed';
    END IF;

    SELECT end_date INTO v_current_end
      FROM member_subscriptions
     WHERE member_id = p_member_id AND status IN ('Active', 'Frozen')
     ORDER BY end_date DESC
     LIMIT 1
       FOR UPDATE;
    v_start := CASE
        WHEN v_current_end IS NULL THEN v_today
        ELSE GREATEST(v_current_end + 1, v_today)
    END;

    INSERT INTO member_subscriptions
        (member_id, plan_id, start_date, end_date, status, remaining_pt_sessions)
    VALUES
        (p_member_id, p_plan_id, v_start, v_start + v_plan.duration_days, 'Pending',
         v_plan.includes_pt_sessions)
    RETURNING subscription_id INTO p_subscription_id;

    -- The payment method list is not repeated here: the payments CHECK is the only source.
    INSERT INTO payments_and_pos
        (member_id, subscription_id, staff_id, transaction_type, item_description, amount,
         payment_method)
    VALUES
        (p_member_id, p_subscription_id, p_staff_id, 'Membership', v_plan.plan_name,
         v_plan.price, p_payment_method);
END
$$;
