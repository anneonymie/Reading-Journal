"""Tests for the web app. Run with:  python3 test_app.py

Each test starts the app on a fresh temporary data folder and uses it the
way a browser would (filling in forms, uploading files). The folder is deleted
straight after the test; a test that leaves a file in it open fails.
"""
import gc
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from journal import VERSION, create_app
from journal import db as dbmod
from journal.db import connect


def png(color=(200, 50, 50), size=(40, 60)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    buf.seek(0)
    return buf


OLD_SCHEMAS = Path(__file__).parent / "old_schemas"


class App:
    instances = []   # deleted by cleanup() after each test

    def __init__(self, old_schema=None, before=None):
        self.tmp = tempfile.TemporaryDirectory()
        App.instances.append(self)
        if old_schema:   # start from a journal made by an earlier release, with before(conn) adding data
            conn = connect(Path(self.tmp.name) / "journal.db")
            try:
                conn.executescript((OLD_SCHEMAS / old_schema).read_text(encoding="utf-8"))
                if before:
                    before(conn)
                conn.commit()
            finally:
                conn.close()
        self.app = create_app(self.tmp.name, testing=True)
        self.client = self.app.test_client()

    def db(self):
        return connect(self.app.config["DB_PATH"])

    def db_rows(self, sql, args=()):
        conn = self.db()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def one(self, sql, args=()):
        conn = self.db()
        try:
            row = conn.execute(sql, args).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def add_work(self, **fields):
        data = {"title": "Test Manga", "format_code": "manga", "length_unit": "chapter", "status": "reading"}
        data.update(fields)
        r = self.client.post("/works/new", data=data, content_type="multipart/form-data")
        assert r.status_code == 302, r.get_data(as_text=True)[:2000]
        return int(re.search(r"/works/(\d+)", r.headers["Location"]).group(1))

    def post_entry(self, work_id, expect=302, **fields):
        r = self.client.post(f"/works/{work_id}/entries", data=fields, content_type="multipart/form-data")
        assert r.status_code == expect, (r.status_code, r.get_data(as_text=True)[:2000])
        return r


def cleanup(strict=True):
    """Delete the data folders the last test made.

    On Windows an open database or file can't be deleted, so with strict=True
    a leftover open handle fails the test instead of leaving the folder behind.
    """
    error = None
    while App.instances:
        tmp = App.instances.pop().tmp
        try:
            tmp.cleanup()
        except OSError as e:
            error = error or e
            gc.collect()   # the leaked handle is garbage once the test returns; free it so the folder still goes
            shutil.rmtree(tmp.name, ignore_errors=True)
    if strict and error:
        raise RuntimeError(f"left a file open in its data folder ({error})")


# ---------------------------------------------------------------- works

def test_pages_load():
    a = App()
    wid = a.add_work()
    for url in ("/", "/works/new", f"/works/{wid}", f"/works/{wid}/edit", f"/works/{wid}/delete", "/?status=reading",
                "/tags", "/tags/1"):
        assert a.client.get(url).status_code == 200, url
    assert a.client.get("/works/999").status_code == 404

def test_foreign_keys_on_every_connection():
    a = App()
    assert a.one("PRAGMA foreign_keys") == 1

def test_add_work_with_everything():
    a = App()
    wid = a.add_work(title="Lantern", length_total="120", creator_name=["Mori", "mori", "Aki", "Ren"],
                     creator_author=["0", "1", "2"], creator_artist=["3"],
                     alt_title=["Ranta", "Lantern", "ranta", ""],
                     source_link=["https://anilist.co/manga/12345/Lantern",
                                  "https://www.mangaupdates.com/series/pm5ww2j/lantern"], cover=(png(), "cover.png"))
    assert a.one("SELECT length_total FROM work WHERE id = ?", (wid,)) == 120
    assert a.one("SELECT COUNT(*) FROM work_creator WHERE work_id = ?", (wid,)) == 3   # duplicate Mori dropped
    assert a.one("SELECT COUNT(*) FROM work_alt_title WHERE work_id = ?", (wid,)) == 1   # same as title, repeat and blank dropped
    assert a.one("SELECT external_id FROM work_source_id WHERE source_code = 'anilist'") == "12345"
    assert a.one("SELECT external_id FROM work_source_id WHERE source_code = 'mangaupdates'") == "pm5ww2j"
    path = a.one("SELECT i.file_path FROM work w JOIN image i ON i.id = w.cover_image_id")
    assert (Path(a.tmp.name) / path).is_file()
    with a.client.get(f"/media/{path}") as r:   # closing releases the image file
        assert r.status_code == 200

def test_work_page_header_and_details():
    a = App()
    wid = a.add_work(title="Lantern", format_code="manhwa", creator_name=["Mori", "Aki"],
                     description_md="A *quiet* story.", alt_title=["Ranta"])
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    head = re.search(r'<header class="work-head">(.*?)</header>', page, re.S).group(1)
    details = re.search(r"<summary>Details</summary>(.*?)</details>", page, re.S).group(1)
    assert "Manhwa by Aki and Mori" in head
    assert head.index("Manhwa by") < head.index("A <em>quiet</em> story.")   # creators, then description
    assert "Ranta" not in head and "<dt>Alternate titles</dt><dd>Ranta</dd>" in details
    assert "quiet" not in details

def creators_line(a, wid):
    meta = re.search(r'<p class="work-meta">(.*?)</p>', a.client.get(f"/works/{wid}").get_data(as_text=True), re.S)
    return " ".join(meta.group(1).split())

def creator_roles(a, wid):
    conn = a.db()
    try:
        return conn.execute("""SELECT c.name, wc.role FROM work_creator wc JOIN creator c ON c.id = wc.creator_id
                               WHERE wc.work_id = ? ORDER BY c.name, wc.role""", (wid,)).fetchall()
    finally:
        conn.close()

def test_creator_roles_shown_once_per_person():
    a = App()
    # Mori is typed twice (different capitals) with a different role each time
    wid = a.add_work(format_code="manhwa", creator_name=["Mori", "Ren", "Asdf", "mori"],
                     creator_author=["0"], creator_artist=["1", "3"])
    assert creators_line(a, wid) == "Manhwa by Mori (Writer and Artist), Ren (Artist) and Asdf"
    assert [tuple(r) for r in creator_roles(a, wid)] == [
        ("Asdf", "unspecified"), ("Mori", "artist"), ("Mori", "author"), ("Ren", "artist")]

def test_creator_without_role():
    a = App()
    wid = a.add_work(format_code="manhwa", creator_name=["Asdf"])
    assert creators_line(a, wid) == "Manhwa by Asdf"

def test_edit_form_keeps_creators_and_roles():
    a = App()
    wid = a.add_work(creator_name=["Mori", "Asdf"], creator_author=["0"], creator_artist=["0"])
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    shown, spare = form.split("<noscript>")[:2]   # the first spare row is the creators'
    rows = re.findall(r'<div class="creator-row".*?</div>', shown, re.S)
    assert len(rows) == 2   # just the two people: no blank rows
    assert 'value="Mori"' in rows[0] and rows[0].count("checked") == 2 and "Role (optional):" in rows[0]
    assert 'value="Asdf"' in rows[1] and "checked" not in rows[1]
    # without JavaScript there's no Add button, so one blank row hides in <noscript>
    assert 'name="creator_name" value=""' in spare and 'value="2"' in spare.split("</noscript>")[0]
    # a role the form doesn't manage, as an import might add
    conn = a.db()
    with conn:
        conn.execute("INSERT INTO creator(name) VALUES ('Kei')")
        conn.execute("INSERT INTO work_creator SELECT ?, id, 'translator' FROM creator WHERE name = 'Kei'", (wid,))
    conn.close()
    # untick Mori's artist role; a tick on a blank row is ignored
    r = a.client.post(f"/works/{wid}/edit", data={"title": "Test Manga", "format_code": "manga",
                      "length_unit": "chapter", "creator_name": ["Mori", "Asdf", ""],
                      "creator_author": ["0"], "creator_artist": ["2"]}, content_type="multipart/form-data")
    assert r.status_code == 302
    assert [tuple(r) for r in creator_roles(a, wid)] == [
        ("Asdf", "unspecified"), ("Kei", "translator"), ("Mori", "author")]

def test_new_work_form_has_one_blank_creator_row():
    a = App()
    shown = a.client.get("/works/new").get_data(as_text=True).split("<noscript>")[0]
    rows = re.findall(r'<div class="creator-row".*?</div>', shown, re.S)
    assert len(rows) == 1 and 'value=""' in rows[0]

def test_creators_kept_when_form_has_errors():
    a = App()
    r = a.client.post("/works/new", data={"title": "", "format_code": "manga", "status": "tbr",
                                          "creator_name": ["Mori"], "creator_artist": ["0"]})
    rows = re.findall(r'<div class="creator-row".*?</div>', r.get_data(as_text=True), re.S)
    assert r.status_code == 400 and 'value="Mori"' in rows[0] and rows[0].count("checked") == 1

def test_alternate_titles_one_per_row():
    a = App()
    wid = a.add_work(alt_title=["Ranta", "Ranta no Hi"])
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    shown, spare = form.split('<legend>Alternate titles</legend>')[1].split("<noscript>")[:2]
    assert re.findall(r'name="alt_title" value="([^"]*)"', shown) == ["Ranta", "Ranta no Hi"]
    assert 'name="alt_title" value=""' in spare   # one blank row for adding without JavaScript
    assert a.client.get("/works/new").get_data(as_text=True).count('name="alt_title" value=""') == 2   # row + spare

def work_dates(a, wid):
    conn = a.db()
    try:
        return tuple(conn.execute("SELECT pub_start, pub_end FROM work WHERE id = ?", (wid,)).fetchone())
    finally:
        conn.close()

def test_publication_dates_from_year_and_month():
    a = App()
    wid = a.add_work(pub_start_year="2019", pub_start_month="04", pub_end_year="2023")
    assert work_dates(a, wid) == ("2019-04", "2023")
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    assert 'name="pub_start_year" value="2019"' in form and '<option value="04" selected>04 April' in form
    # Started April 2019, Ended 2019 is fine: only the year is known for the end
    a.client.post(f"/works/{wid}/edit", data={"title": "T", "format_code": "manga", "pub_start_year": "2019",
                  "pub_start_month": "04", "pub_end_year": "2019"}, content_type="multipart/form-data")
    assert work_dates(a, wid) == ("2019-04", "2019")

def test_publication_date_mistakes_rejected():
    a = App()
    for data, message in [({"pub_start_month": "04"}, "add a year to go with the month"),
                          ({"pub_start_year": "19"}, "four digits"),
                          ({"pub_start_year": "2020", "pub_end_year": "2019"}, "Ended can&#39;t be before Started"),
                          ({"pub_start_year": "2020", "pub_start_month": "05",
                            "pub_end_year": "2020", "pub_end_month": "03"}, "Ended can&#39;t be before Started")]:
        r = a.client.post("/works/new", data={"title": "x", "format_code": "manga", "status": "tbr", **data})
        assert r.status_code == 400 and message in r.get_data(as_text=True), data
    assert a.one("SELECT COUNT(*) FROM work") == 0

def test_old_free_text_publication_date_kept():
    a = App()
    wid = a.add_work()
    conn = a.db()
    with conn:
        conn.execute("UPDATE work SET pub_start = 'Spring 2019' WHERE id = ?", (wid,))
    conn.close()
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    assert "Saved as “Spring 2019”" in form
    legacy = re.search(r'name="pub_start_legacy" value="([^"]*)"', form).group(1)
    base = {"title": "T", "format_code": "manga", "pub_start_legacy": legacy}
    a.client.post(f"/works/{wid}/edit", data=base, content_type="multipart/form-data")
    assert work_dates(a, wid) == ("Spring 2019", None)   # saving without a year keeps it
    a.client.post(f"/works/{wid}/edit", data={**base, "pub_start_year": "2019"}, content_type="multipart/form-data")
    assert work_dates(a, wid) == ("2019", None)          # picking a year replaces it

def test_work_page_year_and_open_sections():
    a = App()
    wid = a.add_work(title="Wolf in the House", pub_start_year="2017", pub_start_month="06")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert '<h1>Wolf in the House <span class="work-year">(2017)</span></h1>' in page
    assert page.count('<details class="panel" open') == 3   # notes, review and details
    assert "Reading status" in page
    no_year = a.add_work(title="Undated")
    assert "<h1>Undated</h1>" in a.client.get(f"/works/{no_year}").get_data(as_text=True)

def test_new_work_logs_initial_status():
    a = App()
    wid = a.add_work(status="tbr")
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "tbr"
    assert a.one("SELECT status_to FROM journal_entry WHERE work_id = ? AND kind = 'status'", (wid,)) == "tbr"

def test_unit_defaults_to_format():
    a = App()
    wid = a.add_work(format_code="light_novel", length_unit="")
    assert a.one("SELECT length_unit FROM work WHERE id = ?", (wid,)) == "volume"

def test_work_form_validation_keeps_input():
    a = App()
    r = a.client.post("/works/new", data={"title": "", "format_code": "scroll", "length_total": "-3",
                                          "description_md": "keep me", "status": "reading"})
    body = r.get_data(as_text=True)
    assert r.status_code == 400
    assert "Title is required" in body and "Choose a format" in body and "Total length" in body
    assert "keep me" in body
    assert a.one("SELECT COUNT(*) FROM work") == 0

def test_duplicate_source_id_rejected_with_link():
    a = App()
    first = a.add_work(title="First", source_link=["https://anilist.co/manga/555"])
    r = a.client.post("/works/new", data={"title": "Second", "format_code": "manga", "status": "tbr",
                                          "source_link": ["anilist.co/manga/555"]})
    body = r.get_data(as_text=True)
    assert r.status_code == 400 and f"/works/{first}" in body and "already used by" in body
    assert a.one("SELECT COUNT(*) FROM work") == 1

def test_source_links_recognized_by_site():
    a = App()
    wid = a.add_work(source_link=["https://archiveofourown.org/works/42/chapters/7", "",
                                  "https://www.mangaupdates.com/series/pm5ww2j/lantern"])
    conn = a.db()
    try:
        assert dict(conn.execute("SELECT source_code, external_id FROM work_source_id WHERE work_id = ?",
                                 (wid,)).fetchall()) == {"ao3": "42", "mangaupdates": "pm5ww2j"}
    finally:
        conn.close()
    # the edit form shows them as links, in site order
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    assert re.findall(r'name="source_link" value="([^"]+)"', form) == [
        "https://www.mangaupdates.com/series/pm5ww2j", "https://archiveofourown.org/works/42"]

def test_bad_source_links_rejected():
    a = App()
    for links, message in [(["https://example.com/works/1"], "isn&#39;t a link to a work on AniList, MangaUpdates or AO3"),
                           (["555"], "Paste the whole link"),   # a bare number could be from any site
                           (["https://anilist.co/manga/1", "https://anilist.co/manga/2"], "only have one AniList link")]:
        r = a.client.post("/works/new", data={"title": "x", "format_code": "manga", "status": "tbr", "source_link": links})
        body = r.get_data(as_text=True)
        assert r.status_code == 400 and message in body, links
        assert all(f'value="{link}"' in body for link in links)   # what was typed is kept
    # the same link twice is just a repeat, not a conflict
    a.add_work(source_link=["https://anilist.co/manga/1", "anilist.co/manga/1"])
    assert a.one("SELECT COUNT(*) FROM work_source_id") == 1

def work_publisher_names(a, wid):
    conn = a.db()
    try:
        return [r[0] for r in conn.execute("""SELECT p.name FROM work_publisher wp JOIN publisher p ON p.id = wp.publisher_id
                                              WHERE wp.work_id = ? ORDER BY wp.position""", (wid,))]
    finally:
        conn.close()

def test_several_publishers():
    a = App()
    wid = a.add_work(publisher=["Kodansha", "", "Yen Press", "kodansha"])
    assert work_publisher_names(a, wid) == ["Kodansha", "Yen Press"]   # in order, repeats dropped
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert "<dt>Publishers</dt><dd>Kodansha<br>Yen Press</dd>" in page
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    assert re.findall(r'name="publisher" value="([^"]+)"', form) == ["Kodansha", "Yen Press"]
    # a second work shares the publisher, whatever the capitals
    other = a.add_work(publisher=["KODANSHA"])
    assert work_publisher_names(a, other) == ["Kodansha"] and a.one("SELECT COUNT(*) FROM publisher") == 2
    # reordering and removing
    a.client.post(f"/works/{wid}/edit", data={"title": "T", "format_code": "manga", "publisher": ["Yen Press"]},
                  content_type="multipart/form-data")
    assert work_publisher_names(a, wid) == ["Yen Press"]
    assert "<dt>Publisher</dt><dd>Yen Press</dd>" in a.client.get(f"/works/{wid}").get_data(as_text=True)

def test_required_fields_marked():
    a = App()
    form = a.client.get("/works/new").get_data(as_text=True)
    assert 'Title <span class="required" aria-hidden="true">*</span>' in form
    assert 'Format <span class="required" aria-hidden="true">*</span>' in form
    assert form.count('class="required"') == 3   # the two fields and the key

def test_not_an_image_rejected():
    a = App()
    r = a.client.post("/works/new", data={"title": "x", "format_code": "manga", "status": "tbr",
                                          "cover": (io.BytesIO(b"not an image"), "cover.png")},
                      content_type="multipart/form-data")
    assert r.status_code == 400 and "an image the journal can read" in r.get_data(as_text=True)
    assert a.one("SELECT COUNT(*) FROM work") == 0

def test_edit_work_and_unit_change_clears_progress():
    a = App()
    wid = a.add_work(source_link=["https://anilist.co/manga/1"])
    a.post_entry(wid, body="hi", progress="12")
    r = a.client.post(f"/works/{wid}/edit", data={"title": "Renamed", "format_code": "manga",
                                                  "length_unit": "volume", "source_link": ["https://anilist.co/manga/1"]},
                      content_type="multipart/form-data", follow_redirects=True)
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and "Renamed" in body and "cleared" in body
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) is None
    assert a.one("SELECT progress_valid FROM journal_entry_progress WHERE work_id = ? AND progress_value IS NOT NULL", (wid,)) == 0
    assert a.one("SELECT external_id FROM work_source_id WHERE work_id = ?", (wid,)) == "1"   # own ID isn't a conflict

