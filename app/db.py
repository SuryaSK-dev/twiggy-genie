import os
from time import sleep

from sqlalchemy import Connection, create_engine
from sqlalchemy.exc import OperationalError

engine = create_engine(
    os.environ["DATABASE_URL"], pool_pre_ping=True, connect_args={"connect_timeout": 5}
)


def connect() -> Connection:
    """Retry checkout only. Never replay SQL or a transaction."""
    for delay in (0.25, 0.5):
        try:
            return engine.connect()
        except OperationalError:
            sleep(delay)
    return engine.connect()
