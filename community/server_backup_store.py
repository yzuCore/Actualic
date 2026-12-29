import json
import secrets
import shutil
import sqlite3
import zipfile
import zlib
from time import time

from core import at_rest
from database.storage import _connection

PURPOSE = "server backups"
PER_OWNER = 3
KEEP_DAYS = 90
TOTAL_BYTES = 2 * 1024 ** 3
FREE_BYTES = 3 * 1024 ** 3
ABANDONED = 86400


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS server_backups (
        id TEXT PRIMARY KEY, owner INTEGER NOT NULL, guild INTEGER NOT NULL, created INTEGER NOT NULL,
        data BLOB NOT NULL) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS server_loads (
        guild INTEGER PRIMARY KEY, owner INTEGER NOT NULL, backup TEXT NOT NULL, channel INTEGER NOT NULL,
        message INTEGER NOT NULL, state TEXT NOT NULL, started INTEGER NOT NULL, data TEXT NOT NULL)""")


def cipher():
    return at_rest.cipher(PURPOSE)


def folder(root):
    return root / "server_backups"


def picture_file(root, backup_id):
    return folder(root) / f"{backup_id}.zip"


def room(root):
    place = folder(root)
    place.mkdir(mode=0o700, parents=True, exist_ok=True)
    used = sum(path.stat().st_size for path in place.iterdir() if path.is_file())
    return used < TOTAL_BYTES and shutil.disk_usage(place).free > FREE_BYTES


def new_id():
    return secrets.token_hex(4)


def add_pictures(path, box, pictures):
    with zipfile.ZipFile(path, "a", zipfile.ZIP_STORED) as archive:
        for key, data in pictures.items():
            archive.writestr(key, box.encrypt(data))


def picture(root, box, backup_id, key):
    from cryptography.fernet import InvalidToken

    try:
        with zipfile.ZipFile(picture_file(root, backup_id)) as archive:
            return box.decrypt(archive.read(key))
    except (KeyError, OSError, zipfile.BadZipFile, InvalidToken):
        return None


def seal(box, manifest):
    return box.encrypt(zlib.compress(json.dumps(manifest, ensure_ascii=False).encode()))


def unseal(box, data):
    from cryptography.fernet import InvalidToken

    try:
        return json.loads(zlib.decompress(box.decrypt(data)))
    except (InvalidToken, zlib.error, ValueError):
        return None


def save_backup(root, box, backup_id, owner, guild, manifest, half_written):
    data = seal(box, manifest)
    with _connection(root) as db:
        prepare(db)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        if count(db, owner) >= PER_OWNER:
            return False
        if half_written.exists():
            half_written.replace(picture_file(root, backup_id))
        db.execute("INSERT INTO server_backups VALUES (?,?,?,?,?)", (backup_id, owner, guild, int(time()), data))
    return True


def count(db, owner):
    return db.execute("SELECT count(*) FROM server_backups WHERE owner=? AND created>?",
                      (owner, int(time()) - KEEP_DAYS * 86400)).fetchone()[0]


def saved_count(root, owner):
    with _connection(root) as db:
        prepare(db)
        return count(db, owner)


def backups(root, box, owner, backup_id=None):
    with _connection(root) as db:
        prepare(db)
        rows = db.execute("SELECT id,guild,created,data FROM server_backups WHERE owner=? AND created>? "
                          "ORDER BY created DESC,id", (owner, int(time()) - KEEP_DAYS * 86400)).fetchall()
    opened = ((ref, guild, created, unseal(box, data)) for ref, guild, created, data in rows
              if backup_id is None or ref == backup_id)
    return [row for row in opened if row[3] is not None]


def delete_backup(root, owner, backup_id):
    with _connection(root) as db:
        prepare(db)
        if db.execute("SELECT 1 FROM server_loads WHERE backup=? AND owner=? AND state='running'",
                      (backup_id, owner)).fetchone():
            return "busy"
        if not db.execute("DELETE FROM server_backups WHERE id=? AND owner=?", (backup_id, owner)).rowcount:
            return "missing"
        db.execute("DELETE FROM server_loads WHERE backup=?", (backup_id,))
    picture_file(root, backup_id).unlink(missing_ok=True)
    return "gone"


def job(root, guild):
    with _connection(root) as db:
        prepare(db)
        row = db.execute("SELECT guild,owner,backup,channel,message,state,started,data FROM server_loads WHERE guild=?",
                         (guild,)).fetchone()
    return as_job(row) if row else None


def as_job(row):
    names = ("guild", "owner", "backup", "channel", "message", "state", "started")
    return dict(zip(names, row[:7]), **json.loads(row[7]))


def running_jobs(root):
    with _connection(root) as db:
        prepare(db)
        return [as_job(row) for row in db.execute(
            "SELECT guild,owner,backup,channel,message,state,started,data FROM server_loads WHERE state='running'")]


def job_values(entry):
    data = json.dumps({key: entry[key] for key in ("made", "done", "notes")}, ensure_ascii=False)
    return entry["owner"], entry["backup"], entry["channel"], entry["message"], entry["state"], entry["started"], data


def start_job(root, entry):
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR REPLACE INTO server_loads VALUES (?,?,?,?,?,?,?,?)", (entry["guild"], *job_values(entry)))


def update_job(root, entry):
    with _connection(root) as db:
        prepare(db)
        return db.execute("""UPDATE server_loads SET owner=?,backup=?,channel=?,message=?,state=?,started=?,data=?
                             WHERE guild=?""", (*job_values(entry), entry["guild"])).rowcount == 1


def sweep(root):
    now = int(time())
    with _connection(root) as db:
        prepare(db)
        db.execute("""DELETE FROM server_backups WHERE created<=? AND id NOT IN
                      (SELECT backup FROM server_loads WHERE state='running')""", (now - KEEP_DAYS * 86400,))
        db.execute("DELETE FROM server_loads WHERE backup NOT IN (SELECT id FROM server_backups)")
        kept = {ref for (ref,) in db.execute("SELECT id FROM server_backups")}
    place = folder(root)
    if not place.is_dir():
        return
    for path in place.iterdir():
        limit = ABANDONED if path.suffix == ".part" else 3600
        if path.is_file() and path.stem not in kept and now - path.stat().st_mtime > limit:
            path.unlink(missing_ok=True)


def owned(db, member):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='server_backups'").fetchone():
        return []
    return [{"id": ref, "guild_id": guild, "created": created} for ref, guild, created in db.execute(
        "SELECT id,guild,created FROM server_backups WHERE owner=? ORDER BY created", (member,))]


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM server_backups WHERE owner=?", (member,))
    db.execute("DELETE FROM server_loads WHERE owner=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM server_loads WHERE guild=?", (guild,))


ERRORS = (OSError, sqlite3.Error, zipfile.BadZipFile)
