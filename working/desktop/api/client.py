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

from desktop.api import models, nem_models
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

    def get_purchase_sync_status(self) -> purchase_models.PurchaseSyncStatus:
        return purchase_models.parse_sync_status(self._request("GET", "/purchases/sync-status"))

    def get_purchase_options(self) -> purchase_models.PurchaseOptions:
        return purchase_models.parse_options(self._request("GET", "/purchases/options"))

    def list_purchases(self, *, search: str | None = None, group: str | None = None, supplier_id: int | None = None,
                       user_id: int | None = None, unassigned: bool = False, date_field: str = "order",
                       date_from: str | None = None, date_to: str | None = None, page: int = 1,
                       page_size: int = 25, sort: str | None = None, direction: str | None = None,
                       age: str | None = None, schedule: str | None = None) -> purchase_models.PurchaseListing:
        def is_count(v) -> bool:
            return type(v) is int and v >= 1

        if (not is_count(page) or not (is_count(page_size) and page_size <= RECEIPT_MAX_PAGE_SIZE) or date_field not in ("order", "expected")
                or (supplier_id is not None and not is_count(supplier_id)) or (user_id is not None and not is_count(user_id))
                or not isinstance(unassigned, bool) or (search is not None and (not isinstance(search, str) or len(search) > 64))
                or group not in (None, "draft", "pending_approval", "confirmed", "cancelled", "open", "closed")
                or sort not in (None, *PURCHASE_SORT_FIELDS) or direction not in (None, "asc", "desc")
                or age not in (None, "within_3", "over_3", "over_7", "over_15")
                or schedule not in (None, "on_time", "approaching", "passed", "none")):
            raise RejectedRequest()
        params: dict[str, Any] = {"page": page, "page_size": page_size, "date_field": date_field}
        if sort is not None:
            params["sort"] = sort
        if direction is not None:
            params["direction"] = direction
        if age is not None:
            params["age"] = age
        if schedule is not None:
            params["schedule"] = schedule
        for key, value in (("search", search or None), ("group", group), ("supplier_id", supplier_id), ("user_id", user_id),
                           ("date_from", date_from), ("date_to", date_to)):
            if value is not None:
                params[key] = value
        if unassigned:
            params["unassigned"] = "true"
        return purchase_models.parse_listing(self._request("GET", "/purchases", params=params))

    def get_purchase(self, order_id: int, *, link_base: str | None = None) -> purchase_models.PurchaseRow:
        """One purchase order (read-only). ``link_base`` is the validated web address reported by the listing."""
        if type(order_id) is not int or not 1 <= order_id <= 2_147_483_647:
            raise RejectedRequest()
        return purchase_models.parse_row(self._request("GET", f"/purchases/{order_id}"), link_base)

    # ---- delayed goods receipts (read-only; Delay Count > 5 receipts, from the synchronised cache) ----------------------------
    def get_receipt_summary(self, *, view: str = "open", state: str | None = None) -> receipt_models.ReceiptSummary:
        if view not in receipt_models.VIEWS or state not in (None, *RECEIPT_STATES):
            raise RejectedRequest()
        params: dict[str, Any] = {"view": view}
        if state is not None:
            params["state"] = state
        return receipt_models.parse_summary(self._request("GET", "/purchases/receipts/summary", params=params))

    def get_receipt_options(self) -> receipt_models.ReceiptOptions:
        return receipt_models.parse_options(self._request("GET", "/purchases/receipts/options"))

    def list_receipts(self, *, view: str = "open", min_delay: int = 5, level: str | None = None, state: str | None = None, supplier_id: int | None = None,
                      scheduled_from: str | None = None, scheduled_to: str | None = None, purchase_id: int | None = None,
                      purchase_order: str | None = None, search: str | None = None, sort: str | None = None, direction: str | None = None,
                      page: int = 1, page_size: int = 25) -> receipt_models.ReceiptPage:
        def is_count(v) -> bool:
            return type(v) is int and v >= 1

        if (min_delay not in (5, 10, 15) or type(min_delay) is not int or level not in (None, *receipt_models.LEVELS)
                or state not in (None, *RECEIPT_STATES) or view not in receipt_models.VIEWS
                or (supplier_id is not None and not is_count(supplier_id)) or (purchase_id is not None and not is_count(purchase_id))
                or not is_count(page) or not (is_count(page_size) and page_size <= RECEIPT_MAX_PAGE_SIZE)
                or sort not in (None, *RECEIPT_SORT_FIELDS) or direction not in (None, "asc", "desc")
                or any(v is not None and (not isinstance(v, str) or len(v) > 64) for v in (purchase_order, search))
                or any(v is not None and (not isinstance(v, str) or len(v) != 10) for v in (scheduled_from, scheduled_to))):
            raise RejectedRequest()
        params: dict[str, Any] = {"view": view, "min_delay": min_delay, "page": page, "page_size": page_size}
        for key, value in (("level", level), ("state", state), ("supplier_id", supplier_id), ("scheduled_from", scheduled_from),
                           ("scheduled_to", scheduled_to), ("purchase_id", purchase_id), ("purchase_order", purchase_order or None),
                           ("search", search or None), ("sort", sort), ("direction", direction)):
            if value is not None:
                params[key] = value
        return receipt_models.parse_page(self._request("GET", "/purchases/receipts", params=params))

    def list_nem_delays(self, *, page: int = 1, page_size: int = 25) -> nem_models.NemPage:
        """PO Receipt NEM receipts with Delay Count 5 or more (read-only, one GET)."""
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        return nem_models.parse_nem_page(self._request("GET", "/purchases/receipts/nem-delayed", params={"page": page, "page_size": page_size}))

    def get_receipt(self, receipt_id: int) -> receipt_models.ReceiptDetail:
        if type(receipt_id) is not int or not 1 <= receipt_id <= 2_147_483_647:
            raise RejectedRequest()
        return receipt_models.parse_detail(self._request("GET", f"/purchases/receipts/{receipt_id}"))

    # ---- purchase intelligence (read-only; Stage 6A endpoints) ----------------------------------------------------
    def get_intelligence_overview(self) -> intelligence_models.Overview:
        return intelligence_models.parse_overview(self._request("GET", "/purchases/intelligence/overview"))

    @staticmethod
    def _intel_params(*, page, page_size, supplier_id=None, user_id=None, unassigned=False, extra=None) -> dict:
        def is_count(v) -> bool:
            return type(v) is int and v >= 1

        if (not is_count(page) or not (is_count(page_size) and page_size <= 100) or (supplier_id is not None and not is_count(supplier_id))
                or (user_id is not None and not is_count(user_id)) or not isinstance(unassigned, bool)):
            raise RejectedRequest()
        params: dict[str, Any] = {"page": page, "page_size": page_size}
        for key, value in (("supplier_id", supplier_id), ("user_id", user_id)):
            if value is not None:
                params[key] = value
        if unassigned:
            params["unassigned"] = "true"
        params.update(extra or {})
        return params

    def list_intelligence_late(self, *, link_base: str | None, supplier_id: int | None = None, user_id: int | None = None,
                               unassigned: bool = False, min_days: int = 1, page: int = 1,
                               page_size: int = 50) -> intelligence_models.LateListing:
        if type(min_days) is not int or min_days < 1:
            raise RejectedRequest()
        params = self._intel_params(page=page, page_size=page_size, supplier_id=supplier_id, user_id=user_id, unassigned=unassigned,
                                    extra={"min_days": min_days} if min_days > 1 else None)
        return intelligence_models.parse_late(self._request("GET", "/purchases/intelligence/late", params=params),
                                              intelligence_models.link_validator(link_base))

    def get_intelligence_attention(self) -> attention_models.Attention:
        """Estimated approval / RFQ ageing (Stage 7B.1c; read-only, cached data)."""
        return attention_models.parse_attention(self._request("GET", "/purchases/intelligence/attention"))

    def list_intelligence_suppliers(self, *, page: int = 1, page_size: int = 50) -> intelligence_models.SuppliersListing:
        params = self._intel_params(page=page, page_size=page_size)
        return intelligence_models.parse_suppliers(self._request("GET", "/purchases/intelligence/suppliers", params=params))

    def list_intelligence_follow_up_people(self, *, page: int = 1, page_size: int = 25) -> intelligence_models.FollowUpPeople:
        params = self._intel_params(page=page, page_size=page_size)
        return intelligence_models.parse_follow_up_people(self._request("GET", "/purchases/intelligence/follow-up/people", params=params))

    def list_intelligence_follow_up(self, *, link_base: str | None, rule: str | None = None, supplier_id: int | None = None,
                                    user_id: int | None = None, unassigned: bool = False, page: int = 1,
                                    page_size: int = 50) -> intelligence_models.FollowUpListing:
        if rule is not None and rule not in intelligence_models.RULES:
            raise RejectedRequest()
        params = self._intel_params(page=page, page_size=page_size, supplier_id=supplier_id, user_id=user_id, unassigned=unassigned,
                                    extra={"rule": rule} if rule else None)
        return intelligence_models.parse_follow_up(self._request("GET", "/purchases/intelligence/follow-up", params=params),
                                                   intelligence_models.link_validator(link_base))
