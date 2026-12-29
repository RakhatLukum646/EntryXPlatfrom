"""Create a private, consistent backup of the payment queue and its invoice files."""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def backup(source: Path, directory: Path) -> Path:
    source = source.resolve(strict=True)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and directory.stat().st_mode & 0o077:
        raise PermissionError(f"Backup directory must be accessible only to its owner: {directory}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = directory / f"payments-{stamp}.db"
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".payments-", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
            with closing(sqlite3.connect(temporary)) as snapshot:
                live.backup(snapshot)
                if snapshot.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError("Payment database backup failed its integrity check.")
                for table in ("payment_request", "payment_attachment"):
                    snapshot.execute(f"SELECT 1 FROM {table} LIMIT 1")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(backup(args.source, args.directory))
