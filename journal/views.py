"""Pages and form handlers."""
import difflib
import math
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template,
                   request, send_from_directory, url_for)

from .db import connect
from .images import ImageError, store_image
from .text import now_utc, parse_utc, render_markdown

bp = Blueprint("journal", __name__)

# How a pasted link is recognized as a source and turned into its ID.
SOURCE_PATTERNS = {
    "anilist": [r"anilist\.co/(?:manga|anime)/(\d+)"],
    "mangaupdates": [r"mangaupdates\.com/series/([0-9a-z]+)", r"mangaupdates\.com/series\.html\?id=(\d+)"],
    "ao3": [r"archiveofourown\.org/works/(\d+)"],
}
PUB_STATUSES = [("", "Unknown"), ("ongoing", "Ongoing"), ("completed", "Completed"),
                ("hiatus", "On hiatus"), ("cancelled", "Canceled")]
MAX_TITLE = 300
# Creator roles the work form manages: stored role -> label shown. A creator added
# with neither role ticked gets the single role NO_ROLE and is shown with no label.
CREATOR_ROLES = {"author": "Writer", "artist": "Artist"}
NO_ROLE = "unspecified"


def db():
    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def lookups():
    c = db()
    return {
        "formats": c.execute("SELECT * FROM format ORDER BY sort_order").fetchall(),
        "units": c.execute("SELECT * FROM progress_unit").fetchall(),
        "statuses": c.execute("SELECT * FROM status ORDER BY sort_order").fetchall(),
        "sources": c.execute("SELECT * FROM source ORDER BY rowid").fetchall(),
        "pub_statuses": PUB_STATUSES,
    }


def get_work_or_404(work_id):
    row = db().execute(
        """SELECT w.*, f.label AS format_label, u.abbrev AS unit_abbrev, u.plural AS unit_plural,
                  i.file_path AS cover_path, cs.status_code, cs.changed_at AS status_changed_at,
                  s.label AS status_label
           FROM work w
           JOIN format f ON f.code = w.format_code
           JOIN progress_unit u ON u.code = w.length_unit
           LEFT JOIN image i ON i.id = w.cover_image_id
           JOIN work_current_status cs ON cs.work_id = w.id
           LEFT JOIN status s ON s.code = cs.status_code
           WHERE w.id = ?""",
        (work_id,),
    ).fetchone()
    if row is None:
        abort(404)
    return row


# ------------------------------------------------------------------ parsing helpers

def parse_number(raw, label, errors, minimum=0.0, allow_zero=True):
    """Return a float, None for blank, or add an error."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        errors.append(f"{label} must be a number.")
        return None
    if not math.isfinite(value) or value < minimum or (not allow_zero and value == 0):
        errors.append(f"{label} must be {'more than' if not allow_zero else 'at least'} {minimum:g}.")
        return None
    return value


def parse_rating(raw, errors):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        errors.append("Rating must be a number from 0.0 to 10.0.")
        return None
    if not value.is_finite() or value < 0 or value > 10 or value != value.quantize(Decimal("0.1")):
        errors.append("Rating must be from 0.0 to 10.0, with at most one decimal place.")
        return None
    return float(value)


def parse_source_links(links, sources, errors):
    """Work out which site each pasted link is from: {source code: ID}."""
    names = {s["code"]: s["name"] for s in sources}
    *others, last = names.values()
    found = {}
    for raw in links:
        match = next(((code, m.group(1)) for code, patterns in SOURCE_PATTERNS.items()
                      for p in patterns if (m := re.search(p, raw.lower()))), None)
        if match is None:
            errors.append(f"“{raw}” isn't a link to a work on {', '.join(others)} or {last}. "
                          "Paste the whole link from the work's page.")
        elif found.get(match[0], match[1]) != match[1]:
            errors.append(f"A work can only have one {names[match[0]]} link.")
        else:
            found[match[0]] = match[1]
    return found


def source_url(source, external_id):
    return source["url_template"].replace("{id}", external_id)


def distinct(values):
    """Non-blank values with repeats dropped (regardless of capitals), in order."""
    seen, out = set(), []
    for value in values:
        value = value.strip()[:MAX_TITLE]
        if value and value.lower() not in seen:
            seen.add(value.lower())
            out.append(value)
    return out


PARTIAL_DATE = re.compile(r"(\d{4})(?:-(0[1-9]|1[0-2]))?")


def split_partial_date(value):
    """'2019-04' -> year, month and no leftover. Anything else is kept whole as a leftover."""
    m = PARTIAL_DATE.fullmatch(value or "")
    if m:
        return {"year": m.group(1), "month": m.group(2) or "", "legacy": ""}
    return {"year": "", "month": "", "legacy": value or ""}


def read_partial_date(form, prefix, label, errors):
    """Combine the year box and month list into '2019' or '2019-04'.

    With no year, a leftover value saved before the pickers existed is kept as it was.
    """
    year, month = form[f"{prefix}_year"], form[f"{prefix}_month"]
    if not year:
        if month:
            errors.append(f"{label}: add a year to go with the month.")
        return form[f"{prefix}_legacy"] or None
    if not re.fullmatch(r"[12]\d{3}", year):
        errors.append(f"{label}: the year must be four digits, like 2019.")
        return None
    if month and not re.fullmatch(r"0[1-9]|1[0-2]", month):
        month = ""
    return f"{year}-{month}" if month else year


def merge_creators(rows):
    """One entry per person (names match regardless of capitals), combining the roles of repeated rows."""
    people = {}
    for r in rows:
        if r["name"]:
            p = people.setdefault(r["name"].lower(), {"name": r["name"], **{k: False for k in CREATOR_ROLES}})
            for k in CREATOR_ROLES:
                p[k] = p[k] or r[k]
    return list(people.values())


def work_creators(work_id):
    """The work's creators as the form shows them: writers first, then artists, then the rest."""
    rows = [{"name": r["name"], **{k: r["role"] == k for k in CREATOR_ROLES}} for r in db().execute(
        f"""SELECT c.name, wc.role FROM work_creator wc JOIN creator c ON c.id = wc.creator_id
            WHERE wc.work_id = ? AND wc.role IN ({",".join("?" * (len(CREATOR_ROLES) + 1))})""",
        (work_id, *CREATOR_ROLES, NO_ROLE))]
    return sorted(merge_creators(rows), key=lambda p: ([not p[k] for k in CREATOR_ROLES], p["name"].lower()))


# ------------------------------------------------------------------ library

@bp.get("/")
def library():
    c = db()
    status = request.args.get("status") or None
    valid = {r["code"] for r in c.execute("SELECT code FROM status")}
    if status not in valid:
        status = None
    # Filter by a tag (with its sub-tags), or by one alias: only works added by that alias.
    tag, alias, tagged, args, keep = None, None, "1", (), {}
    found = find_alias(clean_tag_name(request.args.get("alias"))) if request.args.get("alias") else None
    if found:
        alias = found["alias"]
        tag = c.execute(f"{TAG_SELECT} WHERE t.id = ?", (found["tag_id"],)).fetchone()
        tagged, args, keep = "w.id IN (SELECT work_id FROM work_tag WHERE alias = ?)", (alias,), {"alias": alias}
    elif request.args.get("tag", "").isdigit():
        tag = c.execute(f"{TAG_SELECT} WHERE t.id = ?", (int(request.args["tag"]),)).fetchone()
        if tag:
            tagged, args, keep = TAGGED_OR_INSIDE, (tag["id"],), {"tag": tag["id"]}
    has_inside = bool(tag and not alias and c.execute("SELECT 1 FROM tag WHERE parent_id = ?", (tag["id"],)).fetchone())
    works = c.execute(
        """SELECT w.id, w.title, f.label AS format_label, i.file_path AS cover_path,
                  cs.status_code, s.label AS status_label, w.progress_current, w.length_total,
                  u.abbrev AS unit_abbrev,
                  -- Reading activity: the newest journal entry (status changes included) or progress
                  -- change, or adding the work. Other edits don't count.
                  max(w.created_at, coalesce(w.progress_changed_at, ''),
                      coalesce((SELECT max(posted_at) FROM journal_entry WHERE work_id = w.id), '')) AS last_active
           FROM work w
           JOIN format f ON f.code = w.format_code
           JOIN progress_unit u ON u.code = w.length_unit
           LEFT JOIN image i ON i.id = w.cover_image_id
           JOIN work_current_status cs ON cs.work_id = w.id
           LEFT JOIN status s ON s.code = cs.status_code
           WHERE (? IS NULL OR cs.status_code = ?) AND {tagged}
           ORDER BY last_active DESC, w.id DESC""".replace("{tagged}", tagged),
        (status, status, *args),
    ).fetchall()
    # The status counts follow the tag filter, so they match what each tab shows.
    counts = {r["status_code"]: r["n"] for r in c.execute(
        f"""SELECT cs.status_code, COUNT(*) AS n FROM work_current_status cs JOIN work w ON w.id = cs.work_id
            WHERE {tagged} GROUP BY cs.status_code""", args)}
    total = c.execute(f"SELECT COUNT(*) FROM work w WHERE {tagged}", args).fetchone()[0]
    return render_template("library.html", works=works, status=status, counts=counts, total=total,
                           tag=tag, alias=alias, keep=keep, has_inside=has_inside, **lookups())


# ------------------------------------------------------------------ add / edit works

PUB_DATES = {"pub_start": "Started", "pub_end": "Ended"}


def empty_work_form():
    form = {"title": "", "format_code": "", "length_unit": "", "length_total": "", "pub_status": "",
            "description_md": "", "alt_titles": [], "publishers": [], "source_links": [], "creators": [],
            "status": "tbr"}
    for prefix in PUB_DATES:
        form.update({f"{prefix}_year": "", f"{prefix}_month": "", f"{prefix}_legacy": ""})
    return form


