"""
GateKeeper AI
Database Initialization Module

This module defines the single SQLAlchemy instance used throughout
the application and provides a function to initialize it with Flask.

Import the database instance using:
    from database.database import db
"""

from flask import Flask
from flask_sqlalchemy import SQLAlchemy


# Create exactly one SQLAlchemy instance for the entire application.
db = SQLAlchemy()


def init_db(app: Flask) -> None:
    """
    Initialize the existing SQLAlchemy instance with a Flask app.

    Configuration is read from app.config, which should be populated
    using the Config class defined in config.py before this function
    is called.

    Args:
        app (Flask): The Flask application instance.

    Returns:
        None

    Note:
        This function does not create database tables.
        Table creation is handled separately by app.py.
    """
    if not isinstance(app, Flask):
        raise TypeError("init_db() requires a valid Flask application instance.")

    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        raise RuntimeError(
            "SQLALCHEMY_DATABASE_URI is missing. "
            "Load the database configuration before calling init_db()."
        )

    # Initialize the existing SQLAlchemy instance.
    db.init_app(app)