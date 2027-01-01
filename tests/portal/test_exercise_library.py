"""Exercise library (docs/15 §6, U2): search, filters, paging, the HTMX part, the detail page
and who may change what (docs/09 exercises)."""

from decimal import Decimal

import pytest
from django.urls import reverse

from apps.accounts.models import RoleName
from apps.portal.exercise_library import PAGE_SIZE, steps
from apps.training.models import Exercise, MemberWorkoutLog
from tests.portal.conftest import get, post

pytestmark = pytest.mark.django_db(databases=["default", "audit_log"])
LIST = reverse("staff_exercises")


def _ex(name, group="Chest", equipment=None, level=None, instructions=None) -> Exercise:
    return Exercise.objects.create(exercise_name=name, target_muscle_group=group,
                                   equipment_required=equipment, difficulty_level=level,
                                   instructions=instructions)  # fmt: skip


@pytest.fixture
def catalogue():
    _ex("Barbell Bench Press", "Chest", "Barbell", "Intermediate")
    _ex("Dumbbell Bench Press", "Chest", "Dumbbell", "Beginner")
    _ex("Barbell Curl", "Biceps", "Barbell", "Beginner")
    _ex("Wide Grip Pull-up", "Lats", None, "Expert")


def _names(client, **params) -> list[str]:
    body = get(client, LIST, data=params).content.decode()
    return [n for n in ("Barbell Bench Press", "Dumbbell Bench Press", "Barbell Curl",
                        "Wide Grip Pull-up") if f'class="ex-name">{n}<' in body]  # fmt: skip


@pytest.mark.usefixtures("catalogue")
@pytest.mark.parametrize(
    ("params", "expected"),
    [({}, ["Barbell Bench Press", "Dumbbell Bench Press", "Barbell Curl", "Wide Grip Pull-up"]),
     ({"q": "bench BARBELL"}, ["Barbell Bench Press"]),  # every word, any order and case
     ({"muscle": "chest"}, ["Barbell Bench Press", "Dumbbell Bench Press"]),
     ({"equipment": "barbell"}, ["Barbell Bench Press", "Barbell Curl"]),
     ({"level": "Beginner"}, ["Dumbbell Bench Press", "Barbell Curl"]),
     ({"level": "Nonsense"}, ["Barbell Bench Press", "Dumbbell Bench Press", "Barbell Curl",
                              "Wide Grip Pull-up"]),  # an unknown level is ignored
     ({"muscle": "Chest", "level": "Beginner", "q": "press"}, ["Dumbbell Bench Press"])],
)  # fmt: skip
def test_search_and_filters(client_for, params, expected):
    client, _ = client_for(RoleName.RECEPTIONIST)
    assert _names(client, **params) == expected


@pytest.mark.usefixtures("catalogue")
def test_filters_offer_the_catalogue_values_with_counts(client_for):
    body = get(client_for(RoleName.TRAINER)[0], LIST).content.decode()
    assert 'name="muscle" value="Chest" >Chest <span class="chip-count">2</span>' in body
    assert '<option value="Barbell" >Barbell (2)</option>' in body
    assert 'href="/static/img/bodymap.svg#back"' in body  # Lats card shows the back sheet


@pytest.mark.usefixtures("catalogue")
def test_htmx_gets_only_the_results(client_for):
    client, _ = client_for(RoleName.OWNER)
    part = get(client, LIST, data={"q": "curl"}, headers={"HX-Request": "true"})
    body = part.content.decode()
    assert "<html" not in body and 'role="search"' not in body
    assert 'class="ex-name">Barbell Curl<' in body and "HX-Request" in part["Vary"]
    back = {"HX-Request": "true", "HX-History-Restore-Request": "true"}  # browser Back button
    restore = get(client, LIST, headers=back)
    assert "<html" in restore.content.decode()


