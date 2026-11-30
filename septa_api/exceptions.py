"""Exceptions for the SEPTA API client."""


class SeptaError(Exception):
    """Base exception for SEPTA API errors."""


class SeptaConnectionError(SeptaError):
    """Raised when SEPTA can't be reached or answers with a server error."""


class SeptaRequestError(SeptaError):
    """Raised when SEPTA rejects a request, e.g. an unknown station or stop."""
