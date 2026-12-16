"""Bounded private file storage backed by SQLite for atomic uploads and deletes."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time
import uuid

FILE_LIMIT = 32 * 1024 * 1024
QUOTA = 512 * 1024 * 1024


class Storage:
    def __init__(self, path):
        self.path = Path(path)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS files (
                    id TEXT UNIQUE NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL,
                    modified REAL NOT NULL, content BLOB NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def list_files(self):
        with self.connect() as db:
            files = [dict(row) for row in db.execute(
                "SELECT id, name, size, modified FROM files ORDER BY modified DESC")]
        return {"files": files, "used": sum(file["size"] for file in files),
                "limit": QUOTA, "file_limit": FILE_LIMIT}

    def upload(self, filename, size, source):
        if not self.valid_name(filename) or not 0 <= size <= FILE_LIMIT:
            raise ValueError("Use a valid filename and a file up to 32 MiB.")
        with self.connect() as db:
            # Reserve capacity and write in the same transaction. Short transfers roll back.
            db.execute("BEGIN IMMEDIATE")
            used = db.execute("SELECT coalesce(sum(size), 0) FROM files").fetchone()[0]
            if used + size > QUOTA:
                raise ValueError("The server file quota is full.")
            file_id = uuid.uuid4().hex
            row = db.execute("INSERT INTO files VALUES (?,?,?,?,zeroblob(?))",
                             (file_id, filename, size, time.time(), size)).lastrowid
            if size:
                with db.blobopen("files", "content", row) as blob:
                    remaining = size
                    while remaining:
                        chunk = source.read(min(remaining, 128 * 1024))
                        if not chunk:
                            raise ValueError("The file upload was interrupted.")
                        blob.write(chunk)
                        remaining -= len(chunk)
        return file_id

    @staticmethod
    def valid_name(name):
        return bool(name and len(name) <= 255 and name.isprintable()
                    and "/" not in name and "\\" not in name and name not in (".", ".."))

    @contextmanager
    def read(self, file_id):
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT rowid, name, size FROM files WHERE id=?", (file_id,)).fetchone()
            if row is None:
                yield None, None
                return
            if not row["size"]:
                yield row, None
                return
            with db.blobopen("files", "content", row["rowid"], readonly=True) as blob:
                yield row, blob

    def delete(self, file_id):
        with self.connect() as db:
            return db.execute("DELETE FROM files WHERE id=?", (file_id,)).rowcount == 1
