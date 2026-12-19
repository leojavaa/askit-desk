"""Streamlit entry point for the AskIT Desk employee chat."""

import sqlite3
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from uuid import uuid4

import streamlit as st

from askit_desk.agents.supervisor import PreviousKnowledgeAnswer, handle_message, start_ticket_from_issue
from askit_desk.employees import active_employee_name


ASSISTANT_AVATAR = Path(__file__).resolve().parent / "assets" / "assistant-spark.svg"


@dataclass
class Chat:
    thread_id: str = field(default_factory=lambda: str(uuid4()))
    turns: list[tuple[str, dict]] = field(default_factory=list)

    @property
    def confirmation_id(self) -> str | None:
        # Bind a reply to the preview most recently displayed in this chat.
        return self.turns[-1][1].get("confirmation_id") if self.turns else None


ROUTE_LABELS = {
    "knowledge": "Knowledge search", "preference": "Troubleshooting preference", "ticket_lookup": "Ticket lookup",
    "ticket_create": "Ticket draft", "ticket_review": "Ticket review",
}
STATUS_MESSAGES = {
    "cancelled": "Draft cancelled.",
    "expired": "This draft has expired. Please describe the issue again to start a new draft.",
    "stale_confirmation": "This preview is out of date. Ask to see the current draft before confirming.",
    "no_pending_draft": "There is no draft waiting for confirmation.",
    "stale_turn": "This chat changed while your reply was processing. Please try again.",
    "denied": "Ticket submission was denied.",
    "unavailable": "The service is temporarily unavailable. Please try again.",
}


def employee_avatar(display_name: str) -> str:
    """Render the first and last initials of the selected employee."""
    words = display_name.split()
    initials = words[0][0] if words else "?"
    if len(words) > 1:
        initials += words[-1][0]
    label = escape(initials.upper())
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32">'
        '<circle cx="16" cy="16" r="16" fill="#E6EAEE"/>'
        '<text x="16" y="21" text-anchor="middle" font-family="sans-serif" '
        f'font-size="13" font-weight="600" fill="#334155">{label}</text></svg>'
    )


def show_user_message(text: str, avatar: str) -> None:
    with st.container(horizontal_alignment="right"):
        with st.chat_message("user", avatar=avatar, width="content"):
            st.text(text, text_alignment="left")


def show_ticket_details(ticket: dict) -> None:
    st.text(f"Title: {ticket['title']}")
    if "description" in ticket:
        st.text(f"Description: {ticket['description']}")


def show_answer(result: dict) -> None:
    status = result["status"]
    route_label = ROUTE_LABELS.get(result.get("route"))
    if route_label:
        st.caption(route_label)
    if status == "awaiting_confirmation":
        with st.container(border=True):
            st.markdown("**Ticket draft**")
            for name, value in result["draft"].items():
                if value is not None:
                    st.text(f"{name.replace('_', ' ').capitalize()}: {value}")
    if "ticket_id" in result and status == "ok":
        outcome = {"created": "Ticket created", "existing": "Existing ticket found",
                   "replayed": "Previously submitted ticket"}[result["outcome"]]
        st.text(f"{outcome}: {result['ticket_id']}")
    elif status == "needs_clarification":
        st.text(result.get("question") or "A similar ticket may already exist. Please clarify how this issue differs.")
        candidates = result.get("candidates")
        if candidates:
            for ticket in candidates:
                st.text(f"{ticket['ticket_id']} · {ticket['status'].replace('_', ' ')}")
                show_ticket_details(ticket)
        else:
            # Older saved reviews contain only candidate IDs.
            for ticket_id in result.get("candidate_ids", []):
                st.text(ticket_id)
    else:
        st.text(result.get("message") or result.get("question") or
                STATUS_MESSAGES.get(status, "No answer was available. Please try again."))
    if result.get("route") == "ticket_lookup" and result.get("ticket"):
        show_ticket_details(result["ticket"])
    if steps := result.get("remaining_steps"):
        with st.expander("Remaining troubleshooting steps"):
            for index, step in enumerate(steps, start=2):
                st.text(f"{index}. {step}")
    if result.get("sources"):
        with st.expander("Article sources"):
            for source in result["sources"]:
                location = source["source_ref"]
                if source.get("page_number") is not None:
                    location += f" · PDF page {source['page_number']}"
                st.text(f"{source['article_id']} · {source['title']}\n{location}")


