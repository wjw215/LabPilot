"""Provisioning is local to the server. Web clients only receive opaque sessions."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing

from ..domain import require

LIFETIME = 12 * 3600
NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,47}")


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64*1024**2, dklen=32)


def digest(token):
    return hashlib.sha256(token.encode()).digest()


class Accounts:
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = root / "accounts.sqlite3"
        self.slots = threading.BoundedSemaphore(2)
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users(
                    uid TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, salt BLOB NOT NULL,
                    verifier BLOB NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS logins(
                    token BLOB PRIMARY KEY, uid TEXT NOT NULL REFERENCES users(uid), expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts(
                    name TEXT PRIMARY KEY, attempts INTEGER NOT NULL, until INTEGER NOT NULL);
            """)

    def connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def manage(self, action, name, password=None):
        name = name.strip().lower()
        if not NAME.fullmatch(name):
            raise ValueError("账号限1至48位英文字母、数字和 ._-，以字母或数字开头")
        if action in ("add-user", "reset-password"):
            if not password or not 12 <= len(password) <= 256 or not password.strip():
                raise ValueError("密码长度应为12至256个字符")
            salt = secrets.token_bytes(16)
            verifier = password_hash(password, salt)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT uid FROM users WHERE name=?", (name,)).fetchone()
            if action == "add-user":
                if row:
                    raise ValueError("账号已存在")
                db.execute("INSERT INTO users(uid,name,salt,verifier) VALUES(?,?,?,?)",
                           (secrets.token_hex(16), name, salt, verifier))
            elif not row:
                raise ValueError("账号不存在")
            elif action == "reset-password":
                db.execute("UPDATE users SET salt=?,verifier=? WHERE uid=?", (salt, verifier, row[0]))
            elif action in ("disable", "enable"):
                db.execute("UPDATE users SET enabled=? WHERE uid=?", (action == "enable", row[0]))
            else:
                raise ValueError("未知操作")
            db.execute("DELETE FROM attempts WHERE name=?", (name,))
            if row:
                db.execute("DELETE FROM logins WHERE uid=?", row)

    def login(self, name, password):
        name = name.strip().lower()
        require(NAME.fullmatch(name) and 1 <= len(password) <= 256, "账号或密码错误", 401)
        require(self.slots.acquire(blocking=False), "登录繁忙，请稍后再试", 429)
        try:
            now = int(time.time())
            with closing(self.connect()) as db:
                with db:
                    db.execute("DELETE FROM attempts WHERE until<=?", (now,))
                    db.execute("DELETE FROM logins WHERE expires<=?", (now,))
                    db.execute("""INSERT INTO attempts VALUES(?,1,?) ON CONFLICT(name)
                                  DO UPDATE SET attempts=attempts+1""", (name, now+300))
                    count, = db.execute("SELECT attempts FROM attempts WHERE name=?", (name,)).fetchone()
                require(count <= 5, "尝试次数过多，请5分钟后再试", 429)
                row = db.execute("SELECT uid,salt,verifier FROM users WHERE name=? AND enabled=1",
                                 (name,)).fetchone()
                candidate = password_hash(password, row[1] if row else bytes(16))
                require(hmac.compare_digest(candidate, row[2] if row else bytes(32)) and row,
                        "账号或密码错误", 401)
                token = secrets.token_urlsafe(32)
                with db:
                    # A concurrent reset or disable must also invalidate an in-flight login.
                    saved = db.execute("""INSERT INTO logins SELECT ?,uid,? FROM users
                                          WHERE uid=? AND verifier=? AND enabled=1""",
                                       (digest(token), now+LIFETIME, row[0], row[2]))
                    require(saved.rowcount, "请重新登录", 401)
                    db.execute("DELETE FROM attempts WHERE name=?", (name,))
                return token
        finally:
            self.slots.release()

    def identify(self, token):
        if not token:
            return None
        with closing(self.connect()) as db:
            return db.execute("""SELECT uid,name FROM logins JOIN users USING(uid)
                                 WHERE token=? AND expires>? AND enabled=1""",
                              (digest(token), int(time.time()))).fetchone()

    def logout(self, token):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM logins WHERE token=?", (digest(token),))
