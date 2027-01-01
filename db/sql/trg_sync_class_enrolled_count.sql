-- Trigger 2 (docs/02 §3; PDF Trigger 2; docs/03 D2, docs/04 K14, K35 (4)): keep
-- class_schedules.current_enrolled = non-cancelled bookings of the class.
-- AFTER INSERT OR UPDATE OR DELETE ON class_bookings FOR EACH ROW.
--
-- delta = live(NEW) - live(OLD), live = booking_status <> 'Cancelled' (a missing row is not
-- live). delta 0 (attendance, other columns) leaves the class row alone: marking attendance
-- takes no class lock (FR-TRN-02). GREATEST(0, …) keeps the counter non-negative; no RAISE,
-- the CHECK class_schedules_enrolled_in_range is the last guard. current_enrolled is not in
-- Trigger 5's column list, so this UPDATE does not run it. schedule_id cannot change
-- (Trigger 1 booking_key_immutable).
CREATE OR REPLACE FUNCTION fn_sync_class_enrolled_count() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_delta integer := 0;
BEGIN
    IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.booking_status <> 'Cancelled' THEN
        v_delta := v_delta + 1;
    END IF;
    IF TG_OP IN ('UPDATE', 'DELETE') AND OLD.booking_status <> 'Cancelled' THEN
        v_delta := v_delta - 1;
    END IF;
    IF v_delta <> 0 THEN
        UPDATE class_schedules
           SET current_enrolled = GREATEST(0, current_enrolled + v_delta)
         WHERE schedule_id = CASE WHEN TG_OP = 'DELETE' THEN OLD.schedule_id
                                  ELSE NEW.schedule_id END;
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER trg_sync_class_enrolled_count
AFTER INSERT OR UPDATE OR DELETE ON class_bookings
FOR EACH ROW EXECUTE FUNCTION fn_sync_class_enrolled_count();
