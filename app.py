"""Campus Lost & Found Library: Flask + SQLite."""
import getpass, json, os, re, secrets, sqlite3, sys, time, uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory, session
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

# ---------------- settings (edit here or use environment variables) ----------------
CAMPUS = os.environ.get("CAMPUS", "Your University Campus")
LOCATIONS = ["Main Library", "Student Union", "Science Building", "Engineering Hall",
             "Arts & Humanities", "Gymnasium", "Cafeteria", "Dormitories",
             "Parking Lots", "Lecture Hall A", "Campus Shuttle", "Quad / Outdoor"]
HOLD_PLACES = ["Library front desk", "Security office", "Student Union info desk", "Department office"]
STAFF_ACCOUNTS = os.environ.get("STAFF_ACCOUNTS", "")     # "alice:password1,bob:password2" (no commas in passwords)
STAFF_PASSWORD = os.environ.get("STAFF_PASSWORD")        # old single-password setup: becomes the user "staff"
SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
BASE = os.path.dirname(os.path.abspath(__file__))
# Set DATABASE_URL (e.g. postgresql://user:pass@host:5432/dbname) to use an external PostgreSQL
# database. Leave it unset to use a local SQLite file instead.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
PG = bool(DATABASE_URL)
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE, "lostfound.db"))
UPLOADS = os.environ.get("UPLOAD_DIR", os.path.join(BASE, "uploads"))
# -----------------------------------------------------------------------------------

os.makedirs(UPLOADS, exist_ok=True)
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)  # real visitor IP behind Render / nginx
app.config.update(SECRET_KEY=SECRET_KEY, MAX_CONTENT_LENGTH=6 * 1024 * 1024,
                  SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True)

STOP = set("""the a an and or of in on at to for with was were is are it its this that found left near by
from my had has have been being under over into onto very some one two lost item looks like there their them his her""".split())
SYN = {"phone": ["smartphone", "mobile"], "iphone": ["phone", "smartphone"], "android": ["phone"],
       "bottle": ["flask", "tumbler", "drink"], "flask": ["bottle"], "wallet": ["purse", "cardholder"],
       "purse": ["wallet", "bag"], "bag": ["backpack", "satchel"], "backpack": ["bag", "rucksack"],
       "keys": ["keychain", "keyring"], "key": ["keychain"], "glasses": ["eyeglasses", "spectacles"],
       "earbuds": ["headphones", "airpods"], "airpods": ["earbuds", "headphones"],
       "headphones": ["earphones", "audio"], "laptop": ["computer", "notebook"],
       "charger": ["cable", "adapter"], "umbrella": ["rain"], "jacket": ["coat", "clothing"],
       "hoodie": ["sweater", "clothing"], "sweater": ["hoodie", "clothing"], "id": ["card", "identification"],
       "card": ["id"], "calculator": ["math"], "watch": ["wristwatch"], "book": ["textbook"],
       "textbook": ["book"], "notebook": ["notes"]}


def make_keywords(title: str, desc: str, limit: int = 12) -> list:
    words = re.findall(r"[a-z0-9-]+", f"{title} {title} {desc}".lower())
    freq = Counter(w for w in words if len(w) > 2 and w not in STOP and not w.isdigit())
    base = [w for w, _ in freq.most_common(8)]
    extra = []
    for w in base:
        for s in SYN.get(w, []):
            if s not in base and s not in extra:
                extra.append(s)
    return (base + extra[:4])[:limit]


class DB:
    """Small wrapper so the same queries run on PostgreSQL and on SQLite."""

    def __init__(self):
        if PG:
            import psycopg
            from psycopg.rows import dict_row
            url = DATABASE_URL.replace("postgres://", "postgresql://", 1)
            self.con = psycopg.connect(url, row_factory=dict_row, connect_timeout=10)
        else:
            self.con = sqlite3.connect(DB_PATH)
            self.con.row_factory = sqlite3.Row

    def execute(self, sql, params=()):
        return self.con.execute(sql.replace("?", "%s") if PG else sql, params)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.con.rollback() if exc_type else self.con.commit()
        self.con.close()


def db():
    return DB()


