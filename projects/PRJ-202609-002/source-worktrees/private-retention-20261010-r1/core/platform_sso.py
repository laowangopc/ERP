"""Authlib authorization-code + S256 PKCE flow. No passwords or OAuth tokens in the browser session."""
import os
from urllib.parse import parse_qsl, urlencode, urlsplit
from importlib.metadata import version, PackageNotFoundError

from fastapi import Request, HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse
from core.private_stepup import FLOW_KEY


class PrivateCallbackQuery:
    """Remove authorization codes from the scope used by the HTTP access logger."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/api/identity/callback":
            scope["identity_callback_query"] = scope.get("query_string", b"")
            scope["query_string"] = b""
        await self.app(scope, receive, send)


LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def request_origin(request, cfg):
    """The origin the browser used for this request.

    Behind the bundled gateway (Caddy, same host/network namespace) the app only
    ever sees loopback Host/Origin; the gateway has already checked the browser
    Origin and passes the public origin in X-Forwarded-Host. That header is
    trusted only when the request itself arrived over loopback and it names
    exactly the configured workbench origin.
    """
    direct = str(request.base_url).rstrip("/")
    forwarded = request.headers.get("x-forwarded-host", "")
    client = request.client.host if request.client else ""
    if forwarded and forwarded == cfg.workbench_origin and client in LOOPBACK_HOSTS \
            and urlsplit(direct).hostname in LOOPBACK_HOSTS:
        return forwarded
    return direct


def identity_oauth_class():
    try:
        if version("Authlib") != "1.9.1":
            raise ValueError("platform identity requires the reviewed Authlib version")
        from authlib.integrations.starlette_client import OAuth
    except (ImportError, PackageNotFoundError):
        raise ValueError("platform identity requires the pinned identity dependencies") from None
    return OAuth


def install_platform_sso(app, auth):
    OAuth = identity_oauth_class()
    cfg = auth.provider
    flow_cookie = auth.cookie_name + "_flow"
    secure = cfg.workbench_origin.startswith("https:")
    app.add_middleware(SessionMiddleware, secret_key=auth.config["secret"],
                       session_cookie=flow_cookie, max_age=600, same_site="lax", https_only=secure,
                       path="/api/identity")
    app.add_middleware(PrivateCallbackQuery)
    oauth = OAuth()
    client_kwargs = {"scope": "openid profile email", "code_challenge_method": "S256",
            "token_endpoint_auth_method": "none", "timeout": 5, "trust_env": False,
            "follow_redirects": False}
    # Private CA (e.g. the gateway's internal CA) for the identity provider's HTTPS.
    ca_bundle = os.environ.get("ERP_OIDC_CA_BUNDLE", "").strip()
    if ca_bundle:
        client_kwargs["verify"] = ca_bundle
    oauth.register("platform", client_id=cfg.client_id,
        server_metadata_url=cfg.issuer + "/.well-known/openid-configuration",
        client_kwargs=client_kwargs)
    client = oauth.create_client("platform")

    def logout_url(id_token):
        """Provider logout (ends the single sign-on session too), if advertised."""
        endpoint = (client.server_metadata or {}).get("end_session_endpoint", "")
        parts, issuer_origin = urlsplit(endpoint), urlsplit(cfg.issuer)
        if not endpoint or (parts.scheme, parts.netloc) != (issuer_origin.scheme, issuer_origin.netloc) \
                or parts.query or parts.fragment:
            return None
        query = {"client_id": cfg.client_id, "post_logout_redirect_uri": cfg.workbench_origin + "/"}
        if id_token:
            query["id_token_hint"] = id_token
        return endpoint + "?" + urlencode(query)

    app.state.identity_logout_url = logout_url

    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    async def trusted_metadata():
        metadata = await client.load_server_metadata()
        if metadata.get("issuer") != cfg.issuer:
            raise ValueError("OIDC issuer mismatch")
        issuer_origin = urlsplit(cfg.issuer)
        for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            endpoint = urlsplit(metadata.get(field, ""))
            if (endpoint.scheme, endpoint.netloc) != (issuer_origin.scheme, issuer_origin.netloc) or endpoint.username or endpoint.fragment:
                raise ValueError("OIDC endpoint outside configured issuer origin")

    @app.get("/api/identity/start")
    async def start(request: Request):
        if request_origin(request, cfg) != cfg.workbench_origin:
            return headers(RedirectResponse(cfg.workbench_origin + "/api/identity/start", status_code=303))
        try:
            await trusted_metadata()
            request.session.clear()
            return headers(await client.authorize_redirect(request, cfg.callback))
        except Exception:
            request.session.clear()
            return headers(RedirectResponse(cfg.workbench_origin + "/?sso_error=unavailable", status_code=303))

    @app.get("/api/identity/callback")
    async def callback(request: Request):
        # The clone alone sees the query, so access logging never receives code/state.
        original = request.scope.pop("identity_callback_query", b"")
        failure = "denied"
        fresh = request.session.get(FLOW_KEY)
        try:
            if request_origin(request, cfg) != cfg.workbench_origin or len(original) > 8192:
                raise ValueError("callback origin/query")
            pairs = parse_qsl(original.decode("ascii"), keep_blank_values=True, strict_parsing=True)
            allowed = {"state", "code", "iss", "session_state", "error", "error_description", "error_uri"}
            if (len({key for key, _ in pairs}) != len(pairs) or any(key not in allowed for key, _ in pairs) or
                not dict(pairs).get("state") or (dict(pairs).get("iss") not in {None, cfg.issuer})):
                raise ValueError("invalid callback fields")
            await trusted_metadata()
            callback_scope = dict(request.scope, query_string=original)
            validated = await client.authorize_access_token(Request(callback_scope, request.receive), leeway=30)
            if fresh:
                manager = app.state.office_private.stepup
                target = await run_in_threadpool(manager.finish, request, fresh, validated)
                response = RedirectResponse(cfg.workbench_origin + target, status_code=303)
            else:
                cookie = await run_in_threadpool(auth.establish, validated, request.cookies.get(auth.cookie_name, ""))
                response = RedirectResponse(cfg.workbench_origin + "/", status_code=303)
                response.set_cookie(auth.cookie_name, cookie, httponly=True, secure=secure, samesite="strict", max_age=28800)
        except HTTPException as error:
            failure = "unavailable" if error.status_code == 503 else "denied"
            response = RedirectResponse(cfg.workbench_origin + "/?sso_error=" + failure, status_code=303)
        except Exception:
            response = RedirectResponse(cfg.workbench_origin + "/?sso_error=" + failure, status_code=303)
        finally:
            if fresh and hasattr(app.state, "office_private"):
                app.state.office_private.stepup.cancel(fresh)
            request.session.clear()
        return headers(response)

    @app.get("/api/identity/fresh")
    async def fresh_identity(request: Request):
        ticket = request.session.get(FLOW_KEY)
        try:
            if request_origin(request, cfg) != cfg.workbench_origin:
                raise ValueError("fresh identity origin")
            manager = app.state.office_private.stepup
            ticket = await run_in_threadpool(manager.launch, request)
            await trusted_metadata()
            request.session.clear()
            request.session[FLOW_KEY] = ticket
            return headers(await client.authorize_redirect(request, cfg.callback,
                prompt="login", max_age=0))
        except Exception:
            if ticket and hasattr(app.state, "office_private"):
                app.state.office_private.stepup.cancel(ticket)
            request.session.clear()
            return headers(RedirectResponse(cfg.workbench_origin + "/?sso_error=denied", status_code=303))
