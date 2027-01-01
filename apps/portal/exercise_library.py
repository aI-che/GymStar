"""Exercise library (docs/15 §6, U2): search and filter the catalogue, a card per exercise with
its muscle body map, a detail page with the steps; create/edit/delete as before (docs/09
exercises: staff and Trainer read, Trainer CRU, Owner/Manager CRUD). The list works without
JavaScript (a GET form); with HTMX the results swap in place and the URL follows."""

import re

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_POST

from apps.accounts.guards import rbac
from apps.accounts.rbac import grant
from apps.core.bodymap import GROUPS
from apps.training.models import DifficultyLevel, Exercise, MemberWorkoutLog, ProgramExercise

from .manage import _delete, _save, catalog_keepers
from .member_activity import _is_htmx

PAGE_SIZE = 24
MAX_WORDS = 6
_STEP = re.compile(r"^\s*(\d+)\.\s+(.*\S)\s*$")


def _can(request) -> dict[str, bool]:
    return {f"can_{name}": grant(request.user, "exercises", op) is not None
            for name, op in (("create", "C"), ("update", "U"), ("delete", "D"))}  # fmt: skip


def _filters(request) -> dict[str, str]:
    get = request.GET
    level = get.get("level", "").strip()
    return {
        "q": get.get("q", "").strip()[:120],
        "muscle": get.get("muscle", "").strip()[:40],
        "equipment": get.get("equipment", "").strip()[:60],
        "level": level if level in DifficultyLevel.values else "",
    }


def _matching(f: dict[str, str]):
    rows = Exercise.objects.all()
    for word in f["q"].split()[:MAX_WORDS]:  # every word must appear, in any order
        rows = rows.filter(exercise_name__icontains=word)
    if f["muscle"]:
        rows = rows.filter(target_muscle_group__iexact=f["muscle"])
    if f["equipment"]:
        rows = rows.filter(equipment_required__iexact=f["equipment"])
    if f["level"]:
        rows = rows.filter(difficulty_level=f["level"])
    return rows


@catalog_keepers
def exercises(request):
    f = _filters(request)
    page = Paginator(
        _matching(f)
        .order_by("exercise_name")
        .only("exercise_name", "target_muscle_group", "equipment_required", "difficulty_level"),
        PAGE_SIZE,
    ).get_page(request.GET.get("page"))
    context = {"page": page, "f": f, "filtered": any(f.values()), **_can(request)}
    if _is_htmx(request) and not request.headers.get("HX-History-Restore-Request"):
        response = render(request, "portal/staff/_exercise_results.html", context)
    else:
        muscles = (Exercise.objects.values("target_muscle_group").annotate(count=Count("pk"))
                   .order_by("-count", "target_muscle_group"))  # fmt: skip
        equipment = (Exercise.objects.filter(equipment_required__isnull=False)
                     .values("equipment_required").annotate(count=Count("pk"))
                     .order_by("equipment_required"))  # fmt: skip
        context.update(title="Exercises", muscles=muscles, equipment=equipment,
                       levels=DifficultyLevel.choices)  # fmt: skip
        response = render(request, "portal/staff/exercises.html", context)
    patch_vary_headers(response, ["HX-Request"])  # the same URL answers with a page or a part
    return response


def steps(text: str | None) -> list[str] | None:
    """Numbered instructions ("1. ...\\n2. ...") as a list; None for free text."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    found = [_STEP.match(line) for line in lines]
    if not lines or not all(found):
        return None
    return [m.group(2) for m in found if m]


@catalog_keepers
def exercise_detail(request, exercise_id: int):
    ex = get_object_or_404(Exercise, pk=exercise_id)
    return render(request, "portal/staff/exercise.html", {
        "ex": ex, "title": ex.exercise_name, "steps": steps(ex.instructions),
        "in_programs": ProgramExercise.objects.filter(exercise=ex).count(),
        "logged": MemberWorkoutLog.objects.filter(exercise=ex).count(),
        "known_group": ex.target_muscle_group.strip().lower() in GROUPS,
        **_can(request),
    })  # fmt: skip


class ExerciseForm(forms.ModelForm):
    class Meta:
        model = Exercise
        fields = ["exercise_name", "target_muscle_group", "equipment_required",
                  "difficulty_level", "instructions"]  # fmt: skip
        widgets = {  # suggestions from the catalogue keep one spelling per group (docs/15 P5)
            "target_muscle_group": forms.TextInput(attrs={"list": "muscle-groups"}),
            "equipment_required": forms.TextInput(attrs={"list": "equipment-list"}),
        }
        help_texts = {"instructions": 'One step per line, e.g. "1. Grip the bar".'}


def _exercise_form(request, instance: Exercise | None = None):
    form = ExerciseForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid() and _save(form):
        messages.success(request, "Exercise saved.")
        return redirect("staff_exercise", exercise_id=form.instance.pk)
    datalists = {
        "muscle-groups": Exercise.objects.order_by("target_muscle_group")
        .values_list("target_muscle_group", flat=True).distinct(),
        "equipment-list": Exercise.objects.filter(equipment_required__isnull=False)
        .order_by("equipment_required").values_list("equipment_required", flat=True).distinct(),
    }  # fmt: skip
    back = reverse("staff_exercise", args=[instance.pk]) if instance else reverse("staff_exercises")
    return render(request, "portal/staff/edit.html", {
        "form": form, "title": "Edit exercise" if instance else "New exercise",
        "back_url": back, "datalists": datalists,
    })  # fmt: skip


@rbac("exercises", "C")
def exercise_new(request):
    return _exercise_form(request)


@rbac("exercises", "U")
def exercise_edit(request, exercise_id: int):
    return _exercise_form(request, get_object_or_404(Exercise, pk=exercise_id))


@rbac("exercises", "D")
@require_POST
def exercise_delete(request, exercise_id: int):
    ex = get_object_or_404(Exercise, pk=exercise_id)
    _delete(request, ex, "Exercise deleted.")
    if Exercise.objects.filter(pk=exercise_id).exists():  # refused: in use
        return redirect("staff_exercise", exercise_id=exercise_id)
    return redirect("staff_exercises")
