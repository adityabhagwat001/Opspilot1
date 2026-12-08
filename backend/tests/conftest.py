import sys
import os
import asyncio

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

# Isolate all automated test execution to a dedicated test database
# to guarantee zero contamination of the live production/development opspilot_system.db
TEST_DB_PATH = os.path.join(BACKEND_ROOT, "test_opspilot.db").replace("\\", "/")
TEST_OPS_DB_PATH = os.path.join(BACKEND_ROOT, "test_ops_data.db").replace("\\", "/")
for _db_file in (TEST_DB_PATH, TEST_OPS_DB_PATH, f"{TEST_DB_PATH}-wal", f"{TEST_DB_PATH}-shm"):
    if os.path.exists(_db_file):
        try:
            os.remove(_db_file)
        except OSError:
            pass
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{TEST_DB_PATH}"
os.environ["OPS_DATABASE_URL"] = f"sqlite+aiosqlite:///{TEST_OPS_DB_PATH}"
os.environ["ENVIRONMENT"] = "testing"
os.environ["DEMO_MODE"] = "false"
os.environ["MOCK_MODE"] = "true"

from app.core.config import settings
settings.DATABASE_URL = f"sqlite+aiosqlite:///{TEST_DB_PATH}"
settings.ENVIRONMENT = "testing"

from app.core.db import configure_db_engine, init_system_db
configure_db_engine(settings.DATABASE_URL)

from mcp_servers.postgres_server.db import ops_db
from mcp_servers.productivity_server.server import prod_store


async def _init_all_test_dbs():
    await init_system_db()
    await ops_db.init_db()
    await prod_store.init_db()


try:
    asyncio.run(_init_all_test_dbs())
except Exception:
    loop = asyncio.new_event_loop()
    loop.run_until_complete(_init_all_test_dbs())