def work_form_from_db(work_id):
    c = db()
    w = c.execute("SELECT * FROM work WHERE id = ?", (work_id,)).fetchone()
    form = empty_work_form()
    for key in ("title", "format_code", "length_unit", "pub_status", "description_md"):
        form[key] = w[key] or ""
    for prefix in PUB_DATES:
        for part, value in split_partial_date(w[prefix]).items():
            form[f"{prefix}_{part}"] = value
    form["length_total"] = "" if w["length_total"] is None else f"{w['length_total']:g}"
    form["alt_titles"] = [r["title"] for r in c.execute(
        "SELECT title FROM work_alt_title WHERE work_id = ? ORDER BY id", (work_id,))]
    form["publishers"] = [r["name"] for r in work_publishers(work_id)]
    form["creators"] = work_creators(work_id)
    form["source_links"] = [source_url(r, r["external_id"]) for r in work_sources(work_id)]
    return form


def work_publishers(work_id):
    return db().execute(
        """SELECT p.name FROM work_publisher wp JOIN publisher p ON p.id = wp.publisher_id
           WHERE wp.work_id = ? ORDER BY wp.position, p.name""", (work_id,)).fetchall()


def work_sources(work_id):
    return db().execute(
        """SELECT s.name, s.url_template, x.external_id FROM work_source_id x
           JOIN source s ON s.code = x.source_code WHERE x.work_id = ? ORDER BY s.rowid""",
        (work_id,)).fetchall()


def read_work_form(is_new):
    f = request.form
    form = empty_work_form()
    for key in form:
        form[key] = (f.get(key) or "").strip()
    for key, field in (("alt_titles", "alt_title"), ("publishers", "publisher"), ("source_links", "source_link")):
        form[key] = [v.strip()[:MAX_TITLE] for v in f.getlist(field) if v.strip()]
    # Each creator row is a name plus role tick boxes whose value is the row's number.
    ticked = {k: set(f.getlist(f"creator_{k}")) for k in CREATOR_ROLES}
    form["creators"] = [row for i, name in enumerate(f.getlist("creator_name"))
                        if (row := {"name": name.strip()[:MAX_TITLE],
                                    **{k: str(i) in ticked[k] for k in CREATOR_ROLES}})["name"]]
    errors = []
    lk = lookups()
    formats = {r["code"]: r for r in lk["formats"]}
    units = {r["code"] for r in lk["units"]}

    if not form["title"]:
        errors.append("Title is required.")
    form["title"] = form["title"][:MAX_TITLE]
    if form["format_code"] not in formats:
        errors.append("Choose a format.")
    if form["length_unit"] not in units:
        if form["format_code"] in formats:
            form["length_unit"] = formats[form["format_code"]]["default_unit"]
        else:
            errors.append("Choose a progress unit.")
    total = parse_number(form["length_total"], "Total length", errors, allow_zero=False)
    if form["pub_status"] not in {code for code, _ in PUB_STATUSES}:
        form["pub_status"] = ""
    dates = {prefix: read_partial_date(form, prefix, label, errors) for prefix, label in PUB_DATES.items()}
    start, end = (split_partial_date(dates[p]) for p in PUB_DATES)
    if start["year"] and end["year"]:
        # Compare only as precisely as both are known: Started 2019-04, Ended 2019 is fine.
        n = min(len(dates["pub_start"]), len(dates["pub_end"]))
        if dates["pub_end"][:n] < dates["pub_start"][:n]:
            errors.append("Ended can't be before Started.")
    if is_new and form["status"] not in {r["code"] for r in lk["statuses"]}:
        errors.append("Choose a status.")
    sources = parse_source_links(form["source_links"], lk["sources"], errors)
    parsed = {"length_total": total, "sources": sources, **dates, "publishers": distinct(form["publishers"]),
              "alt_titles": [t for t in distinct(form["alt_titles"]) if t.lower() != form["title"].lower()],
              "creators": merge_creators(form["creators"])}
    return form, parsed, errors


def source_conflicts(sources, work_id):
    """Messages for source IDs that already belong to another work."""
    msgs = []
    for code, ext in sources.items():
        row = db().execute(
            """SELECT w.id, w.title, s.name FROM work_source_id x
               JOIN work w ON w.id = x.work_id JOIN source s ON s.code = x.source_code
               WHERE x.source_code = ? AND x.external_id = ? AND x.work_id IS NOT ?""",
            (code, ext, work_id),
        ).fetchone()
        if row:
            msgs.append((f"{row['name']} ID {ext} is already used by ", row["title"], row["id"]))
    return msgs


def save_related(c, work_id, parsed):
    c.execute("DELETE FROM work_alt_title WHERE work_id = ?", (work_id,))
    for t in parsed["alt_titles"]:
        c.execute("INSERT INTO work_alt_title(work_id, title) VALUES (?, ?)", (work_id, t))
    c.execute("DELETE FROM work_publisher WHERE work_id = ?", (work_id,))
    for pos, name in enumerate(parsed["publishers"]):
        c.execute("INSERT OR IGNORE INTO publisher(name) VALUES (?)", (name,))
        c.execute("""INSERT INTO work_publisher(work_id, publisher_id, position)
                     SELECT ?, id, ? FROM publisher WHERE name = ?""", (work_id, pos, name))
    # Roles the form doesn't manage (e.g. imported translators) are left alone.
    c.execute(f"DELETE FROM work_creator WHERE work_id = ? AND role IN ({','.join('?' * (len(CREATOR_ROLES) + 1))})",
              (work_id, *CREATOR_ROLES, NO_ROLE))
    for p in parsed["creators"]:
        c.execute("INSERT OR IGNORE INTO creator(name) VALUES (?)", (p["name"],))
        cid = c.execute("SELECT id FROM creator WHERE name = ?", (p["name"],)).fetchone()["id"]
        for role in [k for k in CREATOR_ROLES if p[k]] or [NO_ROLE]:
            c.execute("INSERT OR IGNORE INTO work_creator(work_id, creator_id, role) VALUES (?,?,?)",
                      (work_id, cid, role))
    c.execute("DELETE FROM work_source_id WHERE work_id = ?", (work_id,))
    for code, ext in parsed["sources"].items():
        c.execute("INSERT INTO work_source_id(work_id, source_code, external_id) VALUES (?,?,?)",
                  (work_id, code, ext))


def add_status_change(c, work_id, old, new, when=None):
    when = when or now_utc()
    ev = c.execute("INSERT INTO status_event(work_id, status_code, changed_at) VALUES (?,?,?)",
                   (work_id, new, when)).lastrowid
    c.execute("""INSERT INTO journal_entry(work_id, kind, posted_at, status_event_id, status_from, status_to)
                 VALUES (?, 'status', ?, ?, ?, ?)""", (work_id, when, ev, old, new))
    if new == "completed":
        # Finishing means all of it has been read; with no total there's nothing to fill in.
        c.execute("UPDATE work SET progress_current = length_total WHERE id = ? AND length_total IS NOT NULL",
                  (work_id,))


