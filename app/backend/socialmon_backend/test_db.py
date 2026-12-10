from sqlalchemy import text

from socialmon_backend.database import engine


with engine.connect() as conn:

    result = conn.execute(
        text("SELECT NOW();")
    )

    print(result.scalar())