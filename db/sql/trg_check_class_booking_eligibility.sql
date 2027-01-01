-- Trigger 1 (docs/02 §3; PDF Trigger 1; docs/04 K12, K14, K35 (3); R1, R2, R6): may this
-- booking row be written? BEFORE INSERT OR UPDATE ON class_bookings FOR EACH ROW.
-- Refusals: GM001 with a fixed code and no values (K32).
--
-- (a) UPDATE of schedule_id/member_id → booking_key_immutable.
-- (b) Status transitions: Attended/No_Show → Booked/Cancelled → attendance_final (K14);
--     Cancelled → Attended/No_Show → invalid_transition; Attended ↔ No_Show is free.
-- (c) Eligibility, only for INSERT of Booked or UPDATE Cancelled → Booked (PDF guard):
--     class row FOR UPDATE (class_not_found) → Scheduled (class_not_scheduled) → not started,
--     local time (class_already_started) → the member's users row FOR NO KEY UPDATE
--     (member_not_found; not an active Member → member_not_eligible, R6) → fn_lazy_unfreeze
--     (K11; before any single subscription lock, K33 (10)) → an Active subscription covering
--     schedule_date (no_active_subscription; Frozen falls here, K12) → R1 weekly quota of the
--     plan: Booked/Attended bookings of non-cancelled classes in the same ISO week
--     (weekly_quota_reached; G-1) → current_enrolled >= max_participants (class_full).
-- (d) R2, UPDATE Booked → Cancelled: class row FOR UPDATE; started → cancel_after_start.
-- (e) Anything else returns NEW (attendance, other columns, seed rows that are not Booked).
--
-- Lock order (K35 (7)): an existing booking row (the UPDATE) → class_schedules → users →
-- member_subscriptions. The users lock also serialises R1 counts of one member.
CREATE OR REPLACE FUNCTION fn_check_class_booking_eligibility() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_class       class_schedules%ROWTYPE;
    v_active      boolean;
    v_role        text;
    v_quota       smallint;
    v_found       boolean;
    v_week_count  bigint;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.schedule_id IS DISTINCT FROM OLD.schedule_id
           OR NEW.member_id IS DISTINCT FROM OLD.member_id THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'booking_key_immutable';
        END IF;
        IF NEW.booking_status IS DISTINCT FROM OLD.booking_status THEN
            IF OLD.booking_status IN ('Attended', 'No_Show')
               AND NEW.booking_status IN ('Booked', 'Cancelled') THEN
                RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'attendance_final';
            END IF;
            IF OLD.booking_status = 'Cancelled'
               AND NEW.booking_status IN ('Attended', 'No_Show') THEN
                RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'invalid_transition';
            END IF;
        END IF;
    END IF;

    IF (TG_OP = 'INSERT' AND NEW.booking_status = 'Booked')
       OR (TG_OP = 'UPDATE' AND OLD.booking_status = 'Cancelled'
           AND NEW.booking_status = 'Booked') THEN
        SELECT * INTO v_class FROM class_schedules
         WHERE schedule_id = NEW.schedule_id FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'class_not_found';
        END IF;
        IF v_class.status <> 'Scheduled' THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'class_not_scheduled';
        END IF;
        IF v_class.schedule_date + v_class.start_time <= fn_local_now() THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'class_already_started';
        END IF;

        SELECT u.is_active, r.role_name INTO v_active, v_role
          FROM users u JOIN roles r ON r.role_id = u.role_id
         WHERE u.user_id = NEW.member_id
           FOR NO KEY UPDATE OF u;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'member_not_found';
        END IF;
        IF NOT v_active OR v_role <> 'Member' THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'member_not_eligible';
        END IF;

        PERFORM fn_lazy_unfreeze(NEW.member_id);

        SELECT true, p.max_classes_per_week INTO v_found, v_quota
          FROM member_subscriptions s JOIN membership_plans p ON p.plan_id = s.plan_id
         WHERE s.member_id = NEW.member_id AND s.status = 'Active'
           AND s.start_date <= v_class.schedule_date AND s.end_date >= v_class.schedule_date;
        IF v_found IS NULL THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'no_active_subscription';
        END IF;

        IF v_quota IS NOT NULL THEN
            SELECT count(*) INTO v_week_count
              FROM class_bookings b JOIN class_schedules c ON c.schedule_id = b.schedule_id
             WHERE b.member_id = NEW.member_id
               AND b.booking_status IN ('Booked', 'Attended')
               AND c.status <> 'Cancelled'
               AND date_trunc('week', c.schedule_date::timestamp)
                   = date_trunc('week', v_class.schedule_date::timestamp);
            IF v_week_count >= v_quota THEN
                RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'weekly_quota_reached';
            END IF;
        END IF;

        IF v_class.current_enrolled >= v_class.max_participants THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'class_full';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.booking_status = 'Booked' AND NEW.booking_status = 'Cancelled' THEN
        SELECT * INTO v_class FROM class_schedules
         WHERE schedule_id = NEW.schedule_id FOR UPDATE;
        IF v_class.schedule_date + v_class.start_time <= fn_local_now() THEN
            RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'cancel_after_start';
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_check_class_booking_eligibility
BEFORE INSERT OR UPDATE ON class_bookings
FOR EACH ROW EXECUTE FUNCTION fn_check_class_booking_eligibility();
