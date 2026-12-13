"""Campus Lost & Found Library: Flask + SQLite."""
import getpass, json, os, re, secrets, sqlite3, sys, time, uuid
from collections import Counter
from datetime import date, datetime, timezone
from flask import Flask, Response, jsonify, render_template, request, send_from_directory, session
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
        f"""CREATE TABLE IF NOT EXISTS photos(name TEXT PRIMARY KEY, data {blob} NOT NULL)""",
    ]
    new_cols = (("items", "reporter_name"), ("items", "reporter_id"),
                ("items", "logged_by"), ("claims", "handled_by"))
    with db() as con:
        for sql in tables:
            con.execute(sql)
        for table, col in new_cols:  # upgrade older databases in place, keeping their data
            if PG:
                con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} TEXT DEFAULT ''")
            elif col not in [r[1] for r in con.execute(f"PRAGMA table_info({table})")]:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT ''")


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


print("Database:", "PostgreSQL (DATABASE_URL)" if PG else f"SQLite file at {DB_PATH}")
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
