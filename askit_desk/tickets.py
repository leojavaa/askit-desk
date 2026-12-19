"""Read and write support tickets in the local SQLite database."""

import sqlite3
from contextlib import closing
from pathlib import Path
from time import perf_counter

from pydantic import ValidationError

from .observability.metrics import observe_submission
from .observability.tracing import trace_span
from .ticket_authorization import TicketAuthorization
from .ticket_draft import TicketDraft
from .ticket_service import (
    DATABASE, InvalidOperationId, OperationConflict, TicketClarificationRequired,
    TicketCreationDenied, TicketSubmission, TicketSummary, submit_ticket,
)


def lookup_ticket(*, employee_id: str, ticket_id: str, database: Path = DATABASE) -> TicketSummary | None:
    """Return the employee's matching ticket, or None if there is no match."""
    query = """
        SELECT ticket_id, title, description, status, priority
        FROM tickets AS t
        JOIN employees AS e ON e.employee_id = t.employee_id
        WHERE t.employee_id = ? AND t.ticket_id = ? AND e.active = 1
    """
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(query, (employee_id, ticket_id)).fetchone()

    return TicketSummary(**dict(row)) if row is not None else None


def create_ticket(
    *,
    employee_id: str,
    title: str,
    description: str,
    service: str,
    category: str,
    device_ref: str | None = None,
    error_code: str | None = None,
    operation_id: str | None = None,
    database: Path = DATABASE,
) -> str:
    """Return the committed ticket ID, or raise TicketClarificationRequired on ambiguity."""
    result = execute_ticket_submission(
        employee_id=employee_id, operation_id=operation_id, database=database,
        title=title, description=description, service=service, category=category,
        device_ref=device_ref, error_code=error_code,
    )
    return result.ticket_id


def execute_ticket_submission(
    *, employee_id: str, operation_id: str | None, database: Path,
    thread_id: str | None = None, authorization: TicketAuthorization | None = None,
    **draft_fields,
) -> TicketSubmission:
    """Validate and measure a submission, preserving its verified outcome for tool callers."""
    started = perf_counter()
    outcome = "failed"
    with trace_span("create_ticket") as span:
        try:
            with trace_span("ticket.validate_draft"):
                draft = TicketDraft(**draft_fields)
            submission = submit_ticket(
                employee_id=employee_id, draft=draft, operation_id=operation_id, database=database,
                thread_id=thread_id, authorization=authorization,
            )
            outcome = submission.outcome
            return submission
        except (InvalidOperationId, ValidationError):
            outcome = "invalid_input"
            raise
        except TicketClarificationRequired:
            outcome = "needs_clarification"
            raise
        except (OperationConflict, TicketCreationDenied):
            outcome = "denied"
            raise
        finally:
            span.set_attribute("ticket.outcome", outcome)
            observe_submission(outcome, perf_counter() - started)
