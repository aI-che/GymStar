-- Trigger 6 (docs/02 §3; docs/04 K34 (1), U1): a room's capacity cannot drop below a class
-- that is still to come. BEFORE UPDATE OF max_capacity ON rooms_facilities FOR EACH ROW
-- WHEN (NEW.max_capacity < OLD.max_capacity).
--
-- "Still to come" = Scheduled and ending after the local now (schedule_date + end_time >
-- fn_local_now(), K15); the exact complement of schedules_complete (K34 (4)). Past,
-- Completed and Cancelled classes do not block.
-- Lock order (K34 (9)): the room row is already locked by this UPDATE; class_schedules is
-- read without locks. A class insert holding the room FOR SHARE makes this UPDATE wait and
-- is then seen (each statement takes a new snapshot under READ COMMITTED).
-- Refusal: GM001 room_capacity_below_classes, no values (K32).
CREATE OR REPLACE FUNCTION fn_check_room_capacity_reduction() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM class_schedules
        WHERE room_id = NEW.room_id
          AND status = 'Scheduled'
          AND max_participants > NEW.max_capacity
          AND schedule_date + end_time > fn_local_now()
    ) THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'room_capacity_below_classes';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_check_room_capacity_reduction
BEFORE UPDATE OF max_capacity ON rooms_facilities
FOR EACH ROW
WHEN (NEW.max_capacity < OLD.max_capacity)
EXECUTE FUNCTION fn_check_room_capacity_reduction();