def init_db():
    auto = "BIGSERIAL PRIMARY KEY" if PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
    blob = "BYTEA" if PG else "BLOB"
    tables = [
        """CREATE TABLE IF NOT EXISTS items(
          id TEXT PRIMARY KEY, title TEXT NOT NULL, descr TEXT DEFAULT '',
          location TEXT NOT NULL, date_found TEXT NOT NULL, keywords TEXT DEFAULT '[]',
          image_url TEXT DEFAULT '', status TEXT DEFAULT 'held', held_at TEXT DEFAULT '',
          history TEXT DEFAULT '[]', created TEXT)""",
        f"""CREATE TABLE IF NOT EXISTS claims(
          id {auto}, item_id TEXT, claimed_by TEXT, created TEXT)""",
        """CREATE TABLE IF NOT EXISTS users(
          username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, created TEXT)""",
        """CREATE TABLE IF NOT EXISTS lost_reports(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, student_id TEXT NOT NULL, email TEXT DEFAULT '',
          phone TEXT DEFAULT '', title TEXT NOT NULL, descr TEXT DEFAULT '', location TEXT DEFAULT '',
          date_lost TEXT, keywords TEXT DEFAULT '[]', image_url TEXT DEFAULT '',
          status TEXT DEFAULT 'open', handled_by TEXT DEFAULT '', created TEXT)""",
        """CREATE TABLE IF NOT EXISTS item_claims(
          id TEXT PRIMARY KEY, item_id TEXT NOT NULL, name TEXT NOT NULL, student_id TEXT NOT NULL,
          email TEXT DEFAULT '', phone TEXT DEFAULT '', evidence TEXT DEFAULT '', image_url TEXT DEFAULT '',
          status TEXT DEFAULT 'pending', pickup_place TEXT DEFAULT '', staff_note TEXT DEFAULT '',
          handled_by TEXT DEFAULT '', created TEXT, decided TEXT)""",
        """CREATE TABLE IF NOT EXISTS found_tips(
          id TEXT PRIMARY KEY, report_id TEXT NOT NULL, finder_name TEXT DEFAULT '', contact TEXT DEFAULT '',
          where_now TEXT DEFAULT '', location TEXT DEFAULT '', details TEXT DEFAULT '', image_url TEXT DEFAULT '',
          status TEXT DEFAULT 'new', created TEXT)""",
        f"""CREATE TABLE IF NOT EXISTS photos(name TEXT PRIMARY KEY, data {blob} NOT NULL)""",
    ]
    new_cols = (("items", "reporter_name", "TEXT DEFAULT ''"), ("items", "reporter_id", "TEXT DEFAULT ''"),
                ("items", "logged_by", "TEXT DEFAULT ''"), ("claims", "handled_by", "TEXT DEFAULT ''"),
                ("lost_reports", "is_public", "INTEGER DEFAULT 0"))
    with db() as con:
        for sql in tables:
            con.execute(sql)
        for table, col, coltype in new_cols:  # upgrade older databases in place, keeping their data
            if PG:
                con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {coltype}")
            elif col not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coltype}")


def now():
    return datetime.now(timezone.utc).isoformat()


def row_to_item(r, staff=False):
    d = dict(r)
    d["keywords"] = json.loads(d["keywords"] or "[]")
    d["history"] = json.loads(d["history"] or "[]")
    d.pop("created", None)
    if not staff:  # reporter details and staff names are private
        for k in ("reporter_name", "reporter_id", "logged_by"):
            d.pop(k, None)
        for h in d["history"]:
            h.pop("by", None)
    return d


def set_user(username, password):
    username = username.strip().lower()
    with db() as con:
        con.execute("INSERT INTO users(username,password_hash,created) VALUES(?,?,?) "
                    "ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash",
                    (username, generate_password_hash(password), now()))


def sync_env_accounts():
    for pair in (p.strip() for p in STAFF_ACCOUNTS.split(",")):
        if ":" in pair:
            u, p = pair.split(":", 1)
            if u.strip() and p:
                set_user(u, p)
    if STAFF_PASSWORD:
        with db() as con:
            n = con.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        if n == 0:
            set_user("staff", STAFF_PASSWORD)


def staff_only(fn):
    from functools import wraps
    @wraps(fn)
    def wrapper(*a, **k):
        if not session.get("staff"):
            return jsonify(error="Staff login required"), 401
        return fn(*a, **k)
    return wrapper


