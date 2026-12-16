"""Database connection and setup.

Every connection goes through connect(), which switches on foreign keys.
SQLite leaves them off by default, and without them deletes don't cascade.
"""
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"
STARTER_TAGS_PATH = Path(__file__).resolve().parent / "starter_tags.csv"
STARTER_CATEGORIES_PATH = Path(__file__).resolve().parent / "starter_categories.csv"
# The starter tags as they were in 0.6.0, for the upgrades that load them. Never edit it.
UPGRADE_STARTER_TAGS_PATH = Path(__file__).resolve().parent / "starter_tags_for_upgrades.json"
SCHEMA_VERSION = 13
MIN_SQLITE = (3, 43, 0)


def _v2_to_v3(conn):
    # Editing a journal entry no longer moves the series' progress.
    conn.execute("DROP TRIGGER journal_progress_after_update")


def _v3_to_v4(conn):
    # A work can have several publishers: move each work's one publisher into the new tables.
    conn.execute("""CREATE TABLE publisher (
                        id    INTEGER PRIMARY KEY,
                        name  TEXT NOT NULL UNIQUE COLLATE NOCASE
                    ) STRICT""")
    conn.execute("""CREATE TABLE work_publisher (
                        work_id      INTEGER NOT NULL REFERENCES work(id) ON DELETE CASCADE,
                        publisher_id INTEGER NOT NULL REFERENCES publisher(id) ON DELETE CASCADE,
                        position     INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (work_id, publisher_id)
                    ) STRICT""")
    conn.execute("""INSERT OR IGNORE INTO publisher(name)
                    SELECT trim(publisher) FROM work WHERE trim(coalesce(publisher, '')) <> '' ORDER BY id""")
    conn.execute("""INSERT INTO work_publisher(work_id, publisher_id, position)
                    SELECT w.id, p.id, 0 FROM work w JOIN publisher p ON p.name = trim(w.publisher)""")
    conn.execute("ALTER TABLE work DROP COLUMN publisher")


def _v4_to_v5(conn):
    # Tags get editable categories instead of a fixed category word, and the starter tags arrive.
    conn.execute("""CREATE TABLE tag_category (
                        id             INTEGER PRIMARY KEY,
                        name           TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        color          TEXT NOT NULL DEFAULT '#808080'
                                       CHECK (length(color) = 7 AND color GLOB '#[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
                        description_md TEXT,
                        position       INTEGER NOT NULL DEFAULT 0
                    ) STRICT""")
    conn.execute("ALTER TABLE tag ADD COLUMN category_id INTEGER REFERENCES tag_category(id) ON DELETE SET NULL")
    load_upgrade_starter_tags(conn)
    # The old fixed word 'genre' becomes the Genre category; the other old words had no meaning in the app.
    conn.execute("""UPDATE tag SET category_id = (SELECT id FROM tag_category WHERE name = 'Genre')
                    WHERE category = 'genre' AND category_id IS NULL""")
    conn.execute("ALTER TABLE tag DROP COLUMN category")


def _v5_to_v6(conn):
    # A parent tag's CW no longer passes to the tags inside it: only a tag's own CW counts.
    conn.execute("DROP VIEW image_cw")
    conn.execute("DROP VIEW work_cw")
    conn.execute("""CREATE VIEW image_cw AS
                    SELECT it.image_id, MAX(cs.blur) AS blur, MAX(cs.badge) AS badge,
                           group_concat(DISTINCT t.name) AS cw_tags
                    FROM image_tag it
                    JOIN cw_setting cs ON cs.tag_id = it.tag_id
                    JOIN tag t         ON t.id = it.tag_id
                    GROUP BY it.image_id""")
    conn.execute("""CREATE VIEW work_cw AS
                    SELECT wt.work_id, MAX(cs.blur) AS blur, MAX(cs.badge) AS badge,
                           group_concat(DISTINCT t.name) AS cw_tags
                    FROM work_tag wt
                    JOIN cw_setting cs ON cs.tag_id = wt.tag_id
                    JOIN tag t         ON t.id = wt.tag_id
                    GROUP BY wt.work_id""")


