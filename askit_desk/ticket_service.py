"""Duplicate checks and transactional creation for validated ticket drafts."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from .observability.tracing import trace_span
from .ticket_authorization import TicketAuthorization, draft_hash
from .ticket_draft import TicketDraft


DATABASE = Path(__file__).resolve().parents[1] / "runtime" / "askit.db"
WRITE_TIMEOUT_SECONDS = 5.0

# Bound the work per request. An incomplete search must never authorize creation.
CANDIDATE_LIMIT = 50


@dataclass(frozen=True)
class TicketSummary:
    ticket_id: str
    title: str
    description: str
    status: str
    priority: str


@dataclass(frozen=True)
class DuplicateCheck:
    outcome: Literal["existing", "needs_clarification", "no_match"]
    candidates: tuple[TicketSummary, ...] = ()
    search_incomplete: bool = False
    has_strong_matches: bool = False

    @property
    def ticket_ids(self) -> tuple[str, ...]:
        return tuple(ticket.ticket_id for ticket in self.candidates)


def _normalize(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _compare(draft: TicketDraft, row: sqlite3.Row) -> Literal["strong", "possible", "distinct"]:
    device, prior_device = _normalize(draft.device_ref), _normalize(row["device_ref"])
    error, prior_error = _normalize(draft.error_code), _normalize(row["error_code"])
    if device and prior_device and device != prior_device:
        return "distinct"
    if error and prior_error and error != prior_error:
        return "distinct"

    same_category = draft.category == row["category"]
    known_categories = "other" not in (draft.category, row["category"])
    if known_categories and not same_category:
        return "distinct"

    same_device = bool(device and device == prior_device)
    same_error = bool(error and error == prior_error)
    same_description = _normalize(draft.description) == _normalize(row["description"])
    if same_category and (
        (same_device and same_error) or (same_description and (same_device or same_error))
    ):
        return "strong"
    return "possible"


def check_duplicate(
    *, employee_id: str, draft: TicketDraft, database: Path = DATABASE
) -> DuplicateCheck:
    """Compare active tickets for the employee supplied by trusted application code."""
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        return _check_duplicate(connection, employee_id, draft)


def _check_duplicate(
    connection: sqlite3.Connection, employee_id: str, draft: TicketDraft, reviewed_ticket_ids: tuple[str, ...] = (),
) -> DuplicateCheck:
    query = """
        SELECT t.ticket_id, t.title, t.status, t.priority, t.category, t.device_ref, t.error_code, t.description
        FROM tickets AS t
        JOIN employees AS e ON e.employee_id = t.employee_id
        WHERE t.employee_id = ? AND e.active = 1 AND t.service = ?
          AND t.status IN ('open', 'in_progress')
        ORDER BY t.ticket_id
        LIMIT ?
    """
    rows = connection.execute(query, (employee_id, draft.service, CANDIDATE_LIMIT + 1)).fetchall()

    strong = []
    possible = []
    for row in rows[:CANDIDATE_LIMIT]:
        match = _compare(draft, row)
        if match == "distinct":
            continue
        ticket = TicketSummary(ticket_id=row["ticket_id"], title=row["title"], description=row["description"],
                               status=row["status"], priority=row["priority"])
        if match == "strong":
            strong.append(ticket)
        elif ticket.ticket_id not in reviewed_ticket_ids:
            possible.append(ticket)

    incomplete = len(rows) > CANDIDATE_LIMIT
    if len(strong) == 1 and not incomplete:
        return DuplicateCheck("existing", tuple(strong))
    if strong or possible or incomplete:
        return DuplicateCheck("needs_clarification", tuple(strong + possible), incomplete, has_strong_matches=bool(strong))
    return DuplicateCheck("no_match")


class TicketClarificationRequired(ValueError):
    """The caller must resolve the possible matches before submitting again."""

    def __init__(self, check: DuplicateCheck):
        super().__init__("More details are required to distinguish this issue from active tickets.")
        self.check = check


class OperationConflict(ValueError):
    """An operation ID is already bound to another employee or validated draft."""


def _insert_ticket(connection: sqlite3.Connection, employee_id: str, draft: TicketDraft) -> str:
    ticket_id = str(uuid4())
    connection.execute("""
        INSERT INTO tickets (
            ticket_id, employee_id, title, description, service, category, device_ref, error_code
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (ticket_id, employee_id, draft.title, draft.description, draft.service, draft.category,
          draft.device_ref, draft.error_code))
    return ticket_id


