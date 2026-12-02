"""Inode-based PostgreSQL mount for a single Dagu instance."""
import errno
import os
import signal
import stat
import sys
import time
from collections import Counter
from functools import wraps
from pathlib import Path

import llfuse
import psycopg2
from psycopg2.extras import DictCursor

from sample_rows import index_samples

BLOCK = 65536


def transaction(operation):
    @wraps(operation)
    def run(self, *args):
        try:
            with self.db:
                return operation(self, *args)
        except psycopg2.errors.UniqueViolation:
            raise llfuse.FUSEError(errno.EEXIST)
        except (psycopg2.InterfaceError, psycopg2.OperationalError):
            # A lost connection also loses the exclusive advisory lock.
            os.kill(os.getpid(), signal.SIGTERM)
            raise llfuse.FUSEError(errno.EIO)
        except psycopg2.Error as exc:
            print(f"PostgreSQL {operation.__name__} failed ({exc.pgcode})", file=sys.stderr, flush=True)
            raise llfuse.FUSEError(errno.EIO)
    return run


class Storage(llfuse.Operations):
    def __init__(self):
        super().__init__()
        self.db = psycopg2.connect("")
        self.cur = self.db.cursor(cursor_factory=DictCursor)
        self.lookups = Counter()
        self.opens = Counter()
        self.detached = set()
        with self.db:
            self.cur.execute("SELECT pg_try_advisory_lock(741102361389)")
            if not self.cur.fetchone()[0]:
                raise RuntimeError("This database already has an active Dagu mount")
            self.cur.execute(Path(__file__).with_name("schema.sql").read_text())
            self.cur.execute("DELETE FROM inode i WHERE id <> 0 AND NOT EXISTS "
                             "(SELECT FROM entry WHERE inode_id=i.id)")

    def entry(self, parent, name):
        self.cur.execute("SELECT inode_id FROM entry WHERE parent=%s AND name=%s",
                         (parent, os.fsdecode(name)))
        row = self.cur.fetchone()
        if not row:
            raise llfuse.FUSEError(errno.ENOENT)
        return row[0]

    @staticmethod
    def attributes(row):
        attr = llfuse.EntryAttributes()
        # The root has database id zero and FUSE inode number one.
        attr.st_ino = row["id"] + 1
        attr.st_mode, attr.st_uid, attr.st_gid = row["mode"], row["uid"], row["gid"]
        attr.st_size = row["size"]
        attr.st_nlink = row["links"] if row["id"] else 1
        attr.st_atime_ns = row["atime"]
        attr.st_mtime_ns = row["mtime"]
        attr.st_ctime_ns = row["ctime"]
        attr.st_blksize = BLOCK
        attr.st_blocks = (row["size"] + 511) // 512
        attr.entry_timeout = 0
        attr.attr_timeout = 0
        return attr

    def info(self, inode):
        self.cur.execute("SELECT i.*, (SELECT count(*) FROM entry WHERE inode_id=i.id) AS links "
                         "FROM inode i WHERE id=%s", (inode,))
        row = self.cur.fetchone()
        if not row:
            raise llfuse.FUSEError(errno.ENOENT)
        return self.attributes(row)

    def referenced(self, inode):
        attr = self.info(inode)
        self.lookups[inode] += 1
        return attr

    @transaction
    def getattr(self, inode, ctx=None):
        return self.info(inode-1)

    @transaction
    def lookup(self, parent_inode, name, ctx=None):
        parent = parent_inode-1
        if name == b".":
            return self.referenced(parent)
        if name == b"..":
            self.cur.execute("SELECT parent FROM entry WHERE inode_id=%s", (parent,))
            row = self.cur.fetchone()
            return self.referenced(row[0] if row else 0)
        return self.referenced(self.entry(parent, name))

    def collect(self, inode):
        if inode in self.detached and not self.opens[inode] and not self.lookups[inode]:
            self.cur.execute("DELETE FROM inode WHERE id=%s AND NOT EXISTS "
                             "(SELECT FROM entry WHERE inode_id=%s)", (inode, inode))
            self.detached.discard(inode)

    @transaction
    def forget(self, inode_list):
        for number, count in inode_list:
            inode = number-1
            self.lookups[inode] -= count
            if self.lookups[inode] <= 0:
                del self.lookups[inode]
                self.collect(inode)

    def touch_parent(self, parent):
        now = time.time_ns()
        self.cur.execute("UPDATE inode SET mtime=%s,ctime=%s WHERE id=%s", (now, now, parent))

    def new(self, parent, name, mode, ctx, target=None):
        self.cur.execute("INSERT INTO inode(mode,uid,gid,target,size) VALUES (%s,%s,%s,%s,%s) "
                         "RETURNING id", (mode, ctx.uid, ctx.gid, target,
                                          len(os.fsencode(target)) if target else 0))
        inode = self.cur.fetchone()[0]
        self.cur.execute("INSERT INTO entry VALUES (%s,%s,%s)", (parent, os.fsdecode(name), inode))
        self.touch_parent(parent)
        return inode

    @transaction
    def mkdir(self, parent_inode, name, mode, ctx):
        return self.referenced(self.new(parent_inode-1, name, stat.S_IFDIR | mode, ctx))

    @transaction
    def mknod(self, parent_inode, name, mode, rdev, ctx):
        if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
            raise llfuse.FUSEError(errno.EPERM)
        return self.referenced(self.new(parent_inode-1, name, mode, ctx))

    @transaction
    def symlink(self, parent_inode, name, target, ctx):
        inode = self.new(parent_inode-1, name, stat.S_IFLNK | 0o777, ctx, os.fsdecode(target))
        return self.referenced(inode)

    @transaction
    def readlink(self, inode, ctx):
        self.cur.execute("SELECT target FROM inode WHERE id=%s", (inode-1,))
        return os.fsencode(self.cur.fetchone()[0])

    @transaction
    def link(self, inode, new_parent_inode, new_name, ctx):
        parent = new_parent_inode-1
        self.cur.execute("INSERT INTO entry VALUES (%s,%s,%s)", (parent, os.fsdecode(new_name), inode-1))
        if new_name.endswith(b".jsonl"):
            index_samples(self, inode-1, 0)
        self.touch_parent(parent)
        return self.referenced(inode-1)

    def remove(self, parent, name, inode):
        self.cur.execute("DELETE FROM entry WHERE parent=%s AND name=%s", (parent, os.fsdecode(name)))
        self.detached.add(inode)
        self.collect(inode)
        self.touch_parent(parent)

    def ensure_empty(self, inode):
        self.cur.execute("SELECT 1 FROM entry WHERE parent=%s LIMIT 1", (inode,))
        if self.cur.fetchone():
            raise llfuse.FUSEError(errno.ENOTEMPTY)

    def is_ancestor(self, inode, parent):
        # Moving inode under one of its descendants would cut that subtree
        # loose from the root, so the kernel's rename has to refuse it.
        self.cur.execute("WITH RECURSIVE up(id) AS ("
                         " SELECT %s::bigint"
                         " UNION"
                         " SELECT e.parent FROM up JOIN entry e ON e.inode_id=up.id)"
                         " SELECT 1 FROM up WHERE id=%s LIMIT 1", (parent, inode))
        return self.cur.fetchone() is not None

    @transaction
    def unlink(self, parent_inode, name, ctx):
        parent = parent_inode-1
        self.remove(parent, name, self.entry(parent, name))

    @transaction
    def rmdir(self, parent_inode, name, ctx):
        parent = parent_inode-1
        inode = self.entry(parent, name)
        self.ensure_empty(inode)
        self.remove(parent, name, inode)

    @transaction
    def rename(self, parent_inode_old, name_old, parent_inode_new, name_new, ctx):
        old_parent, parent = parent_inode_old-1, parent_inode_new-1
        inode = self.entry(old_parent, name_old)
        if old_parent != parent and self.is_ancestor(inode, parent):
            raise llfuse.FUSEError(errno.EINVAL)
        try:
            target = self.entry(parent, name_new)
        except llfuse.FUSEError as exc:
            if exc.errno != errno.ENOENT:
                raise
        else:
            if target == inode:
                return
            if stat.S_ISDIR(self.info(target).st_mode):
                self.ensure_empty(target)
            self.remove(parent, name_new, target)
        self.cur.execute("UPDATE entry SET parent=%s,name=%s WHERE parent=%s AND name=%s",
                         (parent, os.fsdecode(name_new), old_parent, os.fsdecode(name_old)))
        self.touch_parent(parent)
        self.touch_parent(old_parent)
        if name_new.endswith(b".jsonl"):
            index_samples(self, inode, 0)

    def opendir(self, inode, ctx):
        return self.open(inode, 0, ctx)

    @transaction
    def readdir(self, fh, off):
        # Cookies remain valid when another process creates or renames entries.
        self.cur.execute("SELECT e.name,e.cookie,i.*, (SELECT count(*) FROM entry WHERE inode_id=i.id) AS links "
                         "FROM entry e JOIN inode i ON i.id=e.inode_id "
                         "WHERE e.parent=%s AND e.cookie>%s ORDER BY e.cookie LIMIT 128", (fh, off))
        return [(os.fsencode(row["name"]), self.attributes(row), row["cookie"])
                for row in self.cur.fetchall()]

    def releasedir(self, fh):
        self.release(fh)

    @transaction
    def create(self, parent_inode, name, mode, flags, ctx):
        inode = self.new(parent_inode-1, name, stat.S_IFREG | mode, ctx)
        self.opens[inode] += 1
        return inode, self.referenced(inode)

    def open(self, inode, flags, ctx):
        key = inode-1
        self.opens[key] += 1
        return key

    @transaction
    def release(self, fh):
        self.opens[fh] -= 1
        if not self.opens[fh]:
            del self.opens[fh]
            self.collect(fh)

    def read_bytes(self, inode, offset, size):
        self.cur.execute("SELECT size FROM inode WHERE id=%s", (inode,))
        length = min(size, max(0, self.cur.fetchone()[0] - offset))
        data = bytearray(length)
        if length:
            self.cur.execute("SELECT block,data FROM file_chunk WHERE inode_id=%s AND block BETWEEN %s AND %s",
                             (inode, offset // BLOCK, (offset + length - 1) // BLOCK))
            for block, chunk in self.cur.fetchall():
                start = max(offset, block * BLOCK)
                end = min(offset + length, block * BLOCK + len(chunk))
                if end > start:
                    data[start-offset:end-offset] = chunk[start-block*BLOCK:end-block*BLOCK]
        return bytes(data)

    @transaction
    def read(self, fh, off, size):
        return self.read_bytes(fh, off, size)

    @transaction
    def write(self, fh, off, buf):
        pos = 0
        while pos < len(buf):
            block, start = divmod(off + pos, BLOCK)
            count = min(BLOCK - start, len(buf) - pos)
            self.cur.execute("SELECT data FROM file_chunk WHERE inode_id=%s AND block=%s", (fh, block))
            previous = self.cur.fetchone()
            chunk = bytearray(previous[0]) if previous else bytearray()
            if len(chunk) < start:
                chunk.extend(bytes(start - len(chunk)))
            chunk[start:start+count] = buf[pos:pos+count]
            self.cur.execute("INSERT INTO file_chunk VALUES (%s,%s,%s) ON CONFLICT (inode_id,block) "
                             "DO UPDATE SET data=excluded.data", (fh, block, bytes(chunk)))
            pos += count
        now = time.time_ns()
        self.cur.execute("UPDATE inode SET size=greatest(size,%s),mtime=%s,ctime=%s WHERE id=%s",
                         (off + len(buf), now, now, fh))
        index_samples(self, fh, off)
        return len(buf)

    def truncate(self, inode, length):
        block, tail = divmod(length, BLOCK)
        self.cur.execute("DELETE FROM file_chunk WHERE inode_id=%s AND block >= %s",
                         (inode, block + bool(tail)))
        if tail:
            self.cur.execute("UPDATE file_chunk SET data=substring(data FOR %s) WHERE inode_id=%s AND block=%s",
                             (tail, inode, block))
        now = time.time_ns()
        self.cur.execute("UPDATE inode SET size=%s,mtime=%s,ctime=%s WHERE id=%s", (length, now, now, inode))
        index_samples(self, inode, length)

    @transaction
    def setattr(self, inode, attr, fields, fh, ctx):
        key = inode-1
        if fields.update_size:
            self.truncate(key, attr.st_size)
        self.cur.execute("UPDATE inode SET mode=coalesce(%s,mode),uid=coalesce(%s,uid),"
                         "gid=coalesce(%s,gid),atime=coalesce(%s,atime),mtime=coalesce(%s,mtime),"
                         "ctime=%s WHERE id=%s",
                         (attr.st_mode if fields.update_mode else None,
                          attr.st_uid if fields.update_uid else None,
                          attr.st_gid if fields.update_gid else None,
                          attr.st_atime_ns if fields.update_atime else None,
                          attr.st_mtime_ns if fields.update_mtime else None, time.time_ns(), key))
        return self.info(key)

    def flush(self, fh):
        pass  # Every write commits synchronously.

    def fsync(self, fh, datasync):
        pass

    def fsyncdir(self, fh, datasync):
        pass

    def statfs(self, ctx):
        usage = os.statvfs(os.environ["DAGU_PG_CAPACITY_PATH"])
        result = llfuse.StatvfsData()
        for key in ("f_bsize", "f_frsize", "f_blocks", "f_bfree", "f_bavail",
                    "f_files", "f_ffree", "f_favail", "f_namemax"):
            setattr(result, key, getattr(usage, key))
        return result


if __name__ == "__main__":
    options = (set(llfuse.default_options) - {"nonempty"}) | {"allow_other", "fsname=dagu-postgres"}
    llfuse.init(Storage(), sys.argv[1], options)
    try:
        llfuse.main(workers=1)
    finally:
        llfuse.close()