@bp.route("/works/new", methods=["GET", "POST"])
def work_new():
    if request.method == "GET":
        return render_template("work_form.html", form=empty_work_form(), work=None, errors=[],
                               conflicts=[], **lookups())
    form, parsed, errors = read_work_form(is_new=True)
    conflicts = source_conflicts(parsed["sources"], None)
    if errors or conflicts:
        return render_template("work_form.html", form=form, work=None, errors=errors,
                               conflicts=conflicts, **lookups()), 400
    c = db()
    try:
        with c:
            cover_id = store_image(c, current_app.config["DATA_DIR"], request.files.get("cover"))
            work_id = c.execute(
                """INSERT INTO work(title, format_code, description_md, cover_image_id,
                                    pub_start, pub_end, pub_status, length_unit, length_total)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (form["title"], form["format_code"], form["description_md"] or None, cover_id,
                 parsed["pub_start"], parsed["pub_end"],
                 form["pub_status"] or None, form["length_unit"], parsed["length_total"]),
            ).lastrowid
            save_related(c, work_id, parsed)
            add_status_change(c, work_id, None, form["status"])
    except ImageError as e:
        return render_template("work_form.html", form=form, work=None, errors=[str(e)],
                               conflicts=[], **lookups()), 400
    flash(f"Added {form['title']}.")
    return redirect(url_for(".work_page", work_id=work_id))


@bp.route("/works/<int:work_id>/edit", methods=["GET", "POST"])
def work_edit(work_id):
    work = get_work_or_404(work_id)
    if request.method == "GET":
        return render_template("work_form.html", form=work_form_from_db(work_id), work=work,
                               errors=[], conflicts=[], **lookups())
    form, parsed, errors = read_work_form(is_new=False)
    conflicts = source_conflicts(parsed["sources"], work_id)
    if errors or conflicts:
        return render_template("work_form.html", form=form, work=work, errors=errors,
                               conflicts=conflicts, **lookups()), 400
    c = db()
    unit_changed = form["length_unit"] != work["length_unit"]
    try:
        with c:
            cover_id = work["cover_image_id"]
            if request.form.get("remove_cover"):
                cover_id = None
            new_cover = store_image(c, current_app.config["DATA_DIR"], request.files.get("cover"))
            if new_cover:
                cover_id = new_cover
            c.execute(
                """UPDATE work SET title=?, format_code=?, description_md=?, cover_image_id=?,
                       pub_start=?, pub_end=?, pub_status=?, length_unit=?, length_total=?
                   WHERE id=?""",
                (form["title"], form["format_code"], form["description_md"] or None, cover_id,
                 parsed["pub_start"], parsed["pub_end"],
                 form["pub_status"] or None, form["length_unit"], parsed["length_total"], work_id),
            )
            if unit_changed:
                # Current progress was measured in the old unit, so it no longer means anything.
                c.execute("UPDATE work SET progress_current = NULL WHERE id = ?", (work_id,))
            save_related(c, work_id, parsed)
    except ImageError as e:
        return render_template("work_form.html", form=form, work=work, errors=[str(e)],
                               conflicts=[], **lookups()), 400
    if unit_changed:
        mismatched = db().execute(
            "SELECT COUNT(*) FROM journal_entry_progress WHERE work_id = ? AND progress_valid = 0",
            (work_id,)).fetchone()[0]
        msg = "Saved. The progress unit changed, so current progress was cleared; set it again below."
        if mismatched:
            msg += f" {mismatched} journal {'entry uses' if mismatched == 1 else 'entries use'} a different unit and won't count toward progress."
        flash(msg)
    else:
        flash("Saved.")
    return redirect(url_for(".work_page", work_id=work_id))


@bp.route("/works/<int:work_id>/delete", methods=["GET", "POST"])
def work_delete(work_id):
    work = get_work_or_404(work_id)
    if request.method == "GET":
        n = db().execute("SELECT COUNT(*) FROM journal_entry WHERE work_id = ?", (work_id,)).fetchone()[0]
        return render_template("work_delete.html", work=work, entry_count=n)
    with db() as c:
        c.execute("DELETE FROM work WHERE id = ?", (work_id,))
    flash(f"Deleted {work['title']}.")
    return redirect(url_for(".library"))


# ------------------------------------------------------------------ work page

def render_work(work_id, composer=None, errors=None, status=200):
    c = db()
    work = get_work_or_404(work_id)
    alt_titles = c.execute("SELECT title FROM work_alt_title WHERE work_id = ? ORDER BY id", (work_id,)).fetchall()
    creators = [{"name": p["name"], "roles": " and ".join(label for k, label in CREATOR_ROLES.items() if p[k])}
                for p in work_creators(work_id)]
    entries = c.execute(
        """SELECT je.*, p.progress_valid, u.abbrev AS entry_unit_abbrev, u.plural AS entry_unit_plural,
                  sf.label AS from_label, st.label AS to_label
           FROM journal_entry je
           JOIN journal_entry_progress p ON p.entry_id = je.id
           LEFT JOIN progress_unit u ON u.code = je.progress_unit
           LEFT JOIN status sf ON sf.code = je.status_from
           LEFT JOIN status st ON st.code = je.status_to
           WHERE je.work_id = ?
           ORDER BY je.posted_at, je.id""", (work_id,)).fetchall()
    images = {}
    for r in c.execute(
            """SELECT ji.entry_id, i.id, i.file_path, i.width, i.height, i.alt_text
               FROM journal_entry_image ji JOIN image i ON i.id = ji.image_id
               JOIN journal_entry je ON je.id = ji.entry_id
               WHERE je.work_id = ? ORDER BY ji.position, i.id""", (work_id,)):
        images.setdefault(r["entry_id"], []).append(r)
    completions = c.execute("SELECT completions FROM work_completion_count WHERE work_id = ?",
                            (work_id,)).fetchone()
    if composer is None:
        composer = {"body": "", "progress": "" if work["progress_current"] is None
                    else f"{work['progress_current']:g}", "posted_at": ""}
    return render_template("work.html", work=work, alt_titles=alt_titles, creators=creators,
                           publishers=work_publishers(work_id), work_sources=work_sources(work_id),
                           entries=entries, images=images, image_data=image_data(work_id),
                           highlights=highlight_order(work_id), work_cws=work_cws(work_id),
                           tags=work_tags(work_id), reasons=work_tag_reasons(work_id),
                           shown_as=work_tag_aliases(work_id), categories=categories(), cw_names=cw_tag_names(),
                           open_tag=request.args.get("open_tag", type=int),
                           completions=completions["completions"] if completions else 0,
                           composer=composer, errors=errors or [], **lookups()), status


@bp.get("/works/<int:work_id>")
def work_page(work_id):
    return render_work(work_id)


@bp.post("/works/<int:work_id>/status")
def work_status(work_id):
    work = get_work_or_404(work_id)
    new = request.form.get("status")
    if new not in {r["code"] for r in lookups()["statuses"]}:
        abort(400)
    old = work["status_code"]
    if new == old:
        flash(f"Status is already {work['status_label']}.")
        return redirect(url_for(".work_page", work_id=work_id))
    # Starting a reread, or putting a work back on the TBR pile with some progress, offers a fresh start.
    rereading = old == "completed" and new == "reading"
    offer_reset = rereading or (new == "tbr" and bool(work["progress_current"]))
    reset = request.form.get("reset")
    if offer_reset and reset not in ("yes", "no"):
        return render_template("confirm_reset.html", work=work, new=new, rereading=rereading)
    with db() as c:
        add_status_change(c, work_id, old, new)
        if reset == "yes" and offer_reset:
            c.execute("UPDATE work SET progress_current = 0 WHERE id = ?", (work_id,))
    return redirect(url_for(".work_page", work_id=work_id) + "#latest")


@bp.post("/works/<int:work_id>/progress")
def work_progress(work_id):
    get_work_or_404(work_id)
    errors = []
    value = parse_number(request.form.get("progress"), "Progress", errors)
    if errors:
        return render_work(work_id, errors=errors, status=400)
    with db() as c:
        c.execute("UPDATE work SET progress_current = ? WHERE id = ?", (value, work_id))
    flash("Progress updated.")
    return redirect(url_for(".work_page", work_id=work_id))


@bp.post("/works/<int:work_id>/review")
def work_review(work_id):
    get_work_or_404(work_id)
    errors = []
    rating = parse_rating(request.form.get("rating"), errors)
    if errors:
        return render_work(work_id, errors=errors, status=400)
    review = (request.form.get("review_md") or "").strip() or None
    with db() as c:
        c.execute("UPDATE work SET rating = ?, review_md = ? WHERE id = ?", (rating, review, work_id))
    flash("Review saved.")
    return redirect(url_for(".work_page", work_id=work_id))


@bp.post("/works/<int:work_id>/notes")
def work_notes(work_id):
    get_work_or_404(work_id)
    notes = (request.form.get("notes_md") or "").strip() or None
    with db() as c:
        c.execute("UPDATE work SET notes_md = ? WHERE id = ?", (notes, work_id))
    flash("Notes saved.")
    return redirect(url_for(".work_page", work_id=work_id))


# ------------------------------------------------------------------ journal entries

def place_images(c, entry_id, image_ids):
    """Give the entry exactly these images' positions, in this order, adding any it doesn't have yet.
    An image listed twice (the same file uploaded again) keeps its first place."""
    pos = 0
    for image_id in dict.fromkeys(i for i in image_ids if i):
        c.execute("""INSERT INTO journal_entry_image(entry_id, image_id, position) VALUES (?,?,?)
                     ON CONFLICT(entry_id, image_id) DO UPDATE SET position = excluded.position""",
                  (entry_id, image_id, pos))
        pos += 1


def store_uploads(c, uploads):
    return [store_image(c, current_app.config["DATA_DIR"], up) for up in uploads]


def read_posted_at(errors):
    raw = (request.form.get("posted_at") or "").strip()
    if not raw:
        return None
    value = parse_utc(raw)
    if value is None:
        errors.append("The date couldn't be read. Use the date picker, or the form 2026-10-17T14:03:00Z.")
    return value


@bp.post("/works/<int:work_id>/entries")
def entry_create(work_id):
    work = get_work_or_404(work_id)
    body = (request.form.get("body") or "").strip()
    composer = {"body": body, "progress": request.form.get("progress", ""),
                "posted_at": request.form.get("posted_at", "")}
    errors = []
    progress = parse_number(request.form.get("progress"), "Progress", errors)
    posted_at = read_posted_at(errors)
    uploads = [u for u in request.files.getlist("images") if u and u.filename]
    if not errors and not body and not uploads and progress is None:
        errors.append("Write something, add an image or record your progress.")
    if errors:
        return render_work(work_id, composer=composer, errors=errors, status=400)
    posted_at = posted_at or now_utc()
    # Logging progress on a TBR or Paused work means reading has started again. An entry dated
    # before the latest status change leaves the status alone.
    resume = (progress is not None and work["status_code"] in ("tbr", "paused")
              and posted_at >= work["status_changed_at"])
    c = db()
    try:
        with c:
            if resume:
                add_status_change(c, work_id, work["status_code"], "reading", when=posted_at)
            entry_id = c.execute(
                """INSERT INTO journal_entry(work_id, body_md, posted_at, progress_value, progress_unit)
                   VALUES (?, ?, ?, ?, ?)""",
                (work_id, body or None, posted_at, progress,
                 work["length_unit"] if progress is not None else None),
            ).lastrowid
            place_images(c, entry_id, store_uploads(c, uploads))
    except ImageError as e:
        return render_work(work_id, composer=composer,
                           errors=[f"{e} Nothing was posted; attach the images again."], status=400)
    return redirect(url_for(".work_page", work_id=work_id) + f"#entry-{entry_id}")


def get_entry_or_404(entry_id):
    row = db().execute(
        """SELECT je.*, p.progress_valid, p.series_unit, u.abbrev AS entry_unit_abbrev, u.plural AS entry_unit_plural,
                  su.abbrev AS series_unit_abbrev, su.plural AS series_unit_plural, w.title AS work_title,
                  w.length_total AS series_total,
                  sf.label AS from_label, st.label AS to_label
           FROM journal_entry je
           JOIN journal_entry_progress p ON p.entry_id = je.id
           JOIN work w ON w.id = je.work_id
           JOIN progress_unit su ON su.code = w.length_unit
           LEFT JOIN progress_unit u ON u.code = je.progress_unit
           LEFT JOIN status sf ON sf.code = je.status_from
           LEFT JOIN status st ON st.code = je.status_to
           WHERE je.id = ?""", (entry_id,)).fetchone()
    if row is None:
        abort(404)
    return row


def entry_images(entry_id):
    return db().execute(
        """SELECT i.id, i.file_path, i.width, i.height, ji.position FROM journal_entry_image ji
           JOIN image i ON i.id = ji.image_id WHERE ji.entry_id = ? ORDER BY ji.position, i.id""",
        (entry_id,)).fetchall()


def image_order(kept, new_count):
    """The entry's images in the order the form sent them. Kept images are their ids; uploads are
    ("new", n) for the n-th uploaded file, sent as "new:n". Anything left out goes at the end."""
    ids = [i["id"] for i in kept]
    sent = []
    for x in request.form.getlist("image_order"):
        if x.isdigit() and int(x) in ids:
            sent.append(int(x))
        elif x.startswith("new:") and x[4:].isdigit() and int(x[4:]) < new_count:
            sent.append(("new", int(x[4:])))
    return list(dict.fromkeys(sent + ids + [("new", n) for n in range(new_count)]))


@bp.route("/entries/<int:entry_id>/edit", methods=["GET", "POST"])
def entry_edit(entry_id):
    entry = get_entry_or_404(entry_id)
    imgs = entry_images(entry_id)
    if request.method == "GET":
        form = {"body": entry["body_md"] or "", "posted_at": entry["posted_at"],
                "progress": "" if entry["progress_value"] is None else f"{entry['progress_value']:g}"}
        return render_template("entry_edit.html", entry=entry, images=imgs, form=form, errors=[])

    body = (request.form.get("body") or "").strip()
    form = {"body": body, "posted_at": request.form.get("posted_at", ""),
            "progress": request.form.get("progress", "")}
    errors = []
    posted_at = read_posted_at(errors) or entry["posted_at"]
    is_note = entry["kind"] == "note"
    progress = parse_number(request.form.get("progress"), "Progress", errors) if is_note else None
    remove = {int(x) for x in request.form.getlist("remove_image") if x.isdigit()}
    uploads = [u for u in request.files.getlist("images") if u and u.filename] if is_note else []
    kept = [i for i in imgs if i["id"] not in remove]
    if is_note and not errors and not body and not kept and not uploads and progress is None:
        errors.append("An entry needs text, an image or progress. To remove it entirely, use Delete.")
    if errors:
        return render_template("entry_edit.html", entry=entry, images=imgs, form=form, errors=errors), 400

    # A new progress value keeps the entry's own unit; an entry gaining progress uses the series unit.
    unit = entry["progress_unit"] or entry["series_unit"]
    c = db()
    try:
        with c:
            if is_note:
                c.execute("""UPDATE journal_entry SET body_md = ?, posted_at = ?, edited_at = ?,
                                 progress_value = ?, progress_unit = ? WHERE id = ?""",
                          (body or None, posted_at, now_utc(), progress,
                           unit if progress is not None else None, entry_id))
                for image_id in remove:
                    c.execute("DELETE FROM journal_entry_image WHERE entry_id = ? AND image_id = ?",
                              (entry_id, image_id))
                new_ids = store_uploads(c, uploads)
                place_images(c, entry_id, [new_ids[x[1]] if isinstance(x, tuple) else x
                                           for x in image_order(kept, len(uploads))])
            else:
                c.execute("UPDATE journal_entry SET body_md = ?, posted_at = ?, edited_at = ? WHERE id = ?",
                          (body or None, posted_at, now_utc(), entry_id))
    except ImageError as e:
        return render_template("entry_edit.html", entry=entry, images=imgs, form=form,
                               errors=[f"{e} Nothing was saved."]), 400
    return redirect(url_for(".work_page", work_id=entry["work_id"]) + f"#entry-{entry_id}")


@bp.post("/entries/<int:entry_id>/delete")
def entry_delete(entry_id):
    entry = get_entry_or_404(entry_id)
    back = url_for(".work_page", work_id=entry["work_id"]) + "#latest"
    if entry["kind"] == "status" and db().execute(
            "SELECT COUNT(*) FROM journal_entry WHERE work_id = ? AND kind = 'status'",
            (entry["work_id"],)).fetchone()[0] == 1:
        flash("A work always has a status, so its only status change can't be deleted. Change the status instead.")
        return redirect(back)
    with db() as c:
        c.execute("DELETE FROM journal_entry WHERE id = ?", (entry_id,))   # a status change is undone by a trigger
    flash("Status change deleted." if entry["kind"] == "status" else "Entry deleted.")
    return redirect(back)


# ------------------------------------------------------------------ images: viewer and highlights

def safe_mode_on():
    """Safe mode: images also take their work's CWs (the image_cw view reads the same setting)."""
    row = db().execute("SELECT value FROM app_setting WHERE key = 'safe_mode'").fetchone()
    return bool(row and row[0] == "1")


@bp.app_context_processor
def safe_mode_for_templates():
    return {"safe_mode": safe_mode_on()}


@bp.post("/safe-mode")
def safe_mode_toggle():
    on = not safe_mode_on()
    with db() as c:
        c.execute("""INSERT INTO app_setting(key, value) VALUES ('safe_mode', ?)
                     ON CONFLICT(key) DO UPDATE SET value = excluded.value""", ("1" if on else "0",))
    flash("Safe mode is now on. Every image has the same content warnings as its work, unless its blur override is on."
          if on else "Safe mode is now off. Images are blurred only by their own content warning tags.")
    back = request.form.get("back") or ""
    # Only back to a page of this journal.
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for(".library"))


