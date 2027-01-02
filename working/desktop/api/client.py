# Desktop application`s API communication layer.
from __future__ import annotations
import threading
from typing import Any
import httpx
from desktop.api import (aging_models, backorder_models, dropship_models, gr_models, incoming_models, job_work_models, material_return_models, models, nem_models, overview_models, project_models,
                         rfq_models, sync_models)
from desktop.api.errors import (ConnectionFailed, LoginFailed, NotAuthenticated, PermissionDenied,
                                RejectedRequest, ServiceUnavailable, SessionExpired, UnexpectedResponse)
from desktop.config import DEFAULT_BACKEND_URL, is_loopback_host, validate_backend_url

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

    def _drop_token(self, token: str | None) -> None:
        with self._lock:                                         # a late answer to an earlier login must not end the present one
            if self._token == token:
                self._token = None

    def _get_token(self) -> str | None:
        with self._lock:
            return self._token

    def forget_token(self) -> None:
        self._set_token(None)

    def close(self) -> None:
        self._set_token(None)
        self._http.close()

    #  transport 
    def _request(self, method: str, path: str, *, json: Any = None, params: dict | None = None, auth: bool = True,
                 timeout: float | None = None) -> Any:
        url = self._base_url + path
        if not is_loopback_host(httpx.URL(url).host):             # defence in depth: never leave this computer
            raise ConnectionFailed()
        headers: dict[str, str] = {}
        token = None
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
        return self._interpret(response, auth=auth, path=path, token=token)

    def _interpret(self, response: httpx.Response, *, auth: bool, path: str, token: str | None = None) -> Any:
        status = response.status_code
        if status == 401:
            if auth:
                self._drop_token(token)                           # the token is dead: forget it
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

    # authentication 
    def login(self, username: str, password: str) -> int:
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
        try:
            if self._get_token() is not None:
                self._request("POST", "/auth/logout", timeout=timeout)
        finally:
            self._set_token(None)

    # administrator 
    def list_users(self, *, limit: int = 50, offset: int = 0) -> list[models.UserRow]:
        if not (type(limit) is int and 1 <= limit <= MAX_PAGE_SIZE and type(offset) is int and offset >= 0):
            raise RejectedRequest()
        data = self._request("GET", "/admin/users", params={"limit": limit, "offset": offset})
        return models.parse_list(data, models.parse_user_row)

    def list_departments(self) -> list[models.DepartmentRow]:
        return models.parse_list(self._request("GET", "/admin/departments"), models.parse_department_row)

    #  the shared Odoo sync
    def heartbeat(self) -> sync_models.SyncStatus:
        return sync_models.parse_sync_status(self._request("POST", "/sync/heartbeat"))

    def request_sync(self) -> tuple[str, sync_models.SyncStatus]:
        return sync_models.parse_refresh(self._request("POST", "/sync/refresh"))

    #  the dashboard overview: the eight lists together (read-only)
    def get_overview(self) -> overview_models.Overview:
        return overview_models.parse_overview(self._request("GET", "/purchases/overview"))

    #  Project Stage Aging (read-only)
    def get_project_status(self) -> project_models.ProjectStatus:
        return project_models.parse_project_status(self._request("GET", "/projects/status"))

    def get_project_overview(self) -> project_models.ProjectOverview:
        return project_models.parse_project_overview(self._request("GET", "/projects/overview"))

    def get_project_tasks(self, project_id: int) -> project_models.ProjectDetail:
        if type(project_id) is not int or project_id < 1:
            raise RejectedRequest()
        return project_models.parse_project_detail(self._request("GET", f"/projects/{project_id}/tasks"))

    #  the lists (read-only)
    @staticmethod
    def _list_params(page: int, page_size: int, company: str | None) -> dict:
        if company is None:                                   # both companies
            return {"page": page, "page_size": page_size}
        if company not in nem_models.COMPANIES:
            raise RejectedRequest()
        return {"page": page, "page_size": page_size, "company": company}

    def list_nem_delays(self, *, page: int = 1, page_size: int = 25, company: str | None = None) -> nem_models.NemPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        return nem_models.parse_nem_page(self._request("GET", "/purchases/receipts/nem-delayed", params=params))

    def list_backorders(self, *, page: int = 1, page_size: int = 25, company: str | None = None, dates: str | None = None) -> backorder_models.BackorderPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        if dates not in (None, backorder_models.NO_DATE):
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        if dates is not None:
            params["dates"] = dates
        return backorder_models.parse_backorder_page(self._request("GET", "/purchases/receipts/backorders", params=params))

    def list_overdue_rfqs(self, *, page: int = 1, page_size: int = 25, company: str | None = None) -> rfq_models.RfqPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        return rfq_models.parse_rfq_page(self._request("GET", "/purchases/orders/overdue-rfqs", params=params))

    def list_job_work(self, *, page: int = 1, page_size: int = 25, company: str | None = None, dates: str | None = None) -> job_work_models.JobWorkPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        if dates not in (None, job_work_models.NO_DATE):
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        if dates is not None:
            params["dates"] = dates
        return job_work_models.parse_job_work_page(self._request("GET", "/purchases/transfers/job-work-out", params=params))

    def list_dropship_delayed(self, *, page: int = 1, page_size: int = 25, company: str | None = None) -> dropship_models.DropshipPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        return dropship_models.parse_dropship_page(self._request("GET", "/purchases/receipts/dropship-delayed", params=params))

    def list_material_returns(self, *, page: int = 1, page_size: int = 25, company: str | None = None) -> material_return_models.MaterialReturnPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        return material_return_models.parse_material_return_page(self._request("GET", "/purchases/receipts/material-returns", params=params))

    def list_gr_pending(self, *, page: int = 1, page_size: int = 25, company: str | None = None) -> gr_models.GrPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        return gr_models.parse_gr_page(self._request("GET", "/purchases/receipts/gr-pending", params=params))

    def list_incoming_qc_aging(self, *, page: int = 1, page_size: int = 25, company: str | None = None) -> aging_models.AgingPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        return aging_models.parse_aging_page(
            self._request("GET", "/purchases/incoming-qc-nem/stage-aging", params=params))

    def list_incoming_qc_ready(self, *, page: int = 1, page_size: int = 25, company: str | None = None,
                               history: str | None = None) -> incoming_models.IncomingPage:
        if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= RECEIPT_MAX_PAGE_SIZE:
            raise RejectedRequest()
        if history not in (None, "verified", "unverified"):
            raise RejectedRequest()
        params = self._list_params(page, page_size, company)
        if history is not None:
            params["history"] = history
        return incoming_models.parse_incoming_page(
            self._request("GET", "/purchases/incoming-qc-nem/ready", params=params))
