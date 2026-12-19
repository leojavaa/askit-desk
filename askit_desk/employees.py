"""Read the fictional employee profiles available to the local demo."""

import sqlite3
from contextlib import closing
from pathlib import Path

from askit_desk.tickets import DATABASE


def active_employee_profiles(database: Path = DATABASE) -> dict[str, str]:
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute("""
            SELECT employee_id, display_name FROM employees
            WHERE active = 1 ORDER BY display_name, employee_id
        """)
        return dict(rows)


def active_employee_name(employee_id: str, database: Path = DATABASE) -> str | None:
    """Return the display name only when this exact employee ID is active."""
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        row = db.execute(
            "SELECT display_name FROM employees WHERE employee_id = ? AND active = 1",
            (employee_id,),
        ).fetchone()
    return row[0] if row else None
