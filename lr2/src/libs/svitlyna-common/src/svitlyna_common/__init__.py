from .consul import Registration, ServiceClient, ServiceUnavailable, instance_host
from .events import EventBus
from .web import add_instance_header, setup_logging

__all__ = [
    "EventBus",
    "Registration",
    "ServiceClient",
    "ServiceUnavailable",
    "add_instance_header",
    "instance_host",
    "setup_logging",
]
