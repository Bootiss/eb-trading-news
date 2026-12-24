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
from flask import Flask, jsonify, redirect, render_template_string, request, url_for

APP_VERSION = "v8-rss-background"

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
  <span class="meta">{{ n.source }} | {{ n.published_at }}</span>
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
