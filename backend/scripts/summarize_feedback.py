"""Summarise feedback counts and average delivered-order rating."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import service
from app.db import SessionLocal, init_db


def main() -> None:
    init_db()
    with SessionLocal() as db:
        summary = service.summarize_feedback(db)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
