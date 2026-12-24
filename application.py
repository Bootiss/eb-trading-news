"""
eb-trading-news - Tuần 3: sửa nút thắt hiệu năng (init_db, kết nối DB, RSS).

Beanstalk (Python platform) chạy gunicorn với WSGIPath = application:application,
nên biến WSGI trong file này phải tên là `application`.

Biến môi trường (đặt bằng .ebextensions/02-app.config và eb setenv):
  DB_HOST            endpoint của RDS eb-news-db
  DB_USER            user master của RDS
  DB_NAME            tên database (mặc định newsdb, tự tạo nếu chưa có)
  DB_PASSWORD_PARAM  tên tham số SecureString trong Parameter Store
  RSS_FEEDS          danh sách link RSS, cách nhau bằng dấu phẩy
  REFRESH_MINUTES    tin cũ hơn số phút này thì thread nền tự lấy lại RSS
"""
import os
import socket
import threading
import time
from datetime import datetime, timezone

import boto3
import feedparser
import pymysql
from flask import Flask, abort, jsonify, redirect, render_template_string, request, url_for

APP_VERSION = "v9-notes-crud"

DB_HOST = os.environ.get("DB_HOST", "")
DB_USER = os.environ.get("DB_USER", "admin")
DB_NAME = os.environ.get("DB_NAME", "newsdb")
DB_PASSWORD_PARAM = os.environ.get("DB_PASSWORD_PARAM", "/eb-news/db-password")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
REFRESH_MINUTES = int(os.environ.get("REFRESH_MINUTES", "10"))
RSS_FEEDS = [
    u.strip()
    for u in os.environ.get(
        "RSS_FEEDS",
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114,"
        "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
    ).split(",")
    if u.strip()
]

# Mã theo dõi và từ khóa để gắn mã cho từng tin
SYMBOLS = {
    "ES": ["s&p 500", "s&p", "es futures"],
    "NQ": ["nasdaq", "nq futures"],
    "VIX": ["vix", "volatility"],
    "AAPL": ["apple", "aapl"],
    "NVDA": ["nvidia", "nvda"],
    "TSLA": ["tesla", "tsla"],
}

# Không để một nguồn RSS chậm làm treo request quá lâu
socket.setdefaulttimeout(10)

application = Flask(__name__)

_password_cache = None


def get_db_password():
    """Đọc mật khẩu DB từ Parameter Store (SecureString), cache lại trong process."""
    global _password_cache
    if _password_cache is None:
        if os.environ.get("DB_PASSWORD"):
            _password_cache = os.environ["DB_PASSWORD"]
        else:
            ssm = boto3.client("ssm", region_name=AWS_REGION)
            resp = ssm.get_parameter(Name=DB_PASSWORD_PARAM, WithDecryption=True)
            _password_cache = resp["Parameter"]["Value"]
    return _password_cache