def test_remove_cover_button():
    a = App()
    wid = a.add_work(cover=(png(), "cover.png"))
    form = a.client.get(f"/works/{wid}/edit").get_data(as_text=True)
    assert 'id="remove-cover" name="remove_cover"' in form and 'for="remove-cover" class="remove-cover"' in form
    edit = {"title": "Test Manga", "format_code": "manga", "length_unit": "chapter"}
    # a new upload replaces the cover without ticking remove
    a.client.post(f"/works/{wid}/edit", data={**edit, "cover": (png((0, 0, 255)), "new.png")},
                  content_type="multipart/form-data")
    assert a.one("SELECT COUNT(*) FROM image") == 2
    new = a.one("SELECT cover_image_id FROM work WHERE id = ?", (wid,))
    assert new == a.one("SELECT max(id) FROM image")
    a.client.post(f"/works/{wid}/edit", data={**edit, "remove_cover": "1"}, content_type="multipart/form-data")
    assert a.one("SELECT cover_image_id FROM work WHERE id = ?", (wid,)) is None
    assert 'id="remove-cover"' not in a.client.get(f"/works/{wid}/edit").get_data(as_text=True)

def test_delete_work():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x")
    assert a.client.post(f"/works/{wid}/delete").status_code == 302
    assert a.one("SELECT COUNT(*) FROM work") == 0
    assert a.one("SELECT COUNT(*) FROM journal_entry") == 0
    assert a.one("SELECT COUNT(*) FROM status_event") == 0

# ---------------------------------------------------------------- journal

def test_post_entry_with_images_and_progress():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="Chapter **one**", progress="1", images=[(png(), "a.png"), (png((0, 0, 255)), "b.png")])
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 1
    assert a.one("SELECT COUNT(*) FROM journal_entry_image") == 2
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert "<strong>one</strong>" in page and "Ch 1" in page

def image_json(r):
    assert r.status_code == 200, (r.status_code, r.get_data(as_text=True)[:500])
    return r.get_json()

def test_image_viewer_edits_caption_tags_and_switches():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="look", images=[(png(), "a.png"), (png((0, 0, 255)), "b.png")])
    one_id, two_id = [r[0] for r in a.db_rows("SELECT image_id FROM journal_entry_image ORDER BY position")]
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert f'data-shot="{one_id}"' in page and 'id="image-data"' in page and "data-viewer" in page
    assert 'target="_blank"' not in page   # images open in the viewer
    url = f"/works/{wid}/images/{one_id}"
    got = image_json(a.client.post(url, data={"caption_md": "  so **pretty**  "}))
    assert got["image"]["caption_md"] == "so **pretty**" and "<strong>pretty</strong>" in got["image"]["caption_html"]
    got = image_json(a.client.post(url, data={"caption_md": "<script>x</script>"}))
    assert "<script>" not in got["image"]["caption_html"]   # raw HTML is shown as text
    got = image_json(a.client.post(url, data={"spoiler": "1"}))
    assert got["image"]["spoiler"] and not got["image"]["blur"]
    got = image_json(a.client.post(f"{url}/tags", data={"name": "Childhood"}))   # a new tag, uncategorized
    tag_id = a.one("SELECT id FROM tag WHERE name = 'Childhood'")
    assert [t["id"] for t in got["image"]["tags"]] == [tag_id] and a.one("SELECT category_id FROM tag WHERE id = ?", (tag_id,)) is None
    suggestions = a.client.get(f"/tags/suggest?q=Childhood&image={one_id}").get_json()
    assert suggestions[0]["on_work"]
    got = image_json(a.client.post(f"{url}/tags/{tag_id}/remove"))
    assert got["image"]["tags"] == []
    # An image from another work's journal can't be edited from this one.
    other = a.add_work(title="Other")
    assert a.client.post(f"/works/{other}/images/{one_id}", data={"spoiler": "0"}).status_code == 404
    assert a.one("SELECT spoiler FROM image WHERE id = ?", (one_id,)) == 1

def test_starring_adds_to_highlights_in_order():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, images=[(png(), "a.png"), (png((0, 0, 255)), "b.png")])
    one_id, two_id = [r[0] for r in a.db_rows("SELECT image_id FROM journal_entry_image ORDER BY position")]
    assert image_json(a.client.post(f"/works/{wid}/images/{two_id}", data={"starred": "1"}))["highlights"] == [two_id]
    got = image_json(a.client.post(f"/works/{wid}/images/{one_id}", data={"starred": "1"}))
    assert got["highlights"] == [two_id, one_id] and got["image"]["starred"]   # new ones go at the end
    r = a.client.post(f"/works/{wid}/highlights/order", data={"image": [str(one_id), str(two_id)]})
    assert image_json(r)["highlights"] == [one_id, two_id]
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert "data-highlights-strip" in page and 'data-highlights hidden' not in page
    assert image_json(a.client.post(f"/works/{wid}/images/{one_id}", data={"starred": "0"}))["highlights"] == [two_id]
    # Deleting the entry takes its images out of Highlights.
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    a.client.post(f"/entries/{eid}/delete")
    assert a.one("SELECT COUNT(*) FROM work_gallery") == 0

def test_safe_mode_toggle():
    a = App()
    page = a.client.get("/").get_data(as_text=True)
    assert 'title="Toggle safe mode"' in page and 'aria-pressed="false"' in page and "🔓" in page
    with a.client.post("/safe-mode", data={"back": "/tags?x=1"}, follow_redirects=True) as r:
        body = r.get_data(as_text=True)
        assert r.request.path == "/tags" and "Safe mode is now on." in body and "🔒" in body
    assert a.one("SELECT value FROM app_setting WHERE key = 'safe_mode'") == "1"
    with a.client.post("/safe-mode", data={"back": "//elsewhere.example"}, follow_redirects=True) as r:
        assert r.request.path == "/" and "Safe mode is now off." in r.get_data(as_text=True)   # only back to a journal page
    assert a.one("SELECT value FROM app_setting WHERE key = 'safe_mode'") == "0"

def test_image_cw_box_and_work_cws():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, images=[(png(), "a.png")])
    iid = a.one("SELECT image_id FROM journal_entry_image")
    vid = a.one("SELECT id FROM tag WHERE name = 'Violence'")
    a.client.post(f"/works/{wid}/tags", data={"name": "Violence"})
    url = f"/works/{wid}/images/{iid}/tags"
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert '"work_cws": [{"color"' in page and 'class="shot veiled"' not in page   # the work's CW doesn't blur it
    # The CW box finds content warnings only, and won't add or create anything else.
    names = [s["name"] for s in a.client.get(f"/tags/suggest?q=e&cw=1&image={iid}").get_json()]
    assert names and all(a.one("SELECT 1 FROM tag_cw cw JOIN tag t ON t.id = cw.tag_id WHERE t.name = ?", (n,)) for n in names)
    r = a.client.post(url, data={"name": "Childhood Friends", "cw": "1"})
    assert r.status_code == 400 and "isn't a content warning" in r.get_json()["error"]
    r = a.client.post(url, data={"name": "Brand New", "cw": "1"})
    assert r.status_code == 400 and a.one("SELECT COUNT(*) FROM tag WHERE name = 'Brand New'") == 0
    got = image_json(a.client.post(url, data={"name": "Violence", "cw": "1"}))
    assert got["image"]["blur"] and [t["name"] for t in got["work_cws"]] == ["Violence"]
    assert 'class="shot veiled"' in a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert not image_json(a.client.post(f"{url}/{vid}/remove"))["image"]["blur"]

def test_safe_mode_blurs_images_by_their_works_cw():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, images=[(png(), "a.png")])
    iid = a.one("SELECT image_id FROM journal_entry_image")
    page = lambda: a.client.get(f"/works/{wid}").get_data(as_text=True)
    a.client.post(f"/works/{wid}/tags", data={"name": "Violence"})   # a default CW, set to blur
    assert 'class="shot veiled"' not in page()
    got = image_json(a.client.post(f"/works/{wid}/images/{iid}", data={"spoiler": "0"}))["image"]
    assert not got["inherited"]   # no blur override to offer while safe mode is off
    a.client.post("/safe-mode", data={"back": "/"})
    assert 'class="shot veiled"' in page()
    got = image_json(a.client.post(f"/works/{wid}/images/{iid}", data={"blur_override": "1"}))["image"]
    assert got["inherited"] and not got["blur"] and got["cw_tags"] == ["Violence"]
    assert 'class="shot veiled"' not in page()
    a.client.post(f"/works/{wid}/images/{iid}", data={"spoiler": "1"})
    assert 'class="shot veiled"' in page()   # spoilered

def test_edit_tag_blur_switch():
    a = App()
    vid = a.one("SELECT id FROM tag WHERE name = 'Violence'")
    form = {"name": "Violence", "category": "", "cw": "1", "cw_blur_sent": "1"}
    a.client.post(f"/tags/{vid}", data=form)
    assert a.one("SELECT blur FROM cw_setting WHERE tag_id = ?", (vid,)) == 0
    a.client.post(f"/tags/{vid}", data=dict(form, cw_blur="1"))
    assert a.one("SELECT blur FROM cw_setting WHERE tag_id = ?", (vid,)) == 1
    page = a.client.get(f"/tags/{vid}").get_data(as_text=True)
    assert 'name="cw_blur"' in page and "Blur images with this content warning" in page
    # A tag pop-up on a work doesn't send Blur, so it leaves the setting alone.
    a.client.post(f"/tags/{vid}", data=form)
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Violence"})
    a.client.post(f"/works/{wid}/tags/{vid}", data={"category": "", "cw": "1"})
    assert a.one("SELECT blur FROM cw_setting WHERE tag_id = ?", (vid,)) == 0

def test_same_image_stored_once():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, images=[(png(), "a.png")])
    a.post_entry(wid, images=[(png(), "copy.png")])
    assert a.one("SELECT COUNT(*) FROM image") == 1
    assert a.one("SELECT COUNT(*) FROM journal_entry_image") == 2

def test_empty_entry_rejected():
    a = App()
    wid = a.add_work()
    r = a.post_entry(wid, expect=400, body="   ", progress="")
    assert "Write something" in r.get_data(as_text=True)

def test_bad_progress_keeps_text():
    a = App()
    wid = a.add_work()
    r = a.post_entry(wid, expect=400, body="my thoughts", progress="twelve")
    body = r.get_data(as_text=True)
    assert "Progress must be a number" in body and "my thoughts" in body
    assert a.one("SELECT COUNT(*) FROM journal_entry WHERE kind = 'note'") == 0

def test_bad_image_posts_nothing():
    a = App()
    wid = a.add_work()
    r = a.post_entry(wid, expect=400, body="keep", images=[(png(), "ok.png"), (io.BytesIO(b"junk"), "bad.png")])
    assert "keep" in r.get_data(as_text=True)
    assert a.one("SELECT COUNT(*) FROM journal_entry WHERE kind = 'note'") == 0
    assert a.one("SELECT COUNT(*) FROM image") == 0

def test_raw_html_is_not_run():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="<script>alert(1)</script> [x](javascript:alert(1))")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert "<script>alert(1)" not in page and 'href="javascript:' not in page

def test_backdated_entry():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="old", posted_at="2024-03-05T08:00:00Z")
    assert a.one("SELECT posted_at FROM journal_entry WHERE body_md = 'old'") == "2024-03-05T08:00:00Z"
    a.post_entry(wid, expect=400, body="bad date", posted_at="2024-3-5T08:00:00Z")

def test_progress_prefilled_in_composer():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x", progress="22.5")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert re.search(r'name="progress" inputmode="decimal" autocomplete="off" value="22.5"', page)

def test_edit_entry_rules():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="tyop", progress="120", images=[(png(), "a.png")])
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    a.client.post(f"/works/{wid}/progress", data={"progress": "0"})          # reread reset
    # fixing a typo without touching progress must not move the work back to 120
    r = a.client.post(f"/entries/{eid}/edit", data={"body": "typo", "progress": "120",
                                                    "posted_at": a.one("SELECT posted_at FROM journal_entry WHERE id = ?", (eid,))},
                      content_type="multipart/form-data")
    assert r.status_code == 302
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 0
    assert a.one("SELECT edited_at IS NOT NULL FROM journal_entry WHERE id = ?", (eid,)) == 1
    # raising progress in an edit doesn't move the work either: the journal is a log
    a.client.post(f"/entries/{eid}/edit", data={"body": "typo", "progress": "130"}, content_type="multipart/form-data")
    assert a.one("SELECT progress_value FROM journal_entry WHERE id = ?", (eid,)) == 130
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 0
    # removing the image and adding another
    img = a.one("SELECT image_id FROM journal_entry_image WHERE entry_id = ?", (eid,))
    a.client.post(f"/entries/{eid}/edit", data={"body": "typo", "progress": "130", "remove_image": str(img),
                                                "images": [(png((1, 2, 3)), "n.png")]}, content_type="multipart/form-data")
    conn = a.db()
    try:
        rows = conn.execute("SELECT image_id FROM journal_entry_image WHERE entry_id = ?", (eid,)).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1 and rows[0][0] != img
    # emptying everything is refused
    r = a.client.post(f"/entries/{eid}/edit", data={"body": "", "progress": "",
                                                    "remove_image": str(rows[0][0])}, content_type="multipart/form-data")
    assert r.status_code == 400

def entry_image_ids(a, eid):
    conn = a.db()
    try:
        return [r[0] for r in conn.execute(
            "SELECT image_id FROM journal_entry_image WHERE entry_id = ? ORDER BY position", (eid,))]
    finally:
        conn.close()

def test_edit_entry_reorders_images():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x", images=[(png((1, 1, 1)), "a.png"), (png((2, 2, 2)), "b.png"), (png((3, 3, 3)), "c.png")])
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    first, second, third = entry_image_ids(a, eid)
    page = a.client.get(f"/entries/{eid}/edit").get_data(as_text=True)
    assert re.findall(r'name="image_order" value="(\d+)"', page) == [str(first), str(second), str(third)]
    # move the last image to the front and add a new one, which goes at the end
    a.client.post(f"/entries/{eid}/edit", data={"body": "x", "image_order": [str(third), str(first), str(second)],
                                                "images": [(png((4, 4, 4)), "d.png")]}, content_type="multipart/form-data")
    order = entry_image_ids(a, eid)
    assert order[:3] == [third, first, second] and len(order) == 4
    # removing one keeps the others in order
    a.client.post(f"/entries/{eid}/edit", data={"body": "x", "image_order": [str(i) for i in order],
                                                "remove_image": str(first)}, content_type="multipart/form-data")
    assert entry_image_ids(a, eid) == [third, second, order[3]]

