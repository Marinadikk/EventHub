"""Domain exceptions mapped to HTTP status codes by the exception handlers."""


class DomainError(Exception):
    status_code = 400
    detail = "Bad request"

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or self.detail)
        if detail:
            self.detail = detail


class AuthenticationError(DomainError):
    status_code = 401
    detail = "Not authenticated"


class NotFoundError(DomainError):
    status_code = 404
    detail = "Resource not found"


class ForbiddenError(DomainError):
    status_code = 403
    detail = "Forbidden"


class ConflictError(DomainError):
    status_code = 409
    detail = "Conflict"


class InsufficientTicketsError(ConflictError):
    detail = "Not enough tickets available"


class BookingStateError(ConflictError):
    detail = "Invalid booking state transition"


class EventNotBookableError(ConflictError):
    detail = "Event cannot be booked"
