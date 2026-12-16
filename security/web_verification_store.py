"""What website verification stores: reviews, lobby choices and the channel access it can put back."""

from time import time

from database.storage import _connection

REVIEW_DAYS = 7


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS verification_reviews (
        guild INTEGER NOT NULL, member INTEGER NOT NULL, reasons TEXT NOT NULL, created INTEGER NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")
    # The verify channel's View Channel setting for the verification role before Actualic changed it.
    db.execute("""CREATE TABLE IF NOT EXISTS verification_lobby (
        guild INTEGER PRIMARY KEY, channel INTEGER NOT NULL, role INTEGER NOT NULL, prior TEXT NOT NULL)""")
    # Each channel permission a whole-server setup changed: what it was, and what Actualic set it to.
    db.execute("""CREATE TABLE IF NOT EXISTS verification_access (
        guild INTEGER NOT NULL, channel INTEGER NOT NULL, role INTEGER NOT NULL, permission TEXT NOT NULL,
        prior TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(guild, channel, role, permission)) WITHOUT ROWID""")
    # When the newest member Actualic has dealt with joined, so it can catch up after being offline.
    db.execute("CREATE TABLE IF NOT EXISTS verification_joins (guild INTEGER PRIMARY KEY, seen INTEGER NOT NULL)")


PRIOR = {True: "allow", False: "deny", None: "neutral"}
PRIOR_VALUE = {text: value for value, text in PRIOR.items()}


def lobby_save(root, guild, channel, role, prior):
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR REPLACE INTO verification_lobby VALUES (?,?,?,?)", (guild, channel, role, PRIOR[prior]))


def lobby_take(root, guild, channel, role):
    """The saved earlier setting for this channel and role, removing the record. None if Actualic has none."""
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute("SELECT prior FROM verification_lobby WHERE guild=? AND channel=? AND role=?",
                         (guild, channel, role)).fetchone()
        db.execute("DELETE FROM verification_lobby WHERE guild=?", (guild,))
        return row[0] if row else None


def access_save(root, guild, channel, role, before, after):
    """Remember what each permission was. A second setup keeps the first one's record, unless someone changed it since."""
    with _connection(root) as db:
        prepare(db)
        db.executemany("""INSERT INTO verification_access VALUES (?,?,?,?,?,?)
            ON CONFLICT(guild, channel, role, permission) DO UPDATE SET
            prior=CASE WHEN verification_access.value=excluded.prior THEN verification_access.prior ELSE excluded.prior END,
            value=excluded.value""",
                       [(guild, channel, role, name, PRIOR[before[name]], PRIOR[value]) for name, value in after.items()])


def access_rows(root, guild):
    """{(channel, role): {permission: (earlier value, value Actualic set)}}"""
    out = {}
    with _connection(root) as db:
        prepare(db)
        for channel, role, name, prior, value in db.execute(
                "SELECT channel, role, permission, prior, value FROM verification_access WHERE guild=?", (guild,)):
            out.setdefault((channel, role), {})[name] = (PRIOR_VALUE[prior], PRIOR_VALUE[value])
    return out


def access_forget(root, guild, channel, role):
    with _connection(root) as db:
        db.execute("DELETE FROM verification_access WHERE guild=? AND channel=? AND role=?", (guild, channel, role))


def joins_seen(root, guild, stamp=None):
    """When the newest member dealt with joined. `stamp` moves it on, never back."""
    with _connection(root) as db:
        prepare(db)
        if stamp is not None:
            db.execute("""INSERT INTO verification_joins VALUES (?,?)
                ON CONFLICT(guild) DO UPDATE SET seen=max(seen, excluded.seen)""", (guild, stamp))
        row = db.execute("SELECT seen FROM verification_joins WHERE guild=?", (guild,)).fetchone()
        return row[0] if row else None


def prune(db):
    db.execute("DELETE FROM verification_reviews WHERE created<?", (int(time()) - REVIEW_DAYS * 86400,))


def save_review(root, guild, member, reasons):
    """Store a pending review and return its revision, which the review card carries."""
    created = int(time())
    with _connection(root) as db:
        prepare(db)
        prune(db)
        db.execute("""INSERT INTO verification_reviews VALUES (?,?,?,?)
            ON CONFLICT(guild, member) DO UPDATE SET reasons=excluded.reasons, created=excluded.created""",
                   (guild, member, ",".join(reasons), created))
    return created


def claim_review(root, guild, member, created=None):
    """Atomically remove a pending, unexpired review and return (reasons, created).

    None if it was already decided, has expired, or `created` names an older review of the same member.
    """
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        prune(db)
        row = db.execute("SELECT reasons, created FROM verification_reviews WHERE guild=? AND member=?",
                         (guild, member)).fetchone()
        if row is None or (created is not None and row[1] != created):
            return None
        db.execute("DELETE FROM verification_reviews WHERE guild=? AND member=?", (guild, member))
        return row[0].split(","), row[1]


def take_review(root, guild, member, created=None):
    """Remove and return a pending review's reasons, or None if someone already decided it."""
    claimed = claim_review(root, guild, member, created)
    return claimed[0] if claimed else None


def return_review(root, guild, member, reasons, created):
    """Put a claimed review back after the decision couldn't be carried out."""
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR IGNORE INTO verification_reviews VALUES (?,?,?,?)",
                   (guild, member, ",".join(reasons), created))


def reviews(root, guild):
    with _connection(root) as db:
        prepare(db)
        prune(db)
        return [(member, reasons.split(","), created) for member, reasons, created in db.execute(
            "SELECT member, reasons, created FROM verification_reviews WHERE guild=? ORDER BY created", (guild,))]


def forget_member(db, member):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verification_reviews'").fetchone():
        db.execute("DELETE FROM verification_reviews WHERE member=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM verification_reviews WHERE guild=?", (guild,))
        db.execute("DELETE FROM verification_lobby WHERE guild=?", (guild,))
        db.execute("DELETE FROM verification_access WHERE guild=?", (guild,))
        db.execute("DELETE FROM verification_joins WHERE guild=?", (guild,))
