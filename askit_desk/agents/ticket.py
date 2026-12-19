"""Collect and review an employee ticket across checkpointed chat turns."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, NotRequired, TypedDict
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from askit_desk.agents.model import ModelUnavailable
from askit_desk.agents.ticket_intake import DraftCollection, InvalidExtraction, collect_details
from askit_desk.agents.ticket_reply import (
    Decision, DuplicateReply, explicitly_confirms, interpret_reply, requests_separate_ticket,
)
from askit_desk.ticket_authorization import TicketAuthorization
from askit_desk.ticket_draft import TicketDraft
from askit_desk.tickets import DATABASE
from askit_desk.tools.tickets import build_create_ticket


REVIEW_LIFETIME = timedelta(minutes=5)


class PendingReview(TypedDict):
    """Store plain values so the same review can be loaded after a restart."""
    draft: dict
    confirmation_id: str
    expires_at: str
    candidates: NotRequired[list[dict]]
    candidate_ids: NotRequired[list[str]]
    search_incomplete: NotRequired[bool]
    can_distinguish: NotRequired[bool]
    reviewed_differences: NotRequired[dict[str, str]]


class TicketState(TypedDict):
    pending: PendingReview | None
    collection: NotRequired[DraftCollection | None]
    result: dict | None


def _new_review(draft: TicketDraft) -> PendingReview:
    return PendingReview(
        draft=draft.model_dump(mode="json", exclude_none=True),
        confirmation_id=str(uuid4()),
        expires_at=(datetime.now(UTC) + REVIEW_LIFETIME).isoformat(),
    )


def _candidate_for_explanation(review: PendingReview) -> str | None:
    ids = review.get("candidate_ids", [])
    # Older checkpoints do not distinguish multiple strong matches from possible ones.
    if ids and not review.get("search_incomplete") and review.get("can_distinguish", len(ids) == 1):
        return ids[0]
    return None


def _preview(review: PendingReview) -> dict:
    if "candidate_ids" in review:
        candidate = _candidate_for_explanation(review)
        question = (f"How does this issue differ from ticket {candidate}? Explain the difference "
                    "to review a separate ticket, or cancel this draft." if candidate else
                    "Please clarify the affected device or error code, or cancel this draft.")
        return {
            "status": "needs_clarification", "confirmation_id": review["confirmation_id"],
            "candidate_ids": review["candidate_ids"], "candidates": review.get("candidates", []),
            "search_incomplete": review["search_incomplete"],
            "question": "A similar ticket may already exist. " + question,
        }
    if differences := review.get("reviewed_differences"):
        reasons = "\n".join(f"{ticket_id}: {reason}" for ticket_id, reason in differences.items())
        return {"status": "awaiting_confirmation", "draft": review["draft"],
                "confirmation_id": review["confirmation_id"],
                "separate_ticket": True,
                "question": f"You described these differences:\n{reasons}\nCreate a separate ticket for this draft?"}
    return {"status": "awaiting_confirmation", "draft": review["draft"],
            "confirmation_id": review["confirmation_id"], "question": "Create this ticket?"}


def _collect_draft(state: TicketState) -> Command[Literal["review", "__end__"]]:
    collection = state["collection"]
    assert collection is not None
    if collection["question"]:
        result = {"status": "needs_details", **collection}
        return Command(update={"result": result}, goto=END)
    draft = TicketDraft.model_validate(collection["fields"])
    return Command(update={"collection": None, "pending": _new_review(draft), "result": None}, goto="review")


def _review_draft(state: TicketState) -> Command[Literal["review", "submit", "__end__"]]:
    review = state["pending"]
    assert review is not None
    reply = interrupt(_preview(review))
    if datetime.now(UTC) >= datetime.fromisoformat(review["expires_at"]):
        return Command(update={"pending": None, "result": {"status": "expired"}}, goto=END)
    if "candidate_ids" in review and reply["decision"] in ("confirm", "unclear"):
        return Command(update={"result": None}, goto="review")
    if reply["decision"] == "unclear" and review.get("reviewed_differences"):
        return Command(update={"result": None}, goto="review")
    if reply["decision"] == "unclear":
        clarification = _preview(review) | {
            "question": "Would you like me to create this ticket? Reply yes, request an edit, or cancel."
        }
        return Command(update={"result": clarification}, goto="review")
    if reply["decision"] == "cancel":
        return Command(update={"pending": None, "result": {"status": "cancelled"}}, goto=END)
    if reply["decision"] == "edit":
        revised = TicketDraft.model_validate(reply["revised_draft"])
        current = TicketDraft.model_validate(review["draft"])
        candidate = _candidate_for_explanation(review)
        if candidate and (reason := reply.get("difference_quote")):
            fresh = _new_review(revised)
            differences = review.get("reviewed_differences", {}) if current == revised else {}
            fresh["reviewed_differences"] = {**differences, candidate: reason}
            return Command(update={"pending": fresh, "result": None}, goto="review")
        if "candidate_ids" in review and revised == current:
            return Command(update={"result": None}, goto="review")
        return Command(update={"pending": _new_review(revised), "result": None}, goto="review")
    if reply["decision"] != "confirm":
        raise ValueError("Select confirm, edit, cancel or unclear.")
    return Command(goto="submit")


class TicketConfirmation:
    """Open a ticket workflow using the application's trusted employee and thread."""

    def __init__(self, *, employee_id: str, thread_id: str, database: Path = DATABASE):
        if not employee_id.strip() or not thread_id.strip():
            raise ValueError("Ticket review requires a selected employee and thread.")
        self._employee_id = employee_id
        self._thread_id = thread_id
        self._database = database
        self._checkpoints = database.with_name("checkpoints.sqlite")
        # Encode both IDs so another employee using the same chat ID has a separate history.
        key = json.dumps([employee_id, thread_id], separators=(",", ":"))
        self._config = {"configurable": {"thread_id": key}}
        self._builder = StateGraph(TicketState)
        self._builder.add_node("review", _review_draft)
        self._builder.add_node("submit", self._submit)
        self._builder.add_node("collect", _collect_draft)
        self._builder.add_conditional_edges(
            START, lambda state: "collect" if state.get("collection") else "review",
            ["collect", "review"],
        )

    @contextmanager
    def _open_graph(self, *, write: bool):
        with closing(sqlite3.connect(self._checkpoints, autocommit=True, check_same_thread=False)) as db:
            saver = SqliteSaver(db)
            saver.setup()
            graph = self._builder.compile(checkpointer=saver)
            # A turn checks the current preview and advances it atomically across processes.
            # Close the connection on error to roll back. No lock spans the employee's wait.
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield graph
            if write:
                db.execute("COMMIT")

    def collect(self, text: str, *, new_request: bool = False) -> dict:
        """Start or continue one ticket request, returning a question or a reviewable draft."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Describe the issue or answer the pending question.")
        with self._open_graph(write=False) as graph:
            previous = graph.get_state(self._config)
        review = previous.values.get("pending")
        if review:
            return _preview(review)
        collection = previous.values.get("collection") or {"fields": {}, "question": None}
        # A question alone can be left by an intake with no issue facts yet.
        # The troubleshooting shortcut provides the symptom for that empty intake.
        if new_request and collection["fields"]:
            fields = collection["fields"]
            subject = fields.get("title") or fields.get("description") or fields.get("service")
            label = f" ({subject})" if subject else ""
            return {"status": "needs_details", **collection,
                    "message": f"Continue your current draft{label}. {collection['question']}"}
        try:
            updated = collect_details(collection["fields"], collection["question"], text, from_troubleshooting=new_request)
        except ModelUnavailable as exc:
            return {"status": "unavailable", "error_code": "ticket_intake_unavailable", "message": str(exc)}
        except InvalidExtraction:
            return {"status": "unavailable", "error_code": "invalid_ticket_extraction",
                    "message": "I could not interpret those issue details. Please try again."}

        with self._open_graph(write=True) as graph:
            # Another turn may have advanced this chat while the model was extracting fields.
            if graph.get_state(self._config).config != previous.config:
                return {"status": "stale_turn"}
            state = graph.invoke({"collection": updated, "pending": None, "result": None}, self._config)
            if state["result"] is not None:
                return state["result"]
            return state["__interrupt__"][0].value

    def present(self, draft: TicketDraft) -> dict:
        """Checkpoint a new draft before returning its preview."""
        with self._open_graph(write=True) as graph:
            result = graph.invoke({"pending": _new_review(draft), "collection": None, "result": None}, self._config)
            return result["__interrupt__"][0].value

    def pending_interaction(self) -> dict | None:
        """Read the outstanding ticket question for this employee and thread."""
        with self._open_graph(write=False) as graph:
            state = graph.get_state(self._config).values
        if review := state.get("pending"):
            return _preview(review)
        if collection := state.get("collection"):
            return {"status": "needs_details", **collection}
        return None

    def pending_preview(self) -> dict | None:
        """Restore the preview awaiting employee approval, if any."""
        pending = self.pending_interaction()
        return pending if pending and pending["status"] == "awaiting_confirmation" else None

    def respond_to_text(self, *, confirmation_id: str, text: str) -> dict:
        """Interpret one employee reply to the preview actually displayed in this chat."""
        with self._open_graph(write=False) as graph:
            review = graph.get_state(self._config).values.get("pending")
        if review is None:
            return {"status": "no_pending_draft"}
        if review["confirmation_id"] != confirmation_id:
            return {"status": "stale_confirmation"}

        if not isinstance(text, str):
            raise ValueError("An employee reply must be text.")
        if not text.strip() or datetime.now(UTC) >= datetime.fromisoformat(review["expires_at"]):
            return self.respond(confirmation_id=confirmation_id, decision="unclear")

        separate_preview = bool(review.get("reviewed_differences")) and "candidate_ids" not in review
        if separate_preview and explicitly_confirms(text):
            return self.respond(confirmation_id=confirmation_id, decision="confirm")
        if requests_separate_ticket(text):
            # This phrase can approve only a preview already showing the employee's distinction.
            return self.respond(confirmation_id=confirmation_id, decision="confirm" if separate_preview else "unclear")

        draft = TicketDraft.model_validate(review["draft"])
        try:
            if "candidate_ids" in review:
                reply = interpret_reply(draft, text, clarifying_duplicate=True)
            else:
                reply = interpret_reply(draft, text)
        except ModelUnavailable as exc:
            return {
                "status": "unavailable",
                "error_code": "ticket_reply_unavailable",
                "message": str(exc),
            }

        decision, revised = reply.resolve(draft, text)
        reason = None
        if decision == "edit" and isinstance(reply, DuplicateReply) and reply.difference_quote:
            quote = reply.difference_quote.strip()
            if quote and quote in text and not (explicitly_confirms(quote) or requests_separate_ticket(quote)):
                reason = quote
        # respond() rechecks the ID and expiry after the network call.
        return self.respond(confirmation_id=confirmation_id, decision=decision,
                            revised_draft=revised, difference_quote=reason)

    def respond(self, *, confirmation_id: str, decision: Decision,
                revised_draft: TicketDraft | None = None, difference_quote: str | None = None) -> dict:
        """Resume only the current preview. The chat supplies structured decisions."""
        with self._open_graph(write=True) as graph:
            review = graph.get_state(self._config).values.get("pending")
            if review is None:
                return {"status": "no_pending_draft"}
            if review["confirmation_id"] != confirmation_id:
                return {"status": "stale_confirmation"}
            if decision not in ("confirm", "edit", "cancel", "unclear"):
                raise ValueError("Select confirm, edit, cancel or unclear.")
            if (decision == "edit") != (revised_draft is not None):
                raise ValueError("Only an edit accepts and requires a complete revised draft.")
            reply = {"decision": decision}
            if difference_quote and decision == "edit" and _candidate_for_explanation(review):
                reply["difference_quote"] = difference_quote
            if revised_draft is not None:
                reply["revised_draft"] = revised_draft.model_dump(mode="json")
            result = graph.invoke(Command(resume=reply), self._config)
            if result["result"] is not None:
                return result["result"]
            return result["__interrupt__"][0].value

    def _submit(self, state: TicketState) -> Command[Literal["review", "__end__"]]:
        """Use the saved preview's operation ID even if a committed write is retried."""
        review = state["pending"]
        assert review is not None
        draft = TicketDraft.model_validate(review["draft"])
        operation_id = review["confirmation_id"]
        approval = TicketAuthorization.for_draft(
            employee_id=self._employee_id, thread_id=self._thread_id, operation_id=operation_id,
            draft=draft, expires_at=datetime.fromisoformat(review["expires_at"]),
            reviewed_ticket_ids=tuple(review.get("reviewed_differences", {})),
        )
        tool = build_create_ticket(
            employee_id=self._employee_id, thread_id=self._thread_id,
            operation_id=operation_id, authorization=approval, database=self._database,
        )
        result = tool.invoke(draft.model_dump())
        if result["status"] == "needs_clarification":
            clarification = _new_review(draft)
            clarification["candidate_ids"] = result["candidate_ids"]
            clarification["candidates"] = result["candidates"]
            clarification["search_incomplete"] = result["search_incomplete"]
            clarification["can_distinguish"] = result["can_distinguish"]
            clarification["reviewed_differences"] = review.get("reviewed_differences", {})
            return Command(update={"pending": clarification, "result": None}, goto="review")
        if result["status"] == "unavailable":
            return Command(update={"result": result}, goto="review")
        return Command(update={"pending": None, "result": result}, goto=END)
