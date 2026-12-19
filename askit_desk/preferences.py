"""Store an active employee's explicitly saved troubleshooting style."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

TroubleshootingStyle = Literal["numbered_steps", "brief"]


def get_preference(employee_id: str, database: Path) -> TroubleshootingStyle | None:
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        row = db.execute("""
            SELECT p.troubleshooting_style FROM employee_preferences AS p
            JOIN employees AS e ON e.employee_id = p.employee_id
            WHERE e.employee_id = ? AND e.active = 1
        """, (employee_id,)).fetchone()
    return row[0] if row else None


def save_preference(employee_id: str, style: TroubleshootingStyle, database: Path) -> bool:
    """Insert or replace this employee's preference. Only active profiles can save."""
    uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        result = db.execute("""
            INSERT INTO employee_preferences (employee_id, troubleshooting_style)
            SELECT employee_id, ? FROM employees WHERE employee_id = ? AND active = 1
            ON CONFLICT(employee_id) DO UPDATE SET troubleshooting_style = excluded.troubleshooting_style
        """, (style, employee_id))
        return result.rowcount == 1


def delete_preference(employee_id: str, database: Path) -> bool:
    """Return whether a saved preference was removed."""
    uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        result = db.execute("""
            DELETE FROM employee_preferences WHERE employee_id IN (
                SELECT employee_id FROM employees WHERE employee_id = ? AND active = 1
            )
        """, (employee_id,))
        return result.rowcount == 1