def show_resolution_actions(chat: Chat, employee_id: str, issue: str, *, has_steps: bool) -> None:
    # Bind each click to the answer currently on screen, including after a rerun.
    key = f"{chat.thread_id}_{len(chat.turns)}"
    escalate = st
    if has_steps:
        st.write("Did these steps resolve the issue?")
        resolved, escalate = st.columns(2)
        if resolved.button("Yes, resolved", key=f"resolved_{key}"):
            chat.turns.append(("Yes, resolved", {"status": "resolved", "message": "Glad that resolved your issue."}))
            st.rerun()
    if escalate.button("Still need help — raise a ticket", key=f"escalate_{key}"):
        with st.spinner("Preparing your ticket draft…"):
            draft = start_ticket_from_issue(issue, employee_id=employee_id, thread_id=chat.thread_id)
        chat.turns.append(("Still need help — raise a ticket", draft))
        st.rerun()


def end_employee_session() -> None:
    """Discard this browser session's employee context and chat history."""
    st.session_state.pop("current_employee_id", None)
    for employee_id in st.session_state.pop("chats_by_employee", {}):
        st.session_state.pop(f"selected_chat_{employee_id}", None)


def current_employee() -> tuple[str, str] | None:
    """Show the entry form until this session has an active employee profile."""
    employee_id = st.session_state.get("current_employee_id")
    if employee_id is not None:
        name = active_employee_name(employee_id)
        if name is not None:
            return employee_id, name
        end_employee_session()
        st.warning("This employee profile is no longer available.")

    with st.form("employee_entry"):
        entered_id = st.text_input("Employee ID")
        submitted = st.form_submit_button("Continue")

    if submitted:
        employee_id = entered_id.strip()
        if not employee_id:
            st.error("Enter your employee ID.")
        elif active_employee_name(employee_id) is None:
            st.error("No active profile matches that employee ID.")
        else:
            st.session_state["current_employee_id"] = employee_id
            st.rerun()
    return None


def main() -> None:
    st.set_page_config(page_title="AskIT Desk", page_icon="💬", layout="centered")
    st.title("AskIT Desk")
    try:
        employee = current_employee()
    except sqlite3.Error:
        st.error("The employee database is unavailable. Check the database setup in README.md.")
        st.button("Retry")
        return
    if employee is None:
        return
    employee_id, name = employee
    user_avatar = employee_avatar(name)

    with st.sidebar:
        st.header("Workspace")
        chats_by_employee = st.session_state.setdefault("chats_by_employee", {})
        chats = chats_by_employee.setdefault(employee_id, [])
        selector_key = f"selected_chat_{employee_id}"
        if st.button("New chat", icon=":material/add:", type="primary", width="stretch") or not chats:
            chats.append(Chat())
            st.session_state[selector_key] = len(chats) - 1

        def chat_title(index: int) -> str:
            turns = chats[index].turns
            return f"Chat {index + 1}" if not turns else f"{index + 1}. {turns[0][0][:40]}"

        index = st.selectbox("Conversation", range(len(chats)), format_func=chat_title, key=selector_key)
        chat = chats[index]

        st.divider()
        st.text(f"{name} · {employee_id}")
        st.button("Logout", icon=":material/logout:", type="tertiary", on_click=end_employee_session)

    if not chat.turns:
        st.write("Ask an IT question, check a ticket, or describe an issue to raise one.")
    for index, (text, result) in enumerate(chat.turns):
        with st.container(gap="xsmall"):
            show_user_message(text, user_avatar)
            with st.chat_message("assistant", avatar=str(ASSISTANT_AVATAR)):
                show_answer(result)
                if index == len(chat.turns) - 1 and result.get("route") == "knowledge":
                    has_steps = result["status"] == "ok" and result.get("answer_kind") == "steps"
                    if has_steps or result["status"] in {"needs_details", "not_found"}:
                        show_resolution_actions(chat, employee_id, result.get("issue") or text,
                                                has_steps=has_steps)

    text = st.chat_input("Message AskIT Desk", key=f"message_{chat.thread_id}")
    if text and text.strip():
        show_user_message(text, user_avatar)
        followup = {}
        if chat.turns:
            previous_text, previous = chat.turns[-1]
            if previous.get("route") == "knowledge":
                followup["previous_issue"] = previous.get("issue") or previous_text
                followup["previous_question"] = previous.get("question")
                if previous.get("status") == "ok" and previous.get("sources"):
                    followup["previous_answer"] = PreviousKnowledgeAnswer(
                        question=previous_text, answer=previous["message"],
                        article_id=previous["sources"][0]["article_id"],
                    )
            elif previous.get("status") == "needs_ticket_id" and previous.get("route") == "ticket_lookup":
                followup["awaiting_ticket_id"] = True
        with st.spinner("Working on your request…"):
            result = handle_message(text, employee_id=employee_id, thread_id=chat.thread_id,
                                    confirmation_id=chat.confirmation_id, **followup)
        chat.turns.append((text, result))
        st.rerun()


if __name__ == "__main__":
    main()
