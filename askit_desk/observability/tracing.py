"""Opt-in console and LangSmith traces. Configuration is read once at process startup."""

import json
import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator

from dotenv import dotenv_values
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter


def _console_line(span: ReadableSpan) -> str:
    # Explicit field selection keeps SDK metadata and exception payloads out of output.
    record = {
        "trace_id": trace.format_trace_id(span.context.trace_id),
        "span_id": trace.format_span_id(span.context.span_id),
        "parent_span_id": trace.format_span_id(span.parent.span_id) if span.parent else None,
        "step": span.name,
        "start_unix_ns": span.start_time,
        "duration_ms": (span.end_time - span.start_time) / 1_000_000,
        "status": span.status.status_code.name,
    }
    if "ticket.outcome" in span.attributes:
        record["outcome"] = span.attributes["ticket.outcome"]
    return json.dumps(record) + "\n"


def _destination_headers(settings: dict[str, str | None]) -> dict[str, str]:
    # A named legacy project and a registered agent environment have separate trace stores.
    if project := settings.get("LANGSMITH_PROJECT"):
        return {"Langsmith-Project": project}
    return {
        "Langsmith-Agent-Id": settings.get("LANGSMITH_AGENT_ID") or "askit-desk",
        "Langsmith-Agent-Environment": settings.get("LANGSMITH_AGENT_ENVIRONMENT") or "local",
    }


def _langsmith_exporter(settings: dict[str, str | None]) -> OTLPSpanExporter | None:
    key = settings.get("LANGSMITH_API_KEY")
    if not key:
        logging.getLogger(__name__).warning("LangSmith export disabled: missing API key.")
        return None
    base = settings.get("LANGSMITH_ENDPOINT") or "https://api.smith.langchain.com"
    if not base.startswith("https://"):
        logging.getLogger(__name__).warning("LangSmith export disabled: an HTTPS endpoint is required.")
        return None
    return OTLPSpanExporter(
        endpoint=base.rstrip("/") + "/otel/v1/traces",
        headers={"x-api-key": key, **_destination_headers(settings)},
        timeout=3,
    )


def _build_tracer() -> trace.Tracer | None:
    settings = dotenv_values(Path(__file__).resolve().parents[2] / ".env") | os.environ
    mode = settings.get("ASKIT_TRACE_MODE", "off")
    if mode == "off":
        return None
    if mode == "langsmith":
        exporter = _langsmith_exporter(settings)
        if exporter is None:
            return None
    elif mode == "console":
        exporter = ConsoleSpanExporter(out=sys.stderr, formatter=_console_line)
    else:
        raise ValueError("ASKIT_TRACE_MODE must be off, console or langsmith.")

    provider = TracerProvider(resource=Resource({"service.name": "askit-desk"}))
    provider.add_span_processor(BatchSpanProcessor(exporter, max_queue_size=512, max_export_batch_size=64))
    return provider.get_tracer("askit_desk")


_tracer = _build_tracer()


@contextmanager
def trace_span(name: str) -> Iterator[trace.Span]:
    if _tracer is None:
        yield trace.INVALID_SPAN
        return
    with _tracer.start_as_current_span(
        name, record_exception=False, set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception:
            span.set_status(trace.StatusCode.ERROR)
            raise
