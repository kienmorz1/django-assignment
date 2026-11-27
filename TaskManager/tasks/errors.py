"""One consistent error shape for every 4xx/5xx the API returns:

    {"error": {"code": "VALIDATION_ERROR", "message": "Validation failed",
               "details": [{"field": "title", "issue": "must not be empty"}]}}

`code` and `message` are always strings.
"""
from http import HTTPStatus

from django.http import JsonResponse
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

# Friendlier wording for the generic DRF error codes.
GENERIC_ISSUES = {
    "blank": "must not be empty",
    "required": "is required",
    "null": "must not be null",
}

CODE_BY_STATUS = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    415: "UNSUPPORTED_MEDIA_TYPE",
    429: "TOO_MANY_REQUESTS",
}


def error_response(code, message, details=None, status=400):
    """Build the standard error Response."""
    return Response(
        {"error": {"code": str(code), "message": str(message), "details": list(details or [])}},
        status=status,
    )


def _issue(item):
    return GENERIC_ISSUES.get(getattr(item, "code", None)) or str(item)


def serializer_errors_to_details(errors, prefix=""):
    """Flatten `serializer.errors` into [{"field": ..., "issue": ...}, ...]."""
    details = []
    if isinstance(errors, dict):
        for field, value in errors.items():
            path = f"{prefix}.{field}" if prefix else str(field)
            details.extend(serializer_errors_to_details(value, path))
    elif isinstance(errors, (list, tuple)):
        for index, item in enumerate(errors):
            if isinstance(item, (dict, list, tuple)):
                details.extend(serializer_errors_to_details(item, f"{prefix}[{index}]"))
            else:
                details.append({"field": prefix or "non_field_errors", "issue": _issue(item)})
    else:
        details.append({"field": prefix or "non_field_errors", "issue": _issue(errors)})
    return details


def validation_error_response(errors, status=400, code="VALIDATION_ERROR", message="Validation failed", prefix=""):
    return error_response(code, message, serializer_errors_to_details(errors, prefix), status)


def not_found_response(what="Resource"):
    return error_response("NOT_FOUND", f"{what} not found", [], 404)


def api_exception_handler(exc, context):
    """Safety net: anything DRF raises (bad filter values, invalid page, malformed JSON,
    wrong method, ...) is reshaped into the standard error format."""
    from rest_framework.exceptions import ValidationError

    response = drf_exception_handler(exc, context)
    if response is None:
        return None  # not an API error; let Django deal with it

    if isinstance(exc, ValidationError):
        new = validation_error_response(exc.detail)
    else:
        detail = response.data.get("detail") if isinstance(response.data, dict) else None
        message = str(detail) if detail else HTTPStatus(response.status_code).phrase
        code = CODE_BY_STATUS.get(response.status_code, f"HTTP_{response.status_code}")
        new = error_response(code, message, [], response.status_code)

    for header in ("Allow", "Retry-After", "WWW-Authenticate"):
        if header in response:
            new[header] = response[header]
    return new


def not_found_view(request, exception=None):
    """handler404 for URLs that do not exist at all."""
    return JsonResponse(
        {"error": {"code": "NOT_FOUND", "message": "Resource not found", "details": []}}, status=404
    )