def clip(s, n):
    return (s or "").strip()[:n]


@app.get("/")
def index():
    return render_template("index.html", campus=CAMPUS, locs=LOCATIONS, holds=HOLD_PLACES)


@app.get("/photos/<path:name>")
def photos(name):
    if name[:2] in ("C-", "T-") and not session.get("staff"):
        abort(404)  # claim proof and finder photos are staff-only
    with db() as con:
        r = con.execute("SELECT data FROM photos WHERE name=?", (name,)).fetchone()
    if r:
        resp = Response(bytes(r["data"]), mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp
    return send_from_directory(UPLOADS, name)  # photos saved by older versions


@app.get("/api/me")
def me():
    return jsonify(staff=bool(session.get("staff")), username=session.get("staff") or "")


@app.post("/api/login")
def login():
    j = request.get_json(silent=True) or {}
    user, pw = clip(j.get("username"), 50).lower(), str(j.get("password", ""))
    with db() as con:
        r = con.execute("SELECT password_hash FROM users WHERE username=?", (user,)).fetchone()
    if r and check_password_hash(r["password_hash"], pw):
        session.clear()
        session["staff"] = user
        return jsonify(ok=True, username=user)
    time.sleep(1)  # slows down password guessing
    return jsonify(error="Wrong username or password"), 401


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/items")
def list_items():
    with db() as con:
        expire_stale(con)
        rows = con.execute("SELECT * FROM items ORDER BY date_found DESC, created DESC").fetchall()
    return jsonify(items=[row_to_item(r, bool(session.get("staff"))) for r in rows])


@app.post("/api/keywords")
@staff_only
def keywords():
    j = request.get_json(silent=True) or {}
    return jsonify(keywords=make_keywords(clip(j.get("title"), 80), clip(j.get("desc"), 2000)))


@app.post("/api/items")
@staff_only
def add_item():
    f = request.form
    title, loc = clip(f.get("title"), 80), clip(f.get("location"), 100)
    if not title or not loc:
        return jsonify(error="Item name and location are required"), 400
    rname, rid = clip(f.get("reporter_name"), 80), clip(f.get("reporter_id"), 30)
    if not rname or not rid:
        return jsonify(error="Reporter name and student ID are required"), 400
    if not re.fullmatch(r"[A-Za-z0-9-]{3,30}", rid):
        return jsonify(error="Student ID can only use letters, numbers and dashes"), 400
    descr, held = clip(f.get("descr"), 2000), clip(f.get("held_at"), 100)
    try:
        kws = [clip(k, 30).lower() for k in json.loads(f.get("keywords", "[]")) if clip(k, 30)][:16]
    except ValueError:
        kws = []
    kws = kws or make_keywords(title, descr)
    d = f.get("date_found") or date.today().isoformat()
    try:
        date.fromisoformat(d)
    except ValueError:
        return jsonify(error="Invalid date"), 400
    item_id, image_url = "i" + uuid.uuid4().hex[:10], ""
    photo, photo_data = request.files.get("photo"), None
    if photo:
        photo_data = photo.read()
        if not photo_data.startswith(b"\xff\xd8\xff"):
            return jsonify(error="Photo must be a JPEG"), 400
        if len(photo_data) > 2 * 1024 * 1024:
            return jsonify(error="Photo is too large (2 MB maximum)"), 400
        image_url = f"/photos/{item_id}.jpg"
    history = [{"t": now(), "by": session["staff"], "text": f"Logged as found at {loc}" + (f", held at {held}" if held else "")}]
    with db() as con:
        if photo_data:
            con.execute("INSERT INTO photos(name,data) VALUES(?,?)", (item_id + ".jpg", photo_data))
        con.execute("INSERT INTO items(id,title,descr,location,date_found,keywords,image_url,status,"
                    "held_at,history,created,reporter_name,reporter_id,logged_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (item_id, title, descr, loc, d, json.dumps(kws), image_url, "held",
                     held or "Not yet recorded", json.dumps(history), now(), rname, rid, session["staff"]))
    return jsonify(id=item_id)


