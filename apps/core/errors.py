"""Business refusals raised from PL/pgSQL (docs/04 K32 (1)).

Every procedure, function and trigger refuses with
`RAISE EXCEPTION USING ERRCODE = 'GM001', MESSAGE = '<stable_snake_case_code>'` and puts no
value (id, e-mail, amount) into MESSAGE or DETAIL. P0001, the default of a plain RAISE, is
deliberately not used, so unrelated errors are never mistaken for business answers.
"""

BUSINESS_SQLSTATE = "GM001"


class BusinessError(Exception):
    """A business rule refused the operation (docs/04 K33 (7)); `code` is stable for callers
    and tests, the message is for people. Apps subclass it (MembershipError, CheckinError)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def business_error_code(exc: BaseException) -> str | None:
    """The code of a GM001 refusal (Django's wrapper or the psycopg error itself), else None."""
    for err in (exc, exc.__cause__):
        if getattr(err, "sqlstate", None) == BUSINESS_SQLSTATE:
            diag = getattr(err, "diag", None)
            return getattr(diag, "message_primary", None)
    return None
