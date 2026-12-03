
import os
import sqlite3
from datetime import datetime
from functools import wraps

import click
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, jsonify, flash
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)

app.secret_key = os.environ.get(
    "FLASK_SECRET_KEY",
    "local-development-key-change-before-publishing"
)

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("COOKIE_SECURE", "0") == "1"
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, "pothole.db")


def get_db():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    connection = get_db()

    connection.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS current_reading (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            distance REAL,
            status TEXT,
            source TEXT,
            latitude REAL,
            longitude REAL,
            location_name TEXT,
            updated_at TEXT
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS reading_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            distance REAL NOT NULL,
            status TEXT NOT NULL,
            source TEXT NOT NULL,
            latitude REAL,
            longitude REAL,
            location_name TEXT,
            recorded_at TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS pothole_locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_name TEXT NOT NULL DEFAULT '',
            description TEXT DEFAULT '',
            latitude REAL,
            longitude REAL,
            distance REAL,
            status TEXT NOT NULL DEFAULT 'Needs inspection',
            created_at TEXT NOT NULL
        )
    """)

    # Upgrade older databases so latitude and longitude can be blank.
    columns = connection.execute(
        "PRAGMA table_info(pothole_locations)"
    ).fetchall()

    column_info = {
        column["name"]: column for column in columns
    }

    needs_migration = (
        "latitude" not in column_info
        or "longitude" not in column_info
        or column_info["latitude"]["notnull"] == 1
        or column_info["longitude"]["notnull"] == 1
    )

    if needs_migration:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS pothole_locations_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                location_name TEXT NOT NULL DEFAULT '',
                description TEXT DEFAULT '',
                latitude REAL,
                longitude REAL,
                distance REAL,
                status TEXT NOT NULL DEFAULT 'Needs inspection',
                created_at TEXT NOT NULL
            )
        """)

        connection.execute("""
            INSERT INTO pothole_locations_new (
                id, location_name, description,
                latitude, longitude, distance,
                status, created_at
            )
            SELECT
                id,
                COALESCE(location_name, ''),
                COALESCE(description, ''),
                latitude,
                longitude,
                distance,
                COALESCE(status, 'Needs inspection'),
                created_at
            FROM pothole_locations
        """)

        connection.execute("DROP TABLE pothole_locations")
        connection.execute("""
            ALTER TABLE pothole_locations_new
            RENAME TO pothole_locations
        """)

    admin_count = connection.execute(
        "SELECT COUNT(*) FROM admins"
    ).fetchone()[0]

    admin_username = os.environ.get(
        "ADMIN_USERNAME", ""
    ).strip()

    admin_password = os.environ.get("ADMIN_PASSWORD", "")

    if admin_count == 0:
        if admin_username and len(admin_password) >= 12:
            connection.execute(
                """
                INSERT INTO admins (username, password_hash)
                VALUES (?, ?)
                """,
                (
                    admin_username,
                    generate_password_hash(admin_password)
                )
            )
            print("Initial admin account created.")

        elif admin_username or admin_password:
            print("WARNING: Admin credentials are incomplete.")

        else:
            print(
                "No admin account configured. "
                "Set ADMIN_USERNAME and ADMIN_PASSWORD."
            )

    connection.commit()
    connection.close()


@app.cli.command("create-admin")
def create_admin():
    init_db()

    username = click.prompt(
        "Choose admin username"
    ).strip()

    password = click.prompt(
        "Choose admin password",
        hide_input=True,
        confirmation_prompt=True
    )

    if not username:
        raise click.ClickException(
            "Username cannot be empty."
        )

    if len(password) < 12:
        raise click.ClickException(
            "Use a password with at least 12 characters."
        )

    connection = get_db()

    try:
        connection.execute(
            """
            INSERT INTO admins (username, password_hash)
            VALUES (?, ?)
            """,
            (username, generate_password_hash(password))
        )
        connection.commit()

    except sqlite3.IntegrityError:
        raise click.ClickException(
            "That username already exists."
        )

    finally:
        connection.close()

    click.echo("Admin account created successfully!")


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if "admin_id" not in session:
            return redirect(url_for("admin_login"))

        return function(*args, **kwargs)

    return wrapper