# The images in a work's journal (an image pasted into two entries is listed once).
WORK_IMAGES = """SELECT DISTINCT ji.image_id FROM journal_entry_image ji
                 JOIN journal_entry je ON je.id = ji.entry_id WHERE je.work_id = ?"""


def image_data(work_id, only=None):
    """Everything the image viewer needs for the images in a work's journal, by image id.
    only: just this image. blur comes from the image_cw view, the one rule every screen follows;
    inherited says whether the work's CWs blur it in safe mode (always False with safe mode off),
    which is what the blur override cancels."""
    c = db()
    ids = f"SELECT image_id FROM ({WORK_IMAGES})" + (" WHERE image_id = ?" if only else "")
    args = (work_id, only) if only else (work_id,)
    starred = {r[0] for r in c.execute("SELECT image_id FROM work_gallery WHERE work_id = ?", (work_id,))}
    data = {}
    for r in c.execute(f"""SELECT i.id, i.file_path, i.width, i.height, i.caption_md, i.spoiler, i.blur_override,
                                  coalesce(cw.blur, 0) AS blur, cw.cw_tags
                           FROM image i LEFT JOIN image_cw cw ON cw.image_id = i.id
                           WHERE i.id IN ({ids})""", args):
        data[r["id"]] = {
            "id": r["id"], "src": url_for(".media", rel=r["file_path"]), "width": r["width"], "height": r["height"],
            "caption_md": r["caption_md"] or "", "caption_html": str(render_markdown(r["caption_md"] or "")),
            "spoiler": bool(r["spoiler"]), "blur_override": bool(r["blur_override"]), "starred": r["id"] in starred,
            "blur": bool(r["blur"]), "cw_tags": sorted((r["cw_tags"] or "").split(",")) if r["cw_tags"] else [],
            "inherited": False, "tags": []}
    for r in c.execute(f"""SELECT ji.image_id FROM journal_entry_image ji
                           JOIN journal_entry je ON je.id = ji.entry_id
                           JOIN work_tag wt ON wt.work_id = je.work_id
                           JOIN tag_cw cw ON cw.tag_id = wt.tag_id AND cw.blur = 1
                           WHERE ji.image_id IN ({ids}) GROUP BY ji.image_id""", args) if safe_mode_on() else ():
        data[r[0]]["inherited"] = True
    for r in c.execute(f"""SELECT it.image_id, t.id, t.name, t.color, t.is_cw FROM image_tag it
                           JOIN ({TAG_SELECT}) t ON t.id = it.tag_id
                           WHERE it.image_id IN ({ids}) ORDER BY t.name COLLATE NOCASE""", args):
        data[r[0]]["tags"].append({"id": r[1], "name": r[2], "color": r[3], "is_cw": bool(r[4])})
    return data


def highlight_order(work_id):
    return [r[0] for r in db().execute(
        "SELECT image_id FROM work_gallery WHERE work_id = ? ORDER BY position, rowid", (work_id,))]


def get_work_image_or_404(work_id, image_id):
    """An image from this work's journal; the viewer only edits those."""
    get_work_or_404(work_id)
    if not db().execute(f"SELECT 1 FROM ({WORK_IMAGES}) WHERE image_id = ?", (work_id, image_id)).fetchone():
        abort(404)


def work_cws(work_id):
    """The work's CW tags, offered first when giving an image a CW."""
    return [{"id": t["id"], "name": t["name"], "color": t["color"]} for t in work_tags(work_id) if t["is_cw"]]


def image_reply(work_id, image_id):
    """The changed image, the highlights in order and the work's CWs, for the viewer and the Highlights strip."""
    return jsonify(image=image_data(work_id, only=image_id)[image_id], highlights=highlight_order(work_id),
                   work_cws=work_cws(work_id))


