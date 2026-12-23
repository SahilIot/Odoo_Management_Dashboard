# Custom exception system for desktop application
from __future__ import annotations
class ApiError(Exception):
    default_message = "The request failed."

    def __init__(self, message: str | None = None):
        self.message = message or self.default_message
        super().__init__(self.message)


class NotAuthenticated(ApiError):
    default_message = "You are not signed in."


class SessionExpired(NotAuthenticated):
    default_message = "Your session has ended. Please sign in again."


class LoginFailed(NotAuthenticated):
    default_message = "Sign-in failed. Check your details and try again."


class PermissionDenied(ApiError):
    default_message = "You do not have permission to view this."


class RejectedRequest(ApiError):
    default_message = "The request was not accepted."


class ServiceUnavailable(ApiError):
    default_message = "The backend is unavailable (is the database running?). Try again shortly."


class ConnectionFailed(ApiError):
    default_message = "Cannot reach the backend. Check that it is running on this computer."


class UnexpectedResponse(ApiError):
    default_message = "The backend sent an unexpected response."
