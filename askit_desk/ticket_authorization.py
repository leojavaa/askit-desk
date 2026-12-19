"""Trusted approval for one employee's ticket draft in one conversation."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from .ticket_draft import TicketDraft


def draft_hash(draft: TicketDraft) -> str:
    """Use the same canonical representation for approval and operation receipts."""
    payload = json.dumps(draft.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TicketAuthorization:
    employee_id: str
    thread_id: str
    operation_id: str
    payload_hash: str
    expires_at: datetime
    reviewed_ticket_ids: tuple[str, ...] = ()

    @classmethod
    def for_draft(cls, *, employee_id: str, thread_id: str, operation_id: str,
                  draft: TicketDraft, expires_at: datetime, reviewed_ticket_ids: tuple[str, ...] = ()) -> "TicketAuthorization":
        """Called by trusted application code after establishing employee intent."""
        if expires_at.utcoffset() is None:
            raise ValueError("Approval expiry requires a timezone.")
        return cls(employee_id, thread_id, operation_id, draft_hash(draft), expires_at, reviewed_ticket_ids)

    def permits(self, employee_id: str, thread_id: str, operation_id: str, payload_hash: str) -> bool:
        return (
            self.employee_id == employee_id
            and self.thread_id == thread_id
            and self.operation_id == operation_id
            and self.payload_hash == payload_hash
            and datetime.now(UTC) < self.expires_at
        )
