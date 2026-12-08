import os

bind = f"0.0.0.0:{os.getenv('FLASK_PORT', '5000')}"
workers = 1                                   # see wsgi.py — must stay 1
worker_class = "gthread"
threads = int(os.getenv("GUNICORN_THREADS", "64"))   # live dashboard streams hold a thread each
timeout = 120
graceful_timeout = 20
keepalive = 5
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()