def _v6_to_v7(conn):
    # Each work's tag remembers the alias it was added by, so 'M/M' shows as "M/M (Boys' Love)".
    conn.execute("""ALTER TABLE work_tag ADD COLUMN
                    alias TEXT COLLATE NOCASE REFERENCES tag_alias(alias) ON DELETE SET NULL ON UPDATE CASCADE""")
    conn.execute("CREATE INDEX work_tag_alias ON work_tag(alias)")
    for when, event in (("ins", "INSERT"), ("upd", "UPDATE OF alias, tag_id")):
        conn.execute(f"""CREATE TRIGGER work_tag_alias_matches_{when}
                         BEFORE {event} ON work_tag
                         WHEN NEW.alias IS NOT NULL
                          AND NOT EXISTS (SELECT 1 FROM tag_alias WHERE alias = NEW.alias AND tag_id = NEW.tag_id)
                         BEGIN
                             SELECT RAISE(ABORT, 'that alias belongs to a different tag');
                         END""")
    conn.execute("""CREATE TRIGGER tag_alias_moved
                    AFTER UPDATE OF tag_id ON tag_alias
                    BEGIN
                        UPDATE work_tag SET alias = NULL WHERE alias = NEW.alias AND tag_id <> NEW.tag_id;
                    END""")
    # New starter category: the language a work was first published in.
    load_upgrade_starter_tags(conn, only={"Original Language"})


def _v7_to_v8(conn):
    # Each alias can show on works ("Yaoi (Boys' Love)") or not (just "Boys' Love"). All start shown, as before.
    conn.execute("""ALTER TABLE tag_alias ADD COLUMN
                    show_on_works INTEGER NOT NULL DEFAULT 1 CHECK (show_on_works IN (0,1))""")
    # Two default CWs get capitals like every other tag, unless they've been renamed since.
    for old, new in (("Explicit sex", "Explicit Sex"), ("Sexual assault", "Sexual Assault")):
        conn.execute("UPDATE tag SET name = ? WHERE name = ? COLLATE BINARY", (new, old))


def _v8_to_v9(conn):
    # Status-change entries become the status history: deleting one undoes the change, moving its date moves it.
    # A change whose entry was deleted under the old rules gets its entry back, so it can be seen and deleted.
    conn.execute("""INSERT INTO journal_entry(work_id, kind, posted_at, status_event_id, status_to)
                    SELECT se.work_id, 'status', se.changed_at, se.id, se.status_code FROM status_event se
                    WHERE NOT EXISTS (SELECT 1 FROM journal_entry WHERE status_event_id = se.id)
                    ORDER BY se.changed_at, se.id""")
    # Where an entry's date was edited, the history follows the date shown in the journal.
    conn.execute("""UPDATE status_event SET changed_at = (SELECT posted_at FROM journal_entry WHERE status_event_id = status_event.id)
                    WHERE changed_at <> (SELECT posted_at FROM journal_entry WHERE status_event_id = status_event.id)""")
    from_previous = """UPDATE journal_entry SET status_from = (
                           SELECT p.status_to FROM journal_entry p
                           WHERE p.work_id = journal_entry.work_id AND p.kind = 'status'
                             AND (p.posted_at, p.id) < (journal_entry.posted_at, journal_entry.id)
                           ORDER BY p.posted_at DESC, p.id DESC LIMIT 1)
                       WHERE {where}"""
    conn.execute(from_previous.format(where="kind = 'status'"))
    conn.execute(f"""CREATE TRIGGER journal_status_deleted
                     AFTER DELETE ON journal_entry
                     WHEN OLD.kind = 'status'
                     BEGIN
                         DELETE FROM status_event WHERE id = OLD.status_event_id;
                         {from_previous.format(where="work_id = OLD.work_id AND kind = 'status'")};
                     END""")
    conn.execute(f"""CREATE TRIGGER journal_status_moved
                     AFTER UPDATE OF posted_at ON journal_entry
                     WHEN NEW.kind = 'status' AND NEW.posted_at IS NOT OLD.posted_at
                     BEGIN
                         UPDATE status_event SET changed_at = NEW.posted_at WHERE id = NEW.status_event_id;
                         {from_previous.format(where="work_id = NEW.work_id AND kind = 'status'")};
                     END""")


