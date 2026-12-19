-- Foreign-key enforcement is a connection setting. Enable it before BEGIN.
PRAGMA foreign_keys = ON;

BEGIN;

CREATE TABLE tickets (
    ticket_id   TEXT PRIMARY KEY NOT NULL CHECK (length(trim(ticket_id)) > 0),
    employee_id TEXT NOT NULL REFERENCES employees(employee_id) ON DELETE RESTRICT,
    title       TEXT NOT NULL CHECK (length(trim(title)) > 0),
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    service     TEXT NOT NULL CHECK (service IN ('vpn', 'email', 'wifi', 'account', 'laptop', 'other')),
    category    TEXT NOT NULL CHECK (category IN ('connectivity', 'access', 'hardware', 'software', 'other')),
    device_ref  TEXT,
    error_code  TEXT,
    status      TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'in_progress', 'resolved', 'closed')),
    priority    TEXT NOT NULL DEFAULT 'normal'
                CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    issue_key   TEXT
);

CREATE INDEX idx_tickets_owner_status_service ON tickets(employee_id, status, service);
-- Multiple distinct tickets may share a comparison key.
CREATE INDEX idx_tickets_owner_issue_status ON tickets(employee_id, issue_key, status);

COMMIT;
