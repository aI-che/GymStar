"""Portal forms (docs/04 K40). Django's CharField already refuses NUL characters (H1 note),
so text input never reaches psycopg with one. Business rules stay in the services; the forms
add only the input policy the services leave to card L (password policy, e-mail format,
field lengths, freeze length 7–30)."""

import re
import secrets

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.backends.cached_db import SessionStore as CachedDbSessionStore
from django.contrib.sessions.backends.db import SessionStore as DbSessionStore
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import connection

from apps.accounts.models import PaymentMethod, User
from apps.audit.transactions import audited_atomic
from apps.memberships.models import MembershipPlan

ONLINE_METHODS = [(PaymentMethod.CREDIT_CARD, "Credit card"), (PaymentMethod.TRANSFER, "Transfer")]
_PHONE = re.compile(r"\+?[0-9 ()-]{7,20}")  # users_emergency_phone_format
PHONE_HELP = "Digits, spaces, +, ( ) and - only (7–20 characters)."


# --- one-time form nonce (double submit guard, C-SP note) -----------------------------------


# g3: each form has its own key, and a key keeps its NONCE_KEEP newest nonces (newest last), so
# several tabs (or a reload) of one form can each submit once.
NONCE_KEEP = 5

# S1 (docs/04 K40 (8)): the session is loaded at the start of a request and saved at its end,
# so two parallel POSTs (a fast double click) would both see the nonce. Nonces are therefore
# read and written under a row lock on the django_session row, committed at once; the
# request's own copy is then refreshed so its end-of-request save keeps the other tabs' nonces.
_LOCK_SESSION = (
    "SELECT session_data FROM django_session"
    " WHERE session_key = %s AND expire_date > now() FOR UPDATE"
)
_SAVE_SESSION = "UPDATE django_session SET session_data = %s WHERE session_key = %s"


def _db_session(request) -> DbSessionStore:
    session = request.session
    if not isinstance(session, DbSessionStore) or isinstance(session, CachedDbSessionStore):
        raise ImproperlyConfigured("Form nonces need the database session engine (S1).")
    return session


def _stored(raw: object) -> list[str]:
    if isinstance(raw, str):  # a session from before g3 held one nonce
        return [raw]
    return [v for v in raw if isinstance(v, str)] if isinstance(raw, list) else []


def _update_locked(session: DbSessionStore, name: str, change) -> tuple[bool, list[str]] | None:
    """Apply `change(stored) -> (result, kept)` to the committed nonces under the row lock;
    None when the session has no live row."""
    if session.session_key is None:
        return None
    with audited_atomic(), connection.cursor() as cur:
        cur.execute(_LOCK_SESSION, [session.session_key])
        row = cur.fetchone()
        if row is None:
            return None
        data = session.decode(row[0])
        result, kept = change(_stored(data.pop(name, None)))
        if kept:
            data[name] = kept
        cur.execute(_SAVE_SESSION, [session.encode(data), session.session_key])
    return result, kept


def _set_copy(session: DbSessionStore, name: str, kept: list[str]) -> None:
    if kept:
        session[name] = kept
    else:
        session.pop(name, None)


def issue_nonce(request, key: str) -> str:
    session, name = _db_session(request), f"nonce:{key}"
    value = secrets.token_urlsafe(16)

    def add(stored: list[str]) -> tuple[bool, list[str]]:
        return True, [*stored, value][-NONCE_KEEP:]

    done = _update_locked(session, name, add)
    # A session without a row yet (first page of an anonymous visitor) keeps it in its copy.
    _set_copy(session, name, done[1] if done else add(_stored(session.get(name)))[1])
    return value


def consume_nonce(request, key: str, value: str | None) -> bool:
    """True once per issued nonce; a repeated, wrong or missing nonce is False.

    A match burns that nonce only; a wrong or missing value burns every nonce of the key.
    Atomic across processes: the second of two parallel requests waits for the first one's
    lock and then finds the nonce gone."""
    session, name = _db_session(request), f"nonce:{key}"
    session.pop(name, None)  # this request's (possibly stale) copy

    # Bytes: compare_digest refuses non-ASCII str (TypeError -> a 500 that kept the nonces).
    posted = (value or "").encode()

    def take(stored: list[str]) -> tuple[bool, list[str]]:
        rest = [v for v in stored if not secrets.compare_digest(v.encode(), posted)]
        return (True, rest) if len(rest) < len(stored) else (False, [])

    done = _update_locked(session, name, take)
    if done is None:
        return False
    _set_copy(session, name, done[1])
    return done[0]


def active_plans():
    return MembershipPlan.objects.filter(is_active=True).order_by("price", "plan_name")


class PlanChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj) -> str:
        return f"{obj.plan_name} — {obj.duration_days} days, {obj.price}"


class RegistrationForm(forms.Form):
    first_name = forms.CharField(max_length=60)
    last_name = forms.CharField(max_length=60)
    email = forms.EmailField(max_length=254)
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput, strip=False)
    password2 = forms.CharField(label="Repeat password", widget=forms.PasswordInput, strip=False)
    plan = PlanChoice(queryset=MembershipPlan.objects.none(), empty_label=None)
    payment_method = forms.ChoiceField(choices=ONLINE_METHODS)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = active_plans()  # type: ignore[attr-defined]

    def clean_password1(self) -> str:
        password = self.cleaned_data["password1"]
        if not password.strip():
            raise ValidationError("This field is required.")
        return password

    def clean(self):
        data = super().clean() or {}
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The two passwords do not match.")
        elif p1:
            probe = User(email=data.get("email", ""), first_name=data.get("first_name", ""),
                         last_name=data.get("last_name", ""))  # fmt: skip
            try:
                validate_password(p1, probe)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return data


class FreezeForm(forms.Form):
    days = forms.IntegerField(
        min_value=7, max_value=30,
        error_messages={"min_value": "Choose between 7 and 30 days.",
                        "max_value": "Choose between 7 and 30 days.",
                        "invalid": "Choose between 7 and 30 days.",
                        "required": "Choose between 7 and 30 days."},
    )  # fmt: skip


class RenewForm(forms.Form):
    plan = PlanChoice(queryset=MembershipPlan.objects.none(), empty_label=None)
    payment_method = forms.ChoiceField(choices=ONLINE_METHODS)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = active_plans()  # type: ignore[attr-defined]


class ProfileForm(forms.ModelForm):
    """FR-MEM-04 fields only (docs/09 users: Member RU own); role, e-mail and is_active are
    not fields, so they cannot be posted."""

    class Meta:
        model = User
        fields = ["phone", "emergency_contact_name", "emergency_contact_phone",
                  "preferred_payment_method"]  # fmt: skip
        help_texts = {"emergency_contact_phone": PHONE_HELP}

    def clean(self):
        data = super().clean() or {}
        for name in ("phone", "emergency_contact_name", "emergency_contact_phone"):
            value = (data.get(name) or "").strip()
            data[name] = value or None
        name, phone = data["emergency_contact_name"], data["emergency_contact_phone"]
        if (name is None) != (phone is None):
            raise ValidationError("Give both the emergency contact name and phone, or neither.")
        if phone is not None and not _PHONE.fullmatch(phone):
            self.add_error("emergency_contact_phone", "Enter a valid phone number. " + PHONE_HELP)
        data["preferred_payment_method"] = data.get("preferred_payment_method") or None
        return data