def _v9_to_v10(conn):
    # The CW link: a CW tag can pass its CW to every tag inside it, worked out when needed, never copied.
    # Tags marked by the old "Apply CW to all its children" keep their own CW.
    conn.execute("""ALTER TABLE cw_setting ADD COLUMN
                    link_children INTEGER NOT NULL DEFAULT 0 CHECK (link_children IN (0,1))""")
    conn.execute("""CREATE VIEW tag_cw AS
                    WITH RECURSIVE linked(tag_id, source_id, depth) AS (
                        SELECT t.id, cs.tag_id, 1 FROM cw_setting cs JOIN tag t ON t.parent_id = cs.tag_id
                        WHERE cs.link_children = 1
                        UNION
                        SELECT t.id, l.source_id, l.depth + 1 FROM linked l JOIN tag t ON t.parent_id = l.tag_id
                        WHERE l.depth < 50
                    ),
                    nearest AS (SELECT tag_id, source_id, MIN(depth) AS depth FROM linked GROUP BY tag_id)
                    SELECT t.id AS tag_id,
                           coalesce(own.blur,  src.blur)  AS blur,
                           coalesce(own.badge, src.badge) AS badge,
                           CASE WHEN own.tag_id IS NULL THEN n.source_id END AS linked_from
                    FROM tag t
                    LEFT JOIN cw_setting own ON own.tag_id = t.id
                    LEFT JOIN nearest n      ON n.tag_id = t.id
                    LEFT JOIN cw_setting src ON src.tag_id = n.source_id
                    WHERE own.tag_id IS NOT NULL OR n.tag_id IS NOT NULL""")
    conn.execute("DROP VIEW image_cw")
    conn.execute("DROP VIEW work_cw")
    conn.execute("""CREATE VIEW image_cw AS
                    SELECT it.image_id, MAX(cw.blur) AS blur, MAX(cw.badge) AS badge,
                           group_concat(DISTINCT t.name) AS cw_tags
                    FROM image_tag it
                    JOIN tag_cw cw ON cw.tag_id = it.tag_id
                    JOIN tag t     ON t.id = it.tag_id
                    GROUP BY it.image_id""")
    conn.execute("""CREATE VIEW work_cw AS
                    SELECT wt.work_id, MAX(cw.blur) AS blur, MAX(cw.badge) AS badge,
                           group_concat(DISTINCT t.name) AS cw_tags
                    FROM work_tag wt
                    JOIN tag_cw cw ON cw.tag_id = wt.tag_id
                    JOIN tag t     ON t.id = wt.tag_id
                    GROUP BY wt.work_id""")


def _v10_to_v11(conn):
    # The library's order follows reading activity: journal entries and progress changes, not every edit.
    # Existing works start with no progress date, since there's no record of when it last changed.
    conn.execute("ALTER TABLE work ADD COLUMN progress_changed_at TEXT")
    conn.execute("""CREATE TRIGGER work_progress_changed
                    AFTER UPDATE OF progress_current ON work
                    WHEN NEW.progress_current IS NOT OLD.progress_current
                    BEGIN
                        UPDATE work SET progress_changed_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id = NEW.id;
                    END""")


