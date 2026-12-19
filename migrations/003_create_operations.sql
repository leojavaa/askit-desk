PRAGMA foreign_keys = ON;
BEGIN;

-- SQLite requires a matching unique key for the owner-scoped foreign key.
CREATE UNIQUE INDEX idx_tickets_id_owner ON tickets(ticket_id, employee_id);

CREATE TABLE operations (
    operation_id TEXT PRIMARY KEY NOT NULL CHECK (length(trim(operation_id)) BETWEEN 1 AND 128),
    principal_id TEXT NOT NULL,
    payload_hash TEXT NOT NULL CHECK (length(payload_hash) = 64),
    ticket_id    TEXT NOT NULL,
    outcome      TEXT NOT NULL CHECK (outcome IN ('created', 'existing')),
    committed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (ticket_id, principal_id) REFERENCES tickets(ticket_id, employee_id)
);

COMMIT;