@bp.post("/works/<int:work_id>/images/<int:image_id>")
def image_update(work_id, image_id):
    """The viewer's switches and caption. Only the fields sent are changed."""
    get_work_image_or_404(work_id, image_id)
    f = request.form
    with db() as c:
        if "caption_md" in f:
            c.execute("UPDATE image SET caption_md = ? WHERE id = ?", (f["caption_md"].strip() or None, image_id))
        for field in ("spoiler", "blur_override"):
            if field in f:
                c.execute(f"UPDATE image SET {field} = ? WHERE id = ?", (int(f[field] == "1"), image_id))
        if "starred" in f:
            if f["starred"] == "1":
                # A new highlight goes at the end of the strip.
                c.execute("""INSERT OR IGNORE INTO work_gallery(work_id, image_id, position)
                             SELECT ?, ?, coalesce(MAX(position), -1) + 1 FROM work_gallery WHERE work_id = ?""",
                          (work_id, image_id, work_id))
            else:
                c.execute("DELETE FROM work_gallery WHERE work_id = ? AND image_id = ?", (work_id, image_id))
    return image_reply(work_id, image_id)


@bp.post("/works/<int:work_id>/images/<int:image_id>/tags")
def image_tag_add(work_id, image_id):
    get_work_image_or_404(work_id, image_id)
    name = clean_tag_name(request.form.get("name"))
    if name and request.form.get("cw") == "1":   # the CW box only adds tags that are content warnings
        tag_id = find_tag(name)
        if tag_id is None or not get_tag_or_404(tag_id)["is_cw"]:
            return jsonify(error=f"{name} isn't a content warning. Tick “Make this tag a Content Warning” "
                                 f"on its tag page first, or add it under Tags."), 400
    if name:
        with db() as c:
            c.execute("INSERT OR IGNORE INTO image_tag(image_id, tag_id) VALUES (?, ?)",
                      (image_id, find_or_create_tag(c, name)))
    return image_reply(work_id, image_id)


@bp.post("/works/<int:work_id>/images/<int:image_id>/tags/<int:tag_id>/remove")
def image_tag_remove(work_id, image_id, tag_id):
    get_work_image_or_404(work_id, image_id)
    with db() as c:
        c.execute("DELETE FROM image_tag WHERE image_id = ? AND tag_id = ?", (image_id, tag_id))
    return image_reply(work_id, image_id)


@bp.post("/works/<int:work_id>/highlights/order")
def highlights_order(work_id):
    """Dragging highlights into a new order. Ids that aren't this work's highlights are ignored."""
    get_work_or_404(work_id)
    with db() as c:
        c.executemany("UPDATE work_gallery SET position = ? WHERE work_id = ? AND image_id = ?",
                      [(pos, work_id, int(i)) for pos, i in enumerate(request.form.getlist("image"))
                       if i.isdigit()])
    return jsonify(highlights=highlight_order(work_id))


# ------------------------------------------------------------------ tags

UNCATEGORIZED_COLOR = "#808080"
MAX_TAG_NAME = 100
HEX_COLOR = re.compile(r"#[0-9a-f]{6}")
# One tag with everything a chip needs: its category's name and color, and whether it's a CW.
# is_cw: a CW of its own or through a linked tag above it (cw_from names that tag); own_cw: of its own;
# cw_link: its 🔗 link passes its CW to every tag inside it.
TAG_SELECT = """SELECT t.id, t.name, t.description_md, t.category_id, t.parent_id,
                       coalesce(c.name, 'Uncategorized') AS category_name,
                       coalesce(c.color, '#808080') AS color, c.position AS category_position,
                       cw.tag_id IS NOT NULL AS is_cw, own.tag_id IS NOT NULL AS own_cw,
                       coalesce(own.link_children, 0) AS cw_link, coalesce(own.blur, 1) AS own_blur, cw.blur,
                       (SELECT name FROM tag WHERE id = cw.linked_from) AS cw_from, cw.linked_from AS cw_from_id
                FROM tag t LEFT JOIN tag_category c ON c.id = t.category_id
                LEFT JOIN cw_setting own ON own.tag_id = t.id
                LEFT JOIN tag_cw cw ON cw.tag_id = t.id"""
CATEGORY_ORDER = "c.position IS NULL, c.position, t.name COLLATE NOCASE"   # uncategorized last
# Works with the tag ? itself or any tag inside it, at any depth (for the library filter).
TAGGED_OR_INSIDE = """w.id IN (SELECT wt.work_id FROM work_tag wt
                               JOIN tag_ancestor ta ON ta.tag_id = wt.tag_id WHERE ta.ancestor_id = ?)"""


def categories():
    return db().execute("SELECT * FROM tag_category ORDER BY position, name").fetchall()


def get_tag_or_404(tag_id):
    row = db().execute(f"{TAG_SELECT} WHERE t.id = ?", (tag_id,)).fetchone()
    if row is None:
        abort(404)
    return row


def clean_tag_name(raw):
    return " ".join((raw or "").split())[:MAX_TAG_NAME]


def find_tag(name):
    """The tag with this name or alias (capitals don't matter), or None."""
    row = db().execute("""SELECT id FROM tag WHERE name = ?
                          UNION ALL SELECT tag_id FROM tag_alias WHERE alias = ? LIMIT 1""", (name, name)).fetchone()
    return row[0] if row else None


def find_alias(name):
    """The alias spelled like this (capitals don't matter), as it's stored, with its tag; or None."""
    return db().execute("SELECT alias, tag_id FROM tag_alias WHERE alias = ?", (name,)).fetchone()


def find_or_create_tag(c, name):
    """Typing a name that doesn't exist yet creates it, uncategorized."""
    return find_tag(name) or c.execute("INSERT INTO tag(name) VALUES (?)", (name,)).lastrowid


def suggest_tags(query, exclude=(), on_work=(), extras=True, limit=8):
    """Clever tag search: exact name or alias, then names starting with it, then words starting
    with it, then anything containing it, then near misses (typos). If there's room left,
    tags often used on the same works as the best match follow, marked as similar.
    Tags in on_work still match, marked as already there, after the others that match as well.
    Without extras, only tags matching the text are found: no parents or similar tags."""
    q = " ".join(query.split()).casefold()
    if not q:
        return []
    terms = db().execute("""SELECT name AS term, id AS tag_id, 0 AS is_alias FROM tag
                            UNION ALL SELECT alias, tag_id, 1 FROM tag_alias""").fetchall()
    best = {}
    for term, tag_id, is_alias in terms:
        t = term.casefold()
        if t == q:
            rank = 0
        elif t.startswith(q):
            rank = 1
        elif any(w.startswith(q) for w in re.split(r"[\s/\-:]+", t)):
            rank = 2
        elif q in t:
            rank = 3
        elif len(q) >= 3 and difflib.SequenceMatcher(None, q, t).ratio() >= 0.75:
            rank = 4
        else:
            continue
        if tag_id not in exclude and (tag_id not in best or rank < best[tag_id][0]):
            best[tag_id] = (rank, term if is_alias else None)
    tags = {t["id"]: t for t in db().execute(TAG_SELECT)}
    found = []
    for tag_id, (rank, alias) in best.items():
        tag = tags[tag_id]
        found.append({"id": tag_id, "name": tag["name"], "color": tag["color"], "alias": alias,
                      "category": tag["category_name"], "rank": rank})
        if tag_id in on_work:
            found[-1]["on_work"] = True
    # Among equally good matches, a tag's own name comes before an alias.
    found.sort(key=lambda s: (s["rank"], s["alias"] is not None, s.get("on_work", False),
                              len(s["name"]), s["name"].casefold()))
    # An alias match offers the tag's own name first, then the alias (typing Nonc: Non-Consent, then
    # NonCon aka Non-Consent). Choosing a parent fills in the tag's name either way, so it gets just one.
    if extras:
        found = [pair for s in found for pair in ([dict(s, alias=None), s] if s["alias"] else [s])]
    found = found[:limit]
    # The best match's parent comes straight after it (typing Danmei: Danmei, then Boys' Love).
    parent_id = tags[found[0]["id"]]["parent_id"] if found and extras else None
    if parent_id and parent_id not in exclude and parent_id not in on_work:
        parent = tags[parent_id]
        found = [s for s in found if s["id"] != parent_id]
        after = 2 if len(found) > 1 and found[1]["id"] == found[0]["id"] else 1   # after the tag's alias too
        found.insert(after, {"id": parent_id, "name": parent["name"], "color": parent["color"], "alias": None,
                         "category": parent["category_name"], "parent_of": found[0]["name"]})   # the tag's own name, even if an alias matched
        found = found[:limit]
    if found and extras and len(found) < limit:
        taken = {s["id"] for s in found} | set(exclude) | set(on_work)
        for row in db().execute(f"""{TAG_SELECT} JOIN (
                    SELECT b.tag_id, COUNT(*) AS n FROM work_tag a JOIN work_tag b ON b.work_id = a.work_id
                    WHERE a.tag_id = ? AND b.tag_id <> a.tag_id GROUP BY b.tag_id) s ON s.tag_id = t.id
                    ORDER BY s.n DESC, t.name COLLATE NOCASE""", (found[0]["id"],)):
            if len(found) >= limit:
                break
            if row["id"] not in taken:
                found.append({"id": row["id"], "name": row["name"], "color": row["color"], "alias": None,
                              "category": row["category_name"], "similar_to": found[0]["name"]})
    for s in found:
        s.pop("rank", None)
    return found


@bp.get("/tags/suggest")
def tags_suggest():
    q = request.args.get("q", "")
    ids = lambda sql, arg: {r[0] for r in db().execute(sql, (int(arg),))}
    # Choosing a parent: any tag but itself and the tags already inside it (that would loop).
    parent_for = request.args.get("parent_for", "")
    if parent_for.isdigit():
        inside = ids("SELECT tag_id FROM tag_ancestor WHERE ancestor_id = ?", parent_for)
        return jsonify(suggest_tags(q, exclude=inside, extras=False))
    work = request.args.get("work", "")
    on_work = ids("SELECT tag_id FROM work_tag WHERE work_id = ?", work) if work.isdigit() else ()
    image = request.args.get("image", "")
    if image.isdigit():   # tagging an image in the viewer
        on_work = ids("SELECT tag_id FROM image_tag WHERE image_id = ?", image)
    if request.args.get("cw") == "1":   # the viewer's CW box: content warnings only
        not_cw = {r[0] for r in db().execute("SELECT id FROM tag WHERE id NOT IN (SELECT tag_id FROM tag_cw)")}
        return jsonify(suggest_tags(q, exclude=not_cw, on_work=on_work, extras=False))
    return jsonify(suggest_tags(q, on_work=on_work))


