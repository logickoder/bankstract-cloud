# Worker migrations (Alembic, no ORM)

Schema for the worker Postgres DB lives here. We use Alembic for ordered, reversible migrations
but **no ORM**: every migration is hand-written with `op.execute(...)` / `op.create_table(...)`.
There is no `target_metadata`, so `alembic revision --autogenerate` does nothing useful. Write
the `upgrade()`/`downgrade()` bodies yourself.

## How it runs

The worker calls `db.run_migrations(database_url)` at boot (`upgrade head`), which is idempotent:
it builds a fresh DB from the baseline and applies only new revisions on an existing one. Tests
get this for free (the app lifespan runs on `TestClient` startup against a fresh schema in
`TEST_DATABASE_URL`), so there is a single schema path shared by app, tests, and deploy.

## Adding a migration

```bash
cd apps/worker
uv run alembic revision -m "add foo to api_keys"   # creates versions/<id>_add_foo...py
# edit upgrade()/downgrade() by hand
uv run alembic upgrade head                          # apply to the configured DB
uv run alembic downgrade -1                           # roll back one
```
