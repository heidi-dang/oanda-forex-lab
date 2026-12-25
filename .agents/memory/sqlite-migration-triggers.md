---
name: SQLite migration trigger retention
description: Preserve immutable-evidence guards when Alembic rebuilds SQLite tables.
---

SQLite batch table rebuilds used to add constraints or columns do not preserve
database triggers. Re-create any trigger guards after the rebuild in both the
upgrade and downgrade paths, and assert that the triggers still exist after a
full migration drill.

**Why:** A migration that changed research-table constraints silently removed
existing immutability guards, making later downgrades fail and weakening the
database boundary.

**How to apply:** Whenever an Alembic migration uses `batch_alter_table` on a
SQLite table protected by triggers, explicitly restore those triggers and test
upgrade, downgrade, and prior-revision behavior.
