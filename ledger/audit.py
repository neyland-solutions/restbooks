"""Row helpers and the audit trail. Every write records who did it and what changed."""
import json

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def rows(conn, sql: str, params=()) -> list[dict]:
    return conn.cursor(row_factory=dict_row).execute(sql, params).fetchall()


def one(conn, sql: str, params=()) -> dict | None:
    return conn.cursor(row_factory=dict_row).execute(sql, params).fetchone()


def jsonb(value):
    return None if value is None else Jsonb(value, dumps=lambda v: json.dumps(v, default=str))


def record(conn, firm_id, book_id, actor_id, action: str, table: str, row_id, before=None, after=None, via=None) -> int:
    return conn.execute(
        "insert into audit_event (firm_id, book_id, actor_id, action, table_name, row_id, before, after, via) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (firm_id, book_id, actor_id, action, table, row_id, jsonb(before), jsonb(after), via)).fetchone()[0]


def trail(conn, table: str, row_id) -> list[dict]:
    return rows(conn,
        "select e.at, e.action, e.before, e.after, e.via, a.kind as actor_kind, a.name as actor_name "
        "from audit_event e join actor a on a.id = e.actor_id where e.table_name = %s and e.row_id = %s order by e.id",
        (table, row_id))