def work_tags(work_id):
    # The order goes on the outer query: SQLite doesn't keep an inner query's order through a join.
    return db().execute(f"""SELECT x.*, p.name AS parent_name FROM ({TAG_SELECT}
                                JOIN work_tag wt ON wt.tag_id = t.id AND wt.work_id = ?) x
                            LEFT JOIN tag p ON p.id = x.parent_id
                            ORDER BY x.category_position IS NULL, x.category_position, x.name COLLATE NOCASE""",
                        (work_id,)).fetchall()


def cw_tag_names():
    """Every name of a CW tag that doesn't pass its CW down (no 🔗 link on it or above it): choosing one
    as a parent asks whether to make the tag a CW too. Inside a linked tag it becomes one anyway."""
    asks = """SELECT tag_id FROM tag_cw WHERE tag_id NOT IN (
                  SELECT ta.tag_id FROM tag_ancestor ta
                  JOIN cw_setting cs ON cs.tag_id = ta.ancestor_id AND cs.link_children = 1)"""
    return [r[0] for r in db().execute(f"""SELECT name FROM tag WHERE id IN ({asks})
                                           UNION ALL SELECT alias FROM tag_alias WHERE tag_id IN ({asks})""")]


def work_tag_reasons(work_id):
    return {r["tag_id"]: r["justification_md"] for r in db().execute(
        "SELECT tag_id, justification_md FROM work_tag WHERE work_id = ?", (work_id,))}


def work_tag_aliases(work_id):
    """The alias each tag was added by, spelled as the alias is now (e.g. {Boys' Love's id: 'M/M'}),
    for aliases set to show on works."""
    return {r[0]: r[1] for r in db().execute(
        """SELECT wt.tag_id, a.alias FROM work_tag wt JOIN tag_alias a ON a.alias = wt.alias
           WHERE wt.work_id = ? AND a.show_on_works = 1""",
        (work_id,))}


def after_work_tags(work_id, open_tag=None):
    """The browser's script asks for just the tags box back; without it, return to the page.
    open_tag: a tag just created on this work, whose pop-up opens so it can be set up."""
    if request.headers.get("X-Partial"):
        return render_template("_work_tags.html", work=get_work_or_404(work_id), tags=work_tags(work_id),
                               reasons=work_tag_reasons(work_id), shown_as=work_tag_aliases(work_id),
                               categories=categories(), cw_names=cw_tag_names(), open_tag=open_tag)
    return redirect(url_for(".work_page", work_id=work_id, **({"open_tag": open_tag} if open_tag else {})) + "#tags")


def set_cw(c, tag_id, on, link=None, blur=None):
    """A tag's own CW. link and blur (Edit Tag only) turn its 🔗 link and its image blur on or off;
    a tag that isn't a CW has neither."""
    if on:
        c.execute("INSERT OR IGNORE INTO cw_setting(tag_id) VALUES (?)", (tag_id,))
        if link is not None:
            c.execute("UPDATE cw_setting SET link_children = ? WHERE tag_id = ?", (int(link), tag_id))
        if blur is not None:
            c.execute("UPDATE cw_setting SET blur = ? WHERE tag_id = ?", (int(blur), tag_id))
    else:
        c.execute("DELETE FROM cw_setting WHERE tag_id = ?", (tag_id,))


def read_category_id(raw):
    """A category id from a form, or None for Uncategorized (and for anything unknown)."""
    if raw and raw.isdigit() and db().execute("SELECT 1 FROM tag_category WHERE id = ?", (int(raw),)).fetchone():
        return int(raw)
    return None


@bp.post("/works/<int:work_id>/tags")
def work_tag_add(work_id):
    get_work_or_404(work_id)
    name = clean_tag_name(request.form.get("name"))
    created = None
    if name:
        with db() as c:
            tag_id = find_tag(name)
            if tag_id is None:
                tag_id = created = c.execute("INSERT INTO tag(name) VALUES (?)", (name,)).lastrowid
            # Typed as an alias: the work remembers it, and shows e.g. "M/M (Boys' Love)".
            alias = find_alias(name)
            c.execute("INSERT OR IGNORE INTO work_tag(work_id, tag_id, alias) VALUES (?, ?, ?)",
                      (work_id, tag_id, alias["alias"] if alias else None))
    return after_work_tags(work_id, open_tag=created)


@bp.post("/works/<int:work_id>/tags/<int:tag_id>")
def work_tag_update(work_id, tag_id):
    """The pop-up on a tag: this work's reason and, for an Uncategorized tag, the tag's category,
    parent tag and CW (shared by every work)."""
    get_work_or_404(work_id)
    tag = get_tag_or_404(tag_id)
    reason = (request.form.get("reason") or "").strip() or None
    with db() as c:
        if "category" in request.form:
            c.execute("UPDATE tag SET category_id = ? WHERE id = ?", (read_category_id(request.form.get("category")), tag_id))
            set_cw(c, tag_id, request.form.get("cw") == "1")
        if "parent" in request.form:
            c.execute("UPDATE tag SET parent_id = ? WHERE id = ?", (read_parent(c, tag), tag_id))
        c.execute("UPDATE work_tag SET justification_md = ? WHERE work_id = ? AND tag_id = ?", (reason, work_id, tag_id))
    return after_work_tags(work_id)


@bp.post("/works/<int:work_id>/tags/<int:tag_id>/remove")
def work_tag_remove(work_id, tag_id):
    get_work_or_404(work_id)
    with db() as c:
        c.execute("DELETE FROM work_tag WHERE work_id = ? AND tag_id = ?", (work_id, tag_id))
    return after_work_tags(work_id)


@bp.get("/tags")
def tags_page():
    c = db()
    groups = [{"category": cat, "tags": []} for cat in categories()]
    by_id = {g["category"]["id"]: g for g in groups}
    loose = {"category": None, "tags": []}
    uses = dict(c.execute("SELECT tag_id, COUNT(*) FROM work_tag GROUP BY tag_id").fetchall())
    for t in c.execute(f"{TAG_SELECT} ORDER BY t.name COLLATE NOCASE"):
        by_id.get(t["category_id"], loose)["tags"].append({**dict(t), "uses": uses.get(t["id"], 0)})
    if loose["tags"]:
        groups.append(loose)
    return render_template("tags.html", groups=groups)


@bp.post("/tags")
def tag_create():
    """Find or create a tag by name and open its page."""
    name = clean_tag_name(request.form.get("name"))
    if not name:
        return redirect(url_for(".tags_page"))
    with db() as c:
        tag_id = find_or_create_tag(c, name)
    return redirect(url_for(".tag_page", tag_id=tag_id))


def tag_works(tag_id):
    """What the "Works with this tag" box needs."""
    c = db()
    works = c.execute("""SELECT w.id, w.title, i.file_path AS cover_path, f.label AS format_label, wt.justification_md,
                                a.alias
                         FROM work_tag wt JOIN work w ON w.id = wt.work_id
                         LEFT JOIN tag_alias a ON a.alias = wt.alias
                         JOIN format f ON f.code = w.format_code
                         LEFT JOIN image i ON i.id = w.cover_image_id
                         WHERE wt.tag_id = ? ORDER BY w.title COLLATE NOCASE""", (tag_id,)).fetchall()
    has_children = bool(c.execute("SELECT 1 FROM tag WHERE parent_id = ?", (tag_id,)).fetchone())
    library_count = c.execute(f"SELECT COUNT(*) FROM work w WHERE {TAGGED_OR_INSIDE}", (tag_id,)).fetchone()[0]
    return {"works": works, "has_children": has_children, "library_count": library_count}


def suggest_works(query, exclude=(), limit=8):
    """Works whose title or alternate title matches: starting with the text first, then a word
    starting with it, then containing it anywhere."""
    q = " ".join(query.split()).casefold()
    if not q:
        return []
    best = {}
    rows =db().execute("""SELECT w.id, w.title AS term, w.title, f.label AS format_label, 0 AS is_alt
                           FROM work w JOIN format f ON f.code = w.format_code
                           UNION ALL
                           SELECT w.id, a.title, w.title, f.label, 1 FROM work_alt_title a
                           JOIN work w ON w.id = a.work_id JOIN format f ON f.code = w.format_code""").fetchall()
    for r in rows:
        if r["id"] in exclude:
            continue
        t = r["term"].casefold()
        if t.startswith(q):
            rank = 0
        elif any(w.startswith(q) for w in re.split(r"[\s/\-:]+", t)):
            rank = 1
        elif q in t:
            rank = 2
        else:
            continue
        key = (rank, r["is_alt"])
        if r["id"] not in best or key < best[r["id"]][0]:
            best[r["id"]] = (key, {"id": r["id"], "title": r["title"], "format": r["format_label"],
                                   "alt": r["term"] if r["is_alt"] else None})
    found = sorted(best.values(), key=lambda b: (b[0], b[1]["title"].casefold()))
    return [s for _, s in found[:limit]]


@bp.get("/works/suggest")
def works_suggest():
    tag = request.args.get("not_tag", "")
    exclude = {r[0] for r in db().execute("SELECT work_id FROM work_tag WHERE tag_id = ?", (int(tag),))} if tag.isdigit() else ()
    return jsonify(suggest_works(request.args.get("q", ""), exclude=exclude))


