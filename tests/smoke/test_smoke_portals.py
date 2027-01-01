"""L4 smoke (docs/04 K40 (2)): one real-browser path per portal — HTMX swaps, forms, the
revenue chart, the phone layout — with no console errors."""

import itertools
import re
from datetime import time, timedelta

import pytest
from playwright.sync_api import expect

from apps.accounts.models import RoleName
from tests.training.conftest import insert

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "audit_log"])

D = timedelta(days=1)
_seq = itertools.count(1)


@pytest.fixture
def console_errors(page):
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    return errors


def _class(trainer, day, title) -> int:
    room = insert("rooms_facilities", room_name=f"Smoke Room {next(_seq)}", max_capacity=20)
    return insert("class_schedules", trainer_id=trainer.pk, room_id=room, class_title=title,
                  category="Cardio", max_participants=8, schedule_date=day,
                  start_time=time(18), end_time=time(19))  # fmt: skip


def test_member_books_with_htmx_and_logs_a_workout(page, live_server, login, shot, make_user,
                                                   make_sub, today, console_errors):  # fmt: skip
    member = make_user(RoleName.MEMBER)
    make_sub(today - 2 * D, today + 30 * D, member)
    _class(make_user(RoleName.TRAINER), today + 2 * D, "Smoke Spin")
    insert("exercises", exercise_name="Smoke Squat", target_muscle_group="Legs")
    login(member)
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Classes").click()
    row = page.locator("article", has_text="Smoke Spin")
    page.evaluate("window.__marker = 1")  # survives only if HTMX swaps instead of reloading
    row.get_by_role("button", name="Book").click()
    expect(row.get_by_text("You are booked.")).to_be_visible()
    assert page.evaluate("window.__marker") == 1
    expect(row.get_by_role("button", name="Cancel")).to_be_visible()
    expect(page.locator("#my-bookings").get_by_text("Smoke Spin")).to_be_visible()  # OOB swap
    shot("l4-member-booked")
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Workouts").click()
    # U7 exercise picker: type, the matches appear (HTMX), pick one.
    page.get_by_label("Exercise").fill("Smoke Squat")
    page.get_by_role("radio", name=re.compile("Smoke Squat")).check()
    page.get_by_label("Sets").fill("3")
    page.get_by_label("Reps").fill("5")
    page.get_by_label("Weight (kg)").fill("80")
    page.get_by_role("button", name="Save log").click()
    expect(page.get_by_text("Workout logged.")).to_be_visible()
    expect(page.locator("table").get_by_text("Smoke Squat")).to_be_visible()
    shot("l4-member-workouts")
    assert console_errors == []


def test_trainer_copies_a_template_and_uses_a_pt_session(page, live_server, login, shot,
                                                         make_user, make_sub, today,
                                                         console_errors):  # fmt: skip
    coach, member = make_user(RoleName.TRAINER), make_user(RoleName.MEMBER)
    make_sub(today - 2 * D, today + 30 * D, member, remaining_pt_sessions=3)
    template = insert("workout_programs", trainer_id=coach.pk, program_name="Smoke Base",
                      goal="Strength", is_template=True)  # fmt: skip
    ex = insert("exercises", exercise_name="Smoke Press", target_muscle_group="Chest")
    insert("program_exercises", program_id=template, exercise_id=ex, day_of_week=1,
           order_index=1, target_sets=3, target_reps=8)  # fmt: skip
    login(coach)
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Programs").click()
    page.get_by_label("Template").select_option(label="Smoke Base")
    page.get_by_label("Member email").fill(member.email)
    page.get_by_label("Start date").fill(today.isoformat())
    page.get_by_role("button", name="Copy").click()
    expect(page.get_by_text("Program copied")).to_be_visible()
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Members").click()
    page.get_by_role("button", name="Use a session").click()
    expect(page.get_by_text("2 sessions left")).to_be_visible()
    shot("l4-trainer-members")
    assert console_errors == []


