"""Index complete lines of Dagu's continuous-step and service history journals."""
from psycopg2.extras import execute_values


def index_samples(storage, inode, changed_at):
    cur = storage.cur
    # Recognize files by their directory entries so writes through hard links
    # and a temporary file renamed into place use the same transaction.
    cur.execute("SELECT EXISTS(SELECT FROM entry WHERE inode_id=%s AND "
                "(name ~ '^[0-9]{4,10}[.]jsonl$' OR name='events.jsonl'))", (inode,))
    if not cur.fetchone()[0]:
        return

    cur.execute("DELETE FROM sample_record WHERE inode_id=%s AND end_offset>%s", (inode, changed_at))
    cur.execute("SELECT coalesce(max(end_offset),0) FROM sample_record WHERE inode_id=%s", (inode,))
    start = pos = cur.fetchone()[0]
    cur.execute("SELECT size FROM inode WHERE id=%s", (inode,))
    size = cur.fetchone()[0]
    pending = bytearray()
    while pos < size:
        data = storage.read_bytes(inode, pos, min(65536, size-pos))
        pieces = data.split(b"\n")
        rows = []
        for i, piece in enumerate(pieces):
            # The upstream parser skips lines larger than one MiB.
            if len(pending) <= 1 << 20:
                pending.extend(piece)
            pos += len(piece)
            if i < len(pieces)-1:
                pos += 1
                rows.append((inode, start, pos, bytes(pending) if len(pending) <= 1 << 20 else None))
                start = pos
                pending.clear()
        if rows:
            execute_values(cur, "INSERT INTO sample_record(inode_id,start_offset,end_offset,payload) VALUES %s",
                           rows, template="(%s,%s,%s,parse_sample(%s))", page_size=500)
