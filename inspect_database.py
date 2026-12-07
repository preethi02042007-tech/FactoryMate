import sqlite3
from pathlib import Path

db = Path("assistant.db")

print("Database exists:", db.exists())

if not db.exists():
    raise SystemExit("Database not found. Stopping safely.")

con = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)

tables = con.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
).fetchall()

for (table,) in tables:
    print(f"\nTABLE: {table}")
    columns = con.execute(f'PRAGMA table_info("{table}")').fetchall()

    for column in columns:
        print(f"  {column[1]} | {column[2]}")

con.close()
