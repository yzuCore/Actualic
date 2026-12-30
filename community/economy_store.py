import json
from dataclasses import dataclass, field

from database.storage import _connection

START = 250
ROOM = 10_000
MOST = 10**12


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS economy (
        guild INTEGER, member INTEGER, wallet INTEGER NOT NULL, bank INTEGER NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS economy_member ON economy(member)")


@dataclass
class Account:
    member: int
    wallet: int = START
    bank: int = 0
    data: dict = field(default_factory=dict)

    @property
    def worth(self):
        return self.wallet + self.bank

    @property
    def room(self):
        return ROOM * (1 + self.counts.get("vault", 0))

    @property
    def counts(self):
        return self.data.setdefault("counts", {})

    @property
    def items(self):
        return self.data.setdefault("items", {})

    @property
    def ready(self):
        return self.data.setdefault("ready", {})

    def add(self, name, number=1):
        self.counts[name] = self.counts.get(name, 0) + number

    def earn(self, amount):
        amount = min(amount, MOST - self.worth)
        self.wallet += amount
        self.add("earned", amount)
        return amount

    def pay(self, amount):
        amount = min(amount, self.worth)
        pocket = min(amount, self.wallet)
        self.wallet -= pocket
        self.bank -= amount - pocket
        return amount

    def give(self, item, number=1):
        self.items[item] = self.items.get(item, 0) + number

    def take(self, item, number=1):
        left = self.items.get(item, 0) - number
        if left < 0:
            return False
        if left:
            self.items[item] = left
        else:
            self.items.pop(item)
        return True

    def tell(self, text):
        self.data["news"] = [*self.data.get("news", ()), text][-3:]


def load(db, guild, member):
    row = db.execute("SELECT wallet,bank,data FROM economy WHERE guild=? AND member=?", (guild, member)).fetchone()
    return Account(member, row[0], row[1], json.loads(row[2])) if row else None


def save(db, guild, account):
    if account.wallet < 0 or account.bank < 0 or account.worth > MOST * 2:
        raise ValueError("An account can't hold that amount")
    db.execute("INSERT OR REPLACE INTO economy VALUES (?,?,?,?,?)",
               (guild, account.member, account.wallet, account.bank, json.dumps(account.data, separators=(",", ":"), ensure_ascii=False)))


def change(root, guild, members, work, *, open_first=True, open_others=True):
    with _connection(root) as db:
        prepare(db)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        accounts = {}
        for place, member in enumerate(members):
            accounts[member] = load(db, guild, member) or (Account(member) if (open_others if place else open_first) else None)
        result = work([accounts[member] for member in members])
        for account in accounts.values():
            if account is not None:
                save(db, guild, account)
        return result


def change_all(root, guild, work):
    with _connection(root) as db:
        prepare(db)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT member,wallet,bank,data FROM economy WHERE guild=?", (guild,)).fetchall()
        for member, wallet, bank, data in rows:
            account = Account(member, wallet, bank, json.loads(data))
            work(account)
            save(db, guild, account)
        return len(rows)


def look(root, guild, member):
    with _connection(root) as db:
        prepare(db)
        return load(db, guild, member)


def richest(root, guild):
    with _connection(root) as db:
        prepare(db)
        return db.execute("SELECT member,wallet+bank FROM economy WHERE guild=? AND wallet+bank>0 ORDER BY wallet+bank DESC,member LIMIT 5000",
                          (guild,)).fetchall()


def married(root, guild, member):
    with _connection(root) as db:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='families'").fetchone() and db.execute(
            "SELECT 1 FROM families WHERE guild=? AND kind='marriage' AND (a=? OR b=?)", (guild, member, member)).fetchone())


def erase(root, guild, member=None):
    with _connection(root) as db:
        prepare(db)
        who, args = ("", (guild,)) if member is None else (" AND member=?", (guild, member))
        return db.execute(f"DELETE FROM economy WHERE guild=?{who}", args).rowcount


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM economy WHERE member=?", (member,))


def forget_guild(root, guild):
    erase(root, guild)


def export(db, member):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='economy'").fetchone():
        return []
    return [{"guild_id": guild, "wallet": wallet, "bank": bank, **json.loads(data)}
            for guild, wallet, bank, data in db.execute("SELECT guild,wallet,bank,data FROM economy WHERE member=? ORDER BY guild", (member,))]
