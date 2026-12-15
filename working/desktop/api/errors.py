"""Errors raised by the API client. Messages are fixed, user-safe text: they never contain a response body,
a request body, a password, a token or the server's own error detail."""
from __future__ import annotations


class ApiError(Exception):
    """Base class. ``message`` is safe to show to the user."""
    default_message = "The request failed."

    def __init__(self, message: str | None = None):
        self.message = message or self.default_message
        super().__init__(self.message)


class NotAuthenticated(ApiError):
    default_message = "You are not signed in."


class SessionExpired(NotAuthenticated):
    """A signed-in request was answered with 401: the token expired, was revoked or the account changed."""
    default_message = "Your session has ended. Please sign in again."


class LoginFailed(NotAuthenticated):
    default_message = "Sign-in failed. Check your details and try again."


class PermissionDenied(ApiError):
    default_message = "You do not have permission to view this."


class RejectedRequest(ApiError):
    """HTTP 422: the server did not accept the input."""
    default_message = "The request was not accepted."


class ServiceUnavailable(ApiError):
    default_message = "The backend is unavailable (is the database running?). Try again shortly."


class ConnectionFailed(ApiError):
    default_message = "Cannot reach the backend. Check that it is running on this computer."


class UnexpectedResponse(ApiError):
    default_message = "The backend sent an unexpected response."