@app.post("/api/items/<item_id>/status")
@staff_only
def set_status(item_id):
    j = request.get_json(silent=True) or {}
    status, note = j.get("status"), clip(j.get("note"), 200)
    if status not in ("held", "claimed"):
        return jsonify(error="Invalid status"), 400
    with db() as con:
        r = con.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if not r:
            return jsonify(error="Item not found"), 404
        if r["status"] == "pending":
            return jsonify(error="This item has an active claim. Review it in the Claims tab first."), 409
        history = json.loads(r["history"] or "[]")
        held_at = r["held_at"]
        if status == "claimed":
            history.append({"t": now(), "by": session["staff"], "text": "Claimed by the owner" + (f" ({note})" if note else "")})
            who = clip(j.get("claimed_by"), 100)
            if who:
                con.execute("INSERT INTO claims(item_id,claimed_by,created,handled_by) VALUES(?,?,?,?)", (item_id, who, now(), session["staff"]))
        else:
            held_at = clip(j.get("held_at"), 100) or held_at
            history.append({"t": now(), "by": session["staff"], "text": f"Now held at {held_at}" + (f" ({note})" if note else "")})
        con.execute("UPDATE items SET status=?, held_at=?, history=? WHERE id=?",
                    (status, held_at, json.dumps(history), item_id))
    return jsonify(ok=True)


CLAIM_DAYS = int(os.environ.get("CLAIM_DAYS", "7"))   # unreviewed claims expire and unlock the item
CLAIM_LIMIT, FOUND_LIMIT, LOOKUP_LIMIT = 3, 5, 20     # per visitor per hour
REF_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
EMAIL_RE = r"[^@\s]+@[^@\s]+\.[^@\s]+"


def rate_limited(bucket, limit):
    key, t = (bucket, request.remote_addr or "?"), time.time()
    hits = [x for x in _hits.get(key, []) if t - x < 3600]
    if len(hits) >= limit:
        _hits[key] = hits
        return True
    _hits[key] = hits + [t]
    return False


def refund_hit(bucket):
    h = _hits.get((bucket, request.remote_addr or "?"))
    if h:
        h.pop()


def new_ref(prefix):
    return prefix + "".join(secrets.choice(REF_CHARS) for _ in range(6))


def read_jpeg(file):
    if not file:
        return None, None
    data = file.read()
    if not data.startswith(b"\xff\xd8\xff"):
        return None, "Photo must be a JPEG"
    if len(data) > 2 * 1024 * 1024:
        return None, "Photo is too large (2 MB maximum)"
    return data, None


def add_history(con, item_id, text, by=""):
    r = con.execute("SELECT history FROM items WHERE id=?", (item_id,)).fetchone()
    if r:
        h = json.loads(r["history"] or "[]")
        h.append({"t": now(), "by": by, "text": text})
        con.execute("UPDATE items SET history=? WHERE id=?", (json.dumps(h), item_id))


