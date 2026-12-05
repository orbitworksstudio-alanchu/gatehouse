"""Shared public error codes and framework exception normalization."""

from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from psycopg import Error as DatabaseError
from psycopg import InterfaceError, OperationalError
from psycopg_pool import PoolClosed, PoolTimeout, TooManyRequests
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

CODES_BY_STATUS = {
    400: {
        "validation_error", "invalid_local_time", "invalid_card", "max_per_order_exceeded",
        "unsupported_media_type", "team_too_deep", "team_cycle", "invalid_promo_code",
    },
    401: {"unauthenticated"},
    402: {"payment_declined"},
    403: {"forbidden"},
    404: {"not_found"},
    409: {
        "email_taken", "slug_taken", "already_member", "last_owner", "no_ticket_types",
        "event_cancelled", "quantity_below_sold", "sold_out", "sales_closed",
        "idempotency_conflict", "invalid_order_state", "already_refunded", "ticket_checked_in",
        "not_sold_out", "already_on_waitlist", "already_checked_in", "ticket_void",
        "team_not_empty", "promo_code_taken", "promo_code_exhausted", "promo_code_already_used",
        "max_redemptions_below_used", "seat_unavailable", "transfer_closed", "transfer_limit_reached",
    },
    413: {"payload_too_large"},
    429: {"rate_limited"},
    500: {"internal_error"},
    503: {"service_unavailable"},
}
STATUS_BY_CODE = {code: status for status, codes in CODES_BY_STATUS.items() for code in codes}


class APIError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = STATUS_BY_CODE[code]

    def response(self, headers: Mapping[str, str] | None = None) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": self.code, "message": self.message}},
            status_code=self.status,
            headers={**(headers or {}), "Cache-Control": "no-store"},
        )


FRAMEWORK_ERRORS = {
    400: ("validation_error", "Invalid request."),
    401: ("unauthenticated", "Authentication is required."),
    402: ("payment_declined", "Payment was declined."),
    403: ("forbidden", "This action is forbidden."),
    404: ("not_found", "Resource not found."),
    405: ("not_found", "Resource not found."),
    413: ("payload_too_large", "Request body is too large."),
    415: ("unsupported_media_type", "Expected an application/json request."),
    422: ("validation_error", "Invalid request."),
    429: ("rate_limited", "Too many requests."),
    503: ("service_unavailable", "Service is temporarily unavailable."),
}

DATABASE_UNAVAILABLE = (OperationalError, InterfaceError, PoolClosed, PoolTimeout, TooManyRequests)


async def api_error_handler(_request: Request, error: APIError) -> JSONResponse:
    return error.response()


async def framework_error_handler(_request: Request, error: HTTPException) -> JSONResponse:
    code, message = FRAMEWORK_ERRORS.get(error.status_code, ("internal_error", "Internal server error."))
    return APIError(code, message).response(error.headers)


async def validation_error_handler(_request: Request, _error: RequestValidationError) -> JSONResponse:
    return APIError("validation_error", "Invalid request.").response()


async def database_error_handler(_request: Request, _error: Exception) -> JSONResponse:
    return APIError("service_unavailable", "Service is temporarily unavailable.").response()


async def unexpected_error_handler(_request: Request, _error: Exception) -> JSONResponse:
    return APIError("internal_error", "Internal server error.").response()


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(APIError, api_error_handler)
    app.add_exception_handler(HTTPException, framework_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    for error_type in DATABASE_UNAVAILABLE:
        app.add_exception_handler(error_type, database_error_handler)
    app.add_exception_handler(DatabaseError, unexpected_error_handler)
    app.add_exception_handler(Exception, unexpected_error_handler)
