"""
Application secret key.

Order: SECRET_KEY env -> FLASK_SECRET_KEY env (what .env.example documents) ->
a random key generated once and kept in DATA_DIR/secret_key (mode 0600), so a
restart never invalidates sessions or makes encrypted device passwords unreadable.
"""
import os
import secrets
import logging

log = logging.getLogger("nta.secret_key")
_cached = None


def _data_dir() -> str:
    return os.getenv("DATA_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "instance")


def get_secret_key() -> str:
    global _cached
    env = os.getenv("SECRET_KEY") or os.getenv("FLASK_SECRET_KEY")
    if env and env != "dev-secret":
        return env
    if _cached:
        return _cached
    path = os.path.join(_data_dir(), "secret_key")
    try:
        with open(path) as f:
            key = f.read().strip()
        if len(key) >= 32:
            _cached = key
            return key
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("Could not read %s: %s", path, e)
    key = secrets.token_urlsafe(48)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(key)
        log.warning("SECRET_KEY was not set — generated one and saved it to %s. "
                    "Keep it with your backups; set SECRET_KEY in .env to manage it yourself.", path)
    except OSError as e:
        log.warning("SECRET_KEY not set and %s is not writable (%s): sessions and encrypted "
                    "passwords will not survive a restart.", path, e)
    _cached = key
    return key
