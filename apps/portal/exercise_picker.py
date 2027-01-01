"""Exercise picker (docs/15 §6, U6/U7): a search box plus a short list of matching exercises
as radio buttons, instead of a <select> with every one of the ~4,000 exercises.

The posted value stays the exercise id under the field's own name, so the services and the
existing forms are unchanged. Without JavaScript: type a name and submit; one exact match is
taken, otherwise the form comes back with the matches to choose from. With HTMX the matches
follow the typing (exercise_suggest)."""

from django import forms
from django.db.models import Case, IntegerField, QuerySet, Value, When
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils.safestring import SafeString, mark_safe
from django.views.decorators.http import require_GET

from apps.accounts.guards import rbac
from apps.training.models import Exercise

LIMIT = 8
SEARCH_MAX = 100
QUERY_SUFFIX = "_q"


def search(text: str, limit: int = LIMIT) -> QuerySet[Exercise]:
    """Exercises whose name has every word; names that start with the text come first."""
    text = " ".join(text.replace("\x00", "").split())[:SEARCH_MAX]
    rows = Exercise.objects.all()
    if not text:
        return rows.none()
    for word in text.split()[:6]:
        rows = rows.filter(exercise_name__icontains=word)
    rank = Case(
        When(exercise_name__iexact=text, then=Value(0)),
        When(exercise_name__istartswith=text, then=Value(1)),
        default=Value(2), output_field=IntegerField(),
    )  # fmt: skip
    return rows.annotate(rank=rank).order_by("rank", "exercise_name", "pk")[:limit]


class ExercisePicker(forms.Widget):
    template_name = "portal/_exercise_picker.html"

    def value_from_datadict(self, data, files, name):
        return {"id": data.get(name) or "", "q": data.get(name + QUERY_SUFFIX, "")}

    def value_omitted_from_data(self, data, files, name) -> bool:
        return name not in data and name + QUERY_SUFFIX not in data

    def render(self, name, value, attrs=None, renderer=None) -> SafeString:
        chosen, text, matches = None, "", []
        if isinstance(value, dict):  # posted back: keep what was typed and chosen
            text = value.get("q", "")
            chosen = _by_id(value.get("id"))
            matches = list(search(text)) if text else []
        elif value not in (None, ""):
            chosen = _by_id(value)
        if chosen is not None and chosen not in matches:
            matches.insert(0, chosen)
        if chosen is not None and not text:
            text = chosen.exercise_name
        return mark_safe(render_to_string(self.template_name, {  # noqa: S308 - autoescaped template
            "name": name, "id": (attrs or {}).get("id") or f"id_{name}", "text": text,
            "matches": matches, "chosen": chosen and chosen.pk, "q_name": name + QUERY_SUFFIX,
        }))  # fmt: skip


def _by_id(raw) -> Exercise | None:
    try:
        return Exercise.objects.filter(pk=int(raw)).first()
    except (TypeError, ValueError):
        return None


class ExercisePickField(forms.Field):
    widget = ExercisePicker
    default_error_messages = {
        "required": "Choose an exercise.",
        "choose": "Several exercises match. Choose one below.",
        "none": "No exercise matches that name.",
    }

    def to_python(self, value):
        if not value:
            return None
        if isinstance(value, (int, str)):  # initial data or a plain id
            value = {"id": str(value), "q": ""}
        found = _by_id(value.get("id"))
        if found is not None:
            return found
        text = value.get("q", "").strip()
        if not text:
            return None
        matches = list(search(text, limit=2))
        exact = Exercise.objects.filter(exercise_name__iexact=" ".join(text.split()))
        if exact.count() == 1:
            return exact.first()
        if len(matches) == 1:
            return matches[0]
        raise forms.ValidationError(self.error_messages["choose" if matches else "none"])

    def has_changed(self, initial, data) -> bool:
        return bool(data and (data.get("id") or data.get("q", "").strip()))


@rbac("exercises", "R")
@require_GET
def exercise_suggest(request):
    """HTMX: the match list for one picker (`name` = the field's html name)."""
    name = request.GET.get("name", "exercise")
    if not name.replace("-", "").replace("_", "").isalnum() or len(name) > 60:
        name = "exercise"
    text = request.GET.get(name + QUERY_SUFFIX, "")
    return render(request, "portal/_exercise_matches.html", {
        "name": name, "matches": search(text), "text": text, "chosen": None,
    })  # fmt: skip