def test_desk_checks_in_and_manager_sees_the_revenue_chart(page, live_server, login, shot,
                                                          make_user, make_sub, make_plan,
                                                          today, console_errors):  # fmt: skip
    from apps.memberships.enrollment import enroll_or_renew_member

    manager, member = make_user(RoleName.MANAGER), make_user(RoleName.MEMBER)
    enroll_or_renew_member(member.pk, make_plan(price="150.00").pk, "Cash", manager.pk)
    login(manager)
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Check-in").click()
    # U4: live search (HTMX) lists the member with their status; each match has its button.
    page.get_by_label("Name, e-mail or phone").fill(member.email)
    page.get_by_role("button", name=f"Check in {member.first_name} {member.last_name}").click()
    expect(page.get_by_text("Approved — welcome in")).to_be_visible()
    shot("l4-desk-checkin")
    page.get_by_role("navigation", name="Portal").get_by_role("link", name="Revenue").click()
    expect(page.get_by_role("cell", name="150.00")).to_be_visible()
    # U5: the chart is an @ant-design/plots island (a canvas) that mounts after the table.
    expect(page.locator('[data-island="revenue-board"] canvas').first).to_be_visible()
    expect(page.get_by_text("Revenue in range")).to_be_visible()
    shot("l4-revenue")
    assert console_errors == []


def test_phone_layout_has_no_horizontal_scroll(page, live_server, login, shot, make_user,
                                               make_sub, today):  # fmt: skip
    member = make_user(RoleName.MEMBER)
    make_sub(today - 2 * D, today + 30 * D, member)
    page.set_viewport_size({"width": 375, "height": 812})
    login(member)
    insert(
        "exercises", exercise_name="A Very Long Exercise Name For Width", target_muscle_group="X"
    )
    for path in ("/member/", "/member/classes/", "/member/workouts/", "/member/membership/",
                 "/member/profile/"):  # fmt: skip
        page.goto(f"{live_server.url}{path}")
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, path
    shot("l4-member-phone")


@pytest.mark.parametrize(
    ("role", "paths"),
    [
        (
            RoleName.TRAINER,
            (
                "/trainer/",
                "/trainer/classes/",
                "/trainer/members/",
                "/trainer/programs/",
                "/trainer/programs/new/",
            ),
        ),
        (
            RoleName.OWNER,
            (
                "/staff/",
                "/staff/members/",
                "/staff/checkin/",
                "/staff/classes/",
                "/staff/rooms/",
                "/staff/plans/",
                "/staff/exercises/",
                "/staff/announcements/",
                "/staff/revenue/",
                "/audit/query-logs/",
            ),
        ),
    ],  # fmt: skip
)
def test_phone_layout_of_trainer_and_admin_pages(page, live_server, login, make_user, role,
                                                 paths, console_errors):  # fmt: skip
    page.set_viewport_size({"width": 375, "height": 812})
    login(make_user(role))
    for path in paths:
        page.goto(f"{live_server.url}{path}")
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 0, path
    assert console_errors == []


@pytest.mark.parametrize("width", [1280, 1440])
def test_owner_menu_stays_on_one_row_on_desktop(page, live_server, login, make_user, width,
                                                console_errors):  # fmt: skip
    """2026-12-21 (docs/15 §4): the menu is a sidebar column; every item visible without
    scrolling, one per row, and the top bar stays one row."""
    page.set_viewport_size({"width": width, "height": 900})
    login(make_user(RoleName.OWNER))
    boxes = page.evaluate(
        "[...document.querySelectorAll('aside nav[aria-label=Portal] a')]"
        ".map(a => a.getBoundingClientRect())"
        ".map(r => [Math.round(r.left), Math.round(r.top), Math.round(r.bottom)])"
    )
    assert len(boxes) == 10 and len({left for left, _, _ in boxes}) == 1
    tops = [top for _, top, _ in boxes]
    assert tops == sorted(set(tops)) and max(bottom for _, _, bottom in boxes) <= 900
    assert page.evaluate("document.querySelector('header').getBoundingClientRect().height") < 70
    assert console_errors == []