def test_edit_entry_places_new_images_among_saved_ones():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x", images=[(png((1, 1, 1)), "a.png"), (png((2, 2, 2)), "b.png")])
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    first, second = entry_image_ids(a, eid)
    page = a.client.get(f"/entries/{eid}/edit").get_data(as_text=True)
    assert f'data-remove="{first}"' in page and 'type="checkbox"' not in page   # an × button, not a tick box
    # "new:n" is the n-th uploaded file; it can go anywhere among the saved images
    a.client.post(f"/entries/{eid}/edit",
                  data={"body": "x", "image_order": ["new:1", str(second), "new:0", str(first)],
                        "images": [(png((3, 3, 3)), "c.png"), (png((4, 4, 4)), "d.png")]},
                  content_type="multipart/form-data")
    ids = entry_image_ids(a, eid)
    c_id = a.one("SELECT id FROM image WHERE id NOT IN (?, ?) ORDER BY id LIMIT 1", (first, second))
    d_id = a.one("SELECT max(id) FROM image")
    assert ids == [d_id, second, c_id, first]
    assert a.one("SELECT group_concat(position) FROM (SELECT position FROM journal_entry_image "
                 "WHERE entry_id = ? ORDER BY position)", (eid,)) == "0,1,2,3"
    # removing a saved image while adding one in its place; nonsense order values are ignored
    a.client.post(f"/entries/{eid}/edit",
                  data={"body": "x", "image_order": [str(d_id), "new:0", "new:9", "junk", str(c_id), str(first)],
                        "remove_image": str(second), "images": [(png((5, 5, 5)), "e.png")]},
                  content_type="multipart/form-data")
    e_id = a.one("SELECT max(id) FROM image")
    assert entry_image_ids(a, eid) == [d_id, e_id, c_id, first]
    # uploading a file the entry already has keeps one copy, in its first place
    a.client.post(f"/entries/{eid}/edit",
                  data={"body": "x", "image_order": ["new:0", str(d_id), str(e_id), str(c_id), str(first)],
                        "images": [(png((1, 1, 1)), "a-again.png")]},
                  content_type="multipart/form-data")
    assert entry_image_ids(a, eid) == [first, d_id, e_id, c_id]

def test_edit_entry_page_layout():
    a = App()
    wid = a.add_work(length_total="55")
    a.post_entry(wid, body="x", progress="12")
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    page = a.client.get(f"/entries/{eid}/edit").get_data(as_text=True)
    assert "<h1>Edit Journal Entry</h1>" in page and "of 55 chapters" in page
    assert "+ Add images" in page.split("<legend>Images</legend>")[1].split("</fieldset>")[0]   # inside the box
    assert "You can use Markdown to format your entry" in page
    # no total: a question mark instead
    other = a.add_work()
    a.post_entry(other, body="y", progress="3")
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note' AND work_id = ?", (other,))
    assert "of ? chapters" in a.client.get(f"/entries/{eid}/edit").get_data(as_text=True)

def image_paths_on_page(a, wid, eid):
    """The entry's image files in the order its work page shows them."""
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    entry = page.split(f'id="entry-{eid}"')[1].split("</li>")[0]
    return re.findall(r'<img src="/media/([^"]+)"', entry)

def image_path(a, image_id):
    return a.one("SELECT file_path FROM image WHERE id = ?", (image_id,))

def test_entry_images_shown_in_saved_order():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x", images=[(png((1, 1, 1)), "a.png"), (png((2, 2, 2)), "b.png"), (png((3, 3, 3)), "c.png")])
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    ids = entry_image_ids(a, eid)
    assert ids == sorted(ids)   # posted in the order they were attached
    assert image_paths_on_page(a, wid, eid) == [image_path(a, i) for i in ids]
    a.client.post(f"/entries/{eid}/edit", data={"body": "x", "image_order": [str(i) for i in reversed(ids)]},
                  content_type="multipart/form-data")
    assert image_paths_on_page(a, wid, eid) == [image_path(a, i) for i in reversed(ids)]

def test_edit_entry_bad_image_saves_nothing():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="before", images=[(png((1, 1, 1)), "a.png"), (png((2, 2, 2)), "b.png")])
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    first, second = entry_image_ids(a, eid)
    r = a.client.post(f"/entries/{eid}/edit",
                      data={"body": "after", "remove_image": str(first), "image_order": ["new:0", str(second)],
                            "images": [(io.BytesIO(b"junk"), "bad.png")]}, content_type="multipart/form-data")
    assert r.status_code == 400 and "Nothing was saved" in r.get_data(as_text=True)
    assert a.one("SELECT body_md FROM journal_entry WHERE id = ?", (eid,)) == "before"
    assert entry_image_ids(a, eid) == [first, second]
    assert a.one("SELECT COUNT(*) FROM image") == 2

def test_edit_status_entry_changes_only_its_comment():
    a = App()
    wid = a.add_work(status="reading")
    a.client.post(f"/works/{wid}/status", data={"status": "paused"})
    eid = a.one("SELECT id FROM journal_entry WHERE status_to = 'paused'")
    page = a.client.get(f"/entries/{eid}/edit").get_data(as_text=True)
    assert "<span>Comment</span>" in page and "data-image-input" not in page and 'name="progress"' not in page
    # progress and images sent anyway are ignored
    r = a.client.post(f"/entries/{eid}/edit", data={"body": "Busy month", "progress": "9",
                                                    "images": [(png(), "a.png")]}, content_type="multipart/form-data")
    assert r.status_code == 302
    assert a.one("SELECT body_md FROM journal_entry WHERE id = ?", (eid,)) == "Busy month"
    assert a.one("SELECT progress_value FROM journal_entry WHERE id = ?", (eid,)) is None
    assert a.one("SELECT COUNT(*) FROM image") == 0
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "paused"
    # a status entry can be left with no comment
    a.client.post(f"/entries/{eid}/edit", data={"body": ""}, content_type="multipart/form-data")
    assert a.one("SELECT body_md FROM journal_entry WHERE id = ?", (eid,)) is None
    assert a.one("SELECT COUNT(*) FROM status_event WHERE work_id = ?", (wid,)) == 2

def test_journal_in_date_order():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="written today")
    a.post_entry(wid, body="written long ago", posted_at="2024-03-05T08:00:00Z")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert page.index("written long ago") < page.index("written today")
    # changing an entry's date moves it
    eid = a.one("SELECT id FROM journal_entry WHERE body_md = 'written long ago'")
    a.client.post(f"/entries/{eid}/edit", data={"body": "written long ago", "posted_at": "2099-01-01T00:00:00Z"},
                  content_type="multipart/form-data")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert page.index("written today") < page.index("written long ago")

def test_format_reference_matches_rendering():
    a = App()
    wid = a.add_work()
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    help_box = page.split('<details class="format-help">')[1].split("</details>")[0]
    assert "<code>**bold**</code>" in help_box and "<strong>bold</strong>" in help_box
    assert "<s>strikethrough</s>" in help_box and "<hr" in help_box

def test_delete_entry_keeps_progress():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x", progress="22")
    eid = a.one("SELECT id FROM journal_entry WHERE kind = 'note'")
    assert a.client.post(f"/entries/{eid}/delete").status_code == 302
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 22

def test_mismatched_unit_shows_question_mark():
    a = App()
    wid = a.add_work()
    a.post_entry(wid, body="x", progress="5")
    conn = a.db()
    with conn:
        conn.execute("INSERT INTO journal_entry(work_id, body_md, progress_value, progress_unit) VALUES (?, 'v', 2, 'volume')", (wid,))
    conn.close()
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert 'class="why"' in page and "counts in volumes" in page
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 5

# ---------------------------------------------------------------- tags

def tag_id(a, name):
    return a.one("SELECT id FROM tag WHERE name = ?", (name,))

def work_tag_names(a, wid):
    conn = a.db()
    try:
        return sorted(r[0] for r in conn.execute(
            "SELECT t.name FROM work_tag wt JOIN tag t ON t.id = wt.tag_id WHERE wt.work_id = ?", (wid,)))
    finally:
        conn.close()

def test_add_tags_to_work():
    a = App()
    wid = a.add_work()
    r = a.client.post(f"/works/{wid}/tags", data={"name": "  horror "})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/works/{wid}#tags")
    a.client.post(f"/works/{wid}/tags", data={"name": "yaoi"})                 # an alias finds its tag
    a.client.post(f"/works/{wid}/tags", data={"name": "Tiny   Dragons"})       # a new name makes a new tag
    a.client.post(f"/works/{wid}/tags", data={"name": "HORROR"})               # already there: no repeat
    a.client.post(f"/works/{wid}/tags", data={"name": "   "})                  # blank: nothing
    assert work_tag_names(a, wid) == ["Boys' Love", "Horror", "Tiny Dragons"]
    assert a.one("SELECT category_id FROM tag WHERE name = 'Tiny Dragons'") is None   # new tags start uncategorized
    assert a.one("SELECT COUNT(*) FROM tag WHERE name IN ('yaoi', 'horror')") == 1     # only Horror itself
    assert a.one("SELECT alias FROM work_tag WHERE tag_id = ?", (tag_id(a, "Boys' Love"),)) == "Yaoi"   # remembers how
    assert a.one("SELECT alias FROM work_tag WHERE tag_id = ?", (tag_id(a, "Horror"),)) is None

def test_tag_added_by_alias():
    a = App()
    by_alias, by_name = a.add_work(title="By Alias"), a.add_work(title="By Name")
    a.client.post(f"/works/{by_alias}/tags", data={"name": "yaoi"})
    a.client.post(f"/works/{by_name}/tags", data={"name": "boys' love"})
    bl = tag_id(a, "Boys' Love")
    box = lambda w: a.client.get(f"/works/{w}").get_data(as_text=True).split('id="tags"')[1].split("</section>")[0]
    assert 'Yaoi <span class="alias-of">(Boys&#39; Love)</span>' in box(by_alias)   # "Yaoi (Boys' Love)"
    assert 'href="/?alias=Yaoi"' in box(by_alias)
    assert ">Boys&#39; Love" in box(by_name) and "alias-of" not in box(by_name)
    # the tag page says which works were tagged by an alias, and each alias opens its own works
    page = a.client.get(f"/tags/{bl}").get_data(as_text=True)
    assert "tagged Yaoi" in page and 'href="/?alias=Yaoi"' in page
    # filtering by the tag finds both; by the alias, just the one tagged that way
    a.client.get("/")
    lib = a.client.get(f"/?tag={bl}").get_data(as_text=True)
    assert "By Alias" in lib and "By Name" in lib
    lib = a.client.get("/?alias=YAOI").get_data(as_text=True)
    assert "By Alias" in lib and "By Name" not in lib and "Tagged Yaoi (" in lib
    assert 'href="/?status=reading&amp;alias=Yaoi"' in lib and 'All <span class="count">1</span>' in lib
    assert "By Name" in a.client.get("/?alias=nothing-like-this").get_data(as_text=True)   # unknown: no filter
    # changing an alias's capitals keeps it on the work; removing it shows just the tag
    edit_tag(a, bl, **alias_change("Yaoi", now="YAOI"))
    assert 'YAOI <span class="alias-of">' in box(by_alias)
    edit_tag(a, bl, **alias_change("YAOI", remove="plain"))
    assert "alias-of" not in box(by_alias) and work_tag_names(a, by_alias) == ["Boys' Love"]

def test_rename_alias():
    a = App()
    w1, w2 = a.add_work(title="One"), a.add_work(title="Two")
    a.client.post(f"/works/{w1}/tags", data={"name": "yaoi"})
    a.client.post(f"/works/{w2}/tags", data={"name": "slash"})
    bl = tag_id(a, "Boys' Love")
    shown = lambda w: a.one("SELECT alias FROM work_tag WHERE work_id = ?", (w,))
    # the page lists each alias with its works, and only blank boxes add new ones
    page = a.client.get(f"/tags/{bl}").get_data(as_text=True)
    assert 'data-alias="Yaoi" data-works="1"' in page and 'data-alias="BL" data-works="0"' in page
    assert re.findall(r'name="alias" value="([^"]*)"', page) == [""]
    # a rename carries through to its works, and search finds the new name
    edit_tag(a, bl, **alias_change("Yaoi", now="  Yaoii "))
    assert shown(w1) == "Yaoii" and "Yaoi" not in tag_aliases(a, bl)
    assert suggestions(a, "yaoii")[1]["alias"] == "Yaoii"
    # removing one and adding another never moves works from one to the other
    edit_tag(a, bl, **alias_change("Yaoii", remove="plain"), alias=["Something Else"])
    assert shown(w1) is None and "Something Else" in tag_aliases(a, bl)
    # renaming to another of its aliases combines the two; blank or unchanged does nothing
    edit_tag(a, bl, **alias_change("Slash", now="m/m"))
    assert shown(w2) == "M/M" and "Slash" not in tag_aliases(a, bl)
    before = tag_aliases(a, bl)
    edit_tag(a, bl, **alias_change("M/M", now="  "))
    edit_tag(a, bl, **alias_change("Nobody's Alias", now="Odd"))
    assert tag_aliases(a, bl) == before and shown(w2) == "M/M"
    # two can swap names, and the works go with them
    edit_tag(a, bl, alias_was=["M/M", "BL"], alias_now=["BL", "M/M"], alias_remove=["", ""])
    assert shown(w2) == "BL" and tag_aliases(a, bl) == before
    # another tag's name or alias is refused, and says why
    r = edit_tag(a, bl, **alias_change("BL", now="Horror"))
    assert "already a tag called “Horror”, so the alias “BL” wasn&#39;t renamed" in a.client.get(r.headers["Location"]).get_data(as_text=True)
    r = edit_tag(a, bl, **alias_change("BL", now="yuri"))
    assert "already an alias of Girls&#39; Love, so the alias “BL” wasn&#39;t renamed" in a.client.get(r.headers["Location"]).get_data(as_text=True)
    assert shown(w2) == "BL"
    # the tag and an alias can swap names; renaming an alias to the tag's own name combines them
    edit_tag(a, bl, name="BL", **alias_change("BL", now="Boys' Love"))
    assert a.one("SELECT name FROM tag WHERE id = ?", (bl,)) == "BL" and shown(w2) == "Boys' Love"
    edit_tag(a, bl, **alias_change("Boys' Love", now="bl"))
    assert shown(w2) is None and "Boys' Love" not in tag_aliases(a, bl) and work_tag_names(a, w2) == ["BL"]
    # nothing is left of the in-between names
    assert a.one("SELECT COUNT(*) FROM tag_alias WHERE alias GLOB '*' || char(10) || '*'") == 0

def test_alias_show_on_works():
    a = App()
    w = a.add_work()
    st = tag_id(a, "Sexual Assault")
    box = lambda: a.client.get(f"/works/{w}").get_data(as_text=True).split('id="tags"')[1].split("</section>")[0]
    page = a.client.get(f"/tags/{st}").get_data(as_text=True)
    assert 'name="alias_show" value="Rape/Non-Con"' in page   # starter aliases start shown
    edit_tag(a, st, alias=["NonCon"])
    assert a.one("SELECT show_on_works FROM tag_alias WHERE alias = 'NonCon'") == 1   # new ones too
    a.client.post(f"/works/{w}/tags", data={"name": "noncon"})
    assert 'NonCon <span class="alias-of">(Sexual Assault)</span>' in box()
    # unticked: the work shows just the tag, but still remembers the alias for the library filter
    edit_tag(a, st, alias_was=["NonCon", "Rape/Non-Con"], alias_now=["NonCon", "Rape/Non-Con"],
             alias_remove=["", ""], alias_show=["Rape/Non-Con"])
    assert "alias-of" not in box() and ">Sexual Assault" in box()
    assert a.one("SELECT alias FROM work_tag WHERE work_id = ?", (w,)) == "NonCon"
    assert "Test Manga" in a.client.get("/?alias=noncon").get_data(as_text=True)
    assert a.one("SELECT show_on_works FROM tag_alias WHERE alias = 'Rape/Non-Con'") == 1   # the ticked one stays
    # a rename keeps the setting; ticking it again brings the alias back
    edit_tag(a, st, alias_was=["NonCon"], alias_now=["Non-Con"], alias_remove=[""])
    assert a.one("SELECT show_on_works FROM tag_alias WHERE alias = 'Non-Con'") == 0 and "alias-of" not in box()
    edit_tag(a, st, alias_was=["Non-Con"], alias_now=["Non-Con"], alias_remove=[""], alias_show=["non-con"])
    assert 'Non-Con <span class="alias-of">(Sexual Assault)</span>' in box()
    # a form without the alias rows leaves the settings alone
    edit_tag(a, st)
    assert a.one("SELECT show_on_works FROM tag_alias WHERE alias = 'Non-Con'") == 1

