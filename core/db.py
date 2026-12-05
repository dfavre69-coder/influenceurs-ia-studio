"""Base SQLite : influenceurs, publications, tâches."""
import json
import os
import sqlite3
import threading
import time

from . import config

DB_PATH = os.path.join(config.DATA, "studio.db")
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS influencers (
    id INTEGER PRIMARY KEY,
    handle TEXT UNIQUE,
    name TEXT,
    gender TEXT,
    age INTEGER,
    city TEXT,
    niche TEXT,
    bio TEXT,
    persona TEXT,          -- JSON : personnalité, style de parole, gimmick…
    appearance TEXT,       -- JSON : description physique
    portrait_prompt TEXT,
    voice_instruct TEXT,
    seed INTEGER,
    portrait TEXT,         -- chemin relatif dans data/media
    voice_ref TEXT,        -- wav de référence (voix créée)
    voice_ref_text TEXT,
    favorite INTEGER DEFAULT 0,
    created REAL
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    influencer_id INTEGER,
    topic TEXT,
    script TEXT,
    caption TEXT,
    hashtags TEXT,
    audio TEXT,
    video TEXT,
    status TEXT,
    created REAL
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT,             -- portrait | voice | script | video
    influencer_id INTEGER,
    post_id INTEGER,
    params TEXT,
    priority INTEGER DEFAULT 0,
    status TEXT,           -- queued | running | done | error | cancelled
    progress TEXT,
    error TEXT,
    created REAL,
    updated REAL
);
"""


def conn():
    c = getattr(_local, "conn", None)
    if c is None:
        os.makedirs(config.DATA, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        _local.conn = c
    return c


def init():
    c = conn()
    c.executescript(SCHEMA)
    c.commit()
    # colonnes ajoutées par les versions suivantes (base existante conservée)
    for table, col, typ in (("posts", "format", "TEXT DEFAULT 'short'"), ("posts", "description", "TEXT"),
                            ("posts", "voyage", "TEXT"), ("jobs", "attempts", "INTEGER DEFAULT 0"),
                            ("posts", "chapters", "TEXT"), ("posts", "srt", "TEXT"),
                            ("influencers", "portrait_wide", "TEXT"), ("influencers", "voice_score", "REAL"),
                            ("influencers", "voice_info", "TEXT"), ("influencers", "voice_source", "TEXT"),
                            ("influencers", "voice_consent", "TEXT"), ("influencers", "voice_test", "TEXT"),
                            ("influencers", "base_clip", "TEXT"), ("influencers", "base_clip_wide", "TEXT")):
        cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
        if col not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    c.commit()
    # tâches interrompues par une fermeture brutale -> remises en file
    c.execute("UPDATE jobs SET status='queued', progress='Reprise après redémarrage' WHERE status='running'")
    c.commit()


def row_to_dict(r):
    if r is None:
        return None
    d = dict(r)
    for k in ("persona", "appearance", "params", "chapters", "voice_info", "voyage"):
        if k in d and isinstance(d[k], str) and d[k]:
            try:
                d[k] = json.loads(d[k])
            except Exception:
                pass
    return d


def q(sql, args=()):
    return [row_to_dict(r) for r in conn().execute(sql, args).fetchall()]


def q1(sql, args=()):
    return row_to_dict(conn().execute(sql, args).fetchone())


def x(sql, args=()):
    c = conn()
    cur = c.execute(sql, args)
    c.commit()
    return cur.lastrowid


def count_influencers():
    return conn().execute("SELECT COUNT(*) FROM influencers").fetchone()[0]


def insert_influencer(p):
    return x(
        """INSERT INTO influencers (handle,name,gender,age,city,niche,bio,persona,appearance,
           portrait_prompt,voice_instruct,voice_ref_text,seed,created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (p["handle"], p["name"], p["gender"], p["age"], p["city"], p["niche"], p["bio"],
         json.dumps(p["persona"], ensure_ascii=False), json.dumps(p["appearance"], ensure_ascii=False),
         p["portrait_prompt"], p["voice_instruct"], p.get("voice_ref_text", ""), p["seed"], time.time()))


def update_influencer(inf_id, **fields):
    if not fields:
        return
    cols, vals = [], []
    for k, v in fields.items():
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        cols.append(f"{k}=?")
        vals.append(v)
    vals.append(inf_id)
    x(f"UPDATE influencers SET {', '.join(cols)} WHERE id=?", vals)


def update_post(post_id, **fields):
    cols = [f"{k}=?" for k in fields]
    x(f"UPDATE posts SET {', '.join(cols)} WHERE id=?", list(fields.values()) + [post_id])
