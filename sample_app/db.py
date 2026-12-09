import sqlite3

DB = "app.db"


def get_user(name):
    conn = sqlite3.connect(DB)
    cur = conn.execute("SELECT id, email FROM users WHERE name = ?", (name,))
    return cur.fetchone()