def test_remove_alias_works_choices():
    a = App()
    w1, w2, w3 = (a.add_work(title=t) for t in ("One", "Two", "Three"))
    for w, name in ((w1, "danmei"), (w2, "danmei"), (w3, "yaoi")):
        a.client.post(f"/works/{w}/tags", data={"name": name})
    bl = tag_id(a, "Boys' Love")
    cat = a.one("SELECT category_id FROM tag WHERE id = ?", (bl,))
    a.client.post(f"/works/{w1}/tags/{bl}", data={"category": str(cat), "cw": "1", "reason": "the sword scene"})
    # its own tag: a child in the same category, on the same works with their reasons and content warning
    r = edit_tag(a, bl, cw="1", **alias_change("Danmei", remove="child"))
    assert "Danmei is now a sub-tag of Boys&#39; Love." in a.client.get(r.headers["Location"]).get_data(as_text=True)
    danmei = tag_id(a, "Danmei")
    assert a.one("SELECT parent_id || '|' || category_id FROM tag WHERE id = ?", (danmei,)) == f"{bl}|{cat}"
    assert work_tag_names(a, w1) == ["Danmei"] and work_tag_names(a, w2) == ["Danmei"]
    assert a.one("SELECT justification_md FROM work_tag WHERE work_id = ?", (w1,)) == "the sword scene"
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id = ?", (danmei,)) == 1
    assert "Danmei" not in tag_aliases(a, bl) and work_tag_names(a, w3) == ["Boys' Love"]   # others untouched
    lib = a.client.get(f"/?tag={bl}").get_data(as_text=True)
    assert all(f">{t}<" in lib for t in ("One", "Two", "Three"))   # the parent still finds them
    # taken off its works, and only its works
    a.client.post(f"/works/{w2}/tags", data={"name": "boys' love"})
    edit_tag(a, bl, **alias_change("Yaoi", remove="untag"))
    assert work_tag_names(a, w3) == [] and "Boys' Love" in work_tag_names(a, w2) and "Yaoi" not in tag_aliases(a, bl)
    # the tag taking the alias's name at the same time: no child with the same name
    edit_tag(a, bl, name="Slash", **alias_change("Slash", remove="child"))
    assert a.one("SELECT COUNT(*) FROM tag WHERE name = 'Slash'") == 1 and tag_id(a, "Slash") == bl

def test_tag_box_comes_back_on_its_own_for_the_script():
    a = App()
    wid = a.add_work()
    r = a.client.post(f"/works/{wid}/tags", data={"name": "Fluff"}, headers={"X-Partial": "1"})
    box = r.get_data(as_text=True)
    assert r.status_code == 200
    assert '<section class="panel tags-panel" id="tags"' in box and "<html" not in box and ">Fluff" in box

def test_work_page_lists_cws_apart_from_other_tags():
    a = App()
    wid = a.add_work()
    for name in ("Horror", "Fluff", "Uncharted"):
        a.client.post(f"/works/{wid}/tags", data={"name": name})
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    box = page.split('id="tags"')[1].split("</section>")[0]
    cws, cloud = box.split('class="tag-cloud"')
    assert "Content warnings" in cws and ">Horror" in cws and "Fluff" not in cws
    assert ">Fluff" in cloud and ">Uncharted" in cloud and ">Horror" not in cloud
    assert cloud.index(">Fluff") < cloud.index(">Uncharted")   # grouped by category, uncategorized last
    assert f'style="--cat: {a.one("SELECT color FROM tag_category WHERE name = ?", ("Mood",))}"' in cloud

def test_tag_popup_sets_category_cw_and_reason():
    a = App()
    wid = a.add_work()
    other = a.add_work(title="Other")
    a.client.post(f"/works/{wid}/tags", data={"name": "Tiny Dragons"})
    a.client.post(f"/works/{other}/tags", data={"name": "Tiny Dragons"})
    tid = tag_id(a, "Tiny Dragons")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert f'action="/works/{wid}/tags/{tid}"' in page and '<option value="">Uncategorized</option>' in page
    plot = a.one("SELECT id FROM tag_category WHERE name = 'Plot'")
    a.client.post(f"/works/{wid}/tags/{tid}", data={"category": str(plot), "cw": "1", "reason": "Ch. 3, the egg"})
    assert a.one("SELECT category_id FROM tag WHERE id = ?", (tid,)) == plot
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id = ?", (tid,)) == 1
    assert a.one("SELECT justification_md FROM work_tag WHERE work_id = ? AND tag_id = ?", (wid, tid)) == "Ch. 3, the egg"
    assert a.one("SELECT justification_md FROM work_tag WHERE work_id = ? AND tag_id = ?", (other, tid)) is None   # reason is per work
    # unticking CW and choosing Uncategorized; an unknown category counts as Uncategorized
    a.client.post(f"/works/{wid}/tags/{tid}", data={"category": "999", "reason": ""})
    assert a.one("SELECT category_id FROM tag WHERE id = ?", (tid,)) is None
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id = ?", (tid,)) == 0
    assert a.one("SELECT justification_md FROM work_tag WHERE work_id = ? AND tag_id = ?", (wid, tid)) is None

def tag_popup(page, tid):
    return page.split(f'data-tag-id="{tid}"')[1].split("</details>")[0]

def test_tag_popup_depends_on_category():
    a = App()
    wid = a.add_work()
    # creating a tag on a work opens its pop-up, with category, parent tag and CW
    r = a.client.post(f"/works/{wid}/tags", data={"name": "Tiny Dragons"}, headers={"X-Partial": "1"})
    tid = tag_id(a, "Tiny Dragons")
    box = r.get_data(as_text=True)
    assert re.search(r'<details class="tag-edit" data-tag-popup\s+open>\s*<summary[^>]*data-tag-id="%d"' % tid, box)
    assert 'name="category"' in tag_popup(box, tid) and 'name="parent"' in tag_popup(box, tid)
    a.client.post(f"/works/{wid}/tags", data={"name": "Fluff"})   # an existing tag doesn't open anything
    box = a.client.post(f"/works/{wid}/tags", data={"name": "Fluff"}, headers={"X-Partial": "1"}).get_data(as_text=True)
    assert " open>" not in box
    # a categorized tag's pop-up has just the reason, Edit Tag and Remove
    fluff = tag_popup(box, tag_id(a, "Fluff"))
    assert 'name="category"' not in fluff and 'name="cw"' not in fluff and 'name="reason"' in fluff
    assert f'href="/tags/{tag_id(a, "Fluff")}#edit">Edit Tag' in fluff and "Remove from this work" in fluff
    # saving just a reason leaves the tag's category and CW alone
    mood = a.one("SELECT category_id FROM tag WHERE name = 'Fluff'")
    a.client.post(f"/works/{wid}/tags/{tag_id(a, 'Fluff')}", data={"reason": "so soft"})
    assert a.one("SELECT category_id FROM tag WHERE name = 'Fluff'") == mood
    # the new tag's pop-up sets its parent too, creating a parent that isn't there yet
    a.client.post(f"/works/{wid}/tags/{tid}", data={"category": "", "parent": "Small Creatures", "reason": ""},
                  headers={"X-Partial": "1"})
    assert a.one("SELECT p.name FROM tag t JOIN tag p ON p.id = t.parent_id WHERE t.id = ?", (tid,)) == "Small Creatures"

def test_remove_tag_from_work():
    a = App()
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Fluff"})
    a.client.post(f"/works/{wid}/tags/{tag_id(a, 'Fluff')}/remove")
    assert work_tag_names(a, wid) == [] and tag_id(a, "Fluff")   # off the work, but the tag stays

def suggestions(a, q, work=None):
    r = a.client.get("/tags/suggest", query_string={"q": q, **({"work": work} if work else {})})
    return r.get_json()

def test_tag_suggestions():
    a = App()
    names = lambda q, **kw: [s["name"] for s in suggestions(a, q, **kw)]
    assert names("romance")[0] == "Romance"                     # exact match first
    assert names("rom")[:2] == ["Romance", "Romantasy"]         # then names starting with it, shortest first
    assert "Dark Romance" in names("rom")                       # then words starting with it
    # an alias finds its tag: the tag's own name first, then the alias
    assert [(s["name"], s["alias"]) for s in suggestions(a, "yao")[:2]] == [("Boys' Love", None), ("Boys' Love", "Yaoi")]
    assert names("hororr")[0] == "Horror"                        # a typo still finds it
    # among equally good matches, a tag's own name comes before an alias of another tag
    conn = a.db()
    try:
        with conn:
            conn.execute("INSERT INTO tag(name) VALUES ('Zebra Stripes')")
            conn.execute("INSERT INTO tag_alias(alias, tag_id) VALUES ('Zeb', (SELECT id FROM tag WHERE name = 'Romance'))")
    finally:
        conn.close()
    assert [(s["name"], s["alias"]) for s in suggestions(a, "ze")[:3]] == [
        ("Zebra Stripes", None), ("Romance", None), ("Romance", "Zeb")]
    assert suggestions(a, "   ") == [] and len(suggestions(a, "a")) <= 8
    # tags already on the work still show, marked, after the others that match as well
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Romance"})
    found = {s["name"]: s.get("on_work", False) for s in suggestions(a, "rom", work=wid)}
    assert found["Romance"] is True and found["Romantasy"] is False
    assert list(found).index("Romantasy") < list(found).index("Romance")
    assert "on_work" not in suggestions(a, "romance")[0]   # only when tagging that work
    assert f'data-tag-id="{tag_id(a, "Romance")}"' in a.client.get(f"/works/{wid}").get_data(as_text=True)   # so it can be pointed out
    # typing its exact name or alias puts it first
    a.client.post(f"/works/{wid}/tags", data={"name": "Cozy"})
    first, second = suggestions(a, "iyashikei", work=wid)[:2]
    assert first["name"] == "Cozy" and first["on_work"] is True and first["alias"] is None
    assert second["name"] == "Cozy" and second["on_work"] is True and second["alias"].lower() == "iyashikei"
    # with a parent, it follows the alias rather than splitting the pair
    conn = a.db()
    try:
        with conn:
            conn.execute("INSERT INTO tag(name, parent_id) VALUES ('Quokka Kingdom', (SELECT id FROM tag WHERE name = 'Romance'))")
            conn.execute("INSERT INTO tag_alias(alias, tag_id) VALUES ('Qk', (SELECT id FROM tag WHERE name = 'Quokka Kingdom'))")
    finally:
        conn.close()
    found = suggestions(a, "qk")
    assert [(s["name"], s["alias"]) for s in found[:3]] == [
        ("Quokka Kingdom", None), ("Quokka Kingdom", "Qk"), ("Romance", None)] and found[2]["parent_of"] == "Quokka Kingdom"
    # once works share tags, tags often used with the best match follow it
    for title in ("One", "Two"):
        w = a.add_work(title=title)
        for name in ("Slow Burn", "Mutual Pining"):
            a.client.post(f"/works/{w}/tags", data={"name": name})
    found = suggestions(a, "slow burn")
    assert found[0]["name"] == "Slow Burn"
    assert {"name": "Mutual Pining", "similar_to": "Slow Burn"}.items() <= next(
        s for s in found if s["name"] == "Mutual Pining").items()
    # a child tag's parent comes straight after it
    found = suggestions(a, "otome isekai")
    assert [s["name"] for s in found[:2]] == ["Otome Isekai", "Isekai"] and found[1]["parent_of"] == "Otome Isekai"

def test_tags_page():
    a = App()
    page = a.client.get("/tags").get_data(as_text=True)
    assert "<h1>Tags</h1>" in page
    heads = re.findall(r'<span class="swatch" aria-hidden="true"></span>([^<]+?) <span class="count">', page)
    assert heads == ["Genre", "Audience", "Relationships", "Mood", "Themes", "Plot", "Characters", "Setting", "Form",
                     "Original Language"]
    assert "<p>What happens: the premise and the hooks.</p>" in page   # each category's description
    assert 'id="uncategorized"' not in page   # no Uncategorized section until a tag needs one
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Tiny Dragons"})
    a.client.post(f"/works/{wid}/tags", data={"name": "Fluff"})
    page = a.client.get("/tags").get_data(as_text=True)
    loose = page.split('id="uncategorized"')[1].split("</section>")[0]
    assert ">Tiny Dragons</a>" in loose
    # every category has a drag handle except Uncategorized, which stays at the bottom
    assert page.count('class="drag-handle"') == a.one("SELECT COUNT(*) FROM tag_category") and "drag-handle" not in loose
    mood = page.split(f'id="category-{a.one("SELECT id FROM tag_category WHERE name = ?", ("Mood",))}"')[1].split("</section>")[0]
    assert re.search(r'>Fluff</a> <span class="uses">1</span>', mood)   # how many works use it

def test_edit_add_delete_and_reorder_categories():
    a = App()
    mood = a.one("SELECT id FROM tag_category WHERE name = 'Mood'")
    a.client.post(f"/categories/{mood}", data={"name": "Vibes", "color": "#AA00ff", "description_md": "How it *feels*."})
    assert a.one("SELECT name || ' ' || color FROM tag_category WHERE id = ?", (mood,)) == "Vibes #aa00ff"
    assert "<p>How it <em>feels</em>.</p>" in a.client.get("/tags").get_data(as_text=True)
    # a name already in use, whatever the capitals, changes nothing
    r = a.client.post(f"/categories/{mood}", data={"name": "genre", "color": "#000000"}, follow_redirects=True)
    assert "already a category called" in r.get_data(as_text=True)
    assert a.one("SELECT name || ' ' || color FROM tag_category WHERE id = ?", (mood,)) == "Vibes #aa00ff"
    # adding one puts it last; a color that isn't #rrggbb becomes gray
    a.client.post("/categories", data={"name": "Pairings", "color": "pink"})
    assert a.one("SELECT color FROM tag_category WHERE name = 'Pairings'") == "#808080"
    assert a.one("SELECT name FROM tag_category ORDER BY position DESC LIMIT 1") == "Pairings"
    assert "A category needs a name" in a.client.post("/categories", data={"name": " "}, follow_redirects=True).get_data(as_text=True)
    # deleting one leaves its tags, uncategorized
    fluff = tag_id(a, "Fluff")
    a.client.post(f"/categories/{mood}/delete")
    assert a.one("SELECT category_id FROM tag WHERE id = ?", (fluff,)) is None
    # dragging into a new order; anything left out keeps its place after
    pairings, form = (a.one("SELECT id FROM tag_category WHERE name = ?", (n,)) for n in ("Pairings", "Form"))
    r = a.client.post("/categories/order", data={"order": [str(pairings), str(form), "999"]}, headers={"X-Partial": "1"})
    assert r.status_code == 204
    order = a.one("SELECT group_concat(name, ',') FROM (SELECT name FROM tag_category ORDER BY position)")
    assert order.startswith("Pairings,Form,Genre,Audience,")