def expire_stale(con):
    """Claims nobody reviewed in CLAIM_DAYS expire, so an item is never locked forever."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=CLAIM_DAYS)).isoformat()
    for r in con.execute("SELECT id,item_id FROM item_claims WHERE status='pending' AND created < ?",
                         (cutoff,)).fetchall():
        con.execute("UPDATE item_claims SET status='expired', decided=? WHERE id=?", (now(), r["id"]))
        con.execute("UPDATE items SET status='held' WHERE id=? AND status='pending'", (r["item_id"],))
        add_history(con, r["item_id"], "Claim expired without review; the item is available again")


# ---------------- claims on found items (anyone can submit, staff decide) ----------------
@app.post("/api/items/<item_id>/claim")
def claim_item(item_id):
    f = request.form
    if f.get("website"):  # honeypot
        return jsonify(ref="C-000000")
    name, sid = clip(f.get("name"), 80), clip(f.get("student_id"), 30)
    email, phone, evidence = clip(f.get("email"), 120), clip(f.get("phone"), 30), clip(f.get("evidence"), 2000)
    if not (name and sid and email and evidence):
        return jsonify(error="Name, student ID, email and proof of ownership are required"), 400
    if not re.fullmatch(r"[A-Za-z0-9-]{3,30}", sid):
        return jsonify(error="Student ID can only use letters, numbers and dashes"), 400
    if not re.fullmatch(EMAIL_RE, email):
        return jsonify(error="Please enter a valid email address"), 400
    if len(evidence) < 20:
        return jsonify(error="Please describe the item in more detail (at least 20 characters)"), 400
    photo_data, err = read_jpeg(request.files.get("photo"))
    if err:
        return jsonify(error=err), 400
    if rate_limited("claim", CLAIM_LIMIT):
        return jsonify(error="Too many claims from this connection. Please try again later."), 429
    cid = new_ref("C-")
    with db() as con:
        expire_stale(con)
        # atomic lock: only succeeds if nobody else holds the item right now
        if con.execute("UPDATE items SET status='pending' WHERE id=? AND status='held'", (item_id,)).rowcount != 1:
            refund_hit("claim")  # a blocked attempt shouldn't use up the visitor's limit
            return jsonify(error="This item is no longer available to claim. It may already have a pending claim."), 409
        if photo_data:
            con.execute("INSERT INTO photos(name,data) VALUES(?,?)", (cid + ".jpg", photo_data))
        con.execute("INSERT INTO item_claims(id,item_id,name,student_id,email,phone,evidence,image_url,status,created)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (cid, item_id, name, sid, email, phone, evidence,
                     f"/photos/{cid}.jpg" if photo_data else "", "pending", now()))
        add_history(con, item_id, "Claim submitted; waiting for staff review")
    return jsonify(ref=cid)


@app.post("/api/lookup")  # anonymous claimants and reporters check progress with reference + student ID
def lookup():
    if rate_limited("lookup", LOOKUP_LIMIT):
        return jsonify(error="Too many lookups. Please try again later."), 429
    j = request.get_json(silent=True) or {}
    ref, sid = clip(j.get("ref"), 20).upper(), clip(j.get("student_id"), 30).lower()
    miss = (jsonify(error="No match. Check the reference number and student ID."), 404)
    with db() as con:
        expire_stale(con)
        if ref.startswith("C-"):
            r = con.execute("SELECT c.*, i.title AS item_title FROM item_claims c JOIN items i ON i.id=c.item_id"
                            " WHERE c.id=?", (ref,)).fetchone()
            if r and r["student_id"].lower() == sid:
                return jsonify(kind="claim", status=r["status"], item_title=r["item_title"],
                               pickup_place=r["pickup_place"] or "", note=r["staff_note"] or "",
                               decided=(r["decided"] or "")[:10])
        elif ref.startswith("L-"):
            for r in con.execute("SELECT id,title,status FROM lost_reports WHERE lower(student_id)=?", (sid,)).fetchall():
                if "L-" + r["id"][1:6].upper() == ref:
                    n = con.execute("SELECT COUNT(*) AS n FROM found_tips WHERE report_id=?", (r["id"],)).fetchone()["n"]
                    return jsonify(kind="report", status=r["status"], title=r["title"], has_leads=n > 0)
    return miss


@app.get("/api/counts")
@staff_only
def counts():
    with db() as con:
        expire_stale(con)
        a = con.execute("SELECT COUNT(*) AS n FROM item_claims WHERE status='pending'").fetchone()["n"]
        b = con.execute("SELECT COUNT(*) AS n FROM found_tips WHERE status='new'").fetchone()["n"]
    return jsonify(claims=a, tips=b)


@app.get("/api/claims")
@staff_only
def list_claims():
    with db() as con:
        expire_stale(con)
        rows = con.execute("SELECT c.*, i.title AS item_title, i.image_url AS item_image, i.location AS item_location"
                           " FROM item_claims c JOIN items i ON i.id=c.item_id ORDER BY c.created DESC").fetchall()
    return jsonify(claims=[dict(r) for r in rows])


@app.post("/api/claims/<cid>/decide")
@staff_only
def decide_claim(cid):
    j = request.get_json(silent=True) or {}
    action, place, note = j.get("action"), clip(j.get("place"), 120), clip(j.get("note"), 300)
    by = session["staff"]
    with db() as con:
        c = con.execute("SELECT * FROM item_claims WHERE id=?", (cid,)).fetchone()
        if not c:
            return jsonify(error="Claim not found"), 404
        st, item = c["status"], c["item_id"]
        if action == "approve" and st == "pending":
            if not place:
                return jsonify(error="Enter where the owner should collect the item"), 400
            con.execute("UPDATE item_claims SET status='approved', pickup_place=?, staff_note=?, handled_by=?, decided=?"
                        " WHERE id=?", (place, note, by, now(), cid))
            add_history(con, item, "Claim approved; waiting for the owner to collect it", by)
        elif (action == "deny" and st == "pending") or (action == "release" and st == "approved"):
            con.execute("UPDATE item_claims SET status=?, staff_note=?, handled_by=?, decided=? WHERE id=?",
                        ("denied" if action == "deny" else "cancelled", note, by, now(), cid))
            con.execute("UPDATE items SET status='held' WHERE id=? AND status='pending'", (item,))
            add_history(con, item, "Claim not approved; the item is available again" if action == "deny"
                        else "Pickup cancelled; the item is available again", by)
        elif action == "collected" and st == "approved":
            con.execute("UPDATE item_claims SET status='collected', handled_by=?, decided=? WHERE id=?", (by, now(), cid))
            con.execute("UPDATE items SET status='claimed' WHERE id=?", (item,))
            con.execute("INSERT INTO claims(item_id,claimed_by,created,handled_by) VALUES(?,?,?,?)",
                        (item, f"{c['name']} (ID {c['student_id']})", now(), by))
            add_history(con, item, "Collected by the owner", by)
        else:
            return jsonify(error="That action isn't available for this claim"), 409
    return jsonify(ok=True)


# ---------------- public Lost board + "I found this" tips ----------------
@app.get("/api/lost")
def lost_board():
    with db() as con:
        rows = con.execute("SELECT id,title,descr,location,date_lost,keywords,image_url FROM lost_reports"
                           " WHERE is_public=1 AND status='open' ORDER BY created DESC").fetchall()
    out = []
    for r in rows:  # no names, IDs or contact details here
        d = dict(r)
        d["keywords"] = json.loads(d["keywords"] or "[]")
        d["ref"] = "L-" + d["id"][1:6].upper()
        out.append(d)
    return jsonify(items=out)


@app.post("/api/lost/<rid>/found")
def found_tip(rid):
    f = request.form
    if f.get("website"):
        return jsonify(ok=True)
    finder, contact = clip(f.get("finder_name"), 80), clip(f.get("contact"), 120)
    where_now, loc, details = clip(f.get("where_now"), 100), clip(f.get("location"), 100), clip(f.get("details"), 1000)
    if len(contact) < 5 or len(details) < 10:
        return jsonify(error="Please add a way to contact you and a few details (at least 10 characters)"), 400
    photo_data, err = read_jpeg(request.files.get("photo"))
    if err:
        return jsonify(error=err), 400
    if rate_limited("found", FOUND_LIMIT):
        return jsonify(error="Too many reports from this connection. Please try again later."), 429
    tid = new_ref("T-")
    with db() as con:
        if not con.execute("SELECT id FROM lost_reports WHERE id=? AND is_public=1 AND status='open'", (rid,)).fetchone():
            return jsonify(error="That lost item is no longer listed"), 404
        if photo_data:
            con.execute("INSERT INTO photos(name,data) VALUES(?,?)", (tid + ".jpg", photo_data))
        con.execute("INSERT INTO found_tips(id,report_id,finder_name,contact,where_now,location,details,image_url,status,created)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (tid, rid, finder, contact, where_now, loc, details,
                     f"/photos/{tid}.jpg" if photo_data else "", "new", now()))
    return jsonify(ok=True)


@app.post("/api/tips/<tid>/status")
@staff_only
def tip_status(tid):
    st = (request.get_json(silent=True) or {}).get("status")
    if st not in ("new", "handled"):
        return jsonify(error="Invalid status"), 400
    with db() as con:
        con.execute("UPDATE found_tips SET status=? WHERE id=?", (st, tid))
    return jsonify(ok=True)


print("Database:", "PostgreSQL (DATABASE_URL)" if PG else f"SQLite file at {DB_PATH}")
REPORT_LIMIT = 5      # lost-item reports allowed per visitor per hour
_hits = {}


def too_many_reports():
    ip, t = request.remote_addr or "?", time.time()
    hits = [x for x in _hits.get(ip, []) if t - x < 3600]
    if len(hits) >= REPORT_LIMIT:
        _hits[ip] = hits
        return True
    _hits[ip] = hits + [t]
    return False


@app.post("/api/reports")  # public: any student can file a lost-item report
def add_report():
    f = request.form
    if f.get("website"):  # hidden field only bots fill in
        return jsonify(ref="L-00000")
    name, sid = clip(f.get("name"), 80), clip(f.get("student_id"), 30)
    email, phone = clip(f.get("email"), 120), clip(f.get("phone"), 30)
    title, loc, descr = clip(f.get("title"), 80), clip(f.get("location"), 100), clip(f.get("descr"), 2000)
    if not (name and sid and email and title):
        return jsonify(error="Name, student ID, email and item name are required"), 400
    if not re.fullmatch(r"[A-Za-z0-9-]{3,30}", sid):
        return jsonify(error="Student ID can only use letters, numbers and dashes"), 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return jsonify(error="Please enter a valid email address"), 400
    d = f.get("date_lost") or date.today().isoformat()
    try:
        date.fromisoformat(d)
    except ValueError:
        return jsonify(error="Invalid date"), 400
    rid, image_url, photo_data = "r" + uuid.uuid4().hex[:10], "", None
    photo = request.files.get("photo")
    if photo:
        photo_data = photo.read()
        if not photo_data.startswith(b"\xff\xd8\xff"):
            return jsonify(error="Photo must be a JPEG"), 400
        if len(photo_data) > 2 * 1024 * 1024:
            return jsonify(error="Photo is too large (2 MB maximum)"), 400
        image_url = f"/photos/{rid}.jpg"
    if too_many_reports():  # only valid submissions count towards the limit
        return jsonify(error="Too many reports from this connection. Please try again later."), 429
    with db() as con:
        if photo_data:
            con.execute("INSERT INTO photos(name,data) VALUES(?,?)", (rid + ".jpg", photo_data))
        con.execute("INSERT INTO lost_reports(id,name,student_id,email,phone,title,descr,location,date_lost,"
                    "keywords,image_url,status,created,is_public) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (rid, name, sid, email, phone, title, descr, loc, d,
                     json.dumps(make_keywords(title, descr)), image_url, "open", now(),
                     1 if f.get("is_public") == "1" else 0))
    return jsonify(ref="L-" + rid[1:6].upper())


@app.get("/api/reports")  # staff only: contains personal details
@staff_only
def list_reports():
    with db() as con:
        reps = con.execute("SELECT * FROM lost_reports ORDER BY created DESC").fetchall()
        held = con.execute("SELECT id,title,location,keywords FROM items WHERE status='held'").fetchall()
        tips = con.execute("SELECT * FROM found_tips ORDER BY created DESC").fetchall()
    pool = [(h, set(json.loads(h["keywords"] or "[]")) | set(re.findall(r"[a-z0-9]+", h["title"].lower())))
            for h in held]
    out = []
    for r in reps:
        d = dict(r)
        kws = set(json.loads(d["keywords"] or "[]"))
        d["keywords"] = sorted(kws)
        scored = sorted(((len(kws & k), h) for h, k in pool if kws & k), key=lambda x: -x[0])[:3]
        d["matches"] = [{"id": h["id"], "title": h["title"], "location": h["location"]} for _, h in scored]
        d["ref"] = "L-" + d["id"][1:6].upper()
        d["tips"] = [dict(t) for t in tips if t["report_id"] == d["id"]]
        out.append(d)
    return jsonify(reports=out)


@app.post("/api/reports/<rid>/status")
@staff_only
def report_status(rid):
    st = (request.get_json(silent=True) or {}).get("status")
    if st not in ("open", "resolved", "closed"):
        return jsonify(error="Invalid status"), 400
    with db() as con:
        con.execute("UPDATE lost_reports SET status=?, handled_by=? WHERE id=?", (st, session["staff"], rid))
    return jsonify(ok=True)


init_db()
sync_env_accounts()
with db() as _con:
    if not _con.execute("SELECT 1 FROM users").fetchone():
        print("WARNING: no staff accounts yet. Set STAFF_ACCOUNTS or run: python app.py add-staff USERNAME")

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "add-staff":  # also resets a password
        pw = getpass.getpass(f"Password for {sys.argv[2]}: ")
        if len(pw) < 8:
            sys.exit("Use at least 8 characters.")
        set_user(sys.argv[2], pw)
        sys.exit(f"Saved staff account: {sys.argv[2].strip().lower()}")
    app.run(debug=False, host="127.0.0.1", port=int(os.environ.get("PORT", 5000)))
