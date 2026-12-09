import logging
import os

from fastapi.middleware.cors import CORSMiddleware

from .consul import instance_host


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format=f"%(asctime)s %(levelname)s [{instance_host()}] %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


def add_instance_header(app, service_name: str) -> None:
    """Every response carries X-Instance: <service>@<hostname>."""
    value = f"{service_name}@{instance_host()}"

    @app.middleware("http")
    async def instance_header(request, call_next):
        response = await call_next(request)
        response.headers["X-Instance"] = value
        return response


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
        expose_headers=["X-Instance"],
        max_age=600,
    )
