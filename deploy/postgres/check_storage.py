"""Run inside the Dagu container against its mounted DAGU_HOME."""
import fcntl
import os
import socket
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import psycopg2

root = Path(os.environ["DAGU_HOME"])
with tempfile.TemporaryDirectory(dir=root) as tmp:
    path = Path(tmp) / "artifact"
    data = os.urandom(200000)
    path.write_bytes(data)
    with path.open("r+b") as handle:
        handle.seek(64000)
        handle.write(b"x" * 130000)
        handle.seek(300000)
        handle.write(b"!")
        handle.flush()
        os.fsync(handle.fileno())
    expected = data[:64000] + b"x" * 130000 + data[194000:] + bytes(100000) + b"!"
    assert path.read_bytes() == expected
    alias = path.with_name("hardlink")
    os.link(path, alias)
    link = path.with_name("symlink")
    link.symlink_to(alias.name)
    assert link.read_bytes() == expected
    replacement = path.with_name("replacement")
    replacement.write_bytes(b"new")
    replacement.replace(path)
    assert path.read_bytes() == b"new" and alias.read_bytes() == expected

    with alias.open("rb") as held, alias.open("rb") as contender:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise AssertionError("second exclusive lock succeeded")
        alias.unlink()
        assert held.read() == expected

    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(path.with_name("control.sock")))
    with closing(sqlite3.connect(path.with_name("index.db"))) as db:
        db.execute("create table example(value text)")
        db.execute("insert into example values ('saved')")
        db.commit()
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)

    journal = path.with_name("journal")
    def append(i):
        with journal.open("ab", buffering=0) as stream:
            stream.write(f"{i}\n".encode())
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(append, range(100)))
    assert sorted(map(int, journal.read_text().splitlines())) == list(range(100))
    raw_dir = path.with_name("raw")
    raw_dir.mkdir()
    samples = raw_dir / "2026120203.jsonl"
    staging = raw_dir / "partial"
    staging.write_bytes(b"[1,25,0]\n")
    staging.rename(samples)
    with samples.open("ab", buffering=0) as stream:
        stream.write(b"[2,")
        stream.write(b"50,1]\n[3,")
    with samples.open("r+b") as stream:
        stream.seek(3)
        stream.write(b"75")

    # Read the same bytes through SQL to confirm the mount's backing store.
    with psycopg2.connect(os.environ["DAGU_RESOURCE_PG_DSN"],
                          password=Path(os.environ["DAGU_RESOURCE_PG_PASSWORD_FILE"]).read_text().rstrip("\n")) as db:
        with db.cursor() as cur:
            cur.execute("SELECT dagu_storage.file_bytes(id,0,size::integer) "
                        "FROM dagu_storage.files WHERE path=%s", ("/" + str(journal.relative_to(root)),))
            assert bytes(cur.fetchone()[0]) == journal.read_bytes()
            cur.execute("SELECT duration_us,exit_code FROM dagu_storage.step_samples "
                        "WHERE path=%s ORDER BY start_offset", ("/" + str(samples.relative_to(root)),))
            assert cur.fetchall() == [(75, 0), (50, 1)]
print("PostgreSQL storage checks passed")
