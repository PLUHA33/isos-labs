import os

from fastapi.middleware.cors import CORSMiddleware


def add_cors(app) -> None:
    """CORS for the origins in CORS_ALLOW_ORIGINS (comma-separated, no wildcard).

    Added last, so it is the outermost middleware: preflight requests are answered
    before routing and authentication, and 401/403 responses also carry the headers.
    Bearer tokens travel in a header, not in cookies, so credentials stay disallowed.
    """
    origins = [o.strip() for o in os.environ.get("CORS_ALLOW_ORIGINS", "").split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,
        expose_headers=["X-Instance", "X-Trace-Id"],
        max_age=600,
    )
