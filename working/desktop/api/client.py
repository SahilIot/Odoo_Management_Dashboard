
from __future__ import annotations

import threading
from typing import Any

import httpx

from desktop.api import aging_models, gr_models, incoming_models, models, nem_models
from desktop.api.errors import (ConnectionFailed, LoginFailed, NotAuthenticated, PermissionDenied,
                                RejectedRequest, ServiceUnavailable, SessionExpired, UnexpectedResponse)
from desktop.config import DEFAULT_BACKEND_URL, BackendUrlError, is_loopback_host, validate_backend_url

CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 10.0
MAX_RESPONSE_BYTES = 2_000_000
MAX_PAGE_SIZE = 200
RECEIPT_MAX_PAGE_SIZE = 100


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

    # ---- PO Receipt NEM - Delayed Orders (read-only) --------------------------------------------------------------
    def list_nem_delays(self, *, page: int = 1, page_size: int = 25) -> nem_models.NemPage:
        """Ready PO Receipts NEM receipts with Delay Count 5 or more (read-only, one GET)."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        return nem_models.parse_nem_page(self._request("GET", "/purchases/receipts/nem-delayed", params={"page": page, "page_size": page_size}))

    def list_gr_pending(self, *, page: int = 1, page_size: int = 25) -> gr_models.GrPage:
        """GR entries (PO RETURNS (GR) NEM) still pending that were created 3 days or more ago (read-only, one GET)."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        return gr_models.parse_gr_page(self._request("GET", "/purchases/receipts/gr-pending", params={"page": page, "page_size": page_size}))

    def list_incoming_qc_aging(self, *, page: int = 1, page_size: int = 25) -> aging_models.AgingPage:
        """Incoming QC NEM quality alerts in their current stage for 3 days or more (read-only, one GET)."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        return aging_models.parse_aging_page(
            self._request("GET", "/purchases/incoming-qc-nem/stage-aging", params={"page": page, "page_size": page_size}))

    def list_incoming_qc_ready(self, *, page: int = 1, page_size: int = 25) -> incoming_models.IncomingPage:
        """Incoming QC NEM receipts the dashboard has observed Ready for 48 hours or more (read-only, one GET)."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        return incoming_models.parse_incoming_page(
            self._request("GET", "/purchases/incoming-qc-nem/ready", params={"page": page, "page_size": page_size}))
