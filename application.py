"""
eb-trading-news - khung ứng dụng Flask (Tuần 1).

Beanstalk (Python platform) mặc định chạy gunicorn với WSGIPath = application:application,
nên biến WSGI trong file này PHẢI tên là `application`.
Chức năng tin tức và kết nối RDS sẽ làm ở Tuần 2.
"""
from flask import Flask, jsonify

APP_VERSION = "v2"

application = Flask(__name__)


@application.route("/")
def index():
    return f"<h1>Hello from eb-trading-news</h1><p>Trading news app on AWS Elastic Beanstalk.</p><p>Version: {APP_VERSION}</p>"


@application.route("/health")
def health():
    return jsonify(status="ok", version=APP_VERSION)


if __name__ == "__main__":
    application.run(host="0.0.0.0", port=8000, debug=True)