class TicketCreationDenied(ValueError):
    """The selected profile cannot create a ticket."""


class InvalidOperationId(ValueError):
    """The supplied operation identifier is malformed."""


@dataclass(frozen=True)
class TicketSubmission:
    ticket_id: str
    outcome: Literal["created", "existing", "replayed"]


def create_or_reuse_ticket(
    *, employee_id: str, draft: TicketDraft, operation_id: str | None = None, database: Path = DATABASE
) -> str:
    """Return the ticket ID for callers that only need the identifier."""
    return submit_ticket(
        employee_id=employee_id, draft=draft, operation_id=operation_id, database=database,
    ).ticket_id


def submit_ticket(
    *, employee_id: str, draft: TicketDraft, operation_id: str | None = None, database: Path = DATABASE,
    thread_id: str | None = None, authorization: TicketAuthorization | None = None,
) -> TicketSubmission:
    """Commit a successful operation once. Retries must supply the original operation ID."""
    if operation_id is None:
        operation_id = str(uuid4())
    if (not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 128
            or operation_id.strip() != operation_id or "\x00" in operation_id):
        raise InvalidOperationId("A valid operation ID is required.")

    payload_hash = draft_hash(draft)
    uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=WRITE_TIMEOUT_SECONDS)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            with trace_span("sqlite.write_lock"):
                connection.execute("BEGIN IMMEDIATE")
            # Agent submissions carry thread context. Check expiry after acquiring the write lock.
            if thread_id is not None or authorization is not None:
                if not thread_id or authorization is None or not authorization.permits(
                    employee_id, thread_id, operation_id, payload_hash
                ):
                    raise TicketCreationDenied("A current approval for this exact draft is required.")
            active = connection.execute(
                "SELECT 1 FROM employees WHERE employee_id = ? AND active = 1", (employee_id,)
            ).fetchone()
            if active is None:
                raise TicketCreationDenied("Ticket creation requires an active employee.")

            with trace_span("ticket.lookup_receipt"):
                receipt = connection.execute(
                    "SELECT principal_id, payload_hash, ticket_id FROM operations WHERE operation_id = ?",
                    (operation_id,),
                ).fetchone()
            if receipt is not None:
                if receipt["principal_id"] != employee_id or receipt["payload_hash"] != payload_hash:
                    raise OperationConflict("Operation ID does not match this submission.")
                return TicketSubmission(receipt["ticket_id"], "replayed")

            with trace_span("ticket.check_duplicate"):
                reviewed = authorization.reviewed_ticket_ids if authorization else ()
                check = _check_duplicate(connection, employee_id, draft, reviewed)
            if check.outcome == "needs_clarification":
                raise TicketClarificationRequired(check)
            if check.outcome == "existing":
                ticket_id = check.ticket_ids[0]
                outcome = "existing"
            else:
                with trace_span("ticket.insert"):
                    ticket_id = _insert_ticket(connection, employee_id, draft)
                outcome = "created"
            with trace_span("ticket.store_receipt"):
                connection.execute("""
                    INSERT INTO operations (operation_id, principal_id, payload_hash, ticket_id, outcome)
                    VALUES (?, ?, ?, ?, ?)
                """, (operation_id, employee_id, payload_hash, ticket_id, outcome))

    return TicketSubmission(ticket_id, outcome)