def test_tag_page_edit_rename_and_delete():
    a = App()
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Isekai"})
    a.client.post(f"/works/{wid}/tags/{tag_id(a, 'Isekai')}", data={"category": "", "reason": "Truck-kun"})
    tid = tag_id(a, "Isekai")
    page = a.client.get(f"/tags/{tid}").get_data(as_text=True)
    assert "<h1>Isekai</h1>" in page and "Transported to Another World" in page   # aliases
    assert ">Otome Isekai</a>" in page                                            # the tags inside it
    assert ">Test Manga</a>" in page and "<p>Truck-kun</p>" in page               # its works, with reasons
    assert f'href="/?tag={tid}"' in page
    plot = a.one("SELECT id FROM tag_category WHERE name = 'Plot'")
    a.client.post(f"/tags/{tid}", data={"name": "Isekai!", "category": str(plot), "cw": "1", "description_md": "Off to *elsewhere*"})
    assert a.one("SELECT name || '|' || category_id || '|' || description_md FROM tag WHERE id = ?", (tid,)) == f"Isekai!|{plot}|Off to *elsewhere*"
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id = ?", (tid,)) == 1
    # another tag's name or alias can't be taken
    r = a.client.post(f"/tags/{tid}", data={"name": "yaoi", "category": str(plot)}, follow_redirects=True)
    assert "already a tag or alias" in r.get_data(as_text=True) and a.one("SELECT name FROM tag WHERE id = ?", (tid,)) == "Isekai!"
    # its own alias can: the two swap places
    a.client.post(f"/tags/{tid}", data={"name": "Transported to Another World", "category": str(plot)})
    assert a.one("SELECT name FROM tag WHERE id = ?", (tid,)) == "Transported to Another World"
    assert a.one("SELECT COUNT(*) FROM tag_alias WHERE tag_id = ?", (tid,)) == 0
    # deleting says how many works it's on, and takes it off every one
    page = a.client.get(f"/tags/{tid}").get_data(as_text=True)
    assert "It will also be removed from 1 work." in page and "Works with this tag" in page
    assert "Make this tag a Content Warning" in page
    a.client.post(f"/tags/{tid}/delete")
    assert a.one("SELECT COUNT(*) FROM tag WHERE id = ?", (tid,)) == 0 and work_tag_names(a, wid) == []
    assert a.client.get(f"/tags/{tid}").status_code == 404

def test_tag_page_adds_works_by_typing():
    a = App()
    lantern = a.add_work(title="Lantern", alt_title=["Ranta"])
    a.add_work(title="Lanterns at Dusk")
    other = a.add_work(title="Other")
    fluff = tag_id(a, "Fluff")
    a.client.post(f"/works/{other}/tags", data={"name": "Fluff"})
    found = lambda q: [(w["title"], w["alt"]) for w in a.client.get("/works/suggest", query_string={"q": q, "not_tag": fluff}).get_json()]
    assert found("lant") == [("Lantern", None), ("Lanterns at Dusk", None)]   # title start, shortest first
    assert found("ranta") == [("Lantern", "Ranta")]                           # alternate titles too
    assert found("other") == []                                                # works that already have the tag are left out
    page = a.client.get(f"/tags/{fluff}").get_data(as_text=True)
    assert "data-work-input" in page and "No description yet" not in page
    # picked from the suggestions: the list comes back with the work in it
    box = a.client.post(f"/tags/{fluff}/works", data={"work_id": str(lantern), "title": "Lantern"},
                        headers={"X-Partial": "1"}).get_data(as_text=True)
    assert 'id="tag-works"' in box and ">Lantern</a>" in box
    assert a.one("SELECT COUNT(*) FROM work_tag WHERE tag_id = ?", (fluff,)) == 2
    # typed in full without picking (no script): the exact title or alternate title, any capitals
    a.client.post(f"/tags/{fluff}/works", data={"work_id": "", "title": "lanterns at dusk"})
    assert a.one("SELECT COUNT(*) FROM work_tag WHERE tag_id = ?", (fluff,)) == 3
    r = a.client.post(f"/tags/{fluff}/works", data={"work_id": "", "title": "Nope"}, follow_redirects=True)
    assert "There&#39;s no work called “Nope”." in r.get_data(as_text=True)
    r.close()

def test_work_page_jump_buttons():
    a = App()
    wid = a.add_work()
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    assert 'href="#top"' in page and 'href="#composer"' in page and "data-jump hidden" in page

def test_work_tags_sorted_by_category():
    a = App()
    wid = a.add_work()
    names = ["Tiny Dragons", "Slow Burn", "Japanese", "Horror", "Fantasy", "Workplace", "Mafia", "Enemies to Lovers"]
    for name in names:
        a.client.post(f"/works/{wid}/tags", data={"name": name})
    expected = [r[0] for r in a.db_rows(
        """SELECT t.name FROM work_tag wt JOIN tag t ON t.id = wt.tag_id LEFT JOIN tag_category c ON c.id = t.category_id
           WHERE wt.work_id = ? AND t.id NOT IN (SELECT tag_id FROM tag_cw)
           ORDER BY c.position IS NULL, c.position, t.name COLLATE NOCASE""", (wid,))]
    assert len(expected) >= 5 and expected[-1] == "Tiny Dragons"   # uncategorized last
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    cloud = re.search(r'<div class="tag-cloud">(.*?)</ul>', page, re.S).group(1)
    shown = [re.sub(r"<.*", "", s).strip() for s in re.findall(r'<summary class="chip[^>]*>(.*?)</summary>', cloud, re.S)]
    assert shown == expected, shown

def edit_tag(a, tid, **fields):
    """Post the tag page's Edit form, keeping the current name and category unless given."""
    data = {"name": a.one("SELECT name FROM tag WHERE id = ?", (tid,)),
            "category": str(a.one("SELECT category_id FROM tag WHERE id = ?", (tid,)) or "")}
    data.update(fields)
    return a.client.post(f"/tags/{tid}", data=data)

def alias_change(alias, now=None, remove="", show=True):
    """What Edit Tag sends for one saved alias that's renamed or removed. A ticked box sends its alias."""
    return {"alias_was": [alias], "alias_now": [alias if now is None else now], "alias_remove": [remove],
            "alias_show": [alias] if show else []}

def tag_aliases(a, tid):
    conn = a.db()
    try:
        return sorted(r[0] for r in conn.execute("SELECT alias FROM tag_alias WHERE tag_id = ?", (tid,)))
    finally:
        conn.close()

def test_tag_other_names():
    a = App()
    a.client.post("/tags", data={"name": "Weird Little Guys"})
    tid = tag_id(a, "Weird Little Guys")
    page = a.client.get(f"/tags/{tid}").get_data(as_text=True)
    assert 'name="alias"' in page and 'data-repeat="+ Add another alias"' in page
    # tidied; blanks, repeats and the tag's own name are skipped
    edit_tag(a, tid, alias=["  Odd   Fellows ", "", "odd fellows", "weird little guys", "Gremlins"])
    assert tag_aliases(a, tid) == ["Gremlins", "Odd Fellows"]
    assert suggestions(a, "gremlins")[0]["name"] == "Weird Little Guys"   # an alias finds its tag
    # new ones only add; its own are ignored and another tag's alias is refused
    r = a.client.post(f"/tags/{tid}", data={"name": "Weird Little Guys", "alias": ["gremlins", "yaoi"]},
                      follow_redirects=True)
    assert "“yaoi” is already an alias of Boys&#39; Love" in r.get_data(as_text=True)
    assert tag_aliases(a, tid) == ["Gremlins", "Odd Fellows"]
    edit_tag(a, tid, **alias_change("Odd Fellows", remove="plain"))
    assert tag_aliases(a, tid) == ["Gremlins"] and a.one("SELECT t.name FROM tag_alias a JOIN tag t ON t.id = a.tag_id WHERE alias = 'yaoi'") == "Boys' Love"
    # a form without the boxes leaves aliass alone
    edit_tag(a, tid)
    assert tag_aliases(a, tid) == ["Gremlins"]

def test_tag_parent():
    a = App()
    for name in ("Grandparent", "Parent", "Child"):
        a.client.post("/tags", data={"name": name})
    gp, p, ch = (tag_id(a, n) for n in ("Grandparent", "Parent", "Child"))
    edit_tag(a, p, parent="grandparent")                       # by name, whatever the capitals
    edit_tag(a, ch, parent="Parent")
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (ch,)) == p and a.one("SELECT parent_id FROM tag WHERE id = ?", (p,)) == gp
    a.client.post(f"/tags/{ch}", data={"name": "Child", "alias": ["Kiddo"]})
    edit_tag(a, a.one("SELECT id FROM tag WHERE name = 'Romance'"), parent="kiddo")   # by alias
    assert a.one("SELECT parent_id FROM tag WHERE name = 'Romance'") == ch
    # the Parent tag box suggests any tag but itself and those inside it
    offered = lambda q: [s["name"] for s in a.client.get("/tags/suggest", query_string={"q": q, "parent_for": p}).get_json()]
    assert offered("grandparent") == ["Grandparent"]          # no parents or similar tags added
    assert "Parent" not in offered("parent") and "Child" not in offered("child") and "Romance" not in offered("romance")
    page = a.client.get(f"/tags/{p}").get_data(as_text=True)
    assert f'data-parent-for="{p}"' in page and '<label for="parent-input">Parent tag</label>' in page
    cw_names = json.loads(re.search(r"data-cw-names='([^']*)'", page).group(1))
    assert "Horror" in cw_names and "Romance" not in cw_names   # for the question about marking it as a CW too
    assert "data-allow-new" in page   # offers to create a tag that isn't there yet
    # a loop changes nothing, and says why
    r = edit_tag(a, gp, parent="Child")
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (gp,)) is None
    assert "can&#39;t go inside itself or one of its sub-tags, so the parent tag wasn&#39;t changed" in a.client.get(r.headers["Location"]).get_data(as_text=True)
    # a name that isn't a tag yet becomes one, uncategorized, with this tag inside it
    r = edit_tag(a, ch, parent="Brand New Parent")
    new = tag_id(a, "Brand New Parent")
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (ch,)) == new
    assert a.one("SELECT category_id FROM tag WHERE id = ?", (new,)) is None
    assert "Created the tag Brand New Parent, with Child as a sub-tag." in a.client.get(r.headers["Location"]).get_data(as_text=True)
    # blank takes it out
    edit_tag(a, ch, parent="")
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (ch,)) is None

def test_merge_tags():
    a = App()
    one, two = a.add_work(title="One"), a.add_work(title="Two")
    a.client.post(f"/works/{one}/tags", data={"name": "BL Stuff"})
    a.client.post(f"/works/{two}/tags", data={"name": "BL Stuff"})
    a.client.post(f"/works/{two}/tags", data={"name": "Boys' Love"})
    bl, other = tag_id(a, "Boys' Love"), tag_id(a, "BL Stuff")
    a.client.post(f"/works/{one}/tags/{other}", data={"category": "", "cw": "1", "reason": "the kiss"})
    a.client.post(f"/tags/{other}", data={"name": "BL Stuff", "cw": "1", "description_md": "Mine", "alias": ["Boy Stuff"]})
    a.client.post("/tags", data={"name": "Office BL"})
    edit_tag(a, tag_id(a, "Office BL"), parent="BL Stuff")
    before = tag_aliases(a, bl)
    # naming it as an alias saves the rest, then asks first
    r = a.client.post(f"/tags/{bl}", data={"name": "Boys' Love", "category": "", "alias": before + ["bl stuff"]})
    assert r.headers["Location"].endswith(f"/tags/{bl}/merge?other={other}")
    assert a.one("SELECT category_id FROM tag WHERE id = ?", (bl,)) is None and tag_id(a, "BL Stuff") == other
    page = a.client.get(r.headers["Location"]).get_data(as_text=True)
    assert "Merge into Boys&#39; Love?" in page and ">BL Stuff</a>" in page
    assert "2 works, 1 sub-tag, aliases: Boy Stuff, content warning" in " ".join(page.split())
    r = a.client.post(f"/tags/{bl}/merge", data={"other": [str(other)]}, follow_redirects=True)
    assert "Merged BL Stuff into Boys&#39; Love." in r.get_data(as_text=True)
    assert a.one("SELECT COUNT(*) FROM tag WHERE id = ?", (other,)) == 0
    assert work_tag_names(a, one) == ["Boys' Love"] and work_tag_names(a, two) == ["Boys' Love"]   # no doubles
    assert a.one("SELECT justification_md FROM work_tag WHERE work_id = ? AND tag_id = ?", (one, bl)) == "the kiss"
    assert tag_aliases(a, bl) == sorted(before + ["BL Stuff", "Boy Stuff"])
    assert a.one("SELECT parent_id FROM tag WHERE name = 'Office BL'") == bl
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id = ?", (bl,)) == 1   # either was a CW
    assert a.one("SELECT description_md FROM tag WHERE id = ?", (bl,)) == "Mine"  # filled in, since it had none
    # works keep showing the name they were tagged with; one that had both keeps the target's
    assert a.one("SELECT alias FROM work_tag WHERE work_id = ? AND tag_id = ?", (one, bl)) == "BL Stuff"
    assert a.one("SELECT alias FROM work_tag WHERE work_id = ? AND tag_id = ?", (two, bl)) is None
    assert 'BL Stuff <span class="alias-of">(Boys&#39; Love)</span>' in a.client.get(f"/works/{one}").get_data(as_text=True)

def test_merge_tag_that_contains_the_target():
    a = App()
    for name in ("Top", "Middle", "Bottom", "Side"):
        a.client.post("/tags", data={"name": name})
    top, mid, bottom, side = (tag_id(a, n) for n in ("Top", "Middle", "Bottom", "Side"))
    edit_tag(a, mid, parent="Top")
    edit_tag(a, bottom, parent="Middle")
    edit_tag(a, side, parent="Top")
    # merging Top into Bottom: Middle (which Bottom is inside) moves up rather than loop; Side moves under Bottom
    a.client.post(f"/tags/{bottom}/merge", data={"other": [str(top)]})
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (mid,)) is None
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (bottom,)) == mid
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (side,)) == bottom
    # merging a tag into the one inside it: the target takes its place
    a.client.post(f"/tags/{bottom}/merge", data={"other": [str(mid)]})
    assert a.one("SELECT parent_id FROM tag WHERE id = ?", (bottom,)) is None and tag_aliases(a, bottom) == ["Middle", "Top"]
    # nothing to merge (itself, or unknown) just goes back
    r = a.client.get(f"/tags/{bottom}/merge?other={bottom}&other=999")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/tags/{bottom}")

def test_cw_link_passes_cw_to_tags_inside():
    a = App()
    for name in ("Parent CW", "Kid", "Own Kid", "Grandkid"):
        a.client.post("/tags", data={"name": name})
    parent, kid, own, grand = (tag_id(a, n) for n in ("Parent CW", "Kid", "Own Kid", "Grandkid"))
    edit_tag(a, kid, parent="Parent CW")
    edit_tag(a, own, parent="Parent CW", cw="1")   # a CW of its own
    edit_tag(a, grand, parent="Kid")
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Grandkid"})
    cws = lambda: {r for (r,) in a.db_rows("SELECT t.name FROM tag_cw c JOIN tag t ON t.id = c.tag_id WHERE t.name IN ('Parent CW', 'Kid', 'Own Kid', 'Grandkid')")}
    # a CW without the link passes nothing down, and the tags inside are asked about instead
    edit_tag(a, parent, cw="1")
    assert cws() == {"Parent CW", "Own Kid"} and a.one("SELECT COUNT(*) FROM work_cw") == 0
    assert "Parent CW" in json.loads(re.search(r"data-cw-names='([^']*)'", a.client.get(f"/tags/{kid}").get_data(as_text=True)).group(1))
    # with the link on, every tag inside it at any depth is a CW, with the linked tag's blur and badge
    edit_tag(a, parent, cw="1", cw_link="1")
    assert cws() == {"Parent CW", "Kid", "Own Kid", "Grandkid"}
    assert a.one("SELECT cw_tags FROM work_cw WHERE work_id = ?", (wid,)) == "Grandkid"
    assert a.one("SELECT linked_from FROM tag_cw WHERE tag_id = ?", (grand,)) == parent
    assert a.one("SELECT linked_from FROM tag_cw WHERE tag_id = ?", (own,)) is None   # its own CW
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id IN (?, ?)", (kid, grand)) == 0   # nothing copied
    page = a.client.get(f"/tags/{parent}").get_data(as_text=True)
    assert 'title="CW linking is on: every sub-tag is a content warning too (3)."' in page and "Apply CW" not in page
    grand_page = a.client.get(f"/tags/{grand}").get_data(as_text=True)
    assert f'(from <a href="/tags/{parent}">Parent CW</a> 🔗)' in grand_page
    assert "Parent CW" not in json.loads(re.search(r"data-cw-names='([^']*)'", grand_page).group(1))   # no need to ask
    assert '<span class="cw-label">Content warnings</span>' in a.client.get(f"/works/{wid}").get_data(as_text=True)
    # turning it off takes back only what the link gave
    edit_tag(a, parent, cw="1")
    assert cws() == {"Parent CW", "Own Kid"} and a.one("SELECT COUNT(*) FROM work_cw") == 0
    # the link belongs to the CW: unticking the CW drops both, and a tag that isn't a CW can't link
    edit_tag(a, parent, cw_link="1")
    assert a.one("SELECT COUNT(*) FROM cw_setting WHERE tag_id = ?", (parent,)) == 0 and cws() == {"Own Kid"}

