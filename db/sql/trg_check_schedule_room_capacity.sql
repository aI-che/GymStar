-- Trigger 5 (docs/02 §3; docs/04 S2, K34 (2), (8)): a class fits its room and opens only in
-- an Open room. BEFORE INSERT OR UPDATE OF room_id, max_participants, schedule_date,
-- start_time, end_time, status ON class_schedules FOR EACH ROW. current_enrolled is not in
-- the column list: Trigger 2 (card G) never runs this.
--
-- Lock order (K34 (9)): the class row (being written) → the room row FOR SHARE, so a
-- concurrent capacity reduction or closing waits for this transaction (or vice versa).
-- Refusals: GM001 with a fixed code and no values (K32): room_not_found,
-- room_capacity_exceeded (INSERT, or room/max_participants changed), room_not_open (the row
-- is Scheduled and is new, moved, rescheduled or was not Scheduled before; U2).
-- Ending a class (→ Cancelled/Completed) without a room or size change is never refused and
-- takes no room lock.
CREATE OR REPLACE FUNCTION fn_check_schedule_room_capacity() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_capacity     smallint;
    v_room_status  text;
    v_size_changed boolean := true;   -- INSERT: everything is new
    v_slot_changed boolean := true;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        v_size_changed := NEW.room_id IS DISTINCT FROM OLD.room_id
            OR NEW.max_participants IS DISTINCT FROM OLD.max_participants;
        v_slot_changed := NEW.room_id IS DISTINCT FROM OLD.room_id
            OR NEW.schedule_date IS DISTINCT FROM OLD.schedule_date
            OR NEW.start_time IS DISTINCT FROM OLD.start_time
            OR NEW.end_time IS DISTINCT FROM OLD.end_time
            OR OLD.status IS DISTINCT FROM 'Scheduled';
        IF NOT v_size_changed AND (NEW.status IS DISTINCT FROM 'Scheduled' OR NOT v_slot_changed)
        THEN
            RETURN NEW;
        END IF;
    END IF;

    SELECT max_capacity, status INTO v_capacity, v_room_status
    FROM rooms_facilities WHERE room_id = NEW.room_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'room_not_found';
    END IF;

    IF v_size_changed AND NEW.max_participants > v_capacity THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'room_capacity_exceeded';
    END IF;

    IF NEW.status = 'Scheduled' AND v_slot_changed AND v_room_status <> 'Open' THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'room_not_open';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_check_schedule_room_capacity
BEFORE INSERT OR UPDATE OF room_id, max_participants, schedule_date, start_time, end_time, status
ON class_schedules
FOR EACH ROW EXECUTE FUNCTION fn_check_schedule_room_capacity();
