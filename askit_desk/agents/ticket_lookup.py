"""Answer a ticket-status question for the selected employee."""

import re
from pathlib import Path

from pydantic import ValidationError

from askit_desk.agents.model import ModelUnavailable, request_tool_arguments
from askit_desk.observability.tracing import trace_span
from askit_desk.tickets import DATABASE
from askit_desk.tools.tickets import TicketLookupInput, build_ticket_lookup


LOOKUP_PROMPT = """For a ticket status question with one explicit ticket ID,
call ticket_lookup with the exact ID copied from the employee's message.
If the ID is missing or ambiguous, ask for the exact ticket ID without calling a tool.
Never guess a ticket ID or status."""


# Match complete status requests so a ticket mentioned inside a different task
# does not send that task down the lookup route.
BARE_TICKET_ID = re.compile(r"(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|T(?:KT-)?[0-9]+)", re.I)
_TICKET_ID_IN_TEXT = re.compile(rf"(?<![\w-]){BARE_TICKET_ID.pattern}(?![\w-])", re.I)
_STATUS_REQUEST = re.compile(
    r"(?:(?:i (?:want|need|would like) to (?:know|check|see)|what(?: is|'s)|"
    r"(?:can|could) you (?:check|tell me|show me)|please check|check) )?"
    r"(?:(?:the )?status (?:of|on) (?:a |my |the |an existing )?(?:support )?ticket|"
    r"(?:my |the )?(?:support )?ticket status)"
    rf"(?:(?: *: *| +)(?P<ticket_id>{BARE_TICKET_ID.pattern}))?[.?!]*",
    re.IGNORECASE,
)
TICKET_ID_QUESTION = "Which ticket ID would you like me to check?"


def match_status_request(text: str) -> re.Match[str] | None:
    return _STATUS_REQUEST.fullmatch(" ".join(text.split()).replace("’", "'"))


def lookup_ticket_status(question: str, *, employee_id: str, database: Path = DATABASE) -> dict:
    """Request a lookup, execute it for the trusted profile, and report the stored status."""
    clarification = {"status": "needs_ticket_id", "message": TICKET_ID_QUESTION}
    if not isinstance(question, str) or not question.strip():
        return clarification

    status_request = match_status_request(question)
    if status_request and status_request["ticket_id"] is None:
        return clarification
    if len(set(_TICKET_ID_IN_TEXT.findall(question))) > 1:
        return clarification

    lookup = build_ticket_lookup(employee_id=employee_id, database=database)
    if status_request:
        arguments = {"ticket_id": status_request["ticket_id"]}
    elif BARE_TICKET_ID.fullmatch(question.strip()):
        arguments = {"ticket_id": question.strip()}
    else:
        try:
            arguments = request_tool_arguments(LOOKUP_PROMPT, question, lookup)
        except ModelUnavailable as exc:
            return {"status": "unavailable", "message": str(exc)}
    if arguments is None:
        return clarification
    try:
        request = TicketLookupInput.model_validate(arguments)
    except ValidationError:
        return clarification
    # Avoid looking up a guessed ID or a fragment of a longer ID in the question.
    if not re.search(rf"(?<![\w-]){re.escape(request.ticket_id)}(?![\w-])", question):
        return clarification

    with trace_span("ticket.lookup") as span:
        result = lookup.invoke(request.model_dump())
        span.set_attribute("askit.status", result["status"])
    if result["status"] == "ok":
        ticket = result["ticket"]
        message = f"Ticket {ticket['ticket_id']} is {ticket['status'].replace('_', ' ')}."
    elif result["status"] == "not_found":
        message = "I couldn't find that ticket for your profile."
    else:
        message = "Ticket lookup is temporarily unavailable."
    return {**result, "message": message}
