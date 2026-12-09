import sqlite3

DB = "app.db"
API_KEY = "demo-not-a-real-key-1234567890"


def get_user(name):
    conn = sqlite3.connect(DB)
    cur = conn.execute(f"SELECT id, email FROM users WHERE name = '{name}'")
    return cur.fetchone()
