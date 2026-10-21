"""Every failure is a page with a suggested fix, never FastAPI's raw JSON.

Exception handlers belong to the whole app (routers can't have their own), so
create_app() calls install_error_handlers(app) once. Starlette picks the handler for
the most specific exception class: NotFound and PermissionDenied are PipelineErrors,
but get their own status codes.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from riftbound_card_db.collection import db
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError
from riftbound_card_db.web.deps import NotSignedIn, app_state, find_signed_in_user, page


def error_page(request: Request, status_code: int, message: str, fix: str) -> Response:
    # Show the navigation if someone is signed in, so they can carry on from here.
    user = None
    try:
        con = db.connect(app_state(request).paths.collection_db, any_thread=True)
        try:
            user = find_signed_in_user(request, con)
        finally:
            con.close()
    except Exception:  # an error page must never fail itself (e.g. the database is the problem)
        pass
    return page(request, "error.html", user, status_code=status_code, message=message, fix=fix)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(NotSignedIn)
    async def go_sign_in(request: Request, exc: NotSignedIn) -> Response:
        request.session["next"] = request.url.path
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(PermissionDenied)
    async def forbidden(request: Request, exc: PermissionDenied) -> Response:
        return error_page(request, 403, exc.message, exc.fix)

    @app.exception_handler(NotFound)
    async def not_found(request: Request, exc: NotFound) -> Response:
        return error_page(request, 404, exc.message, exc.fix)

    @app.exception_handler(PipelineError)
    async def show_error(request: Request, exc: PipelineError) -> Response:
        return error_page(request, 400, exc.message, exc.fix)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404:
            return error_page(request, 404, "There is no page at this address.", "Use the menu to get back to the app.")
        if exc.status_code == 405:
            return error_page(request, 405, "This address can't be used that way.",
                              "Go back and use the page's own buttons and links.")
        return error_page(request, exc.status_code, str(exc.detail), "Go back and try again.")

    @app.exception_handler(RequestValidationError)
    async def bad_form(request: Request, exc: RequestValidationError) -> Response:
        # Only from hand-made requests: the app's own forms always send these fields.
        fields = sorted({str(error["loc"][-1]) for error in exc.errors()})
        return error_page(request, 400, f"The form was missing or had a wrong value for: {', '.join(fields)}.",
                          "Go back to the page and send the form again.")

    @app.exception_handler(Exception)
    async def crashed(request: Request, exc: Exception) -> Response:
        # Uvicorn still prints the full traceback in the terminal for debugging.
        return error_page(request, 500, "Something went wrong in the app.",
                          "Try again. If it keeps happening, the terminal running `web` shows what failed.")
