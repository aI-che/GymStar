-- SP 2 (docs/02 §3; PDF signature, C3; docs/04 K36 (2)): copy a template program for a
-- member in one atomic step. The caller's transaction (audited_atomic) owns COMMIT/ROLLBACK;
-- nothing here commits.
--
-- Checks in this order, each a GM001 refusal with a bare code (K32 (1)), no values:
-- template_not_found, not_a_template (the template row is read FOR SHARE, so it cannot be
-- deleted or turned into a member program while being copied), trainer_not_allowed (not an
-- active Trainer), member_not_eligible (not an active Member). Any trainer may clone any
-- template; the copy belongs to p_trainer_id.
-- New header: the template's program_name and goal, is_template false, start_date =
-- p_start_date, end_date NULL, trainer_notes = COALESCE(p_notes, template note). All
-- program_exercises rows are copied by one INSERT … SELECT. An input p_new_program_id is
-- ignored and overwritten (INOUT carries the new id back).
CREATE OR REPLACE PROCEDURE sp_clone_workout_program(
    p_trainer_id BIGINT,
    p_member_id BIGINT,
    p_template_id BIGINT,
    p_start_date DATE,
    p_notes TEXT,
    INOUT p_new_program_id BIGINT DEFAULT NULL
)
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_template workout_programs%ROWTYPE;
BEGIN
    p_new_program_id := NULL;

    SELECT * INTO v_template FROM workout_programs WHERE program_id = p_template_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'template_not_found';
    END IF;
    IF NOT v_template.is_template THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'not_a_template';
    END IF;

    PERFORM 1
       FROM users u JOIN roles r ON r.role_id = u.role_id
      WHERE u.user_id = p_trainer_id AND u.is_active AND r.role_name = 'Trainer';
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'trainer_not_allowed';
    END IF;

    PERFORM 1
       FROM users u JOIN roles r ON r.role_id = u.role_id
      WHERE u.user_id = p_member_id AND u.is_active AND r.role_name = 'Member';
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = 'member_not_eligible';
    END IF;

    INSERT INTO workout_programs
        (trainer_id, member_id, program_name, goal, is_template, start_date, end_date,
         trainer_notes)
    VALUES
        (p_trainer_id, p_member_id, v_template.program_name, v_template.goal, false,
         p_start_date, NULL, COALESCE(p_notes, v_template.trainer_notes))
    RETURNING program_id INTO p_new_program_id;

    INSERT INTO program_exercises
        (program_id, exercise_id, day_of_week, order_index, target_sets, target_reps,
         target_rpe, rest_seconds)
    SELECT p_new_program_id, exercise_id, day_of_week, order_index, target_sets, target_reps,
           target_rpe, rest_seconds
      FROM program_exercises
     WHERE program_id = p_template_id;
END;
$$;