@bp.post("/tags/<int:tag_id>/works")
def tag_work_add(tag_id):
    """Tag a work from the tag's page: picked from the suggestions, or typed as its exact title."""
    get_tag_or_404(tag_id)
    raw = request.form.get("work_id", "")
    work = None
    if raw.isdigit():
        work = db().execute("SELECT id FROM work WHERE id = ?", (int(raw),)).fetchone()
    elif request.form.get("title", "").strip():
        title = " ".join(request.form["title"].split())
        work = db().execute("""SELECT id FROM work WHERE title = ? COLLATE NOCASE
                               UNION ALL SELECT work_id FROM work_alt_title WHERE title = ? COLLATE NOCASE LIMIT 1""",
                            (title, title)).fetchone()
        if work is None and not request.headers.get("X-Partial"):
            flash(f"There's no work called “{title}”.")
    if work:
        with db() as c:
            c.execute("INSERT OR IGNORE INTO work_tag(work_id, tag_id) VALUES (?, ?)", (work[0], tag_id))
    if request.headers.get("X-Partial"):
        return render_template("_tag_works.html", tag=get_tag_or_404(tag_id), **tag_works(tag_id))
    return redirect(url_for(".tag_page", tag_id=tag_id) + "#tag-works")


@bp.get("/tags/<int:tag_id>")
def tag_page(tag_id):
    tag = get_tag_or_404(tag_id)
    c = db()
    aliases = c.execute("""SELECT a.alias, a.show_on_works,
                                  (SELECT COUNT(*) FROM work_tag wt WHERE wt.alias = a.alias) AS works
                           FROM tag_alias a WHERE a.tag_id = ? ORDER BY a.alias COLLATE NOCASE""", (tag_id,)).fetchall()
    parent = get_tag_or_404(tag["parent_id"]) if tag["parent_id"] else None
    children = c.execute(f"{TAG_SELECT} WHERE t.parent_id = ? ORDER BY t.name COLLATE NOCASE", (tag_id,)).fetchall()
    # How many tags, at any depth, the 🔗 link reaches.
    inside = c.execute("SELECT COUNT(*) FROM tag_ancestor WHERE ancestor_id = ? AND depth > 0", (tag_id,)).fetchone()[0]
    return render_template("tag.html", tag=tag, aliases=aliases, parent=parent,
                           children=children, inside=inside, cw_names=cw_tag_names(),
                           categories=categories(), **tag_works(tag_id))


def read_parent(c, tag):
    """The tag named in the Parent tag box (a name or alias), or None when it's blank. A name that
    isn't a tag yet becomes one, uncategorized. One that would loop keeps the current parent and says why."""
    raw = clean_tag_name(request.form.get("parent"))
    if not raw:
        return None
    # A pop-up saved in the background has no page to show a message on.
    note = (lambda msg: None) if request.headers.get("X-Partial") else flash
    parent_id = find_tag(raw)
    if parent_id is None:
        note(f"Created the tag {raw}, with {tag['name']} as a sub-tag.")
        return c.execute("INSERT INTO tag(name) VALUES (?)", (raw,)).lastrowid
    if c.execute("SELECT 1 FROM tag_ancestor WHERE tag_id = ? AND ancestor_id = ?", (parent_id, tag["id"])).fetchone():
        note(f"{tag['name']} can't go inside itself or one of its sub-tags, so the parent tag wasn't changed.")
        return tag["parent_id"]
    return parent_id


def read_other_names(name):
    """The boxes for new aliases: tidied, without blanks, repeats or the tag's own name."""
    seen, names = {name.casefold()}, []
    for raw in request.form.getlist("alias"):
        n = clean_tag_name(raw)
        if n and n.casefold() not in seen:
            seen.add(n.casefold())
            names.append(n)
    return names


# What happens to the works tagged by an alias when it's removed.
ALIAS_REMOVALS = ("plain", "child", "untag")


def read_alias_changes(tag):
    """What to do with each saved alias: (renames as [old, new], removals as [alias, what happens to its works],
    show on works as [alias, 1 or 0]). Each saved alias sends its name, the name it should have, a removal
    if × was picked, and its name again in alias_show if Show on works is ticked, so renaming one is
    never mistaken for removing it and adding another."""
    tag_id = tag["id"]
    current = {r[0].casefold(): r[0] for r in db().execute("SELECT alias FROM tag_alias WHERE tag_id = ?", (tag_id,))}
    renames, removals, shows = [], [], []
    shown = {a.casefold() for a in request.form.getlist("alias_show")}
    for was, now, remove in zip(request.form.getlist("alias_was"), request.form.getlist("alias_now"),
                                request.form.getlist("alias_remove")):
        alias = current.pop(was.casefold(), None)
        if alias is None:   # already gone, or not this tag's
            continue
        now = clean_tag_name(now)
        if remove:
            removals.append((alias, remove if remove in ALIAS_REMOVALS else "plain"))
            continue
        shows.append((alias, int(was.casefold() in shown)))
        if now and now != alias:
            taken = db().execute("SELECT name FROM tag WHERE name = ? AND id <> ?", (now, tag_id)).fetchone()
            other = db().execute("""SELECT t.name FROM tag_alias a JOIN tag t ON t.id = a.tag_id
                                    WHERE a.alias = ? AND t.id <> ?""", (now, tag_id)).fetchone()
            if taken:
                flash(f"There's already a tag called “{taken[0]}”, so the alias “{alias}” wasn't renamed.")
            elif other:
                flash(f"“{now}” is already an alias of {other[0]}, so the alias “{alias}” wasn't renamed.")
            else:
                renames.append((alias, now))
    return renames, removals, shows


def remove_alias(c, tag_id, name, category_id, alias, works):
    """Remove an alias. Its works become tagged with just the tag (plain), with a new sub-tag
    named after the alias (child), or lose the tag (untag)."""
    if works == "child" and alias.casefold() == name.casefold():   # the tag itself is taking this name
        works = "plain"
    if works == "untag":
        c.execute("DELETE FROM work_tag WHERE tag_id = ? AND alias = ?", (tag_id, alias))
    tagged = [r[0] for r in c.execute("SELECT work_id FROM work_tag WHERE tag_id = ? AND alias = ?", (tag_id, alias))]
    c.execute("DELETE FROM tag_alias WHERE alias = ?", (alias,))   # works still tagged by it show just the tag
    if works == "child":
        child_id = c.execute("INSERT INTO tag(name, category_id, parent_id) VALUES (?, ?, ?)",
                             (alias, category_id, tag_id)).lastrowid
        # Its works keep the content warning they had.
        c.execute("INSERT INTO cw_setting(tag_id, blur, badge) SELECT ?, blur, badge FROM cw_setting WHERE tag_id = ?",
                  (child_id, tag_id))
        c.executemany("UPDATE work_tag SET tag_id = ? WHERE tag_id = ? AND work_id = ?",
                      [(child_id, tag_id, w) for w in tagged])
        flash(f"{alias} is now a sub-tag of {name}.")


def finish_alias_rename(c, name, interim, new):
    """Give an alias its new name; its works follow. A name that's already an alias of the tag,
    or the tag's own name, combines the two."""
    existing = c.execute("SELECT alias FROM tag_alias WHERE alias = ?", (new,)).fetchone()
    if existing:
        c.execute("UPDATE work_tag SET alias = ? WHERE alias = ?", (existing[0], interim))
    if existing or new.casefold() == name.casefold():
        c.execute("DELETE FROM tag_alias WHERE alias = ?", (interim,))
    else:
        c.execute("UPDATE tag_alias SET alias = ? WHERE alias = ?", (new, interim))


@bp.post("/tags/<int:tag_id>")
def tag_update(tag_id):
    tag = get_tag_or_404(tag_id)
    name = clean_tag_name(request.form.get("name")) or tag["name"]
    other = find_tag(name)
    if other and other != tag_id:
        flash(f"There's already a tag or alias called “{name}”, so the name wasn't changed.")
        name = tag["name"]
    category_id = read_category_id(request.form.get("category"))
    renames, removals, shows = read_alias_changes(tag)
    to_merge = []
    with db() as c:
        parent_id = read_parent(c, tag) if "parent" in request.form else tag["parent_id"]
        set_cw(c, tag_id, request.form.get("cw") == "1", link=request.form.get("cw_link") == "1",
               blur=request.form.get("cw_blur") == "1" if "cw_blur_sent" in request.form else None)
        c.executemany("UPDATE tag_alias SET show_on_works = ? WHERE alias = ?", [(on, a) for a, on in shows])
        for alias, works in removals:
            remove_alias(c, tag_id, name, category_id, alias, works)
        # Renamed aliases first step aside to a name nobody can type, so two can swap names
        # and the tag can take an alias's old name.
        for i, (alias, _) in enumerate(renames):
            c.execute("UPDATE tag_alias SET alias = ? WHERE alias = ?", (f"\n{i}", alias))
        # Renaming a tag to one of its own aliases swaps them: the alias goes, since a name and alias can't match.
        c.execute("DELETE FROM tag_alias WHERE alias = ? AND tag_id = ?", (name, tag_id))
        c.execute("UPDATE tag SET name = ?, category_id = ?, description_md = ?, parent_id = ? WHERE id = ?",
                  (name, category_id, (request.form.get("description_md") or "").strip() or None, parent_id, tag_id))
        for i, (_, new) in enumerate(renames):
            finish_alias_rename(c, name, f"\n{i}", new)
        # New aliases only ever add; they never change works already tagged.
        for n in read_other_names(name):
            owner = c.execute("SELECT id FROM tag WHERE name = ?", (n,)).fetchone()
            if owner:   # a tag of its own: offer to merge it in, after saving the rest
                to_merge.append(owner[0])
            elif find_tag(n) == tag_id:   # already one of its aliases
                continue
            elif find_tag(n):
                owner = get_tag_or_404(find_tag(n))
                flash(f"“{n}” is already an alias of {owner['name']}, so it wasn't added.")
            else:
                c.execute("INSERT INTO tag_alias(alias, tag_id) VALUES (?, ?)", (n, tag_id))
    if to_merge:
        return redirect(url_for(".tag_merge_page", tag_id=tag_id, other=to_merge))
    return redirect(url_for(".tag_page", tag_id=tag_id))