def optional_float(value, field_name):
    value = (value or "").strip()

    if not value:
        return None

    try:
        return float(value)
    except (ValueError, TypeError):
        raise ValueError("Invalid " + field_name + ".")


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/dashboard")
def dashboard():
    return render_template("dashboard.html")


@app.route("/history")
def history_page():
    return render_template("history.html")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get("password", "")

        connection = get_db()

        admin = connection.execute(
            "SELECT * FROM admins WHERE username = ?",
            (username,)
        ).fetchone()

        connection.close()

        if admin and check_password_hash(
            admin["password_hash"], password
        ):
            session.clear()
            session["admin_id"] = admin["id"]
            session["admin_username"] = admin["username"]

            return redirect(url_for("admin_panel"))

        flash("Incorrect username or password.")

    return render_template("login.html")


@app.route("/admin")
@admin_required
def admin_panel():
    connection = get_db()

    locations = connection.execute("""
        SELECT *
        FROM pothole_locations
        ORDER BY id DESC
    """).fetchall()

    connection.close()

    return render_template(
        "admin.html",
        locations=locations
    )


@app.route("/admin/logout", methods=["POST"])
@admin_required
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin/locations/add", methods=["POST"])
@admin_required
def add_pothole_location():
    connection = None

    try:
        location_name = request.form.get(
            "location_name", ""
        ).strip()

        description = request.form.get(
            "description", ""
        ).strip()

        latitude = optional_float(
            request.form.get("latitude"),
            "latitude"
        )

        longitude = optional_float(
            request.form.get("longitude"),
            "longitude"
        )

        distance = optional_float(
            request.form.get("distance"),
            "sensor distance"
        )

        status_value = request.form.get(
            "status", "Needs inspection"
        ).strip()

        allowed_statuses = [
            "Possible pothole",
            "Needs inspection",
            "Normal road"
        ]

        if len(location_name) > 120:
            raise ValueError("Location name is too long.")

        if len(description) > 500:
            raise ValueError("Description is too long.")

        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError("Invalid latitude.")

        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError("Invalid longitude.")

        if distance is not None and not 0 < distance <= 400:
            raise ValueError("Invalid sensor distance.")

        if status_value not in allowed_statuses:
            status_value = "Needs inspection"

        created_at = datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        connection = get_db()

        connection.execute("""
            INSERT INTO pothole_locations (
                location_name,
                description,
                latitude,
                longitude,
                distance,
                status,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            location_name,
            description,
            latitude,
            longitude,
            distance,
            status_value,
            created_at
        ))

        connection.commit()
        flash("Pothole location saved successfully!")

    except (ValueError, TypeError):
        if connection:
            connection.rollback()

        flash(
            "Please check the entered values. "
            "GPS coordinates must be within valid ranges "
            "and sensor distance must be between 0 and 400 cm."
        )

    finally:
        if connection:
            connection.close()

    return redirect(url_for("admin_panel"))


@app.route(
    "/admin/locations/delete/<int:location_id>",
    methods=["POST"]
)
@admin_required
def delete_pothole_location(location_id):
    connection = get_db()

    connection.execute(
        "DELETE FROM pothole_locations WHERE id = ?",
        (location_id,)
    )

    connection.commit()
    connection.close()

    flash("Pothole location deleted.")

    return redirect(url_for("admin_panel"))


@app.route("/admin/publish", methods=["POST"])
@admin_required
def publish_manual_reading():
    connection = None

    try:
        distance = optional_float(
            request.form.get("distance"),
            "distance"
        )

        latitude = optional_float(
            request.form.get("latitude"),
            "latitude"
        )

        longitude = optional_float(
            request.form.get("longitude"),
            "longitude"
        )

        if distance is not None and not 0 < distance <= 400:
            raise ValueError("Invalid distance.")

        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError("Invalid latitude.")

        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError("Invalid longitude.")

        if (latitude is None) != (longitude is None):
            raise ValueError("Both coordinates are required together.")

        status_value = request.form.get(
            "status", "Normal road"
        )

        allowed_statuses = [
            "Normal road",
            "Possible pothole",
            "Needs inspection"
        ]

        if status_value not in allowed_statuses:
            raise ValueError("Invalid road status.")

        location_name = request.form.get(
            "location_name", ""
        ).strip()

        recorded_at = datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        connection = get_db()

        connection.execute("""
            INSERT OR REPLACE INTO current_reading
            (id, distance, status, source, latitude,
             longitude, location_name, updated_at)
            VALUES (1, ?, ?, 'ADMIN ENTRY', ?, ?, ?, ?)
        """, (
            distance,
            status_value,
            latitude,
            longitude,
            location_name,
            recorded_at
        ))

        if distance is not None:
            connection.execute("""
                INSERT INTO reading_history
                (distance, status, source, latitude,
                 longitude, location_name, recorded_at)
                VALUES (?, ?, 'ADMIN ENTRY', ?, ?, ?, ?)
            """, (
                distance,
                status_value,
                latitude,
                longitude,
                location_name,
                recorded_at
            ))

        connection.commit()

        if distance is None:
            flash(
                "Reading published successfully. "
                "No distance was entered, so it was not added to numeric history."
            )
        else:
            flash("Reading published and saved in history!")

    except (ValueError, TypeError):
        if connection:
            connection.rollback()

        flash(
            "Please check the distance and GPS values. "
            "Distance must be between 0 and 400 cm when entered."
        )

    finally:
        if connection:
            connection.close()

    return redirect(url_for("admin_panel"))


@app.route("/admin/clear-reading", methods=["POST"])
@admin_required
def clear_manual_reading():
    connection = get_db()

    connection.execute(
        "DELETE FROM current_reading WHERE id = 1"
    )

    connection.commit()
    connection.close()

    flash(
        "Current reading cleared. History is preserved."
    )

    return redirect(url_for("admin_panel"))


@app.route("/api/latest")
def get_latest():
    connection = get_db()

    reading = connection.execute(
        "SELECT * FROM current_reading WHERE id = 1"
    ).fetchone()

    connection.close()

    if reading is None:
        return jsonify({
            "distance": None,
            "status": "Waiting for device",
            "device": "Offline",
            "source": "NO DATA",
            "time": "--",
            "updated_at": None,
            "latitude": None,
            "longitude": None,
            "location_name": ""
        })

    return jsonify({
        "distance": reading["distance"],
        "status": reading["status"],
        "device": "Manual entry",
        "source": reading["source"],
        "time": reading["updated_at"],
        "updated_at": reading["updated_at"],
        "latitude": reading["latitude"],
        "longitude": reading["longitude"],
        "location_name": reading["location_name"]
    })


@app.route("/api/locations")
def get_pothole_locations():
    connection = get_db()

    locations = connection.execute("""
        SELECT id, location_name, description,
               latitude, longitude, distance,
               status, created_at
        FROM pothole_locations
        ORDER BY id DESC
    """).fetchall()

    connection.close()

    return jsonify({
        "total": len(locations),
        "locations": [
            dict(location) for location in locations
        ]
    })


@app.route("/api/history")
def get_history():
    connection = get_db()

    total = connection.execute(
        "SELECT COUNT(*) FROM reading_history"
    ).fetchone()[0]

    readings = connection.execute("""
        SELECT id, distance, status, source,
               latitude, longitude, location_name, recorded_at
        FROM reading_history
        ORDER BY id DESC
        LIMIT 200
    """).fetchall()

    connection.close()

    return jsonify({
        "total": total,
        "returned": len(readings),
        "readings": [
            dict(reading) for reading in readings
        ]
    })


@app.route("/api/statistics")
def get_statistics():
    connection = get_db()

    stats = connection.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status = 'Normal road'
                THEN 1 ELSE 0 END) AS normal_count,
            SUM(CASE WHEN status = 'Possible pothole'
                THEN 1 ELSE 0 END) AS pothole_count,
            SUM(CASE WHEN status = 'Needs inspection'
                THEN 1 ELSE 0 END) AS inspection_count,
            AVG(distance) AS average_distance
        FROM reading_history
    """).fetchone()

    connection.close()

    return jsonify({
        "total": stats["total"] or 0,
        "normal": stats["normal_count"] or 0,
        "possible_potholes": stats["pothole_count"] or 0,
        "needs_inspection": stats["inspection_count"] or 0,
        "average_distance": (
            round(stats["average_distance"], 2)
            if stats["average_distance"] is not None
            else None
        )
    })


@app.route("/api/status")
def status():
    return jsonify({
        "project": "SMART POTHOLE DETECTOR SYSTEM",
        "server": "Online"
    })


init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
