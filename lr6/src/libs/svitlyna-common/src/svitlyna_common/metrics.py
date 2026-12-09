"""Domain and asynchronous-path metrics shared by the services.

Gauges that describe a database (outbox, sagas, quota) are reported by every instance
of the service with the same value; dashboards and alerts take max by service.
"""

from prometheus_client import Counter, Gauge, Histogram

MESSAGES = Counter(
    "svitlyna_messages_total", "Deliveries handled by this consumer instance", ["queue", "result"],
)
REDELIVERIES = Counter(
    "svitlyna_message_redeliveries_total", "Deliveries that were a repeated attempt", ["queue"],
)
MESSAGE_DURATION = Histogram(
    "svitlyna_message_handling_seconds", "Time spent in the message handler", ["queue"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

OUTBOX_PUBLISHED = Counter("svitlyna_outbox_published_total", "Outbox rows published by this instance")
OUTBOX_PENDING = Gauge("svitlyna_outbox_pending_events", "Unpublished outbox rows")
OUTBOX_LAG = Gauge(
    "svitlyna_outbox_lag_seconds", "Age of the oldest unpublished outbox row (0 if none)",
)

UPLOADS = Counter("svitlyna_uploads_total", "Upload requests by outcome", ["result"])
UPLOADED_BYTES = Counter("svitlyna_uploaded_bytes_total", "Bytes of accepted uploads")
SAGAS_FINISHED = Counter("svitlyna_sagas_finished_total", "Upload sagas by final state", ["state"])
SAGA_DURATION = Histogram(
    "svitlyna_saga_duration_seconds", "From upload to the final state of the saga", ["state"],
    buckets=(0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0),
)
SAGAS_OPEN = Gauge("svitlyna_sagas_open", "Sagas in STARTED or COMPENSATING")
SAGA_OLDEST_OPEN = Gauge(
    "svitlyna_saga_oldest_open_seconds", "Age of the oldest saga in STARTED or COMPENSATING (0 if none)",
)
DEAD_LETTERS = Counter("svitlyna_dead_letters_total", "Dead-lettered events received by gallery", ["type"])
QUOTA_USED = Gauge("svitlyna_quota_used_bytes", "Quota used by all users together")
