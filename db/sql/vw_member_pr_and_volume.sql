-- View 3 (docs/02 §4; docs/04 K36 (3); TXN-UC-03): one row per (member, exercise) with logs.
-- personal_record_kg  = heaviest weight;
-- estimated_1rm_kg    = best Epley estimate, ROUND(.., 2) (105 × (1 + 8/30.0) is not exactly
--                       133 in numeric);
-- total_volume_kg     = SUM(sets × reps × weight); sets_completed::int first, because
--                       SMALLINT × SMALLINT overflows and would break the view for everyone;
-- muscle_group_volume_kg = the same total over the member's exercises of that muscle group.
-- No ORDER BY here (K31 (1)): readers order.
CREATE OR REPLACE VIEW vw_member_pr_and_volume AS
SELECT l.member_id,
       l.exercise_id,
       e.exercise_name,
       e.target_muscle_group,
       MAX(l.weight_kg) AS personal_record_kg,
       ROUND(MAX(l.weight_kg * (1 + l.reps_completed / 30.0)), 2) AS estimated_1rm_kg,
       SUM(l.sets_completed::int * l.reps_completed * l.weight_kg) AS total_volume_kg,
       SUM(SUM(l.sets_completed::int * l.reps_completed * l.weight_kg))
           OVER (PARTITION BY l.member_id, e.target_muscle_group) AS muscle_group_volume_kg,
       COUNT(*) AS log_count,
       MAX(l.performed_date) AS last_performed_date
  FROM member_workout_logs l
  JOIN exercises e ON e.exercise_id = l.exercise_id
 GROUP BY l.member_id, l.exercise_id, e.exercise_name, e.target_muscle_group;
