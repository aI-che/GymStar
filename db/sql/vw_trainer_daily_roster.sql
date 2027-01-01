-- View 2 (docs/02 §4; FR-TRN-01; docs/04 K35 (5), G-1): one row per class, every status.
-- remaining_capacity = max_participants - current_enrolled; attended/no-show counts;
-- attendance_rate = attended / current_enrolled rounded to 4 places, NULL for an empty class
-- and for a cancelled class (its bookings stay but are not measured, G-1).
-- No ORDER BY here (K31 (1)); TrainerDailyRoster orders by date, start time, id.
CREATE OR REPLACE VIEW vw_trainer_daily_roster AS
SELECT c.schedule_id,
       c.schedule_date,
       c.start_time,
       c.end_time,
       c.class_title,
       c.category,
       c.status,
       c.trainer_id,
       u.first_name AS trainer_first_name,
       u.last_name AS trainer_last_name,
       c.room_id,
       r.room_name,
       c.max_participants,
       c.current_enrolled,
       (c.max_participants - c.current_enrolled)::integer AS remaining_capacity,
       count(b.booking_id) FILTER (WHERE b.booking_status = 'Attended') AS attended_count,
       count(b.booking_id) FILTER (WHERE b.booking_status = 'No_Show') AS no_show_count,
       CASE WHEN c.status <> 'Cancelled' THEN
           ROUND(count(b.booking_id) FILTER (WHERE b.booking_status = 'Attended')::numeric
                 / NULLIF(c.current_enrolled, 0), 4)
       END AS attendance_rate
  FROM class_schedules c
  JOIN users u ON u.user_id = c.trainer_id
  JOIN rooms_facilities r ON r.room_id = c.room_id
  LEFT JOIN class_bookings b ON b.schedule_id = c.schedule_id
 GROUP BY c.schedule_id, u.user_id, r.room_id;
