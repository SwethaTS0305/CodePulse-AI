"""Session/CSRF boundary and login routes for the existing local dashboard."""
import secrets
from fastapi import Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from . import auth


class LoginInput(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1024)


def store(request):
    return auth.Store(getattr(request.app.state, "auth_db_path", None))


def cookie(response, request, session):
    response.set_cookie(auth.COOKIE, session["token"], httponly=True,
                        secure=request.url.scheme == "https", samesite="strict", path="/",
                        max_age=auth.ABSOLUTE_SECONDS if session["authenticated"] else auth.PRELOGIN_SECONDS)


def error_response(exc):
    headers = {"Cache-Control": "no-store"}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status, headers=headers)


def install(app, frontend, require_local):
    @app.exception_handler(auth.AuthError)
    async def auth_error_handler(request, exc):
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request, exc):
        if request.url.path == "/api/auth/login":
            # Never echo passwords from Pydantic's invalid-input details.
            return JSONResponse({"detail": "Enter a username/email and a password within the allowed lengths."}, status_code=422, headers={"Cache-Control": "no-store"})
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def authentication_boundary(request, call_next):
        path = request.url.path
        guarded = path in {"/", "/login", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"} or path.startswith("/api/")
        if not guarded:
            return await call_next(request)
        try:
            require_local(request)  # Retain local-client, strict Host and Origin restrictions.
            public = path in {"/login", "/api/auth/session", "/api/auth/login"}
            session = None
            token = request.cookies.get(auth.COOKIE)
            if not public or path == "/api/auth/login":
                session = await run_in_threadpool(store(request).session, token, touch=True)
            if not public and (not session or not session["authenticated"]):
                if path == "/" or path in {"/docs", "/docs/oauth2-redirect", "/redoc"}:
                    return RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})
                raise auth.AuthError(401, "Sign in to continue. Your session may have expired.")
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                provided = request.headers.get("x-csrf-token", "")
                if not session or auth.TOKEN.fullmatch(provided) is None or not secrets.compare_digest(session["csrf"], provided):
                    raise auth.AuthError(403, "Session validation failed. Reload the page and try again.")
            request.state.auth_session = session
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        except auth.AuthError as exc:
            return error_response(exc)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers={"Cache-Control": "no-store"})

    @app.get("/login", include_in_schema=False)
    def login_page():
        return FileResponse(frontend / "login.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/auth/session")
    def session_state(request: Request):
        database = store(request)
        if not database.configured():
            return JSONResponse({"authenticated": False, "setup_required": True,
                                 "message": "Create the local owner account using the PowerShell setup command in README.md. Web registration is disabled."}, headers={"Cache-Control": "no-store"})
        token = request.cookies.get(auth.COOKIE)
        session = database.session(token, touch=True)
        created = None
        if session is None:
            created = database.new_prelogin()
            session = created
        response = JSONResponse({"authenticated": bool(session["authenticated"]), "setup_required": False,
                                 "csrf_token": session["csrf"], "idle_timeout_seconds": auth.IDLE_SECONDS,
                                 "absolute_timeout_seconds": auth.ABSOLUTE_SECONDS}, headers={"Cache-Control": "no-store"})
        if created:
            cookie(response, request, created)
        return response

    @app.post("/api/auth/login")
    def login(payload: LoginInput, request: Request):
        result = store(request).login(request.cookies.get(auth.COOKIE), payload.identifier, payload.password)
        response = JSONResponse({"authenticated": True, "username": result["username"]})
        cookie(response, request, result)
        return response

    @app.post("/api/auth/logout")
    def logout(request: Request):
        store(request).logout(request.cookies.get(auth.COOKIE))
        response = JSONResponse({"authenticated": False, "message": "Signed out."})
        response.delete_cookie(auth.COOKIE, path="/", httponly=True,
                               secure=request.url.scheme == "https", samesite="strict")
        return response
