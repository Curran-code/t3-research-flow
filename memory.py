"""Append-only, per-project research notes. The caller owns the SQLite transaction."""

import hashlib
import json
import re
import sqlite3


_META = 'm.id, m."key", m.version, m.section, m.title, m.summary, m.source, m.evidence, m.created'
_FIELDS = ("section", "title", "summary", "detail", "source", "evidence", "key")


def _has_index(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='rf_notes_fts'").fetchone() is not None


def schema(db):
    """Use built-in FTS5 trigrams when available, including for unsegmented Chinese."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS rf_notes(
            id INTEGER PRIMARY KEY, identity TEXT NOT NULL, version INTEGER NOT NULL,
            digest TEXT NOT NULL, "key" TEXT,
            section TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
            detail TEXT NOT NULL, source TEXT NOT NULL, evidence TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE(identity, version)
        )""")
    db.execute("CREATE INDEX IF NOT EXISTS rf_notes_section ON rf_notes(section, id)")
    if _has_index(db):
        return
    fields = ", ".join(_FIELDS)
    try:
        db.execute(f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS rf_notes_fts USING fts5(
                {fields}, content='rf_notes', content_rowid='id', tokenize='trigram'
            )""")
    except sqlite3.OperationalError as exc:
        if 'no such module' in str(exc) or 'no such tokenizer' in str(exc):
            return
        raise
    values = ", ".join("new." + f for f in _FIELDS)
    db.execute(f"""
        CREATE TRIGGER IF NOT EXISTS rf_notes_index AFTER INSERT ON rf_notes BEGIN
          INSERT INTO rf_notes_fts(rowid, {fields}) VALUES(new.id, {values});
        END""")
    if db.execute("SELECT 1 FROM rf_notes LIMIT 1").fetchone():
        db.execute("INSERT INTO rf_notes_fts(rf_notes_fts) VALUES('rebuild')")


def _text(name, value, required=True):
    if not isinstance(value, str) or '\x00' in value or (required and not value.strip()):
        raise ValueError(f"Invalid research note {name}")
    return value


def write(db, section, title, summary, detail, *, source, evidence='', key=None):
    """Append a revision only on change. Without a key, identical notes share a record."""
    for name, value in (("section", section), ("title", title), ("summary", summary),
                        ("source", source), ("detail", detail), ("evidence", evidence)):
        _text(name, value, name not in ("detail", "evidence"))
    if key is not None:
        _text("key", key)
    data = dict(section=section, title=title, summary=summary, detail=detail,
                source=source, evidence=evidence, key=key)
    digest = hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()
    data.update(digest=digest, identity="k:" + key if key else "d:" + digest)
    # The check and version allocation are one write statement, including in autocommit mode.
    cur = db.execute("""
        INSERT INTO rf_notes(identity, version, digest, "key", section, title, summary,
                             detail, source, evidence)
        SELECT :identity, 1 + coalesce((SELECT max(version) FROM rf_notes
                                         WHERE identity=:identity), 0),
               :digest, :key, :section, :title, :summary, :detail, :source, :evidence
        WHERE :digest IS NOT (SELECT digest FROM rf_notes WHERE identity=:identity
                              ORDER BY version DESC LIMIT 1)
        """, data)
    inserted = cur.rowcount == 1
    if inserted:
        row = db.execute(f"SELECT {_META} FROM rf_notes m WHERE id=?", (cur.lastrowid,)).fetchone()
    else:
        row = db.execute(f"""SELECT {_META} FROM rf_notes m WHERE identity=:identity
                             AND digest=:digest ORDER BY version DESC LIMIT 1""", data).fetchone()
    return dict(row, inserted=inserted)


def _size(value):
    return len(json.dumps(value, ensure_ascii=False))


def _compact(row, space):
    """Keep source and record identity intact. Trim only what exceeds the JSON budget."""
    item = dict(row)
    size = _size(item)
    if size <= space:
        return item, False
    for field in ("evidence", "summary", "title"):
        original = item[field]
        if len(original) < 2:
            continue
        low, high = 0, len(original) - 1
        while low < high:
            mid = (low + high + 1) // 2
            item[field] = original[:mid] + "…"
            if _size(item) <= space:
                low = mid
            else:
                high = mid - 1
        item[field] = original[:low] + "…"
        if _size(item) <= space:
            return item, True
    return None, True


def search(db, query='', sections=None, limit=8, budget=2600, history=False):
    """Literal AND search. Results are bounded in JSON characters and never include detail."""
    out = {"items": [], "truncated": False}
    if type(limit) is not int or limit < 1 or type(budget) is not int or budget < _size(out):
        raise ValueError("Expected a positive limit and a JSON character budget of at least 33")
    _text("query", query, False)
    if sections is not None and not isinstance(sections, (list, tuple)):
        raise ValueError("sections must be a list")
    params, where = [], []
    if not history:
        where.append("""NOT EXISTS (SELECT 1 FROM rf_notes n
                        WHERE n.identity=m.identity AND n.version>m.version)""")
    if sections:
        params.extend(_text("section", s) for s in sections)
        where.append("m.section IN (" + ",".join("?" for _ in sections) + ")")
    terms = list(dict.fromkeys(t for t in re.split(r'[\s,，、]+', query) if t))
    indexed = [t for t in terms if len(t) >= 3] if terms and _has_index(db) else []
    join, order = "", "m.id DESC"
    if indexed:
        join = "JOIN rf_notes_fts ON rf_notes_fts.rowid=m.id"
        params.append(" AND ".join('"' + t.replace('"', '""') + '"' for t in indexed))
        where.append("rf_notes_fts MATCH ?")
        order = "bm25(rf_notes_fts, 3, 5, 4, 1, 2, 1, 3), m.id DESC"
    elif not terms and not history:
        # Surface one current note from each requested topic before its older siblings.
        order = "row_number() OVER (PARTITION BY m.section ORDER BY m.id DESC), m.id DESC"
    # 1–2 character tokens cannot match the trigram index. Treat SQL and FTS syntax literally.
    for term in terms:
        if term not in indexed:
            where.append("(" + " OR ".join(
                f"instr(lower(m.{field}), lower(?))" for field in _FIELDS) + ")")
            params.extend([term] * len(_FIELDS))
    conditions = " AND ".join(where) or "1"
    rows = db.execute(f"""SELECT {_META} FROM rf_notes m {join}
                         WHERE {conditions} ORDER BY {order} LIMIT ?""", params + [limit + 1]).fetchall()
    if len(rows) > limit:
        out["truncated"] = True
        rows.pop()
    remaining = budget - _size(out)
    # When a large first summary would crowd out other requested topics, share the budget.
    sizes = [_size(dict(row)) for row in rows]
    needed = sum(sizes) + 2 * (len(rows) - 1)
    for i, row in enumerate(rows):
        if i:
            remaining -= 2
        space = remaining
        if needed > remaining:
            space = min(remaining, max(320, (remaining + 2) // (len(rows) - i) - 2))
        item, trimmed = _compact(row, space)
        if not item and space < remaining:
            item, trimmed = _compact(row, remaining)
        out["truncated"] |= trimmed
        if not item:
            break
        out["items"].append(item)
        remaining -= _size(item)
        needed -= sizes[i] + 2
    return out


def get(db, id, offset=0, limit=4000):
    """Read a single historical record by stable ID. Offsets count Unicode characters."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
        raise ValueError("Expected nonnegative offset and positive limit")
    row = db.execute(f"""
        SELECT {_META}, substr(m.detail, ?, ?) AS detail, length(m.detail) AS total
        FROM rf_notes m WHERE m.id=?""", (offset + 1, limit, id)).fetchone()
    if not row:
        raise ValueError("No such research note")
    end = offset + len(row["detail"])
    return dict(row, offset=offset, next_offset=end if end < row["total"] else None)
