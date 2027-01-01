import os
from fastapi import HTTPException, Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from utils import tester_access
from utils.jwt_util import verify_token

security = HTTPBearer()

# Endpoints an authenticated-but-pending-password-change user may still call --
# the change-password endpoint itself, plus session endpoints needed to
# complete or abandon the flow. Everything else 403s while the flag is set.
# See migration 045 / controllers/auth.py's must_change_password claim.
_PASSWORD_CHANGE_EXEMPT_PATHS = {
    "/api/auth/change-password",
    "/api/auth/logout",
    "/api/auth/me",
}

# The broker and customer portals sign their users in with the same key, from
# their own user tables, so their role "1" is a portal admin and not one of ours.
_BROKER_API = "/api/broker/"
_CUSTOMER_API = "/api/consumer/"


def portal_api(payload: dict):
    """The only part of the API a portal login may call; None for a staff login.

    Only staff logins carry a `modules` list (controllers/auth.py). Anything
    without one is treated as a customer login, never as staff.
    """
    if "broker_id" in payload:
        return _BROKER_API
    if not isinstance(payload.get("modules"), list):
        return _CUSTOMER_API
    return None


async def require_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
):
    """
    JWT auth dependency.  Guarantees:
      1. Token is valid and unexpired.
      2. Token's rep_id matches this deployment's TENANT_REP_ID (defense-in-depth).
         If the token pre-dates multi-tenancy (no rep_id claim), the check is
         skipped so existing sessions continue to work without forced re-login.
      3. If the token carries must_change_password=true, only a small allowlist
         of auth/session endpoints are reachable -- every other protected route
         403s until the password is changed (see change-password's re-issued
         token). Legacy tokens without this claim are unaffected.
      4. A broker login reaches only /api/broker/, a customer login only
         /api/consumer/ (see portal_api).
      5. A tester (role 9) reaches only what utils/tester_access.py opens.
    """
    payload = verify_token(credentials.credentials)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    token_rep_id  = payload.get("rep_id")
    tenant_rep_id = int(os.getenv("TENANT_REP_ID", "0")) or None

    if token_rep_id is not None and tenant_rep_id is not None:
        if token_rep_id != tenant_rep_id:
            raise HTTPException(
                status_code=403,
                detail="Token issued for a different tenant",
            )

    # scope["path"] is the address the router matched. request.url is built from
    # the Host header, which the caller controls.
    portal = portal_api(payload)
    if portal and not request.scope["path"].startswith(portal):
        raise HTTPException(status_code=403, detail="This login cannot open this part of ORBIC.")

    if payload.get("must_change_password") and request.url.path not in _PASSWORD_CHANGE_EXEMPT_PATHS:
        raise HTTPException(
            status_code=403,
            detail="Password change required before continuing",
        )

    if tester_access.is_tester(payload.get("role")):
        if not tester_access.path_open(request.method, request.url.path):
            raise HTTPException(status_code=403, detail="This is not part of the test.")
        closed = await tester_access.closed_reason(payload.get("user_id"))
        if closed and request.url.path not in _PASSWORD_CHANGE_EXEMPT_PATHS:
            raise HTTPException(status_code=403, detail=closed)

    return payload


async def require_admin(payload: dict = Depends(require_auth)):
    if str(payload.get("role")) not in ("1", "admin"):
        raise HTTPException(status_code=403, detail="Admin access required")
    return payload


def require_module(module: str):
    """
    Dependency factory: 403s unless the caller's JWT `modules` claim includes
    `module`. Config-based entitlement for this pilot phase -- see
    docs/ORBIC_PRODUCT_MODULARIZATION_SCOPE.md section 15 and
    utils/tenant_module_config.py. A token without a `modules` list is refused.
    """

    async def _check(payload: dict = Depends(require_auth)):
        if module not in (payload.get("modules") or []):
            raise HTTPException(
                status_code=403,
                detail=f"The '{module}' module is not included in your ORBIC subscription",
            )
        return payload

    return _check


def require_any_module(*modules: str):
    """
    Like require_module, but passes if the caller has ANY of the listed
    modules -- for the handful of endpoints genuinely shared by two product
    flows (e.g. a commission row edit used by both Sales and Commission
    Audit). A token without a `modules` list is refused.
    """

    async def _check(payload: dict = Depends(require_auth)):
        claim = payload.get("modules") or []
        if not any(m in claim for m in modules):
            raise HTTPException(
                status_code=403,
                detail=f"None of the required modules ({', '.join(modules)}) are included in your ORBIC subscription",
            )
        return payload

    return _check
