"""Training services (docs/04 K36 (4), H-1; TXN-UC-03). Each runs in its own audited_atomic().

- clone_workout_program(): SP 2 via the PDF template `CALL sp_clone_workout_program(…)`.
- create_program(): a program header and all its exercise rows in one transaction; no
  member = a template (is_template is derived, never an input).
- log_workout(): one logged set; performed_date omitted = the column default (local today).
  trainer_feedback is not an input (R5, card H2).

Input contract (K32 (3)): ids and counts plain ints (bool excluded), weights/RPE Decimal or
int (a float is a TypeError: binary floats are not exact kilograms), dates `date` (not
`datetime`), texts str; else TypeError before any query. Out-of-domain values (CHECK ranges,
NUMERIC scale, ids outside BIGINT) are refused without a query too; the CHECKs stay the last
guard. Rules not enforced in the database, by design: create_program's trainer/member roles
and log_workout's "the member's own, non-template program" (program_not_owned).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.db import DatabaseError, IntegrityError, connection

from apps.audit.transactions import audited_atomic
from apps.core.errors import BusinessError, business_error_code

from .models import RPE_MAX, RPE_MIN, ProgramGoal


class TrainingError(BusinessError):
    """A training request was refused."""


@dataclass(frozen=True)
class ExerciseSlot:
    """One program_exercises row of create_program() (docs/02 program_exercises)."""

    exercise_id: int
    day_of_week: int
    order_index: int
    target_sets: int
    target_reps: int
    target_rpe: Decimal | int | None = None
    rest_seconds: int | None = None


MAX_PROGRAM_EXERCISES = 200
SP2_CODES = frozenset(
    {"template_not_found", "not_a_template", "trainer_not_allowed", "member_not_eligible"}
)
GOALS = frozenset(ProgramGoal.values)
_BIGINT = range(-(2**63), 2**63)
_SMALLINT_POSITIVE = range(1, 2**15)
_SMALLINT_NON_NEGATIVE = range(0, 2**15)
_NAME_MAX = 100
_WEIGHT_MAX = Decimal("9999.99")  # NUMERIC(6,2)

# The PDF template (TXN-UC-03), verbatim; INOUT p_new_program_id is left to its default.
_CALL = "CALL sp_clone_workout_program(%s, %s, %s, %s, %s)"
_CHECK_PROGRAM = (
    "SELECT EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active AND r.role_name = 'Trainer'),"
    " %s::bigint IS NULL OR EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active AND r.role_name = 'Member'),"
    # FOR KEY SHARE (K36 (6)): the lock the deferred FK would only take at COMMIT, taken now
    # in exercise_id order, so a concurrent DELETE waits (RESTRICT) or came first (refusal).
    " (SELECT count(*) FROM (SELECT 1 FROM exercises WHERE exercise_id = ANY(%s::bigint[])"
    " ORDER BY exercise_id FOR KEY SHARE) e)"
)
_INSERT_PROGRAM = (
    "INSERT INTO workout_programs (trainer_id, member_id, program_name, goal, is_template,"
    " start_date, end_date, trainer_notes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
    " RETURNING program_id"
)
# One fixed template for any number of rows (the audit log stores templates, not values).
_INSERT_SLOTS = (
    "INSERT INTO program_exercises (program_id, exercise_id, day_of_week, order_index,"
    " target_sets, target_reps, target_rpe, rest_seconds)"
    " SELECT %s, * FROM unnest(%s::bigint[], %s::smallint[], %s::smallint[], %s::smallint[],"
    " %s::smallint[], %s::numeric[], %s::smallint[])"
)
_CHECK_LOG = (
    "SELECT EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active AND r.role_name = 'Member'),"
    # FOR KEY SHARE on the exercise and program rows (K36 (6)), as in _CHECK_PROGRAM.
    " EXISTS (SELECT 1 FROM exercises WHERE exercise_id = %s FOR KEY SHARE),"
    # The member's own program; a template has member_id NULL (CHECK is_template =
    # (member_id IS NULL)), so it can never match.
    " %s::bigint IS NULL OR EXISTS (SELECT 1 FROM workout_programs"
    " WHERE program_id = %s AND member_id = %s FOR KEY SHARE),"
    " COALESCE(%s::date > fn_local_today(), false)"
)
_LOG_COLUMNS = (
    "member_id, exercise_id, program_id, sets_completed, reps_completed, weight_kg, rpe,"
    " member_comment"
)
_INSERT_LOG = (
    f"INSERT INTO member_workout_logs ({_LOG_COLUMNS})"  # noqa: S608 - constant columns
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING log_id"
)
_INSERT_LOG_DATED = (
    f"INSERT INTO member_workout_logs ({_LOG_COLUMNS}, performed_date)"  # noqa: S608
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING log_id"
)


def _is_int(value: object) -> bool:
    return type(value) is int  # bool is an int subclass: excluded on purpose


def _is_number(value: object) -> bool:
    return _is_int(value) or type(value) is Decimal


def _is_date(value: object) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _optional(value: object, check) -> bool:
    return value is None or check(value)


def _fits(value: Decimal | int, places: int, low: Decimal, high: Decimal) -> bool:
    """Finite, within [low, high] and with at most `places` decimals (no silent rounding)."""
    number = Decimal(value)
    if not number.is_finite() or not low <= number <= high:
        return False
    return number == number.quantize(Decimal(1).scaleb(-places))


def _rpe_ok(value: Decimal | int | None) -> bool:
    return value is None or _fits(value, 1, RPE_MIN, RPE_MAX)


# --- clone_workout_program --------------------------------------------------------------


def clone_workout_program(
    trainer_id: int,
    member_id: int,
    template_id: int,
    start_date: date,
    notes: str | None = None,
) -> int:
    """SP 2: copy template `template_id` for the member; returns the new program_id."""
    if not (_is_int(trainer_id) and _is_int(member_id) and _is_int(template_id)):
        raise TypeError("trainer_id, member_id and template_id must be ints")
    if not _is_date(start_date):
        raise TypeError("start_date must be a date")
    if not _optional(notes, lambda v: type(v) is str):
        raise TypeError("notes must be a str or None")
    for value, code in (
        (template_id, "template_not_found"),  # SP 2's order: template → trainer → member
        (trainer_id, "trainer_not_allowed"),
        (member_id, "member_not_eligible"),
    ):
        if value not in _BIGINT:
            raise TrainingError(code, "The program could not be copied.")
    try:
        with audited_atomic(), connection.cursor() as cur:
            cur.execute(_CALL, [trainer_id, member_id, template_id, start_date, notes])
            return cur.fetchone()[0]
    except DatabaseError as exc:
        code = business_error_code(exc)
        if code not in SP2_CODES:
            raise
        raise TrainingError(code, "The program could not be copied.") from exc


# --- create_program (H-1) --------------------------------------------------------------


def _check_slot(slot: object) -> None:
    if type(slot) is not ExerciseSlot:
        raise TypeError("exercises must be ExerciseSlot items")
    ints = (slot.exercise_id, slot.day_of_week, slot.order_index, slot.target_sets,
            slot.target_reps)  # fmt: skip
    if not all(_is_int(v) for v in ints):
        raise TypeError("ExerciseSlot ids and counts must be ints")
    if not _optional(slot.target_rpe, _is_number) or not _optional(slot.rest_seconds, _is_int):
        raise TypeError("target_rpe must be a Decimal or int, rest_seconds an int")


def _slot_values_ok(slot: ExerciseSlot) -> bool:
    return (
        1 <= slot.day_of_week <= 7
        and slot.order_index in _SMALLINT_POSITIVE
        and slot.target_sets in _SMALLINT_POSITIVE
        and slot.target_reps in _SMALLINT_POSITIVE
        and _rpe_ok(slot.target_rpe)
        and (slot.rest_seconds is None or slot.rest_seconds in _SMALLINT_NON_NEGATIVE)
    )


def _check_program_input(trainer_id, member_id, program_name, goal, exercises, start_date,
                         end_date, trainer_notes) -> list[ExerciseSlot]:  # fmt: skip
    if not _is_int(trainer_id) or not _optional(member_id, _is_int):
        raise TypeError("trainer_id must be an int, member_id an int or None")
    if type(program_name) is not str or type(goal) is not str:
        raise TypeError("program_name and goal must be strs")
    if not isinstance(exercises, (list, tuple)):
        raise TypeError("exercises must be a list or tuple of ExerciseSlot")
    for slot in exercises:
        _check_slot(slot)
    if not (_optional(start_date, _is_date) and _optional(end_date, _is_date)):
        raise TypeError("start_date and end_date must be dates or None")
    if not _optional(trainer_notes, lambda v: type(v) is str):
        raise TypeError("trainer_notes must be a str or None")

    if not program_name.strip() or len(program_name) > _NAME_MAX:
        raise TrainingError("invalid_program_name", "A program needs a name (up to 100).")
    if goal not in GOALS:
        raise TrainingError("invalid_goal", "Unknown goal.")
    if not exercises:
        raise TrainingError("no_exercises", "A program needs at least one exercise.")
    if len(exercises) > MAX_PROGRAM_EXERCISES:
        raise TrainingError("too_many_exercises", "A program has at most 200 exercises.")
    if not all(_slot_values_ok(slot) for slot in exercises):
        raise TrainingError("invalid_exercise_values", "An exercise row is out of range.")
    if len({(s.day_of_week, s.order_index) for s in exercises}) != len(exercises):
        raise TrainingError("duplicate_slot", "Two exercises share a day and position.")
    if end_date is not None and (start_date is None or end_date <= start_date):
        raise TrainingError("invalid_date_range", "The program must end after it starts.")
    # Ids outside BIGINT: the pre-check query's order, trainer → member → exercise (K36 (6)).
    if trainer_id not in _BIGINT:
        raise TrainingError("trainer_not_allowed", "No such active trainer.")
    if member_id is not None and member_id not in _BIGINT:
        raise TrainingError("member_not_eligible", "No such active member.")
    if any(s.exercise_id not in _BIGINT for s in exercises):
        raise TrainingError("exercise_not_found", "No such exercise.")
    return list(exercises)


def create_program(
    *,
    trainer_id: int,
    member_id: int | None = None,
    program_name: str,
    goal: str,
    exercises: Sequence[ExerciseSlot],
    start_date: date | None = None,
    end_date: date | None = None,
    trainer_notes: str | None = None,
) -> int:
    """A program (template when member_id is None) with its exercise rows; returns its id."""
    slots = _check_program_input(trainer_id, member_id, program_name, goal, exercises,
                                 start_date, end_date, trainer_notes)  # fmt: skip
    exercise_ids = sorted({s.exercise_id for s in slots})
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_CHECK_PROGRAM, [trainer_id, member_id, member_id, exercise_ids])
        trainer_ok, member_ok, found = cur.fetchone()
        if not trainer_ok:
            raise TrainingError("trainer_not_allowed", "No such active trainer.")
        if not member_ok:
            raise TrainingError("member_not_eligible", "No such active member.")
        if found != len(exercise_ids):
            raise TrainingError("exercise_not_found", "No such exercise.")
        cur.execute(
            _INSERT_PROGRAM,
            [trainer_id, member_id, program_name, goal, member_id is None, start_date,
             end_date, trainer_notes],
        )  # fmt: skip
        program_id = cur.fetchone()[0]
        cur.execute(
            _INSERT_SLOTS,
            [
                program_id,
                [s.exercise_id for s in slots],
                [s.day_of_week for s in slots],
                [s.order_index for s in slots],
                [s.target_sets for s in slots],
                [s.target_reps for s in slots],
                [None if s.target_rpe is None else Decimal(s.target_rpe) for s in slots],
                [s.rest_seconds for s in slots],
            ],
        )
    return program_id


# --- log_workout -----------------------------------------------------------------------


def _check_log_input(member_id, exercise_id, sets_completed, reps_completed, weight_kg, rpe,
                     program_id, performed_date, member_comment) -> None:  # fmt: skip
    if not all(_is_int(v) for v in (member_id, exercise_id, sets_completed, reps_completed)):
        raise TypeError("member_id, exercise_id, sets_completed and reps_completed must be ints")
    if not _is_number(weight_kg) or not _optional(rpe, _is_number):
        raise TypeError("weight_kg and rpe must be Decimal or int (not float)")
    if not _optional(program_id, _is_int) or not _optional(performed_date, _is_date):
        raise TypeError("program_id must be an int, performed_date a date (or None)")
    if not _optional(member_comment, lambda v: type(v) is str):
        raise TypeError("member_comment must be a str or None")
    if not (
        sets_completed in _SMALLINT_POSITIVE
        and reps_completed in _SMALLINT_POSITIVE
        and _fits(weight_kg, 2, Decimal(0), _WEIGHT_MAX)
        and _rpe_ok(rpe)
    ):
        raise TrainingError("invalid_values", "The logged values are out of range.")
    for value, code in (
        (member_id, "member_not_eligible"),
        (exercise_id, "exercise_not_found"),
        (program_id, "program_not_owned"),
    ):
        if value is not None and value not in _BIGINT:
            raise TrainingError(code, "The workout could not be logged.")


def log_workout(
    *,
    member_id: int,
    exercise_id: int,
    sets_completed: int,
    reps_completed: int,
    weight_kg: Decimal | int,
    rpe: Decimal | int | None = None,
    program_id: int | None = None,
    performed_date: date | None = None,
    member_comment: str | None = None,
) -> int:
    """One logged row (sets × reps at one weight, S4); returns log_id."""
    _check_log_input(member_id, exercise_id, sets_completed, reps_completed, weight_kg, rpe,
                     program_id, performed_date, member_comment)  # fmt: skip
    rpe_value = None if rpe is None else Decimal(rpe)
    params = [member_id, exercise_id, program_id, sets_completed, reps_completed,
              Decimal(weight_kg), rpe_value, member_comment]  # fmt: skip
    try:
        with audited_atomic(), connection.cursor() as cur:
            cur.execute(
                _CHECK_LOG,
                [member_id, exercise_id, program_id, program_id, member_id, performed_date],
            )
            member_ok, exercise_ok, program_ok, in_future = cur.fetchone()
            if not member_ok:
                raise TrainingError("member_not_eligible", "No such active member.")
            if not exercise_ok:
                raise TrainingError("exercise_not_found", "No such exercise.")
            if not program_ok:
                raise TrainingError("program_not_owned", "Not one of the member's programs.")
            if in_future:
                raise TrainingError("date_in_future", "A workout cannot be logged ahead.")
            if performed_date is None:
                cur.execute(_INSERT_LOG, params)
            else:
                cur.execute(_INSERT_LOG_DATED, [*params, performed_date])
            return cur.fetchone()[0]
    except IntegrityError as exc:  # the CHECKs stay the last guard
        name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) or ""
        if not name.startswith("workout_logs_"):
            raise
        raise TrainingError("invalid_values", "The logged values are out of range.") from exc


# --- add_trainer_feedback (R5, card H2) -------------------------------------------------

_CHECK_FEEDBACK = (
    "SELECT EXISTS (SELECT 1 FROM users u JOIN roles r ON r.role_id = u.role_id"
    " WHERE u.user_id = %s AND u.is_active AND r.role_name = 'Trainer'),"
    " EXISTS (SELECT 1 FROM member_workout_logs WHERE log_id = %s)"
)
# One conditional UPDATE (R5): only trainer_feedback, only when the log belongs to one of the
# trainer's programs or its member attended one of the trainer's classes.
_FEEDBACK = (
    "UPDATE member_workout_logs l SET trainer_feedback = %s WHERE l.log_id = %s AND ("
    " EXISTS (SELECT 1 FROM workout_programs w"
    " WHERE w.program_id = l.program_id AND w.trainer_id = %s)"
    " OR EXISTS (SELECT 1 FROM class_bookings b"
    " JOIN class_schedules c ON c.schedule_id = b.schedule_id"
    " WHERE b.member_id = l.member_id AND c.trainer_id = %s"
    " AND b.booking_status = 'Attended'))"
)


def add_trainer_feedback(*, log_id: int, trainer_id: int, feedback: str) -> None:
    """R5: write trainer_feedback on a log the trainer may comment on (docs/02 §5)."""
    if not (_is_int(log_id) and _is_int(trainer_id)):
        raise TypeError("log_id and trainer_id must be ints")
    if type(feedback) is not str:
        raise TypeError("feedback must be a str")
    if not feedback.strip():
        raise TrainingError("feedback_required", "Feedback cannot be empty.")
    if trainer_id not in _BIGINT:  # order: trainer → log → permission
        raise TrainingError("trainer_not_allowed", "No such active trainer.")
    if log_id not in _BIGINT:
        raise TrainingError("log_not_found", "No such workout log.")
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_CHECK_FEEDBACK, [trainer_id, log_id])
        trainer_ok, log_ok = cur.fetchone()
        if not trainer_ok:
            raise TrainingError("trainer_not_allowed", "No such active trainer.")
        if not log_ok:
            raise TrainingError("log_not_found", "No such workout log.")
        cur.execute(_FEEDBACK, [feedback, log_id, trainer_id, trainer_id])
        if cur.rowcount == 0:
            raise TrainingError("feedback_not_allowed", "Not one of the trainer's members.")
