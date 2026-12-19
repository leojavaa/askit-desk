"""Employee-scoped ticket tools for the support agent."""

import logging
import sqlite3
from dataclasses import asdict
from pathlib import Path

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, ConfigDict, Field

from askit_desk.ticket_authorization import TicketAuthorization
from askit_desk.ticket_draft import TicketDraft
from askit_desk.ticket_service import OperationConflict, TicketClarificationRequired, TicketCreationDenied
from askit_desk.tickets import DATABASE, execute_ticket_submission, lookup_ticket


class TicketLookupInput(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True
    )

    ticket_id: str = Field(min_length=1, max_length=128, description="Exact support ticket ID")


def build_ticket_lookup(*, employee_id: str, database: Path = DATABASE) -> BaseTool:
    """Bind lookup to the trusted profile for this agent session."""
    if not isinstance(employee_id, str) or not employee_id.strip():
        raise ValueError("Ticket lookup requires a selected employee profile.")

    @tool(args_schema=TicketLookupInput)
    def ticket_lookup(ticket_id: str) -> dict:
        """Get a ticket summary by exact ID for the selected employee."""
        try:
            ticket = lookup_ticket(employee_id=employee_id, ticket_id=ticket_id, database=database)
        except sqlite3.Error as exc:
            logging.getLogger(__name__).warning("Ticket lookup unavailable (%s)", type(exc).__name__)
            return {"status": "unavailable", "ticket": None, "error_code": "ticket_lookup_unavailable"}

        if ticket is None:
            return {"status": "not_found", "ticket": None}

        return {"status": "ok", "ticket": asdict(ticket)}

    return ticket_lookup


def build_create_ticket(
    *, employee_id: str, thread_id: str, operation_id: str,
    authorization: TicketAuthorization | None, database: Path = DATABASE,
) -> BaseTool:
    """Bind one write tool to the application's current employee, thread and operation."""
    if not all(isinstance(value, str) and value.strip() for value in (employee_id, thread_id, operation_id)):
        raise ValueError("Ticket creation requires employee, thread and operation context.")
    if operation_id != operation_id.strip() or len(operation_id) > 128 or "\x00" in operation_id:
        raise ValueError("A valid operation ID is required.")

    @tool(args_schema=TicketDraft)
    def create_ticket(**draft_fields) -> dict:
        """Submit the employee's authorized IT ticket draft. Report the returned outcome."""
        try:
            result = execute_ticket_submission(
                employee_id=employee_id, thread_id=thread_id, operation_id=operation_id,
                authorization=authorization, database=database, **draft_fields,
            )
        except TicketClarificationRequired as exc:
            return {
                "status": "needs_clarification", "candidate_ids": list(exc.check.ticket_ids),
                "candidates": [asdict(ticket) for ticket in exc.check.candidates],
                "search_incomplete": exc.check.search_incomplete,
                "can_distinguish": not (exc.check.search_incomplete or exc.check.has_strong_matches),
            }
        except (TicketCreationDenied, OperationConflict):
            return {"status": "denied"}
        except sqlite3.Error as exc:
            logging.getLogger(__name__).warning("Ticket creation unavailable (%s)", type(exc).__name__)
            return {"status": "unavailable", "error_code": "ticket_creation_unavailable"}

        return {"status": "ok", "outcome": result.outcome, "ticket_id": result.ticket_id,
                "operation_id": operation_id}

    return create_ticket