def test_library_filter_includes_tags_inside():
    a = App()
    for name in ("Outer", "Inner", "Innermost"):
        a.client.post("/tags", data={"name": name})
    edit_tag(a, tag_id(a, "Inner"), parent="Outer")
    edit_tag(a, tag_id(a, "Innermost"), parent="Inner")
    deep = a.add_work(title="Deep One")
    a.add_work(title="Untagged One")
    a.client.post(f"/works/{deep}/tags", data={"name": "Innermost"})
    a.client.get("/")   # clears the "Added..." messages
    outer = tag_id(a, "Outer")
    page = a.client.get(f"/?tag={outer}").get_data(as_text=True)
    assert "Deep One" in page and "Untagged One" not in page and "or one of its sub-tags" in page
    assert 'All <span class="count">1</span>' in page
    tag_page = a.client.get(f"/tags/{outer}").get_data(as_text=True)
    assert "Show in library, with its sub-tags (1)" in tag_page and "No works have this tag yet" in tag_page

def test_find_or_create_tag_from_tags_page():
    a = App()
    r = a.client.post("/tags", data={"name": "shonen"})
    assert r.headers["Location"].endswith(f"/tags/{tag_id(a, 'Shounen')}")
    r = a.client.post("/tags", data={"name": "Weird Little Guys"})
    assert r.headers["Location"].endswith(f"/tags/{tag_id(a, 'Weird Little Guys')}")

def test_library_filter_by_tag():
    a = App()
    cozy = a.add_work(title="Cozy One", status="reading")
    a.add_work(title="Other One", status="reading")
    paused = a.add_work(title="Paused Cozy", status="paused")
    for w in (cozy, paused):
        a.client.post(f"/works/{w}/tags", data={"name": "Cozy"})
    a.client.get("/")
    tid = tag_id(a, "Cozy")
    page = a.client.get(f"/?tag={tid}").get_data(as_text=True)
    assert "Cozy One" in page and "Paused Cozy" in page and "Other One" not in page
    assert 'All <span class="count">2</span>' in page and 'Reading <span class="count">1</span>' in page   # counts follow the tag
    assert f'href="/?status=paused&amp;tag={tid}"' in page and '× Clear' in page
    page = a.client.get(f"/?tag={tid}&status=paused").get_data(as_text=True)
    assert "Paused Cozy" in page and "Cozy One" not in page
    assert "Other One" in a.client.get("/?tag=999").get_data(as_text=True)   # an unknown tag shows everything
    empty = tag_id(a, "Fluff")
    assert "No works are tagged Fluff yet" in a.client.get(f"/?tag={empty}").get_data(as_text=True)

def test_deleting_work_keeps_its_tags():
    a = App()
    wid = a.add_work()
    a.client.post(f"/works/{wid}/tags", data={"name": "Tiny Dragons"})
    a.client.post(f"/works/{wid}/delete")
    assert a.one("SELECT COUNT(*) FROM work_tag") == 0 and tag_id(a, "Tiny Dragons")

# ---------------------------------------------------------------- status, progress, review

def test_status_change_logs_entry():
    a = App()
    wid = a.add_work(status="reading")
    a.client.post(f"/works/{wid}/status", data={"status": "paused"})
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "paused"
    assert a.one("SELECT status_from || '>' || status_to FROM journal_entry WHERE kind = 'status' ORDER BY id DESC") == "reading>paused"

