"""POST /auth/login, POST /auth/logout, GET /auth/me."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import get_now, get_principal, get_session, unauthenticated
from app.api.schemas import LoginRequest, TokenResponse, UserOut, user_out
from app.auth import service
from app.auth.service import AuthenticationFailed, Principal
from app.models.auth import User

router = APIRouter(prefix="/auth", tags=["auth"])
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request, response: Response, session: Session = Depends(get_session),
          now: datetime = Depends(get_now)) -> TokenResponse:
    response.headers.update(_NO_STORE)
    try:
        result = service.authenticate(session, username=body.username, password=body.password,
                                      secret=request.app.state.settings.jwt_secret, now=now,
                                      ttl_seconds=request.app.state.token_ttl_seconds)
    except AuthenticationFailed:
        raise unauthenticated() from None
    return TokenResponse(access_token=result.access_token, expires_in=result.expires_in)


@router.post("/logout", status_code=204)
def logout(principal: Principal = Depends(get_principal), session: Session = Depends(get_session),
           now: datetime = Depends(get_now)) -> Response:
    service.logout(session, principal, now=now)
    return Response(status_code=204, headers=_NO_STORE)


@router.get("/me", response_model=UserOut)
def me(response: Response, principal: Principal = Depends(get_principal), session: Session = Depends(get_session),
       now: datetime = Depends(get_now)) -> UserOut:
    response.headers.update(_NO_STORE)
    return user_out(session.get(User, principal.user_id), now)
