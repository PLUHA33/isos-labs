import logging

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
