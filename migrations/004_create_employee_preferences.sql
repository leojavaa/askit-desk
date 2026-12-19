BEGIN;

CREATE TABLE employee_preferences (
    employee_id TEXT PRIMARY KEY NOT NULL REFERENCES employees(employee_id) ON DELETE CASCADE,
    troubleshooting_style TEXT NOT NULL CHECK (troubleshooting_style IN ('numbered_steps', 'brief'))
);

COMMIT;