def merge_candidates(tag_id):
    """The tags named by ?other= (or the form) that can be merged into this one."""
    ids = {int(x) for x in request.values.getlist("other") if x.isdigit() and int(x) != tag_id}
    return [t for t in (db().execute(f"{TAG_SELECT} WHERE t.id = ?", (i,)).fetchone() for i in sorted(ids)) if t]


@bp.get("/tags/<int:tag_id>/merge")
def tag_merge_page(tag_id):
    tag = get_tag_or_404(tag_id)
    others = merge_candidates(tag_id)
    if not others:
        return redirect(url_for(".tag_page", tag_id=tag_id))
    c = db()
    count = lambda sql, i: c.execute(sql, (i,)).fetchone()[0]
    details = [{"tag": t,
                "works": count("SELECT COUNT(*) FROM work_tag WHERE tag_id = ?", t["id"]),
                "children": count("SELECT COUNT(*) FROM tag WHERE parent_id = ?", t["id"]),
                "aliases": [r[0] for r in c.execute("SELECT alias FROM tag_alias WHERE tag_id = ? ORDER BY alias COLLATE NOCASE", (t["id"],))]}
               for t in others]
    return render_template("tag_merge.html", tag=tag, others=details)


def merge_tag(c, target_id, other_id):
    """Fold one tag into another: its works, images, aliases and sub-tags move over,
    a CW, description or category fills in what the target lacks, and its name becomes an alias.
    Its works keep showing the name they had, e.g. "Danmei (Boys' Love)"."""
    target = c.execute("SELECT * FROM tag WHERE id = ?", (target_id,)).fetchone()
    other = c.execute("SELECT * FROM tag WHERE id = ?", (other_id,)).fetchone()
    moving = c.execute("SELECT work_id, justification_md, alias FROM work_tag WHERE tag_id = ?", (other_id,)).fetchall()
    c.execute("INSERT OR IGNORE INTO image_tag(image_id, tag_id) SELECT image_id, ? FROM image_tag WHERE tag_id = ?",
              (target_id, other_id))
    c.execute("""INSERT OR IGNORE INTO cw_setting(tag_id, blur, badge, link_children)
                 SELECT ?, blur, badge, link_children FROM cw_setting WHERE tag_id = ?""", (target_id, other_id))
    c.execute("UPDATE tag SET description_md = coalesce(description_md, ?), category_id = coalesce(category_id, ?) WHERE id = ?",
              (other["description_md"], other["category_id"], target_id))
    # Nesting: the target takes the other's place if it was inside it, and the other's children move
    # inside the target, except one the target is itself inside, which moves up instead of looping.
    if target["parent_id"] == other_id:
        c.execute("UPDATE tag SET parent_id = ? WHERE id = ?", (other["parent_id"], target_id))
    for (child_id,) in c.execute("SELECT id FROM tag WHERE parent_id = ? AND id <> ?", (other_id, target_id)).fetchall():
        loops = c.execute("SELECT 1 FROM tag_ancestor WHERE tag_id = ? AND ancestor_id = ?", (target_id, child_id)).fetchone()
        c.execute("UPDATE tag SET parent_id = ? WHERE id = ?", (other["parent_id"] if loops else target_id, child_id))
    c.execute("UPDATE tag_alias SET tag_id = ? WHERE tag_id = ?", (target_id, other_id))
    c.execute("DELETE FROM tag WHERE id = ?", (other_id,))
    c.execute("INSERT INTO tag_alias(alias, tag_id) VALUES (?, ?)", (other["name"], target_id))
    # A work with both keeps the target's reason and name, or takes the other's reason if it had none.
    for work_id, reason, alias in moving:
        c.execute("UPDATE work_tag SET justification_md = coalesce(justification_md, ?) WHERE work_id = ? AND tag_id = ?",
                  (reason, work_id, target_id))
        c.execute("INSERT OR IGNORE INTO work_tag(work_id, tag_id, justification_md, alias) VALUES (?, ?, ?, ?)",
                  (work_id, target_id, reason, alias or other["name"]))


@bp.post("/tags/<int:tag_id>/merge")
def tag_merge(tag_id):
    tag = get_tag_or_404(tag_id)
    others = merge_candidates(tag_id)
    with db() as c:
        for t in others:
            merge_tag(c, tag_id, t["id"])
    if others:
        flash(f"Merged {', '.join(t['name'] for t in others)} into {tag['name']}.")
    return redirect(url_for(".tag_page", tag_id=tag_id))


@bp.post("/tags/<int:tag_id>/delete")
def tag_delete(tag_id):
    tag = get_tag_or_404(tag_id)
    with db() as c:
        c.execute("DELETE FROM tag WHERE id = ?", (tag_id,))
    flash(f"Deleted the tag {tag['name']}.")
    return redirect(url_for(".tags_page"))


def read_category_form(errors, current_id=None):
    name = " ".join((request.form.get("name") or "").split())[:60]
    color = (request.form.get("color") or "").lower()
    if not name:
        errors.append("A category needs a name.")
    elif db().execute("SELECT 1 FROM tag_category WHERE name = ? AND id IS NOT ?", (name, current_id)).fetchone():
        errors.append(f"There's already a category called “{name}”.")
    if not HEX_COLOR.fullmatch(color):
        color = UNCATEGORIZED_COLOR
    return name, color, (request.form.get("description_md") or "").strip() or None


@bp.post("/categories")
def category_create():
    errors = []
    name, color, description = read_category_form(errors)
    if errors:
        flash(errors[0])
        return redirect(url_for(".tags_page"))
    with db() as c:
        cat_id = c.execute("""INSERT INTO tag_category(name, color, description_md, position)
                              VALUES (?, ?, ?, (SELECT coalesce(max(position) + 1, 0) FROM tag_category))""",
                           (name, color, description)).lastrowid
    return redirect(url_for(".tags_page") + f"#category-{cat_id}")


@bp.post("/categories/<int:cat_id>")
def category_update(cat_id):
    if not db().execute("SELECT 1 FROM tag_category WHERE id = ?", (cat_id,)).fetchone():
        abort(404)
    errors = []
    name, color, description = read_category_form(errors, cat_id)
    if errors:
        flash(errors[0] + " Nothing was changed.")
    else:
        with db() as c:
            c.execute("UPDATE tag_category SET name = ?, color = ?, description_md = ? WHERE id = ?",
                      (name, color, description, cat_id))
    return redirect(url_for(".tags_page") + f"#category-{cat_id}")


@bp.post("/categories/<int:cat_id>/delete")
def category_delete(cat_id):
    row = db().execute("SELECT name FROM tag_category WHERE id = ?", (cat_id,)).fetchone()
    if row is None:
        abort(404)
    with db() as c:
        c.execute("DELETE FROM tag_category WHERE id = ?", (cat_id,))
    flash(f"Deleted the category {row['name']}. Its tags are now Uncategorized.")
    return redirect(url_for(".tags_page"))


@bp.post("/categories/order")
def category_order():
    """Categories in the order they were dragged into; any left out keep their place after them."""
    known = [r[0] for r in db().execute("SELECT id FROM tag_category ORDER BY position, name")]
    sent = [int(x) for x in request.form.getlist("order") if x.isdigit() and int(x) in known]
    with db() as c:
        for pos, cat_id in enumerate(dict.fromkeys(sent + known)):
            c.execute("UPDATE tag_category SET position = ? WHERE id = ?", (pos, cat_id))
    if request.headers.get("X-Partial"):
        return "", 204
    return redirect(url_for(".tags_page"))


# ------------------------------------------------------------------ files

CHANGELOG_PATH = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def hide_empty_unreleased(text):
    """Drop the "Unreleased" heading when nothing has been added under it yet."""
    return re.sub(r"^## Unreleased\s*(?=^## |\Z)", "", text, flags=re.M)


@bp.get("/changelog")
def changelog():
    text = hide_empty_unreleased(CHANGELOG_PATH.read_text(encoding="utf-8"))
    return render_template("changelog.html", text=text)


@bp.get("/credits")
def credits():
    return render_template("credits.html")


@bp.get("/media/<path:rel>")
def media(rel):
    # Only files inside images/ are served. Reject any "..", backslash or empty part outright,
    # because normalizing "images/../journal.db" would otherwise reach the database.
    parts = rel.split("/")
    if (len(parts) < 2 or parts[0] != "images" or "\\" in rel
            or any(p in ("", ".", "..") for p in parts)):
        abort(404)
    return send_from_directory(current_app.config["DATA_DIR"], rel, max_age=31536000)


@bp.app_errorhandler(404)
def not_found(_e):
    return render_template("message.html", title="Not found",
                           message="That page doesn't exist. It may have been deleted."), 404


@bp.app_errorhandler(413)
def too_large(_e):
    return render_template("message.html", title="Upload too large",
                           message="That upload is over 200 MB in total. Post fewer images at once."), 413


@bp.app_errorhandler(sqlite3.IntegrityError)
def integrity_error(e):
    current_app.logger.warning("Integrity error: %s", e)
    return render_template("message.html", title="That change wasn't saved",
                           message=f"The journal rejected it to protect your data ({e}). Go back and try again."), 400
