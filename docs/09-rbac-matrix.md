# Role permissions

Owner inherits Manager permissions and Manager inherits Receptionist permissions. Trainer and Member have separate scopes. C, R, U and D mean create, read, update and delete. A dash means no access. Staff permissions include inherited grants.

| Table / view | Owner | Manager | Receptionist | Trainer | Member |
|---|---|---|---|---|---|
| roles | CRUD | — | — | — | — |
| users | CRUD (D = deactivation, R6) | CRU | CRU (registration) | R (assigned members) | RU own (FR-MEM-04 fields) |
| trainer_specializations | CRUD | CRUD | R | RU own | R |
| membership_plans | CRUD (price only by Owner) | R | R | — | R |
| member_subscriptions | CRUD | CRU | CRU (SP 1) | R (assigned members) | R own; C/U through SP 1 only (FR-MEM-02) |
| payments_and_pos | CRUD | CR (inherited from Receptionist) | CR | — | R own |
| rooms_facilities | CRUD | CRUD | R | R | — |
| class_schedules | CRUD | CRUD (R3) | R | R own | R |
| class_bookings | CRUD | CRUD | CRU | U own classes (Attended/No_Show, `checked_in_at`) | CRU own (R2); no delete |
| attendance_checkins | CRUD | CR (inherited from Receptionist) | CR | — | R own |
| exercises | CRUD | CRUD | R | CRU | R |
| workout_programs | CRUD | R | — | CRUD own; SP 2 | R own |
| program_exercises | CRUD | R | — | CRUD own programs | R own |
| member_workout_logs | CRUD | R | — | R assigned members; U only `trainer_feedback` (R5) | CRUD own |
| announcements | CRUD | CRUD | R | R (targeted role) | R (targeted role) |
| query_logs | **R (only Owner, FR-ADM-06)** | — | — | — | — |
| vw_admin_monthly_revenue | R | R | — | — | — |
| vw_trainer_daily_roster | R | R | R | R own | R (future classes) |
| vw_member_pr_and_volume | R | R | — | R assigned members | R own |

Anonymous visitors may register a Member account. The enrollment procedure then records an online payment without a cashier. Receptionists, managers and owners can freeze or unfreeze subscriptions. Members can manage only their own subscriptions.
