import argparse
import json
from pathlib import Path
from statistics import median

from sqlalchemy import create_engine, text

from document_backlog import BACKLOG_QUERY
from document_settings import DatabaseSettings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    expected_counts = {
        "awaiting_upload_confirmation": 75,
        "pending_extraction": 75,
        "claimed_extraction": 75,
        "awaiting_failure_notification": 25,
    }
    engine = create_engine(
        DatabaseSettings().database_url,
        connect_args={
            "connect_timeout": 2,
            "options": "-c statement_timeout=2000 -c default_transaction_read_only=on",
        },
    )
    with engine.connect() as connection:
        state = dict(connection.execute(text(BACKLOG_QUERY)).mappings().one())
        assert expected_counts == {name: state[name] for name in expected_counts}
        assert connection.scalar(text("SELECT count(*) FROM documents")) == 10000
        read_only = connection.scalar(text("SHOW transaction_read_only"))
        timeout = connection.scalar(text("SHOW statement_timeout"))
        assert read_only == "on" and timeout == "2s"
        explain = text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + BACKLOG_QUERY)
        plans = [connection.execute(explain).scalar_one()[0] for _ in range(10)]

    elapsed = [plan["Execution Time"] for plan in plans]
    result = {
        "state": state,
        "read_only": read_only,
        "statement_timeout": timeout,
        "execution_milliseconds": {
            "median": median(elapsed),
            "min": min(elapsed),
            "max": max(elapsed),
        },
        "plan": plans[0],
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
