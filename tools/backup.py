"""Back up the SQLite databases with the online backup API (safe while the app is running).
   python3 tools/backup.py [destination-folder]
Backups hold synthetic data plus password hashes and the audit log, so they are written readable only by their owner."""
import contextlib
import os
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent


def backup(data_dir, dest_dir):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = Path(dest_dir) / f"backup-{stamp}"
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    done = []
    for name in ("ops.db", "erp.db", "auth.db"):
        src = Path(data_dir) / name
        if not src.exists():
            continue
        target = out / name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
        with contextlib.closing(sqlite3.connect(f"file:{src}?mode=ro", uri=True)) as a, \
                contextlib.closing(sqlite3.connect(target)) as b:
            a.backup(b)
        os.chmod(target, 0o600)
        done.append(name)
    return out, done


if __name__ == "__main__":
    dest = sys.argv[1] if len(sys.argv) > 1 else HERE / "backups"
    folder, files = backup(HERE / "data", dest)
    print(f"Backed up {', '.join(files)} to {folder}")
