"""HTTP client for the dashboard backend (httpx, synchronous; the GUI runs it on worker threads).

Safety properties:
  * Loopback-only: the base address is validated, and every request URL is re-checked before it is sent.
  * The JWT is kept in memory only (a private attribute). It is never written to disk, logged, printed or put
    in an exception, in ``repr`` or in a URL. Passwords are sent once in the login request body and not kept.
  * No redirects are followed, environment proxy settings are ignored (trust_env=False), and cookies are not used.
  * Responses are validated; error messages are fixed text and never include the server's body.
"""
from __future__ import annotations

import threading
from typing import Any

import httpx

from desktop.api import models, purchase_models
from desktop.api.errors import (ApiError, ConnectionFailed, LoginFailed, NotAuthenticated, PermissionDenied,
                                RejectedRequest, ServiceUnavailable, SessionExpired, UnexpectedResponse)
from desktop.config import DEFAULT_BACKEND_URL, BackendUrlError, is_loopback_host, validate_backend_url

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 10.0
MAX_RESPONSE_BYTES = 2_000_000
MAX_PAGE_SIZE = 200


def make_http_client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT), follow_redirects=False,
                        trust_env=False, headers={"Accept": "application/json", "User-Agent": "odoo-dashboard-desktop/0.1"})


class ApiClient:
    def __init__(self, base_url: str = DEFAULT_BACKEND_URL, *, http_client: httpx.Client | None = None):
        self._base_url = validate_backend_url(base_url)          # raises BackendUrlError
        self._http = http_client or make_http_client()
        self._token: str | None = None
        self._lock = threading.Lock()

    def __repr__(self) -> str:                                   # never shows the token
        return f"ApiClient(base_url={self._base_url!r}, signed_in={self.is_authenticated})"

    __str__ = __repr__

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def is_authenticated(self) -> bool:
        with self._lock:
            return self._token is not None

    def _set_token(self, token: str | None) -> None:
        with self._lock:
            self._token = token

    def _get_token(self) -> str | None:
        with self._lock:
            return self._token

    def forget_token(self) -> None:
        """Drops the in-memory token without contacting the server."""
        self._set_token(None)

    def close(self) -> None:
        self._set_token(None)
        self._http.close()

    # ---- transport -----------------------------------------------------------------------------------------------
    def _request(self, method: str, path: str, *, json: Any = None, params: dict | None = None, auth: bool = True,
                 timeout: float | None = None) -> Any:
        url = self._base_url + path
        if not is_loopback_host(httpx.URL(url).host):             # defence in depth: never leave this computer
            raise ConnectionFailed()
        headers: dict[str, str] = {}
        if auth:
            token = self._get_token()
            if token is None:
                raise NotAuthenticated()
            headers["Authorization"] = "Bearer " + token
        try:
            response = self._http.request(method, url, json=json, params=params, headers=headers or None,
                                          **({"timeout": timeout} if timeout else {}))
        except (httpx.TimeoutException, httpx.NetworkError, httpx.ProtocolError, httpx.TooManyRedirects):
            raise ConnectionFailed() from None
        except httpx.HTTPError:
            raise ConnectionFailed() from None
        return self._interpret(response, auth=auth, path=path)

    def _interpret(self, response: httpx.Response, *, auth: bool, path: str) -> Any:
        status = response.status_code
        if status == 401:
            if auth:
                self._set_token(None)                             # the token is dead: forget it
                raise SessionExpired()
            raise LoginFailed()
        if status == 403:
            raise PermissionDenied()
        if status == 422:
            raise RejectedRequest()
        if status == 503:
            raise ServiceUnavailable()
        if status == 204:
            return None
        if status != 200:
            raise UnexpectedResponse()
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise UnexpectedResponse()
        try:
            return response.json()
        except ValueError:
            raise UnexpectedResponse() from None

    # ---- authentication ------------------------------------------------------------------------------------------
    def login(self, username: str, password: str) -> int:
        """Signs in and keeps the token in memory. Returns the token lifetime in seconds (the token is not exposed)."""
        if not isinstance(username, str) or not isinstance(password, str) or not username.strip() or not password:
            raise LoginFailed()
        self._set_token(None)
        data = self._request("POST", "/auth/login", json={"username": username, "password": password}, auth=False)
        try:
            token, expires = data["access_token"], data["expires_in"]
            if (not isinstance(token, str) or not token or data.get("token_type", "bearer").lower() != "bearer"
                    or not isinstance(expires, int) or isinstance(expires, bool)):
                raise UnexpectedResponse()
        except (KeyError, TypeError, AttributeError):
            raise UnexpectedResponse() from None
        self._set_token(token)
        return expires

    def get_current_user(self) -> models.CurrentUser:
        return models.parse_current_user(self._request("GET", "/auth/me"))

    def logout(self, *, timeout: float | None = None) -> None:
        """Revokes the token on the server and ALWAYS forgets it locally, even if the request fails."""
        try:
            if self._get_token() is not None:
                self._request("POST", "/auth/logout", timeout=timeout)
        finally:
            self._set_token(None)

    # ---- administrator --------------------------------------------------------------------------------------------
    def list_users(self, *, limit: int = 50, offset: int = 0) -> list[models.UserRow]:
        if not (type(limit) is int and 1 <= limit <= MAX_PAGE_SIZE and type(offset) is int and offset >= 0):
            raise RejectedRequest()
        data = self._request("GET", "/admin/users", params={"limit": limit, "offset": offset})
        return models.parse_list(data, models.parse_user_row)

    def list_departments(self) -> list[models.DepartmentRow]:
        return models.parse_list(self._request("GET", "/admin/departments"), models.parse_department_row)

    # ---- purchase dashboard (read-only) --------------------------------------------------------------------------
    def get_purchase_summary(self) -> purchase_models.PurchaseSummary:
        return purchase_models.parse_summary(self._request("GET", "/purchases/summary"))

    def get_purchase_options(self) -> purchase_models.PurchaseOptions:
        return purchase_models.parse_options(self._request("GET", "/purchases/options"))

    def list_purchases(self, *, search: str | None = None, group: str | None = None, supplier_id: int | None = None,
                       user_id: int | None = None, unassigned: bool = False, date_field: str = "order",
                       date_from: str | None = None, date_to: str | None = None, page: int = 1,
                       page_size: int = 25) -> purchase_models.PurchaseListing:
        def is_count(v) -> bool:
            return type(v) is int and v >= 1

        if (not is_count(page) or not (is_count(page_size) and page_size <= MAX_PAGE_SIZE) or date_field not in ("order", "expected")
                or (supplier_id is not None and not is_count(supplier_id)) or (user_id is not None and not is_count(user_id))
                or not isinstance(unassigned, bool) or (search is not None and (not isinstance(search, str) or len(search) > 64))
                or group not in (None, "draft", "pending_approval", "confirmed", "cancelled", "open", "closed")):
            raise RejectedRequest()
        params: dict[str, Any] = {"page": page, "page_size": page_size, "date_field": date_field}
        for key, value in (("search", search or None), ("group", group), ("supplier_id", supplier_id), ("user_id", user_id),
                           ("date_from", date_from), ("date_to", date_to)):
            if value is not None:
                params[key] = value
        if unassigned:
            params["unassigned"] = "true"
        return purchase_models.parse_listing(self._request("GET", "/purchases", params=params))
