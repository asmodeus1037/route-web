"""Durable operation receipts and retries on the persistent application volume."""
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager


class OperationJournal:
    def __init__(self, directory):
        self.path = os.path.join(directory, 'operations.sqlite3')

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                kind TEXT, id TEXT, body TEXT NOT NULL, state TEXT DEFAULT 'pending',
                retry REAL DEFAULT 0, error TEXT DEFAULT '', PRIMARY KEY(kind,id))""")
            db.execute("CREATE INDEX IF NOT EXISTS outstanding_operations ON operations(kind) WHERE state!='done'")
            yield db

    def register(self, kind, key, payload):
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self.connection() as db:
            db.execute('INSERT OR IGNORE INTO operations(kind,id,body) VALUES(?,?,?)', (kind,key,body))
            stored, state = db.execute('SELECT body,state FROM operations WHERE kind=? AND id=?',
                                       (kind,key)).fetchone()
            return state if stored == body else 'conflict'

    def get(self, kind, key):
        with self.connection() as db:
            row = db.execute('SELECT body,state FROM operations WHERE kind=? AND id=?', (kind,key)).fetchone()
            return (json.loads(row[0]),row[1]) if row else (None,None)

    def mark(self, kind, key, state, error=''):
        with self.connection() as db:
            db.execute('UPDATE operations SET state=?,error=?,retry=? WHERE kind=? AND id=?',
                       (state,str(error)[:350], time.time()+60 if error else 0, kind,key))

    def pending(self, kind, due=True):
        with self.connection() as db:
            rows = db.execute("""SELECT id,body,error FROM operations WHERE kind=? AND state!='done'
                                 AND (?=0 OR retry<=?) ORDER BY rowid""", (kind,int(due),time.time())).fetchall()
            return [(key,json.loads(body),error) for key,body,error in rows]

    def complete_many(self, kind, keys):
        keys = tuple(keys)
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS deliveries (
                kind TEXT NOT NULL, id TEXT NOT NULL, confirmed_at REAL NOT NULL, PRIMARY KEY(kind,id))""")
            confirmed_at = time.time()
            db.executemany("INSERT OR IGNORE INTO deliveries VALUES(?,?,?)",
                           ((kind, key, confirmed_at) for key in keys))
            db.executemany("UPDATE operations SET state='done', error='' WHERE kind=? AND id=?",
                           ((kind, key) for key in keys))
