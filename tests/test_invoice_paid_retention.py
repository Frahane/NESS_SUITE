import sqlite3
from datetime import datetime, timedelta, timezone

import invoice


def test_paid_invoice_rows_are_retained_while_unpaid_old_rows_are_pruned(tmp_path, monkeypatch):
    db_path = tmp_path / 'invoice.db'
    monkeypatch.setattr(invoice, 'DB_PATH', str(db_path))
    old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    expired = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    with sqlite3.connect(db_path) as db:
        db.execute('''CREATE TABLE invoices (
            id INTEGER PRIMARY KEY, status TEXT, expires_at TEXT, created_at TEXT,
            tx_hash TEXT
        )''')
        db.execute("INSERT INTO invoices VALUES (1,'paid',?,?,?)", (expired, old, 'a' * 64))
        db.execute("INSERT INTO invoices VALUES (2,'unpaid',?,?,NULL)", (expired, old))
        db.execute("INSERT INTO invoices VALUES (3,'cancelled',?,?,NULL)", (expired, old))
        db.execute("INSERT INTO invoices VALUES (4,'unpaid',?,?,NULL)", (future, old))

    invoice.cleanup_invoices_expired()

    with sqlite3.connect(db_path) as db:
        rows = {row[0]: row[1] for row in db.execute('SELECT id,status FROM invoices')}
    assert rows == {1: 'paid', 4: 'unpaid'}