def test_paging_keeps_the_filters(client_for):
    for n in range(PAGE_SIZE + 3):
        _ex(f"Press {n:02d}")
    _ex("Curl only")
    client, _ = client_for(RoleName.MANAGER)
    first = get(client, LIST, data={"q": "press"}).content.decode()
    assert f"Showing 1–{PAGE_SIZE} of {PAGE_SIZE + 3}" in first
    assert "?q=press&amp;page=2" in first
    second = get(client, LIST, data={"q": "press", "page": 2}).content.decode()
    assert second.count('class="ex-card"') == 3 and "Page 2 of 2" in second


def test_no_match_says_so(client_for):
    body = get(client_for(RoleName.OWNER)[0], LIST, data={"q": "zzz"}).content.decode()
    assert "No exercise matches these filters." in body


def test_numbered_instructions_become_steps():
    assert steps("1. Grip the bar.\n2. Pull.\n\n") == ["Grip the bar.", "Pull."]
    assert steps("Hinge at the hips.\nKeep a flat back.") is None
    assert steps("1. Grip.\nThen pull.") is None and steps(None) is None


def test_detail_page_shows_map_steps_and_use(client_for, make_user):
    ex = _ex("Wide Grip Pull-up", "Lats", instructions="1. Hang from the bar.\n2. Pull up.")
    member = make_user(RoleName.MEMBER)
    MemberWorkoutLog.objects.create(member=member, exercise=ex, sets_completed=3,
                                    reps_completed=8, weight_kg=Decimal("0"))  # fmt: skip
    client, _ = client_for(RoleName.RECEPTIONIST)
    body = get(client, reverse("staff_exercise", args=[ex.pk])).content.decode()
    assert '<ol class="ex-steps"><li>Hang from the bar.</li><li>Pull up.</li></ol>' in body
    assert body.count("--bm-lats:var(--bm-hit)") == 2 and "Target: Lats" in body
    assert "<dt>Workouts logged by members</dt><dd>1</dd>" in body
    assert ">Edit</a>" not in body and "Delete</button>" not in body  # read-only role


def test_detail_page_of_an_unmapped_group(client_for):
    ex = _ex("Rowing Machine", "Cardio", instructions="Row steadily.")
    body = get(client_for(RoleName.OWNER)[0], reverse("staff_exercise", args=[ex.pk]))
    text = body.content.decode()
    assert "The map has no drawing for “Cardio”." in text and "<p>Row steadily.</p>" in text


@pytest.mark.parametrize(("role", "status"), [(RoleName.TRAINER, 200), (RoleName.OWNER, 200),
                                              (RoleName.RECEPTIONIST, 403)])  # fmt: skip
def test_edit_follows_the_update_grant(client_for, role, status):
    ex = _ex("Row")
    response = get(client_for(role)[0], reverse("staff_exercise_edit", args=[ex.pk]))
    assert response.status_code == status


def test_edit_suggests_catalogue_spellings_and_returns_to_the_exercise(client_for):
    ex = _ex("Row", "Middle Back", "Cable")
    client, _ = client_for(RoleName.TRAINER)
    url = reverse("staff_exercise_edit", args=[ex.pk])
    form = get(client, url).content.decode()
    assert 'list="muscle-groups"' in form and '<option value="Middle Back">' in form
    assert '<datalist id="equipment-list"><option value="Cable"></datalist>' in form
    data = {"exercise_name": "Seated Row", "target_muscle_group": "Middle Back"}
    response = post(client, url, data)
    assert response.status_code == 302 and response["Location"] == reverse("staff_exercise",
                                                                         args=[ex.pk])  # fmt: skip


def test_a_refused_delete_stays_on_the_exercise(client_for, make_user):
    ex = _ex("Row")
    MemberWorkoutLog.objects.create(member=make_user(RoleName.MEMBER), exercise=ex,
                                    sets_completed=1, reps_completed=1,
                                    weight_kg=Decimal("10"))  # fmt: skip
    client, _ = client_for(RoleName.MANAGER)
    response = post(client, reverse("staff_exercise_delete", args=[ex.pk]))
    assert response["Location"] == reverse("staff_exercise", args=[ex.pk])
    free = _ex("Free")
    response = post(client, reverse("staff_exercise_delete", args=[free.pk]))
    assert response["Location"] == LIST and not Exercise.objects.filter(pk=free.pk).exists()