def _v11_to_v12(conn):
    # Images get a caption, a spoiler switch and a blur override; they inherit their work's CWs.
    # Captions belonged to a highlight before and were never used, so that column goes.
    conn.execute("ALTER TABLE image ADD COLUMN caption_md TEXT")
    conn.execute("ALTER TABLE image ADD COLUMN spoiler INTEGER NOT NULL DEFAULT 0 CHECK (spoiler IN (0,1))")
    conn.execute("ALTER TABLE image ADD COLUMN blur_override INTEGER NOT NULL DEFAULT 0 CHECK (blur_override IN (0,1))")
    conn.execute("ALTER TABLE work_gallery DROP COLUMN caption_md")
    # A highlight whose image is no longer in that work's journal goes.
    conn.execute("""DELETE FROM work_gallery WHERE NOT EXISTS (
                        SELECT 1 FROM journal_entry_image ji JOIN journal_entry e ON e.id = ji.entry_id
                        WHERE ji.image_id = work_gallery.image_id AND e.work_id = work_gallery.work_id)""")
    conn.execute("""CREATE TRIGGER journal_image_removed
                    AFTER DELETE ON journal_entry_image
                    BEGIN
                        DELETE FROM work_gallery
                        WHERE image_id = OLD.image_id
                          AND work_id = (SELECT work_id FROM journal_entry WHERE id = OLD.entry_id)
                          AND NOT EXISTS (SELECT 1 FROM journal_entry_image ji JOIN journal_entry e ON e.id = ji.entry_id
                                          WHERE ji.image_id = OLD.image_id AND e.work_id = work_gallery.work_id);
                    END""")
    conn.execute("""CREATE TRIGGER journal_entry_highlights_deleted
                    BEFORE DELETE ON journal_entry
                    BEGIN
                        DELETE FROM work_gallery
                        WHERE work_id = OLD.work_id
                          AND image_id IN (SELECT image_id FROM journal_entry_image WHERE entry_id = OLD.id)
                          AND NOT EXISTS (SELECT 1 FROM journal_entry_image ji JOIN journal_entry e ON e.id = ji.entry_id
                                          WHERE ji.image_id = work_gallery.image_id AND e.work_id = OLD.work_id
                                            AND e.id <> OLD.id);
                    END""")
    conn.execute("DROP VIEW image_cw")
    conn.execute("""CREATE VIEW image_cw AS
                    WITH cws(image_id, blur, badge, name) AS (
                        SELECT it.image_id, cw.blur, cw.badge, t.name
                        FROM image_tag it
                        JOIN tag_cw cw ON cw.tag_id = it.tag_id
                        JOIN tag t     ON t.id = it.tag_id
                        UNION ALL
                        SELECT ji.image_id, CASE WHEN i.blur_override = 1 THEN 0 ELSE cw.blur END, cw.badge, t.name
                        FROM journal_entry_image ji
                        JOIN image i         ON i.id = ji.image_id
                        JOIN journal_entry e ON e.id = ji.entry_id
                        JOIN work_tag wt     ON wt.work_id = e.work_id
                        JOIN tag_cw cw       ON cw.tag_id = wt.tag_id
                        JOIN tag t           ON t.id = wt.tag_id
                    )
                    SELECT image_id,
                           MAX(blur)  AS blur,
                           MAX(badge) AS badge,
                           group_concat(DISTINCT name) AS cw_tags
                    FROM cws
                    GROUP BY image_id""")


def _v12_to_v13(conn):
    # Images are blurred by their own CW tags only; their work's CWs count only while safe mode is on.
    conn.execute("DROP VIEW image_cw")
    conn.execute("""CREATE VIEW image_cw AS
                    WITH cws(image_id, blur, badge, name) AS (
                        SELECT it.image_id, cw.blur, cw.badge, t.name
                        FROM image_tag it
                        JOIN tag_cw cw ON cw.tag_id = it.tag_id
                        JOIN tag t     ON t.id = it.tag_id
                        UNION ALL
                        SELECT ji.image_id, CASE WHEN i.blur_override = 1 THEN 0 ELSE cw.blur END, cw.badge, t.name
                        FROM journal_entry_image ji
                        JOIN image i         ON i.id = ji.image_id
                        JOIN journal_entry e ON e.id = ji.entry_id
                        JOIN work_tag wt     ON wt.work_id = e.work_id
                        JOIN tag_cw cw       ON cw.tag_id = wt.tag_id
                        JOIN tag t           ON t.id = wt.tag_id
                        WHERE EXISTS (SELECT 1 FROM app_setting WHERE key = 'safe_mode' AND value = '1')
                    )
                    SELECT image_id,
                           MAX(blur)  AS blur,
                           MAX(badge) AS badge,
                           group_concat(DISTINCT name) AS cw_tags
                    FROM cws
                    GROUP BY image_id""")


# General is the base every journal gets; the others are add-ons, each bringing its own tags.
STARTER_PACKS = ("General", "18+ Romance", "BL", "GL")
TAG_COLUMNS = ["Pack", "Category", "Tag", "Parent", "CW", "Aliases", "Aliases not shown on works", "Description", "Sources"]


def split_names(cell):
    """A spreadsheet cell holding several names, separated by semicolons."""
    return [n.strip() for n in (cell or "").split(";") if n.strip()]


