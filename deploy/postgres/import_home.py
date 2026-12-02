"""Import a stopped Dagu home mounted read-only at /legacy into an empty schema."""
import os
import stat
from pathlib import Path

from pgfs import BLOCK, Storage
from sample_rows import index_samples


def import_home(root):
    storage = Storage()  # Holds the same session lock as a live mount.
    cur = storage.cur
    links = {}
    count = 0

    def copy_entry(path, parent):
        nonlocal count
        info = path.lstat()
        mode = info.st_mode
        if stat.S_ISSOCK(mode):
            return  # A Unix socket belongs to the stopped process.
        if not any(test(mode) for test in (stat.S_ISREG, stat.S_ISDIR, stat.S_ISLNK, stat.S_ISFIFO)):
            raise ValueError(f"Unsupported device at {path}")
        key = (info.st_dev, info.st_ino)
        inode = links.get(key)
        if inode is None:
            target = os.readlink(path) if stat.S_ISLNK(mode) else None
            size = info.st_size if stat.S_ISREG(mode) or target is not None else 0
            cur.execute("INSERT INTO inode(mode,uid,gid,size,atime,mtime,ctime,target) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                        (mode, info.st_uid, info.st_gid, size, info.st_atime_ns,
                         info.st_mtime_ns, info.st_ctime_ns, target))
            inode = cur.fetchone()[0]
            if stat.S_ISREG(mode):
                with path.open("rb") as src:
                    block = 0
                    while data := src.read(BLOCK):
                        if data.count(0) != len(data):
                            cur.execute("INSERT INTO file_chunk VALUES (%s,%s,%s)", (inode, block, data))
                        block += 1
                    after = os.fstat(src.fileno())
                    if (after.st_size, after.st_mtime_ns) != (size, info.st_mtime_ns):
                        raise RuntimeError(f"Source changed during import: {path}")
            if info.st_nlink > 1 and not stat.S_ISDIR(mode):
                links[key] = inode
        cur.execute("INSERT INTO entry VALUES (%s,%s,%s)", (parent, path.name, inode))
        if path.name.endswith(".jsonl"):
            index_samples(storage, inode, 0)
        count += 1
        if stat.S_ISDIR(mode):
            for child in path.iterdir():
                copy_entry(child, inode)

    try:
        with storage.db:
            cur.execute("SELECT EXISTS(SELECT FROM entry) OR EXISTS(SELECT FROM resource_sample)")
            if cur.fetchone()[0]:
                raise RuntimeError("Import requires an empty Dagu database")
            for path in root.iterdir():
                copy_entry(path, 0)
    finally:
        storage.db.close()
    print(f"Imported {count} entries in one transaction")


if __name__ == "__main__":
    os.environ["PGPASSWORD"] = Path(os.environ["PGPASSWORD_FILE"]).read_text().rstrip("\n")
    import_home(Path("/legacy"))
