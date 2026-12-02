
import os
import sqlite3
import secrets
from collections import deque
from threading import Lock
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

# Serial monitor: stores recent messages in server memory.
SERIAL_LINES = deque(maxlen=150)
SERIAL_LOCK = Lock()
SERIAL_LAST_SEEN = None


def get_db():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection


def read_app_settings(connection):
    row = connection.execute(
        """
        SELECT demo_location_enabled, demo_latitude,
               demo_longitude, demo_location_name
        FROM app_settings
        WHERE id = 1
        """
    ).fetchone()

    if row is None:
        return {
            "demo_location_enabled": 0,
            "demo_latitude": 21.3330,
            "demo_longitude": 83.6170,
            "demo_location_name": "Bargarh, Odisha (DEMO SAMPLE)"
        }

    return dict(row)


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
        CREATE TABLE IF NOT EXISTS app_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            demo_location_enabled INTEGER NOT NULL DEFAULT 0,
            demo_latitude REAL NOT NULL DEFAULT 21.3330,
            demo_longitude REAL NOT NULL DEFAULT 83.6170,
            demo_location_name TEXT NOT NULL
                DEFAULT 'Bargarh, Odisha (DEMO SAMPLE)'
        )
    """)

    connection.execute("""
        INSERT OR IGNORE INTO app_settings (
            id, demo_location_enabled, demo_latitude,
            demo_longitude, demo_location_name
        )
        VALUES (
            1, 0, 21.3330, 83.6170,
            'Bargarh, Odisha (DEMO SAMPLE)'
        )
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
    settings = read_app_settings(connection)
    connection.close()

    return render_template(
        "admin.html",
        demo_settings=settings
    )


@app.route("/admin/demo-location", methods=["POST"])
@admin_required
def save_demo_location():
    connection = None

    try:
        enabled = (
            1 if request.form.get(
                "demo_location_enabled"
            ) == "1" else 0
        )

        latitude = float(
            request.form.get("demo_latitude", "21.3330")
        )

        longitude = float(
            request.form.get("demo_longitude", "83.6170")
        )

        location_name = request.form.get(
            "demo_location_name",
            "Bargarh, Odisha (DEMO SAMPLE)"
        ).strip()

        if not (
            -90 <= latitude <= 90
            and -180 <= longitude <= 180
        ):
            raise ValueError("Invalid coordinates.")

        if not location_name or len(location_name) > 120:
            raise ValueError("Invalid location name.")

        connection = get_db()

        connection.execute("""
            UPDATE app_settings
            SET demo_location_enabled = ?,
                demo_latitude = ?,
                demo_longitude = ?,
                demo_location_name = ?
            WHERE id = 1
        """, (
            enabled,
            latitude,
            longitude,
            location_name
        ))

        connection.commit()

        flash(
            "Demo location settings saved. Demo mode is "
            + ("ON." if enabled else "OFF.")
        )

    except (ValueError, TypeError):
        flash(
            "Please check the demo location name and coordinates."
        )

    finally:
        if connection:
            connection.close()

    return redirect(url_for("admin_panel"))


@app.route("/admin/logout", methods=["POST"])
@admin_required
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin/publish", methods=["POST"])
@admin_required
def publish_manual_reading():
    connection = None

    try:
        distance = float(
            request.form.get("distance", "")
        )

        latitude_text = request.form.get(
            "latitude", ""
        ).strip()

        longitude_text = request.form.get(
            "longitude", ""
        ).strip()

        if not 0 < distance <= 400:
            raise ValueError("Invalid distance.")

        latitude = (
            float(latitude_text) if latitude_text else None
        )

        longitude = (
            float(longitude_text) if longitude_text else None
        )

        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError("Invalid latitude.")

        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError("Invalid longitude.")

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
            VALUES (1, ?, ?, 'MANUAL DEMO', ?, ?, ?, ?)
        """, (
            distance,
            status_value,
            latitude,
            longitude,
            location_name,
            recorded_at
        ))

        connection.execute("""
            INSERT INTO reading_history
            (distance, status, source, latitude,
             longitude, location_name, recorded_at)
            VALUES (?, ?, 'MANUAL DEMO', ?, ?, ?, ?)
        """, (
            distance,
            status_value,
            latitude,
            longitude,
            location_name,
            recorded_at
        ))

        connection.commit()
        flash("Reading published and saved in history!")

    except (ValueError, TypeError):
        if connection:
            connection.rollback()

        flash("Please check the distance and GPS values.")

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

    settings = read_app_settings(connection)
    connection.close()

    demo_enabled = bool(
        settings["demo_location_enabled"]
    )

    if reading is None:
        return jsonify({
            "distance": None,
            "status": "Waiting for device",
            "device": "Offline",
            "source": "NO DATA",
            "time": "--",
            "updated_at": None,
            "latitude": (
                settings["demo_latitude"] if demo_enabled else None
            ),
            "longitude": (
                settings["demo_longitude"] if demo_enabled else None
            ),
            "location_name": (
                settings["demo_location_name"] if demo_enabled else ""
            ),
            "demo_location": demo_enabled
        })

    return jsonify({
        "distance": reading["distance"],
        "status": reading["status"],
        "device": "Manual entry",
        "source": reading["source"],
        "time": reading["updated_at"],
        "updated_at": reading["updated_at"],
        "latitude": (
            settings["demo_latitude"]
            if demo_enabled else reading["latitude"]
        ),
        "longitude": (
            settings["demo_longitude"]
            if demo_enabled else reading["longitude"]
        ),
        "location_name": (
            settings["demo_location_name"]
            if demo_enabled else reading["location_name"]
        ),
        "demo_location": demo_enabled
    })


# Receive one Arduino serial line through an authenticated request.
@app.route("/api/serial-ingest", methods=["POST"])
def serial_ingest():
    global SERIAL_LAST_SEEN

    expected_token = os.environ.get(
        "SERIAL_INGEST_TOKEN", ""
    ).strip()

    supplied_token = request.headers.get(
        "X-Serial-Token", ""
    )

    if (
        not expected_token
        or not secrets.compare_digest(
            supplied_token, expected_token
        )
    ):
        return jsonify({
            "ok": False,
            "error": "Unauthorized"
        }), 401

    payload = request.get_json(silent=True) or {}
    line = str(payload.get("line", "")).strip()

    if not line:
        return jsonify({
            "ok": False,
            "error": "Empty serial line"
        }), 400

    line = line[:500]
    received_at = datetime.now().strftime("%H:%M:%S")

    with SERIAL_LOCK:
        SERIAL_LINES.append({
            "time": received_at,
            "line": line
        })

        SERIAL_LAST_SEEN = datetime.now().timestamp()

    return jsonify({"ok": True})


# Public dashboard reads serial messages from this endpoint.
@app.route("/api/serial")
def serial_status():
    with SERIAL_LOCK:
        lines = list(SERIAL_LINES)
        last_seen = SERIAL_LAST_SEEN

    bridge_online = (
        last_seen is not None
        and (datetime.now().timestamp() - last_seen) < 15
    )

    return jsonify({
        "online": bridge_online,
        "lines": lines[-100:],
        "last_seen": last_seen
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
        "developer": "Animesh Kumar Sahu",
        "school": "PM SHRI Kendriya Vidyalaya, Bargarh",
        "server": "Online"
    })


init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
