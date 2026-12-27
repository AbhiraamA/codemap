# 5. SQL

Run this after prompt 3 is merged. Both change the Java recorder.

Read AGENTS.md and CONTRIBUTING.md first.

- Map: read .sql files and migrations. Show tables, views, functions, procedures and triggers, and what each one reads, writes or calls. Link them to the application code that uses them. Start with Postgres and SQLite, then MySQL.
- Live: codemap already catches queries from Python and Node (codemap/live/sql.py and codemap/live/storage.py). Add Go, Java and PHP. Consider SQLite in C and Rust, and tell me if it isn't practical.
- Show views and triggers that a query sets off. Mark anything worked out from reading the code as a guess, not as something seen.
- Never change a user's database: no new tables, functions, extensions or settings. Read-only lookups are fine, but ask me before running any against the user's database.
- Hide values in secret-looking columns.
- Test against real local databases with triggers, views and nested procedures.
