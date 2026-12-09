"""Campus Lost & Found Library: Flask + SQLite."""
import hmac, json, os, re, secrets, sqlite3, time, uuid
from collections import Counter
from datetime import date, datetime, timezone
from flask import Flask, jsonify, render_template, request, send_from_directory, session

# ---------------- settings (edit here or use environment variables) ----------------
CAMPUS = os.environ.get("CAMPUS", "Your University Campus")
LOCATIONS = ["Main Library", "Student Union", "Science Building", "Engineering Hall",
             "Arts & Humanities", "Gymnasium", "Cafeteria", "Dormitories",
             "Parking Lots", "Lecture Hall A", "Campus Shuttle", "Quad / Outdoor"]
HOLD_PLACES = ["Library front desk", "Security office", "Student Union info desk", "Department office"]
STAFF_PASSWORD = os.environ.get("STAFF_PASSWORD")        # required
SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
BASE = os.path.dirname(os.path.abspath(__file__))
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


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS items(
          id TEXT PRIMARY KEY, title TEXT NOT NULL, descr TEXT DEFAULT '',
          location TEXT NOT NULL, date_found TEXT NOT NULL, keywords TEXT DEFAULT '[]',
          image_url TEXT DEFAULT '', status TEXT DEFAULT 'held', held_at TEXT DEFAULT '',
          history TEXT DEFAULT '[]', created TEXT);
        CREATE TABLE IF NOT EXISTS claims(   -- private: never sent to the browser
          id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT, claimed_by TEXT, created TEXT);
        """)


def now():
    return datetime.now(timezone.utc).isoformat()


def row_to_item(r):
    d = dict(r)
    d["keywords"] = json.loads(d["keywords"] or "[]")
    d["history"] = json.loads(d["history"] or "[]")
    d.pop("created", None)
    return d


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
    return send_from_directory(UPLOADS, name)


@app.get("/api/me")
def me():
    return jsonify(staff=bool(session.get("staff")))


@app.post("/api/login")
def login():
    pw = (request.get_json(silent=True) or {}).get("password", "")
    if STAFF_PASSWORD and hmac.compare_digest(pw.encode(), STAFF_PASSWORD.encode()):
        session["staff"] = True
        return jsonify(ok=True)
    time.sleep(1)  # slows down password guessing
    return jsonify(error="Wrong password"), 401


@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(ok=True)


@app.get("/api/items")
def list_items():
    with db() as con:
        rows = con.execute("SELECT * FROM items ORDER BY date_found DESC, created DESC").fetchall()
    return jsonify(items=[row_to_item(r) for r in rows])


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
    photo = request.files.get("photo")
    if photo:
        data = photo.read()
        if not data.startswith(b"\xff\xd8\xff"):
            return jsonify(error="Photo must be a JPEG"), 400
        with open(os.path.join(UPLOADS, item_id + ".jpg"), "wb") as fh:
            fh.write(data)
        image_url = f"/photos/{item_id}.jpg"
    history = [{"t": now(), "text": f"Logged as found at {loc}" + (f", held at {held}" if held else "")}]
    with db() as con:
        con.execute("INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (item_id, title, descr, loc, d, json.dumps(kws), image_url, "held",
                     held or "Not yet recorded", json.dumps(history), now()))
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
            history.append({"t": now(), "text": "Claimed by the owner" + (f" ({note})" if note else "")})
            who = clip(j.get("claimed_by"), 100)
            if who:
                con.execute("INSERT INTO claims(item_id,claimed_by,created) VALUES(?,?,?)", (item_id, who, now()))
        else:
            held_at = clip(j.get("held_at"), 100) or held_at
            history.append({"t": now(), "text": f"Now held at {held_at}" + (f" ({note})" if note else "")})
        con.execute("UPDATE items SET status=?, held_at=?, history=? WHERE id=?",
                    (status, held_at, json.dumps(history), item_id))
    return jsonify(ok=True)


init_db()
if not STAFF_PASSWORD:
    print("WARNING: set STAFF_PASSWORD, or nobody will be able to log in as staff.")

if __name__ == "__main__":
    app.run(debug=False, host="127.0.0.1", port=int(os.environ.get("PORT", 5000)))
