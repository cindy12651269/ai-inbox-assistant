# The migration job of the Azure template: the migrations as the administrator, then the API's role
# gets its login. Safe to run again. The password is hashed here, so it is not sent in the clear.
set -e
alembic upgrade head
python - <<'PY'
import os

import psycopg
from psycopg import sql

with psycopg.connect(os.environ["MIGRATION_DATABASE_URL"], autocommit=True) as conn:
    hashed = conn.pgconn.encrypt_password(os.environ["APP_DB_PASSWORD"].encode(), b"inbox_app").decode()
    conn.execute(sql.SQL("ALTER ROLE inbox_app LOGIN PASSWORD {}").format(sql.Literal(hashed)))
print("inbox_app can log in")
PY
