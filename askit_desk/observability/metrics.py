"""Process-local ticket metrics, exported in Prometheus text format."""

import logging

from prometheus_client import CollectorRegistry, Histogram, generate_latest


_registry = CollectorRegistry()
_submission_duration = Histogram(
    "askit_ticket_submission_duration_seconds",
    "Time from ticket draft validation through submission completion.",
    labelnames=("outcome",),
    registry=_registry,
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


def observe_submission(outcome: str, duration_seconds: float) -> None:
    try:
        _submission_duration.labels(outcome=outcome).observe(duration_seconds)
    except Exception:
        # Telemetry failure must not turn a committed write into an apparent failure.
        logging.getLogger(__name__).warning("Ticket submission metric unavailable")


def export_metrics() -> str:
    """Return a snapshot from the current application process."""
    return generate_latest(_registry).decode("utf-8")
