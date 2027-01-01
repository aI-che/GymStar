from typing import TYPE_CHECKING, Any

from django.contrib.auth.base_user import BaseUserManager
from django.db.models import Value
from django.db.models.functions import Lower

if TYPE_CHECKING:
    from .models import User


class UserManager(BaseUserManager["User"]):
    """`create_user` defaults to the Member role (K18); `create_superuser` = Owner role (K22)."""

    use_in_migrations = True

    def get_by_natural_key(self, username: str | None) -> "User":
        # Matches the UNIQUE (lower(email)) index (docs/02 users.email).
        return self.alias(_email_lower=Lower("email")).get(
            _email_lower=Lower(Value(username or ""))
        )

    def _create(self, email: str, password: str | None, role_name: str, **fields: Any) -> "User":
        from .models import Role

        if not email:
            raise ValueError("Users must have an email address.")
        fields.setdefault("role", None)
        if fields["role"] is None:
            fields["role"] = Role.objects.get(role_name=role_name)
        user = self.model(email=self.normalize_email(email), **fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **fields: Any) -> "User":
        from .models import RoleName

        return self._create(email, password, RoleName.MEMBER, **fields)

    def create_superuser(self, email: str, password: str | None = None, **fields: Any) -> "User":
        from .models import RoleName

        fields.pop("role", None)
        return self._create(email, password, RoleName.OWNER, **fields)