def get_conn(with_db=True):
    return pymysql.connect(
        host=DB_HOST,
        user=DB_USER,
        password=get_db_password(),
        database=DB_NAME if with_db else None,
        connect_timeout=5,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


_local = threading.local()


def db():
    """Mỗi thread giữ một kết nối MySQL và dùng lại cho các request sau.
    ping(reconnect=True) tự nối lại nếu RDS đã đóng kết nối (ví dụ sau wait_timeout)."""
    conn = getattr(_local, "conn", None)
    if conn is None or not conn.open:
        conn = get_conn()
        _local.conn = conn
    else:
        conn.ping(reconnect=True)
    return conn


def init_db():
    """Tạo database và bảng nếu chưa có. Chạy được nhiều lần không lỗi."""
    with get_conn(with_db=False) as conn, conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` CHARACTER SET utf8mb4")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS news (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(500) NOT NULL,
                link VARCHAR(700) NOT NULL,
                summary TEXT,
                source VARCHAR(200),
                symbols VARCHAR(100),
                published_at DATETIME,
                fetched_at DATETIME NOT NULL,
                UNIQUE KEY uq_link (link(255))
            ) CHARACTER SET utf8mb4
            """
        )
        # Ghi chú của người dùng cho từng tin. Xóa tin thì xóa luôn ghi chú của tin đó.
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS notes (
                id INT AUTO_INCREMENT PRIMARY KEY,
                news_id INT NOT NULL,
                content TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                KEY idx_news (news_id),
                CONSTRAINT fk_notes_news FOREIGN KEY (news_id) REFERENCES news(id) ON DELETE CASCADE
            ) CHARACTER SET utf8mb4
            """
        )


_db_ready = False
_db_lock = threading.Lock()


def ensure_db():
    """Gọi init_db đúng một lần cho mỗi process gunicorn, không chạy lại ở mỗi request."""
    global _db_ready
    if _db_ready:
        return
    with _db_lock:
        if not _db_ready:
            init_db()
            _db_ready = True


def tag_symbols(text):
    text = text.lower()
    return ",".join(sym for sym, words in SYMBOLS.items() if any(w in text for w in words))


def fetch_rss():
    """Lấy tin từ các nguồn RSS, lưu vào RDS, bỏ qua tin trùng link. Trả về số tin mới."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    added = 0
    with db().cursor() as cur:
        for url in RSS_FEEDS:
            feed = feedparser.parse(url)
            source = feed.feed.get("title", url)[:200]
            for e in feed.entries:
                title = (e.get("title") or "").strip()[:500]
                link = (e.get("link") or "").strip()[:700]
                if not title or not link:
                    continue
                summary = e.get("summary", "")
                published = None
                if e.get("published_parsed"):
                    published = datetime.fromtimestamp(time.mktime(e.published_parsed))
                added += cur.execute(
                    "INSERT IGNORE INTO news (title, link, summary, source, symbols, published_at, fetched_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (title, link, summary, source, tag_symbols(title + " " + summary), published, now),
                )
    return added


def last_fetch_minutes():
    with db().cursor() as cur:
        cur.execute("SELECT MAX(fetched_at) AS t FROM news")
        t = cur.fetchone()["t"]
    if t is None:
        return None
    return (datetime.now(timezone.utc).replace(tzinfo=None) - t).total_seconds() / 60


_rss_started = False
_rss_lock = threading.Lock()


def rss_loop():
    """Chạy nền: mỗi phút kiểm tra tin có cũ hơn REFRESH_MINUTES không, cũ thì lấy RSS.
    GET_LOCK của MySQL bảo đảm cùng lúc chỉ một process (trên mọi instance) lấy RSS."""
    while True:
        try:
            ensure_db()
            age = last_fetch_minutes()
            if age is None or age > REFRESH_MINUTES:
                with db().cursor() as cur:
                    cur.execute("SELECT GET_LOCK('eb_news_rss', 0) AS ok")
                    got_lock = cur.fetchone()["ok"] == 1
                if got_lock:
                    try:
                        added = fetch_rss()
                        application.logger.info("RSS nen: them %s tin", added)
                    finally:
                        with db().cursor() as cur:
                            cur.execute("SELECT RELEASE_LOCK('eb_news_rss')")
        except Exception as exc:  # lỗi RSS hay DB không được làm chết thread nền
            application.logger.warning("RSS nen loi: %s", exc)
        time.sleep(60)


@application.before_request
def start_rss_thread():
    global _rss_started
    if _rss_started:
        return
    with _rss_lock:
        if not _rss_started:
            threading.Thread(target=rss_loop, name="rss-loop", daemon=True).start()
            _rss_started = True


PAGE = """
<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><title>eb-trading-news</title>
<style>body{font-family:sans-serif;max-width:900px;margin:20px auto;padding:0 10px}
li{margin-bottom:10px} .meta{color:#666;font-size:13px} .tag{background:#eef;padding:1px 6px;margin-right:4px}</style>
</head><body>
<h1>eb-trading-news</h1>
<p class="meta">Version {{ version }} | Instance {{ host }}</p>
<p>Lọc theo mã:
  <a href="{{ url_for('index') }}">Tất cả</a>
  {% for s in symbols %}<a href="{{ url_for('index', symbol=s) }}">{{ s }}</a> {% endfor %}
  | <a href="{{ url_for('refresh') }}">Làm mới tin</a>
</p>
<ul>
{% for n in news %}
  <li><a href="{{ n.link }}" target="_blank">{{ n.title }}</a><br>
  <span class="meta">{{ n.source }} | {{ n.published_at }} | <a href="{{ url_for('news_detail', news_id=n.id) }}">Ghi chú</a></span>
  {% for s in (n.symbols or '').split(',') if s %}<span class="tag">{{ s }}</span>{% endfor %}</li>
{% else %}
  <li>Chưa có tin. Bấm "Làm mới tin".</li>
{% endfor %}
</ul>
</body></html>
"""


@application.route("/")
def index():
    ensure_db()
    symbol = request.args.get("symbol", "").upper()
    with db().cursor() as cur:
        if symbol in SYMBOLS:
            cur.execute(
                "SELECT * FROM news WHERE FIND_IN_SET(%s, symbols) ORDER BY published_at DESC LIMIT 50",
                (symbol,),
            )
        else:
            cur.execute("SELECT * FROM news ORDER BY published_at DESC LIMIT 50")
        news = cur.fetchall()
    return render_template_string(
        PAGE, news=news, symbols=list(SYMBOLS), version=APP_VERSION, host=socket.gethostname()
    )


NOTE_MAX = 2000

NEWS_PAGE = """
<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><title>Ghi chú - eb-trading-news</title>
<style>body{font-family:sans-serif;max-width:900px;margin:20px auto;padding:0 10px}
li{margin-bottom:10px} .meta{color:#666;font-size:13px} textarea{width:100%;height:80px}
.err{color:#b00} form.inline{display:inline}</style>
</head><body>
<p><a href="{{ url_for('index') }}">Về trang chủ</a></p>
<h2><a href="{{ n.link }}" target="_blank">{{ n.title }}</a></h2>
<p class="meta">{{ n.source }} | {{ n.published_at }}</p>
<h3>Ghi chú ({{ notes|length }})</h3>
{% if error %}<p class="err">{{ error }}</p>{% endif %}
<form method="post" action="{{ url_for('note_create', news_id=n.id) }}">
  <textarea name="content" maxlength="{{ max_len }}" placeholder="Viết ghi chú cho tin này"></textarea><br>
  <button type="submit">Thêm ghi chú</button>
</form>
<ul>
{% for c in notes %}
  <li>{{ c.content }}<br>
  <span class="meta">Sửa lần cuối {{ c.updated_at }}</span>
  <a href="{{ url_for('note_edit', note_id=c.id) }}">Sửa</a>
  <form class="inline" method="post" action="{{ url_for('note_delete', note_id=c.id) }}"
        onsubmit="return confirm('Xóa ghi chú này?')"><button type="submit">Xóa</button></form></li>
{% else %}
  <li>Chưa có ghi chú.</li>
{% endfor %}
</ul>
</body></html>
"""

EDIT_PAGE = """
<!doctype html>
<html lang="vi"><head><meta charset="utf-8"><title>Sửa ghi chú</title>
<style>body{font-family:sans-serif;max-width:900px;margin:20px auto;padding:0 10px}
textarea{width:100%;height:120px} .err{color:#b00}</style>
</head><body>
<p><a href="{{ url_for('news_detail', news_id=c.news_id) }}">Quay lại tin</a></p>
<h3>Sửa ghi chú</h3>
{% if error %}<p class="err">{{ error }}</p>{% endif %}
<form method="post">
  <textarea name="content" maxlength="{{ max_len }}">{{ c.content }}</textarea><br>
  <button type="submit">Lưu</button>
</form>
</body></html>
"""


def clean_note(text):
    """Trả về (nội dung, lỗi). Ghi chú không được rỗng và không dài quá NOTE_MAX ký tự."""
    text = (text or "").strip()
    if not text:
        return None, "Ghi chú đang trống."
    if len(text) > NOTE_MAX:
        return None, f"Ghi chú dài quá {NOTE_MAX} ký tự."
    return text, None


def get_news_or_404(news_id):
    with db().cursor() as cur:
        cur.execute("SELECT * FROM news WHERE id = %s", (news_id,))
        n = cur.fetchone()
    if n is None:
        abort(404)
    return n


def get_note_or_404(note_id):
    with db().cursor() as cur:
        cur.execute("SELECT * FROM notes WHERE id = %s", (note_id,))
        c = cur.fetchone()
    if c is None:
        abort(404)
    return c


def render_news(n, error=None, status=200):
    with db().cursor() as cur:
        cur.execute("SELECT * FROM notes WHERE news_id = %s ORDER BY updated_at DESC", (n["id"],))
        notes = cur.fetchall()
    return render_template_string(NEWS_PAGE, n=n, notes=notes, error=error, max_len=NOTE_MAX), status


# Read: xem một tin và các ghi chú của tin đó
@application.route("/news/<int:news_id>")
def news_detail(news_id):
    ensure_db()
    return render_news(get_news_or_404(news_id))


# Create: thêm ghi chú cho một tin
@application.route("/news/<int:news_id>/notes", methods=["POST"])
def note_create(news_id):
    ensure_db()
    n = get_news_or_404(news_id)
    content, error = clean_note(request.form.get("content"))
    if error:
        return render_news(n, error=error, status=400)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with db().cursor() as cur:
        cur.execute(
            "INSERT INTO notes (news_id, content, created_at, updated_at) VALUES (%s, %s, %s, %s)",
            (news_id, content, now, now),
        )
    return redirect(url_for("news_detail", news_id=news_id))


# Update: sửa nội dung một ghi chú
@application.route("/notes/<int:note_id>/edit", methods=["GET", "POST"])
def note_edit(note_id):
    ensure_db()
    c = get_note_or_404(note_id)
    if request.method == "GET":
        return render_template_string(EDIT_PAGE, c=c, error=None, max_len=NOTE_MAX)
    content, error = clean_note(request.form.get("content"))
    if error:
        return render_template_string(EDIT_PAGE, c=c, error=error, max_len=NOTE_MAX), 400
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with db().cursor() as cur:
        cur.execute("UPDATE notes SET content = %s, updated_at = %s WHERE id = %s", (content, now, note_id))
    return redirect(url_for("news_detail", news_id=c["news_id"]))


# Delete: xóa một ghi chú
@application.route("/notes/<int:note_id>/delete", methods=["POST"])
def note_delete(note_id):
    ensure_db()
    c = get_note_or_404(note_id)
    with db().cursor() as cur:
        cur.execute("DELETE FROM notes WHERE id = %s", (note_id,))
    return redirect(url_for("news_detail", news_id=c["news_id"]))


@application.route("/refresh")
def refresh():
    ensure_db()
    fetch_rss()
    return redirect(url_for("index"))


@application.route("/health")
def health():
    # ALB health check gọi route này, không đụng DB để instance không bị đánh dấu hỏng khi DB chậm
    return jsonify(status="ok", version=APP_VERSION)


@application.route("/health/db")
def health_db():
    try:
        ensure_db()
        with db().cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM news")
            n = cur.fetchone()["n"]
        return jsonify(db="ok", news_count=n)
    except Exception as exc:  # trả lỗi rõ ràng để dễ debug khi chưa mở security group
        return jsonify(db="error", detail=str(exc)), 500


if __name__ == "__main__":
    application.run(host="0.0.0.0", port=8000, debug=True)