def test_completed_fills_in_progress():
    a = App()
    wid = a.add_work(length_total="64")
    a.post_entry(wid, body="x", progress="30")
    a.client.post(f"/works/{wid}/status", data={"status": "completed"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 64
    # with no total, completing leaves progress alone
    ongoing = a.add_work(title="Ongoing")
    a.post_entry(ongoing, body="x", progress="12")
    a.client.post(f"/works/{ongoing}/status", data={"status": "completed"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (ongoing,)) == 12
    # adding a work as Completed fills it in too
    done = a.add_work(title="Done", status="completed", length_total="10")
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (done,)) == 10

def test_same_status_does_nothing():
    a = App()
    wid = a.add_work(status="reading")
    a.client.post(f"/works/{wid}/status", data={"status": "reading"})
    assert a.one("SELECT COUNT(*) FROM status_event WHERE work_id = ?", (wid,)) == 1

def test_reread_prompt():
    a = App()
    wid = a.add_work(status="reading")
    a.post_entry(wid, body="done", progress="64")
    a.client.post(f"/works/{wid}/status", data={"status": "completed"})
    r = a.client.post(f"/works/{wid}/status", data={"status": "reading"})
    assert r.status_code == 200 and "Reset progress to 0" in r.get_data(as_text=True)
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "completed"   # nothing yet
    a.client.post(f"/works/{wid}/status", data={"status": "reading", "reset": "yes"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 0
    assert a.one("SELECT completions FROM work_completion_count WHERE work_id = ?", (wid,)) == 1
    a.post_entry(wid, body="reread", progress="3")
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 3

def test_reread_keep_progress():
    a = App()
    wid = a.add_work(status="completed")
    a.client.post(f"/works/{wid}/progress", data={"progress": "50"})
    a.client.post(f"/works/{wid}/status", data={"status": "reading", "reset": "no"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 50
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "reading"

def test_paused_to_reading_no_prompt():
    a = App()
    wid = a.add_work(status="paused")
    r = a.client.post(f"/works/{wid}/status", data={"status": "reading"})
    assert r.status_code == 302

def test_back_to_tbr_offers_reset():
    a = App()
    wid = a.add_work(status="reading")
    a.post_entry(wid, body="x", progress="20")
    r = a.client.post(f"/works/{wid}/status", data={"status": "tbr"})
    assert r.status_code == 200 and "Reset progress to 0" in r.get_data(as_text=True)
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "reading"   # nothing yet
    a.client.post(f"/works/{wid}/status", data={"status": "tbr", "reset": "yes"})
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "tbr"
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 0

def test_back_to_tbr_keep_progress():
    a = App()
    wid = a.add_work(status="dropped")
    a.client.post(f"/works/{wid}/progress", data={"progress": "7"})
    a.client.post(f"/works/{wid}/status", data={"status": "tbr", "reset": "no"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 7
    assert a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,)) == "tbr"

def test_back_to_tbr_without_progress_no_prompt():
    a = App()
    wid = a.add_work(status="reading")
    assert a.client.post(f"/works/{wid}/status", data={"status": "tbr"}).status_code == 302
    # a reset answer sent for a change that doesn't offer one is ignored
    a.client.post(f"/works/{wid}/progress", data={"progress": "5"})
    a.client.post(f"/works/{wid}/status", data={"status": "paused", "reset": "yes"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 5

def current_status(a, wid):
    return a.one("SELECT status_code FROM work_current_status WHERE work_id = ?", (wid,))

def test_deleting_status_entry_undoes_it():
    a = App()
    wid = a.add_work(status="reading", length_total="10")
    a.client.post(f"/works/{wid}/status", data={"status": "completed"})
    assert a.one("SELECT completions FROM work_completion_count WHERE work_id = ?", (wid,)) == 1
    eid = a.one("SELECT id FROM journal_entry WHERE status_to = 'completed'")
    with a.client.post(f"/entries/{eid}/delete", follow_redirects=True) as r:
        assert "Status change deleted." in r.get_data(as_text=True)
    assert current_status(a, wid) == "reading"
    assert a.one("SELECT completions FROM work_completion_count WHERE work_id = ?", (wid,)) is None
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 10   # progress stays

def test_only_status_entry_cannot_be_deleted():
    a = App()
    wid = a.add_work(status="tbr")
    eid = a.one("SELECT id FROM journal_entry WHERE work_id = ?", (wid,))
    with a.client.post(f"/entries/{eid}/delete", follow_redirects=True) as r:
        assert "A work always has a status" in r.get_data(as_text=True)
    assert current_status(a, wid) == "tbr" and a.one("SELECT COUNT(*) FROM journal_entry") == 1

def test_moving_status_entry_date_moves_the_change():
    a = App()
    wid = a.add_work(status="tbr")
    a.client.post(f"/works/{wid}/status", data={"status": "paused"})
    a.client.post(f"/works/{wid}/status", data={"status": "dropped"})
    eid = a.one("SELECT id FROM journal_entry WHERE status_to = 'paused'")
    a.client.post(f"/entries/{eid}/edit", data={"body": "", "posted_at": "2099-01-01T00:00:00Z"},
                  content_type="multipart/form-data")
    assert current_status(a, wid) == "paused"
    assert a.one("SELECT status_from FROM journal_entry WHERE id = ?", (eid,)) == "dropped"

def test_logging_progress_resumes_reading():
    for start in ("tbr", "paused"):
        a = App()
        wid = a.add_work(status=start)
        a.post_entry(wid, body="started", progress="1")
        assert current_status(a, wid) == "reading", start
        rows = a.db()
        try:   # the status change comes just before the entry, with the same date
            feed = rows.execute("SELECT kind, status_from, status_to, posted_at FROM journal_entry "
                                "WHERE work_id = ? ORDER BY posted_at, id", (wid,)).fetchall()
        finally:
            rows.close()
        assert [tuple(f)[:3] for f in feed[-2:]] == [("status", start, "reading"), ("note", None, None)]
        assert feed[-1]["posted_at"] == feed[-2]["posted_at"]
        cleanup()

def test_logging_progress_leaves_other_statuses_alone():
    a = App()
    for status in ("completed", "dropped", "reading"):
        wid = a.add_work(status=status)
        a.post_entry(wid, body="more", progress="1")
        assert current_status(a, wid) == status
    wid = a.add_work(status="tbr")
    a.post_entry(wid, body="just thinking about it")   # no progress, no change
    assert current_status(a, wid) == "tbr"

def test_backdated_progress_entry_leaves_status_alone():
    a = App()
    wid = a.add_work(status="paused")
    a.post_entry(wid, body="from before the pause", progress="3", posted_at="2020-01-01T00:00:00Z")
    assert current_status(a, wid) == "paused"
    assert a.one("SELECT COUNT(*) FROM journal_entry WHERE work_id = ? AND kind = 'status'", (wid,)) == 1

def test_manual_progress_can_go_down_or_clear():
    a = App()
    wid = a.add_work()
    a.client.post(f"/works/{wid}/progress", data={"progress": "30"})
    a.client.post(f"/works/{wid}/progress", data={"progress": "10"})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) == 10
    a.client.post(f"/works/{wid}/progress", data={"progress": ""})
    assert a.one("SELECT progress_current FROM work WHERE id = ?", (wid,)) is None
    assert a.client.post(f"/works/{wid}/progress", data={"progress": "-1"}).status_code == 400

def test_rating_and_review():
    a = App()
    wid = a.add_work()
    a.client.post(f"/works/{wid}/review", data={"rating": "8.5", "review_md": "Great"})
    assert a.one("SELECT rating FROM work WHERE id = ?", (wid,)) == 8.5
    for bad in ("8.55", "11", "-1", "nan", "abc"):
        assert a.client.post(f"/works/{wid}/review", data={"rating": bad}).status_code == 400, bad
    assert a.one("SELECT rating FROM work WHERE id = ?", (wid,)) == 8.5

def test_notes():
    a = App()
    wid = a.add_work()
    notes = lambda: a.client.get(f"/works/{wid}").get_data(as_text=True).split('id="notes"')[1].split("</details>")[0]
    view, form = notes().split("data-form")
    assert "No notes yet." in view and ">Add notes</button>" in view
    assert "hidden>" in form.split("<textarea")[0]   # the form waits behind the Add button
    a.client.post(f"/works/{wid}/notes", data={"notes_md": "Up to the *festival* arc"})
    view, form = notes().split("data-form")
    assert '<div class="prose"><p>Up to the <em>festival</em> arc</p>' in view and ">Edit</button>" in view
    assert ">Up to the *festival* arc</textarea>" in form   # the form holds the Markdown to edit
    a.client.post(f"/works/{wid}/notes", data={"notes_md": "  "})   # emptying clears them
    assert a.one("SELECT notes_md FROM work WHERE id = ?", (wid,)) is None

def test_edit_details_button_beside_title():
    a = App()
    wid = a.add_work(title="Lantern", pub_start_year="2017")
    page = a.client.get(f"/works/{wid}").get_data(as_text=True)
    row = re.search(r'<div class="title-row">(.*?)</div>', page, re.S).group(1)
    assert row.index("<h1>Lantern") < row.index(f'href="/works/{wid}/edit">Edit Details</a>')

def test_library_filter():
    a = App()
    a.add_work(title="Reading one", status="reading")
    a.add_work(title="Paused one", status="paused")
    a.client.get("/")                       # clears the "Added …" messages
    page = a.client.get("/?status=paused").get_data(as_text=True)
    assert "Paused one" in page and "Reading one" not in page
    page = a.client.get("/").get_data(as_text=True)
    assert 'All <span class="count">2</span>' in page and 'Paused <span class="count">1</span>' in page
    assert "Paused one" in a.client.get("/?status=nonsense").get_data(as_text=True)   # unknown filter shows all

def test_library_most_recent_first():
    a = App()
    older = a.add_work(title="Older")
    a.add_work(title="Newer")
    a.client.get("/")                       # clears the "Added …" messages
    page = a.client.get("/").get_data(as_text=True)
    assert page.index("Newer") < page.index("Older")
    a.post_entry(older, body="back to this one", posted_at="2099-01-01T00:00:00Z")   # a journal entry counts as activity
    page = a.client.get("/").get_data(as_text=True)
    assert page.index("Older") < page.index("Newer")

def test_library_order_follows_reading_activity():
    a = App()
    one, two = a.add_work(title="Work One"), a.add_work(title="Work Two")
    conn = a.db()
    try:   # both added and last read long ago, One more recently
        for wid, when in ((one, "2026-02-01T00:00:00Z"), (two, "2026-01-01T00:00:00Z")):
            conn.execute("UPDATE work SET created_at = ? WHERE id = ?", (when, wid))
            conn.execute("UPDATE journal_entry SET posted_at = ? WHERE work_id = ?", (when, wid))
        conn.commit()
    finally:
        conn.close()
    order = lambda: (lambda page: page.index("Work One") < page.index("Work Two"))(a.client.get("/").get_data(as_text=True))
    a.client.get("/")   # clears the "Added …" messages
    assert order()
    # Edits that aren't reading don't move Two up: details, notes, review, tags, and deleting a status change
    a.client.post(f"/works/{two}/edit", data={"title": "Work Two", "format_code": "manga", "length_unit": "chapter"},
                  content_type="multipart/form-data")
    a.client.post(f"/works/{two}/notes", data={"notes_md": "hmm"})
    a.client.post(f"/works/{two}/review", data={"review_md": "fine", "rating": "7"})
    a.client.post(f"/works/{two}/tags", data={"name": "Horror"})
    a.client.post(f"/works/{two}/status", data={"status": "paused"})
    a.client.post(f"/entries/{a.one('SELECT max(id) FROM journal_entry WHERE work_id = ?', (two,))}/delete")
    assert a.one("SELECT updated_at > '2026-06-01' FROM work WHERE id = ?", (two,)) == 1   # it was edited
    assert order()
    # Changing its progress does
    a.client.post(f"/works/{two}/progress", data={"progress": "3"})
    assert a.one("SELECT progress_changed_at > '2026-06-01' FROM work WHERE id = ?", (two,)) == 1
    assert not order()
    # and so does a status change on One (it's a journal entry), made later than that
    conn = a.db()
    try:
        conn.execute("UPDATE work SET progress_changed_at = '2026-06-01T00:00:00Z' WHERE id = ?", (two,))
        conn.commit()
    finally:
        conn.close()
    a.client.post(f"/works/{one}/status", data={"status": "paused"})
    assert order()

def test_missing_pages_and_bad_requests():
    a = App()
    wid = a.add_work()
    assert a.client.get("/entries/999/edit").status_code == 404
    assert a.client.post("/entries/999/delete").status_code == 404
    assert a.client.post("/works/999/status", data={"status": "paused"}).status_code == 404
    assert a.client.post(f"/works/{wid}/status", data={"status": "nonsense"}).status_code == 400
    assert a.one("SELECT COUNT(*) FROM status_event WHERE work_id = ?", (wid,)) == 1

def test_upload_too_large():
    a = App()
    wid = a.add_work()
    a.app.config["MAX_CONTENT_LENGTH"] = 10_000   # stand-in for the real 200 MB limit
    r = a.post_entry(wid, expect=413, body="x", images=[(io.BytesIO(b"0" * 20_000), "big.png")])
    assert "Upload too large" in r.get_data(as_text=True)
    assert a.one("SELECT COUNT(*) FROM journal_entry WHERE kind = 'note'") == 0

def test_empty_library_message():
    a = App()
    page = a.client.get("/").get_data(as_text=True)
    assert "You don't have any works in your journal. Use the Add Work button to add one." in page
    assert ">Add Work</a>" in page
    assert "Restoring or moving your journal" in page

def test_media_cannot_escape_data_folder():
    a = App()
    for url in ("/media/journal.db", "/media/images/../journal.db", "/media/images/%2e%2e/journal.db",
                "/media/images/./../journal.db", "/media/images//journal.db", "/media/images/..%5Cjournal.db",
                "/media/images/..\\journal.db"):
        assert a.client.get(url).status_code == 404, url

def test_reopening_existing_data_folder():
    a = App()
    a.add_work(title="Persisted")
    again = create_app(a.tmp.name, testing=True)
    assert "Persisted" in again.test_client().get("/").get_data(as_text=True)

def test_footer_version_links_and_credit():
    a = App()
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION)
    footer = re.search(r'<footer class="site">(.*?)</footer>', a.client.get("/").get_data(as_text=True), re.S).group(1)
    assert f'Reading Journal {VERSION} • <a href="/changelog">Changelog</a> • <a href="/credits">Credits</a>' in footer
    for href in ('href="/"', 'href="/tags"', 'href="/works/new"'):
        assert href in footer, href

def test_credits_page():
    a = App()
    r = a.client.get("/credits")
    page = r.get_data(as_text=True)
    r.close()
    assert r.status_code == 200 and "<h1>Credits</h1>" in page
    # CC BY: creator, that it was changed, and a link to the license
    assert "The notebook icon by EmojiOne, recolored, licensed under" in page
    assert 'href="https://creativecommons.org/licenses/by/4.0/"' in page
    # the font and SortableJS licenses ship with the app and are linked
    for path in ("/static/fonts/OFL-zen-maru-gothic.txt", "/static/MIT-sortablejs.txt"):
        assert f'href="{path}"' in page, path
        f = a.client.get(path)
        assert f.status_code == 200, path
        f.close()
    s = a.client.get("/static/Sortable.min.js")
    assert s.status_code == 200 and b"Sortable 1.15.6 - MIT" in s.data
    s.close()

def test_changelog_page():
    a = App()
    r = a.client.get("/changelog")
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and "<h1>Changelog</h1>" in page and "<h2>0.1.0" in page

def test_changelog_hides_empty_unreleased():
    from journal.views import hide_empty_unreleased
    empty = "# Changelog\n\n## Unreleased\n\n## 0.2.0 (2027-01-01)\n\n- Thing\n"
    assert hide_empty_unreleased(empty) == "# Changelog\n\n## 0.2.0 (2027-01-01)\n\n- Thing\n"
    assert hide_empty_unreleased("# Changelog\n\n## Unreleased\n") == "# Changelog\n\n"
    filled = "# Changelog\n\n## Unreleased\n\n- New thing\n\n## 0.2.0 (2027-01-01)\n"
    assert hide_empty_unreleased(filled) == filled

def test_logo_served():
    a = App()
    r = a.client.get("/static/emojione-notebook.svg")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"
    r.close()

# ---------------------------------------------------------------- database upgrades

@contextmanager
def schema_version(target, migrations):
    """Pretend the app's schema is at `target`, with these upgrade steps."""
    saved = dbmod.SCHEMA_VERSION, dbmod.MIGRATIONS
    dbmod.SCHEMA_VERSION, dbmod.MIGRATIONS = target, migrations
    try:
        yield
    finally:
        dbmod.SCHEMA_VERSION, dbmod.MIGRATIONS = saved

def refused(a):
    """Start-up check that must fail; returns the message the person would see."""
    try:
        dbmod.init_db(a.app.config["DB_PATH"])
    except dbmod.SetupError as e:
        return str(e)
    raise AssertionError("the journal opened a database it should have refused")

def backups(a):
    return sorted(Path(a.tmp.name, "backups").glob("*.db"))

def add_shelf(conn):
    conn.execute("ALTER TABLE work ADD COLUMN shelf TEXT")

def has_shelf(a):
    return a.one("SELECT COUNT(*) FROM pragma_table_info('work') WHERE name = 'shelf'") == 1

# The safety tests below pretend the app has moved past the real current version V.
V = dbmod.SCHEMA_VERSION

def test_upgrade_backs_up_then_migrates():
    a = App()
    a.add_work(title="Before")
    with schema_version(V + 1, {V: add_shelf}):
        dbmod.init_db(a.app.config["DB_PATH"])
    assert a.one("PRAGMA user_version") == V + 1 and has_shelf(a)
    [backup] = backups(a)
    old = connect(backup)
    try:
        assert old.execute("PRAGMA user_version").fetchone()[0] == V
        assert old.execute("SELECT title FROM work").fetchone()[0] == "Before"
        assert old.execute("SELECT COUNT(*) FROM pragma_table_info('work') WHERE name = 'shelf'").fetchone()[0] == 0
    finally:
        old.close()

def test_upgrade_runs_every_step_in_order():
    a = App()
    a.add_work()
    steps = {V: add_shelf, V + 1: lambda c: c.execute("UPDATE work SET shelf = 'top'")}
    with schema_version(V + 2, steps):
        dbmod.init_db(a.app.config["DB_PATH"])
    assert a.one("PRAGMA user_version") == V + 2
    assert a.one("SELECT shelf FROM work") == "top"
    assert len(backups(a)) == 1   # one backup per upgrade, not per step

def test_failed_upgrade_changes_nothing():
    a = App()
    def broken(conn):
        add_shelf(conn)
        raise ValueError("step went wrong")
    with schema_version(V + 1, {V: broken}):
        msg = refused(a)
    [backup] = backups(a)
    assert "nothing was changed" in msg and "step went wrong" in msg and str(backup) in msg
    assert a.one("PRAGMA user_version") == V and not has_shelf(a)
    assert a.one("PRAGMA foreign_keys") == 1

def test_upgrade_that_breaks_links_is_undone():
    a = App()
    orphan = lambda c: c.execute("INSERT INTO work_creator VALUES (999, 999, 'author')")
    with schema_version(V + 1, {V: orphan}):
        msg = refused(a)
    assert "broken links" in msg
    assert a.one("PRAGMA user_version") == V
    assert a.one("SELECT COUNT(*) FROM work_creator") == 0

def test_newer_database_refused():
    a = App()
    conn = a.db()
    try:
        conn.execute(f"PRAGMA user_version = {V + 1}")
    finally:
        conn.close()
    msg = refused(a)
    assert "newer version" in msg
    assert a.one("PRAGMA user_version") == V + 1
    assert backups(a) == []

def test_missing_upgrade_step_refused():
    a = App()
    with schema_version(V + 2, {V: add_shelf}):   # no step from V + 1 to V + 2
        msg = refused(a)
    assert f"no upgrade from version {V + 1}" in msg
    assert a.one("PRAGMA user_version") == V and not has_shelf(a)
    assert backups(a) == []

def test_upgrade_from_v2_journal():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'Old Work', 'manga')")
        conn.execute("INSERT INTO journal_entry(work_id, body_md, progress_value, progress_unit) VALUES (1, 'old', 64, 'chapter')")
    a = App(old_schema="schema_v2.sql", before=old_data)   # starting the app upgrades it
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert a.one("SELECT progress_current FROM work WHERE id = 1") == 64   # data kept
    # the upgraded journal has the same tables, views and triggers as a brand-new one
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
    finally:
        conn.close()
        new_conn.close()
    # v3 rule: correcting an old entry during a reread leaves progress alone
    a.client.post("/works/1/progress", data={"progress": "0"})
    eid = a.one("SELECT id FROM journal_entry WHERE body_md = 'old'")
    a.client.post(f"/entries/{eid}/edit", data={"body": "old", "progress": "65"}, content_type="multipart/form-data")
    assert a.one("SELECT progress_current FROM work WHERE id = 1") == 0

def test_upgrade_from_v3_journal_moves_publishers():
    def old_data(conn):
        conn.executemany("INSERT INTO work(id, title, format_code, publisher) VALUES (?, ?, 'manga', ?)",
                         [(1, "One", "Kodansha"), (2, "Two", " kodansha "), (3, "Three", None), (4, "Four", "")])
    a = App(old_schema="schema_v3.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert work_publisher_names(a, 1) == ["Kodansha"] and work_publisher_names(a, 2) == ["Kodansha"]
    assert work_publisher_names(a, 3) == [] and work_publisher_names(a, 4) == []
    assert a.one("SELECT COUNT(*) FROM publisher") == 1
    # same tables, views, triggers and columns as a brand-new journal
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info(?)"
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        for table in ("work", "publisher", "work_publisher"):
            assert conn.execute(columns, (table,)).fetchall() == new_conn.execute(columns, (table,)).fetchall(), table
    finally:
        conn.close()
        new_conn.close()
    assert "<dt>Publisher</dt><dd>Kodansha</dd>" in a.client.get("/works/2").get_data(as_text=True)

def test_upgrade_from_v4_journal_adds_tag_categories():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.execute("INSERT INTO tag(id, name, category) VALUES (50, 'My Own Tag', 'trope'), (51, 'Space Opera', 'genre')")
        conn.execute("INSERT INTO tag(id, name) VALUES (52, 'romance')")   # a starter tag's name, typed differently
        conn.execute("INSERT INTO work_tag(work_id, tag_id, justification_md) VALUES (1, 50, 'why')")
    a = App(old_schema="schema_v4.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    # tags already there are kept, with their links; the old word 'genre' becomes the Genre category
    assert a.one("SELECT category_id FROM tag WHERE id = 50") is None
    assert a.one("SELECT c.name FROM tag t JOIN tag_category c ON c.id = t.category_id WHERE t.id = 51") == "Genre"
    assert a.one("SELECT justification_md FROM work_tag WHERE tag_id = 50") == "why"
    # an existing tag with a starter name isn't duplicated; it gets the starter category
    assert a.one("SELECT COUNT(*) FROM tag WHERE name = 'Romance'") == 1
    assert a.one("SELECT c.name FROM tag t JOIN tag_category c ON c.id = t.category_id WHERE t.id = 52") == "Genre"
    # the starter list arrived, the same as in a brand-new journal
    fresh = App()
    for sql in ("SELECT COUNT(*) FROM tag_category", "SELECT COUNT(*) FROM tag_alias",
                "SELECT COUNT(*) FROM cw_setting", "SELECT COUNT(*) FROM tag WHERE parent_id IS NOT NULL"):
        assert a.one(sql) == fresh.one(sql), sql
    assert a.one("SELECT COUNT(*) FROM tag") == fresh.one("SELECT COUNT(*) FROM tag") + 2   # plus the two of mine
    # same tables, views, triggers and columns as a brand-new journal
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info(?)"
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        for table in ("tag", "tag_category"):
            assert conn.execute(columns, (table,)).fetchall() == new_conn.execute(columns, (table,)).fetchall(), table
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v5_journal_stops_cw_inheritance():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.execute("INSERT INTO tag(id, name, parent_id) VALUES (900, 'My Gore', (SELECT id FROM tag WHERE name = 'Violence'))")
        conn.execute("INSERT INTO work_tag(work_id, tag_id) VALUES (1, 900)")
        conn.execute("INSERT INTO tag(id, name) VALUES (901, 'Boys'' Love')")
        conn.execute("INSERT INTO tag_alias(alias, tag_id) VALUES ('Yaoi', 901)")
        assert conn.execute("SELECT COUNT(*) FROM work_cw").fetchone()[0] == 1   # inherited before
    a = App(old_schema="schema_v5.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert a.one("SELECT COUNT(*) FROM work_cw") == 0 and a.one("SELECT parent_id FROM tag WHERE id = 900")
    a.client.post("/works/1/tags", data={"name": "Violence"})
    assert a.one("SELECT cw_tags FROM work_cw WHERE work_id = 1") == "Violence"
    # tags remember the alias they were added by, and the Original Language tags arrived
    a.client.post("/works/1/tags", data={"name": "yaoi"})
    assert a.one("SELECT alias FROM work_tag WHERE work_id = 1 AND tag_id = (SELECT id FROM tag WHERE name = 'Boys'' Love')") == "Yaoi"
    assert a.one("SELECT COUNT(*) FROM tag t JOIN tag_category c ON c.id = t.category_id WHERE c.name = 'Original Language'") == 4
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('work_tag')"
    # same tables, views and triggers as a brand-new journal, and the views say the same thing
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    view = "SELECT sql FROM sqlite_master WHERE name = ?"
    squash = lambda sql: re.sub(r"\s+", "", sql)   # spacing aside
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        assert conn.execute(columns).fetchall() == new_conn.execute(columns).fetchall()
        for name in ("image_cw", "work_cw"):
            assert squash(conn.execute(view, (name,)).fetchone()[0]) == squash(new_conn.execute(view, (name,)).fetchone()[0]), name
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v6_journal_adds_alias_on_works():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.execute("INSERT INTO tag(id, name) VALUES (901, 'Boys'' Love')")
        conn.execute("INSERT INTO tag_alias(alias, tag_id) VALUES ('Yaoi', 901)")
        conn.execute("INSERT INTO work_tag(work_id, tag_id, justification_md) VALUES (1, 901, 'why')")
    a = App(old_schema="schema_v6.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    r = a.client.get("/works/1")
    assert r.status_code == 200 and ">Boys&#39; Love" in r.get_data(as_text=True)   # the page that failed before
    assert a.one("SELECT justification_md FROM work_tag WHERE tag_id = 901") == "why" and a.one("SELECT alias FROM work_tag") is None
    a.client.post("/works/1/tags/901/remove")
    a.client.post("/works/1/tags", data={"name": "yaoi"})
    assert a.one("SELECT alias FROM work_tag WHERE work_id = 1") == "Yaoi"
    assert a.one("SELECT COUNT(*) FROM tag t JOIN tag_category c ON c.id = t.category_id WHERE c.name = 'Original Language'") == 4
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('work_tag')"
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        assert conn.execute(columns).fetchall() == new_conn.execute(columns).fetchall()
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v7_journal_adds_alias_setting_and_capitals():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.execute("INSERT INTO tag(id, name) VALUES (901, 'Boys'' Love')")
        conn.execute("INSERT INTO tag_alias(alias, tag_id) VALUES ('Yaoi', 901)")
        conn.execute("INSERT INTO work_tag(work_id, tag_id, alias) VALUES (1, 901, 'Yaoi')")
        conn.execute("UPDATE tag SET name = 'sexual assault (renamed)' WHERE name = 'Sexual assault'")
    a = App(old_schema="schema_v7.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert a.one("SELECT show_on_works FROM tag_alias WHERE alias = 'Yaoi'") == 1   # shown, as before
    assert 'Yaoi <span class="alias-of">' in a.client.get("/works/1").get_data(as_text=True)
    # the default CW gets its capitals; one renamed by hand is left as it is
    assert a.one("SELECT COUNT(*) FROM tag WHERE name = 'Explicit Sex' COLLATE BINARY") == 1
    assert a.one("SELECT COUNT(*) FROM tag WHERE name = 'sexual assault (renamed)' COLLATE BINARY") == 1
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('tag_alias')"
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        assert conn.execute(columns).fetchall() == new_conn.execute(columns).fetchall()
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v8_journal_links_status_entries():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.executemany("INSERT INTO status_event(id, work_id, status_code, changed_at) VALUES (?, 1, ?, ?)",
                         [(1, "tbr", "2026-01-01T00:00:00Z"), (2, "reading", "2026-02-01T00:00:00Z"),
                          (3, "completed", "2026-03-01T00:00:00Z"), (4, "reading", "2026-04-01T00:00:00Z")])
        add = """INSERT INTO journal_entry(work_id, kind, posted_at, status_event_id, status_from, status_to)
                 VALUES (1, 'status', ?, ?, ?, ?)"""
        conn.execute(add, ("2026-01-01T00:00:00Z", 1, None, "tbr"))
        conn.execute(add, ("2026-02-01T00:00:00Z", 2, "tbr", "reading"))
        # the Completed entry was deleted under the old rules, so the change still counted
        conn.execute(add, ("2026-05-01T00:00:00Z", 4, "completed", "reading"))   # its date was edited later
    a = App(old_schema="schema_v8.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    conn = a.db()
    try:
        feed = [tuple(r) for r in conn.execute("SELECT status_event_id, status_from, status_to, posted_at FROM journal_entry "
                                               "ORDER BY posted_at, id")]
        assert feed == [(1, None, "tbr", "2026-01-01T00:00:00Z"), (2, "tbr", "reading", "2026-02-01T00:00:00Z"),
                        (3, "reading", "completed", "2026-03-01T00:00:00Z"), (4, "completed", "reading", "2026-05-01T00:00:00Z")]
        assert conn.execute("SELECT changed_at FROM status_event WHERE id = 4").fetchone()[0] == "2026-05-01T00:00:00Z"
    finally:
        conn.close()
    # the returned Completed entry can now be deleted, and that undoes it
    eid = a.one("SELECT id FROM journal_entry WHERE status_event_id = 3")
    a.client.post(f"/entries/{eid}/delete")
    assert a.one("SELECT COUNT(*) FROM work_completion_count") == 0
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    trigger = "SELECT sql FROM sqlite_master WHERE name = ?"
    squash = lambda sql: re.sub(r"\s+", "", sql)
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        for name in ("journal_status_deleted", "journal_status_moved"):
            assert squash(conn.execute(trigger, (name,)).fetchone()[0]) == squash(new_conn.execute(trigger, (name,)).fetchone()[0]), name
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v9_journal_adds_cw_link():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.execute("INSERT INTO tag(id, name) VALUES (900, 'Old Parent'), (901, 'Old Kid')")
        conn.execute("UPDATE tag SET parent_id = 900 WHERE id = 901")
        conn.execute("INSERT INTO cw_setting(tag_id, blur, badge) VALUES (900, 0, 1), (901, 1, 0)")   # as "Apply CW" left them
        conn.execute("INSERT INTO work_tag(work_id, tag_id) VALUES (1, 901)")
    a = App(old_schema="schema_v9.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert a.one("SELECT link_children FROM cw_setting WHERE tag_id = 900") == 0   # not linked
    assert a.one("SELECT blur || badge FROM work_cw WHERE work_id = 1") == "10"     # the kid keeps its own CW and settings
    edit_tag(a, 900, cw="1", cw_link="1")
    edit_tag(a, 901)   # untick the kid's own CW: the link still makes it one
    assert a.one("SELECT linked_from FROM tag_cw WHERE tag_id = 901") == 900
    assert a.one("SELECT blur || badge FROM work_cw WHERE work_id = 1") == "01"     # now the parent's settings
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('cw_setting')"
    view = "SELECT sql FROM sqlite_master WHERE name = ?"
    squash = lambda sql: re.sub(r"\s+", "", sql)
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        assert conn.execute(columns).fetchall() == new_conn.execute(columns).fetchall()
        for name in ("tag_cw", "image_cw", "work_cw"):
            assert squash(conn.execute(view, (name,)).fetchone()[0]) == squash(new_conn.execute(view, (name,)).fetchone()[0]), name
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v10_journal_tracks_progress_changes():
    def old_data(conn):
        conn.execute("""INSERT INTO work(id, title, format_code, progress_current, created_at, updated_at)
                        VALUES (1, 'One', 'manga', 4, '2026-01-01T00:00:00Z', '2026-03-01T00:00:00Z')""")
    a = App(old_schema="schema_v10.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert a.one("SELECT progress_changed_at FROM work WHERE id = 1") is None   # not known yet
    assert a.one("SELECT progress_current FROM work WHERE id = 1") == 4
    a.client.post("/works/1/progress", data={"progress": "5"})
    assert a.one("SELECT progress_changed_at FROM work WHERE id = 1") is not None
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info('work')"
    trigger = "SELECT sql FROM sqlite_master WHERE name = 'work_progress_changed'"
    squash = lambda sql: re.sub(r"\s+", "", sql)
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        assert conn.execute(columns).fetchall() == new_conn.execute(columns).fetchall()
        assert squash(conn.execute(trigger).fetchone()[0]) == squash(new_conn.execute(trigger).fetchone()[0])
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v11_journal_adds_image_captions_and_inherited_cws():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga'), (2, 'Two', 'manga')")
        conn.execute("INSERT INTO image(id, file_path, sha256, mime_type) VALUES (1, 'images/a.png', 'a', 'image/png')")
        conn.execute("INSERT INTO journal_entry(id, work_id, body_md) VALUES (1, 1, 'x')")
        conn.execute("INSERT INTO journal_entry_image(entry_id, image_id) VALUES (1, 1)")
        conn.execute("INSERT INTO work_gallery(work_id, image_id, caption_md) VALUES (1, 1, 'old'), (2, 1, NULL)")
        conn.execute("INSERT INTO work_tag(work_id, tag_id) SELECT 1, id FROM tag WHERE name = 'Violence'")
    a = App(old_schema="schema_v11.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert list(map(tuple, a.db_rows("SELECT work_id FROM work_gallery"))) == [(1,)]   # work 2's journal never had it
    assert list(map(tuple, a.db_rows("SELECT caption_md, spoiler, blur_override FROM image"))) == [(None, 0, 0)]
    assert a.db_rows("SELECT * FROM image_cw") == []   # safe mode is off, so work 1's CW doesn't blur it
    objects = "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY 1, 2"
    columns = "SELECT name, type, \"notnull\", dflt_value, pk FROM pragma_table_info(?)"
    sql = "SELECT sql FROM sqlite_master WHERE name = ?"
    squash = lambda text: re.sub(r"\s+", "", re.sub(r"--[^\n]*", "", text))
    fresh = App()
    conn, new_conn = a.db(), fresh.db()
    try:
        assert conn.execute(objects).fetchall() == new_conn.execute(objects).fetchall()
        for table in ("image", "work_gallery"):
            assert conn.execute(columns, (table,)).fetchall() == new_conn.execute(columns, (table,)).fetchall()
        for name in ("image_cw", "journal_image_removed", "journal_entry_highlights_deleted"):
            assert squash(conn.execute(sql, (name,)).fetchone()[0]) == squash(new_conn.execute(sql, (name,)).fetchone()[0]), name
    finally:
        conn.close()
        new_conn.close()

def test_upgrade_from_v12_journal_blurs_images_by_own_cws_only():
    def old_data(conn):
        conn.execute("INSERT INTO work(id, title, format_code) VALUES (1, 'One', 'manga')")
        conn.execute("INSERT INTO image(id, file_path, sha256, mime_type) VALUES (1, 'images/a.png', 'a', 'image/png')")
        conn.execute("INSERT INTO journal_entry(id, work_id, body_md) VALUES (1, 1, 'x')")
        conn.execute("INSERT INTO journal_entry_image(entry_id, image_id) VALUES (1, 1)")
        conn.execute("INSERT INTO work_tag(work_id, tag_id) SELECT 1, id FROM tag WHERE name = 'Violence'")
        assert conn.execute("SELECT blur FROM image_cw").fetchone()[0] == 1   # level 12: inherited
    a = App(old_schema="schema_v12.sql", before=old_data)
    assert a.one("PRAGMA user_version") == V and len(backups(a)) == 1
    assert a.db_rows("SELECT * FROM image_cw") == []
    sql = "SELECT sql FROM sqlite_master WHERE name = 'image_cw'"
    squash = lambda text: re.sub(r"\s+", "", re.sub(r"--[^\n]*", "", text))
    fresh = App()
    assert squash(a.one(sql)) == squash(fresh.one(sql))

def test_starter_tags_in_new_journal():
    a = App()
    cats = a.one("SELECT group_concat(name, ', ') FROM (SELECT name FROM tag_category ORDER BY position)")
    assert cats == "Genre, Audience, Relationships, Mood, Themes, Plot, Characters, Setting, Form, Original Language"
    assert a.one("SELECT group_concat(name, ', ') FROM (SELECT t.name FROM tag t JOIN tag_category c ON c.id = t.category_id WHERE c.name = 'Original Language' ORDER BY t.id)") == "Japanese, Chinese, Korean, English"
    assert a.one("SELECT description_md FROM tag_category WHERE name = 'Plot'") == "What happens: the premise and the hooks."
    tag = lambda name: a.one("""SELECT c.name || '|' || (t.id IN (SELECT tag_id FROM cw_setting))
                                FROM tag t JOIN tag_category c ON c.id = t.category_id WHERE t.name = ?""", (name,))
    assert tag("Horror") == "Genre|1" and tag("Found Family") == "Relationships|0" and tag("Violence") == "Themes|1"
    assert a.one("SELECT t.name FROM tag_alias a JOIN tag t ON t.id = a.tag_id WHERE a.alias = 'yaoi'") == "Boys' Love"
    assert a.one("SELECT p.name FROM tag t JOIN tag p ON p.id = t.parent_id WHERE t.name = 'Otome Isekai'") == "Isekai"
    assert a.one("SELECT COUNT(*) FROM tag WHERE category_id IS NULL") == 0
    # loading again changes nothing
    conn = a.db()
    try:
        before = conn.execute("SELECT COUNT(*) FROM tag").fetchone()[0]
        dbmod.load_starter_tags(conn)
        assert conn.execute("SELECT COUNT(*) FROM tag").fetchone()[0] == before
        conn.rollback()
    finally:
        conn.close()

def test_starter_files_are_consistent():
    """The checks a hand-edited spreadsheet needs: known packs and categories, parents that exist, no clashing names."""
    import csv
    with open(dbmod.STARTER_TAGS_PATH, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == dbmod.TAG_COLUMNS
        rows = [r for r in reader if r["Tag"].strip()]
    categories, _ = dbmod.read_starter_files()
    assert all(re.fullmatch(r"#[0-9a-f]{6}", c["color"]) for c in categories)
    known = {c["name"] for c in categories}
    pack_of = {}
    for r in rows:
        name = r["Tag"].strip()
        assert r["Pack"] in dbmod.STARTER_PACKS, (name, r["Pack"])
        assert r["Category"] in known, (name, r["Category"])
        assert r["CW"].strip().lower() in ("", "yes"), (name, r["CW"])
        assert ";" not in name and name == " ".join(name.split()), name
        pack_of.setdefault(name.casefold(), set()).add(r["Pack"])
    owner = {}
    for r in rows:
        for alias in dbmod.split_names(r["Aliases"]) + dbmod.split_names(r["Aliases not shown on works"]):
            assert alias.casefold() not in pack_of, f"{alias} is a tag and an alias"
            assert owner.setdefault(alias.casefold(), r["Tag"].casefold()) == r["Tag"].casefold(), f"{alias} is on two tags"
    parent = {}
    for r in rows:
        if r["Parent"].strip():
            p = r["Parent"].strip().casefold()
            assert p in pack_of, f"{r['Tag']}'s parent {r['Parent']} isn't a tag"
            parent[r["Tag"].casefold()] = p
    for name in parent:   # no loops
        seen, at = set(), name
        while at in parent:
            assert at not in seen, f"{name} is inside itself"
            seen.add(at)
            at = parent[at]

def test_starter_packs_load_only_what_is_picked():
    import csv
    folder = Path(tempfile.mkdtemp())
    try:
        with open(folder / "cats.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["Category", "Color", "Description"])
            w.writerows([["Genre", "#B4532A", "What kind"], ["Leads", "#374db9", "One lead"], ["Unused", "#000000", ""]])
        with open(folder / "tags.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(dbmod.TAG_COLUMNS)
            w.writerows([["General", "Genre", "Mafia Story", "", "", "Mob Story", "Mafiya", "Works featuring the *mafia*.", "a page"],
                         ["18+ Romance", "Leads", "Possessive Behavior", "", "", "", "", "", ""],
                         ["BL", "Leads", "Possessive Top", "Possessive Behavior", "yes", "Possessive Seme", "", "", ""],
                         ["GL", "Leads", "Possessive Top", "Possessive Behavior", "yes", "Possessive Tachi", "", "", ""]])
        def journal(packs):
            conn = sqlite3.connect(":memory:")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(dbmod.SCHEMA_PATH.read_text(encoding="utf-8"))
            dbmod.add_starter_tags(conn, *dbmod.read_starter_files(folder / "tags.csv", folder / "cats.csv", packs))
            return conn
        # General is always included, even when only add-ons are picked
        cats, tags = dbmod.read_starter_files(folder / "tags.csv", folder / "cats.csv", {"BL"})
        assert {t["name"] for t in tags} == {"Possessive Top"}   # read_starter_files takes the packs as given
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(dbmod.SCHEMA_PATH.read_text(encoding="utf-8"))
            real = dbmod.read_starter_files
            dbmod.read_starter_files = lambda packs: real(folder / "tags.csv", folder / "cats.csv", packs)
            try:
                dbmod.load_starter_tags(conn, packs={"BL"})
            finally:
                dbmod.read_starter_files = real
            assert conn.execute("SELECT COUNT(*) FROM tag WHERE name IN ('Mafia Story', 'Possessive Top')").fetchone()[0] == 2
        finally:
            conn.close()
        conn = journal({"General", "BL", "GL"})
        try:
            q = lambda sql: conn.execute(sql).fetchall()
            assert q("SELECT name, color FROM tag_category ORDER BY position") == [("Genre", "#b4532a"), ("Leads", "#374db9")]   # only categories in use
            assert q("SELECT description_md FROM tag WHERE name = 'Mafia Story'") == [("Works featuring the *mafia*.",)]
            assert sorted(q("SELECT alias, show_on_works FROM tag_alias")) == [("Mafiya", 0), ("Mob Story", 1), ("Possessive Seme", 1), ("Possessive Tachi", 1)]
            assert q("SELECT parent_id, id IN (SELECT tag_id FROM cw_setting) FROM tag WHERE name = 'Possessive Top'") == [(None, 1)]   # its parent's pack wasn't picked
            assert q("SELECT COUNT(*) FROM tag WHERE name = 'Possessive Behavior'") == [(0,)]
        finally:
            conn.close()
        conn = journal({"General", "18+ Romance", "BL"})
        try:
            assert conn.execute("SELECT p.name FROM tag t JOIN tag p ON p.id = t.parent_id WHERE t.name = 'Possessive Top'").fetchall() == [("Possessive Behavior",)]
            assert conn.execute("SELECT COUNT(*) FROM tag_alias WHERE alias = 'Possessive Tachi'").fetchone()[0] == 0
        finally:
            conn.close()
    finally:
        shutil.rmtree(folder)

def test_up_to_date_database_not_backed_up():
    a = App()
    dbmod.init_db(a.app.config["DB_PATH"])
    assert backups(a) == []


# ---------------------------------------------------------------- dev mode

def test_dev_mode_uses_demo_journal():
    import run
    data_dir, port = run.dev_settings({})
    assert data_dir.name == "journal-demo" and port == 8420
    assert run.dev_settings({"JOURNAL_DATA": "elsewhere"})[0] == Path("elsewhere")

def test_dev_mode_rereads_templates():
    import run
    with tempfile.TemporaryDirectory() as tmp:
        assert run.dev_app(tmp).jinja_env.auto_reload

def test_dev_mode_shows_error_instead_of_stopping():
    import run
    with tempfile.TemporaryDirectory() as tmp:
        not_a_folder = Path(tmp) / "file.txt"
        not_a_folder.write_text("x")
        app = run.dev_app(not_a_folder)   # create_app can't make a data folder here
        statuses = []
        body = b"".join(app({}, lambda status, headers: statuses.append(status)))
    assert statuses[0].startswith("500") and b"couldn't start" in body


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            cleanup()
            print(f"PASS  {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
            cleanup(strict=False)
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