def read_starter_files(tags_path=STARTER_TAGS_PATH, categories_path=STARTER_CATEGORIES_PATH, packs=None):
    """The starter categories and tags from the two spreadsheet files, for the packs named (all if None).

    Saved as UTF-8 with a marker at the start, so Excel shows accented letters. A tag listed in
    several packs is one tag with every pack's aliases."""
    with open(categories_path, encoding="utf-8-sig", newline="") as f:
        categories = [{"name": r["Category"].strip(), "color": r["Color"].strip().lower(), "description": r["Description"].strip()}
                      for r in csv.DictReader(f) if r["Category"].strip()]
    tags = []
    with open(tags_path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if not r["Tag"].strip() or (packs is not None and r["Pack"].strip() not in packs):
                continue
            tags.append({"name": r["Tag"].strip(), "category": r["Category"].strip(), "parent": r["Parent"].strip() or None,
                         "cw": r["CW"].strip().lower() == "yes",
                         "aliases": [(a, True) for a in split_names(r["Aliases"])]
                                    + [(a, False) for a in split_names(r["Aliases not shown on works"])],
                         "description": r["Description"].strip() or None})
    return categories, tags


def load_starter_tags(conn, packs=None):
    """Add the starter tags from starter_tags.csv for a new journal: General plus the add-on packs named,
    or every pack if None."""
    add_starter_tags(conn, *read_starter_files(packs=None if packs is None else {"General", *packs}))


def load_upgrade_starter_tags(conn, only=None):
    """The starter tags as released in 0.6.0, for the version 5 and 7 upgrades (just the categories named in `only`).
    starter_tags_for_upgrades.json never changes, so those upgrades always do the same thing."""
    data = json.loads(UPGRADE_STARTER_TAGS_PATH.read_text(encoding="utf-8"))
    cats = [c for c in data["categories"] if only is None or c["name"] in only]
    parent_of = {child: t["name"] for c in cats for t in c["tags"] for child in t["children"]}
    add_starter_tags(conn, [{k: c[k] for k in ("name", "color", "description")} for c in cats],
                     [{"name": t["name"], "category": c["name"], "parent": parent_of.get(t["name"]), "cw": t["cw"],
                       "aliases": [(a, True) for a in t["aliases"]], "description": None}
                      for c in cats for t in c["tags"]])


def add_starter_tags(conn, categories, tags):
    """Add starter categories and tags. Anything that already exists by name is left as it is, except
    that an uncategorized tag gets its starter category, a starter CW is marked, and a missing description
    is filled in. A category is only added if a tag uses it. Aliases that would clash with an existing
    name, a parent that isn't there, and nesting that would loop, are skipped."""
    one = lambda sql, args: conn.execute(sql, args).fetchone()
    position = one("SELECT coalesce(max(position) + 1, 0) FROM tag_category", ())[0]
    used = {t["category"] for t in tags}
    for cat in categories:
        if cat["name"] in used and not one("SELECT 1 FROM tag_category WHERE name = ?", (cat["name"],)):
            conn.execute("INSERT INTO tag_category(name, color, description_md, position) VALUES (?,?,?,?)",
                         (cat["name"], cat["color"], cat["description"], position))
            position += 1
    for t in tags:
        if one("SELECT 1 FROM tag_alias WHERE alias = ?", (t["name"],)):
            continue
        cat = one("SELECT id FROM tag_category WHERE name = ?", (t["category"],))
        cat_id = cat[0] if cat else None
        conn.execute("INSERT OR IGNORE INTO tag(name, category_id) VALUES (?, ?)", (t["name"], cat_id))
        tag_id = one("SELECT id FROM tag WHERE name = ?", (t["name"],))[0]
        conn.execute("UPDATE tag SET category_id = ? WHERE id = ? AND category_id IS NULL", (cat_id, tag_id))
        if t["description"]:
            conn.execute("UPDATE tag SET description_md = ? WHERE id = ? AND description_md IS NULL", (t["description"], tag_id))
        if t["cw"]:
            conn.execute("INSERT OR IGNORE INTO cw_setting(tag_id) VALUES (?)", (tag_id,))
    # Aliases and nesting refer to other tags, so they go in once every tag exists.
    for t in tags:
        row = one("SELECT id FROM tag WHERE name = ?", (t["name"],))
        if row is None:
            continue
        for alias, shown in t["aliases"]:
            if not (one("SELECT 1 FROM tag WHERE name = ?", (alias,))
                    or one("SELECT 1 FROM tag_alias WHERE alias = ?", (alias,))):
                if shown:   # the upgrades before version 8 have no show_on_works column yet
                    conn.execute("INSERT INTO tag_alias(alias, tag_id) VALUES (?, ?)", (alias, row[0]))
                else:
                    conn.execute("INSERT INTO tag_alias(alias, tag_id, show_on_works) VALUES (?, ?, 0)", (alias, row[0]))
        parent = one("SELECT id FROM tag WHERE name = ?", (t["parent"],)) if t["parent"] else None
        current = one("SELECT parent_id FROM tag WHERE id = ?", (row[0],))[0]
        if parent and current is None and not one(
                "SELECT 1 FROM tag_ancestor WHERE tag_id = ? AND ancestor_id = ?", (parent[0], row[0])):
            conn.execute("UPDATE tag SET parent_id = ? WHERE id = ?", (parent[0], row[0]))


# Upgrade steps: MIGRATIONS[n](conn) takes a database from version n to n + 1.
# All steps run in one transaction, so they must use conn.execute(), never
# conn.executescript(), which commits part-way through.
# old_schemas/ keeps each earlier schema.sql so tests can upgrade a real old database.
MIGRATIONS = {2: _v2_to_v3, 3: _v3_to_v4, 4: _v4_to_v5, 5: _v5_to_v6, 6: _v6_to_v7, 7: _v7_to_v8, 8: _v8_to_v9, 9: _v9_to_v10,
              10: _v10_to_v11, 11: _v11_to_v12, 12: _v12_to_v13}


class SetupError(RuntimeError):
    """A problem the person running the app has to fix (shown as a plain message)."""


def check_sqlite():
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        raise SetupError(
            f"This Python comes with SQLite {sqlite3.sqlite_version}, but the journal needs "
            f"{'.'.join(map(str, MIN_SQLITE))} or newer. Install Python 3.13 or newer from python.org."
        )


def connect(db_path):
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        conn.close()
        raise SetupError("SQLite refused to enable foreign keys; the journal can't run safely.")
    return conn


def init_db(db_path):
    """Create the database on first run, upgrade an older one, refuse anything unexpected."""
    check_sqlite()
    conn = connect(db_path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            tables = conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
            if tables:
                raise SetupError(f"{db_path} already contains data that isn't a reading journal.")
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            load_starter_tags(conn)
        elif version > SCHEMA_VERSION:
            raise SetupError(
                f"{db_path} was last used by a newer version of the journal (database version {version}; "
                f"this app supports up to {SCHEMA_VERSION}). Install the newer version to open it."
            )
        elif version < SCHEMA_VERSION:
            migrate(conn, db_path, version)
        # Write-ahead logging lets the phone and the PC use the journal at the same time.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.commit()
    finally:
        conn.close()


def migrate(conn, db_path, version):
    """Back up, then run every upgrade step from `version` in one transaction."""
    missing = [n for n in range(version, SCHEMA_VERSION) if n not in MIGRATIONS]
    if missing:
        raise SetupError(
            f"{db_path} is database version {version}, and this app has no upgrade from version "
            f"{missing[0]}. Nothing was changed."
        )
    backup = backup_db(conn, db_path, version)
    conn.isolation_level = None   # BEGIN and COMMIT are issued by hand below
    # Steps that rebuild a table need foreign keys off (it can't change inside a
    # transaction); every link is checked before committing instead.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for n in range(version, SCHEMA_VERSION):
            MIGRATIONS[n](conn)
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(f"it left {len(broken)} broken links between records")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except Exception as e:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise SetupError(
            f"Upgrading {db_path} failed, so nothing was changed: {e}. "
            f"A copy from before the upgrade is at {backup}."
        ) from e
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.isolation_level = ""


def backup_db(conn, db_path, version):
    """Copy the database into backups/ next to it and check the copy before returning its path."""
    folder = Path(db_path).parent / "backups"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")   # no colons: Windows forbids them in names
    dest_path = folder / f"journal-v{version}-{stamp}.db"
    try:
        folder.mkdir(exist_ok=True)
        dest = connect(dest_path)
        try:
            conn.backup(dest)
            ok = (dest.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                  and dest.execute("PRAGMA user_version").fetchone()[0] == version)
        finally:
            dest.close()
    except (sqlite3.Error, OSError) as e:
        raise SetupError(f"Couldn't back up {db_path} before upgrading ({e}), so it wasn't upgraded.") from e
    if not ok:
        raise SetupError(f"The backup of {db_path} didn't check out, so it wasn't upgraded.")
    return dest_path
