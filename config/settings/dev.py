from .base import *  # noqa: F403
from .base import env

# R-2: in development reset mails are printed to the runserver console, never sent.
EMAIL_BACKEND = env.str(
    "DJANGO_EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend"
)
PASSWORD_RESET_ENABLED = env.bool("DJANGO_PASSWORD_RESET_ENABLED", default=True)
DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="GymMng (dev) <no-reply@localhost>")
