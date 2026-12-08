"""
SQLAlchemy instance, shared across app.py, models.py and routes/.
Kept in its own module (rather than app.py) to avoid circular imports.
"""
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
