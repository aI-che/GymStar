"""Audit the whole HTTP request, including session reads and response writes."""

from django.db import connections

from .wrapper import BUSINESS_ALIAS, QueryAuditLoggerWrapper, reset_scope_stack


class RequestSQLMiddleware:
    """Install one wrapper before SessionMiddleware, before an actor is known."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        wrapper = QueryAuditLoggerWrapper(source="web")
        request._sql_audit = wrapper
        reset_scope_stack()
        try:
            with connections[BUSINESS_ALIAS].execute_wrapper(wrapper):
                return self.get_response(request)
        finally:
            del request._sql_audit
            reset_scope_stack()


class AuditLoggerMiddleware:
    """Resolve Django's lazy user inside the wrapper and attribute subsequent SQL."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not hasattr(request, "_sql_audit"):
            # Standalone use outside the normal middleware chain.
            return RequestSQLMiddleware(self._bind_actor)(request)
        return self._bind_actor(request)

    def _bind_actor(self, request):
        user = getattr(request, "user", None)
        request._sql_audit.user_id = user.pk if user is not None and user.is_authenticated else None
        return self.get_response(request)
