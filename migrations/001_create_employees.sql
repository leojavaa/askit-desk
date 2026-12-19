BEGIN;

CREATE TABLE employees (
    employee_id  TEXT PRIMARY KEY NOT NULL CHECK (length(trim(employee_id)) > 0),
    display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
    department   TEXT NOT NULL CHECK (length(trim(department)) > 0),
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

COMMIT;
