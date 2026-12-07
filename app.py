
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

THRESHOLD_CM = 7.0


def get_db():
    connection = sqlite3.connect(DATABASE, timeout=20)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def column_names(connection, table):
    return {
        row["name"]
        for row in connection.execute(
            f"PRAGMA table_info({table})"
        ).fetchall()
    }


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
            location_name TEXT DEFAULT '',
            description TEXT DEFAULT '',
            latitude REAL,
            longitude REAL,
            distance REAL,
            status TEXT DEFAULT 'Needs inspection',
            created_at TEXT NOT NULL
        )
    """)

    # Migrate older databases if their location fields were required.
    location_info = connection.execute(
        "PRAGMA table_info(pothole_locations)"
    ).fetchall()

    location_columns = {
        row["name"]: row for row in location_info
    }

    optional_fields = (
        "location_name",
        "latitude",
        "longitude",
        "status"
    )

    if any(
        name in location_columns
        and location_columns[name]["notnull"] == 1
        for name in optional_fields
    ):
        connection.execute("""
            CREATE TABLE pothole_locations_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                location_name TEXT DEFAULT '',
                description TEXT DEFAULT '',
                latitude REAL,
                longitude REAL,
                distance REAL,
                status TEXT DEFAULT 'Needs inspection',
                created_at TEXT NOT NULL
            )
        """)

        old_names = set(location_columns)

        def old_col(name, fallback):
            return name if name in old_names else fallback

        connection.execute(f"""
            INSERT INTO pothole_locations_new
            (
                id, location_name, description,
                latitude, longitude, distance,
                status, created_at
            )
            SELECT
                id,
                COALESCE({old_col('location_name', "''")}, ''),
                COALESCE({old_col('description', "''")}, ''),
                {old_col('latitude', 'NULL')},
                {old_col('longitude', 'NULL')},
                {old_col('distance', 'NULL')},
                COALESCE(
                    {old_col('status', "'Needs inspection'")},
                    'Needs inspection'
                ),
                COALESCE({old_col('created_at', "''")}, '')
            FROM pothole_locations
        """)

        connection.execute(
            "DROP TABLE pothole_locations"
        )

        connection.execute("""
            ALTER TABLE pothole_locations_new
            RENAME TO pothole_locations
        """)

    # Add any missing columns safely.
    columns = column_names(
        connection,
        "pothole_locations"
    )

    if "location_name" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN location_name TEXT DEFAULT ''"
        )

    if "description" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN description TEXT DEFAULT ''"
        )

    if "latitude" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN latitude REAL"
        )

    if "longitude" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN longitude REAL"
        )

    if "distance" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN distance REAL"
        )

    if "status" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN status TEXT DEFAULT 'Needs inspection'"
        )

    if "created_at" not in columns:
        connection.execute(
            "ALTER TABLE pothole_locations ADD COLUMN created_at TEXT DEFAULT ''"
        )

    connection.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS pothole_detections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_id INTEGER,
            location_name TEXT,
            latitude REAL,
            longitude REAL,
            distance REAL NOT NULL,
            detected_at TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS device_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            pothole_active INTEGER NOT NULL DEFAULT 0
        )
    """)

    connection.execute("""
        INSERT OR IGNORE INTO device_state
        (id, pothole_active)
        VALUES (1, 0)
    """)

    admin_count = connection.execute(
        "SELECT COUNT(*) FROM admins"
    ).fetchone()[0]

    admin_username = os.environ.get(
        "ADMIN_USERNAME", ""
    ).strip()

    admin_password = os.environ.get(
        "ADMIN_PASSWORD", ""
    )

    if admin_count == 0:
        if admin_username and len(admin_password) >= 12:
            connection.execute(
                """
                INSERT INTO admins
                (username, password_hash)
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
            INSERT INTO admins
            (username, password_hash)
            VALUES (?, ?)
            """,
            (
                username,
                generate_password_hash(password)
            )
        )

        connection.commit()

    except sqlite3.IntegrityError:
        raise click.ClickException(
            "That username already exists."
        )

    finally:
        connection.close()

    click.echo(
        "Admin account created successfully!"
    )


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if "admin_id" not in session:
            return redirect(
                url_for("admin_login")
            )

        return function(*args, **kwargs)

    return wrapper


def optional_number(field_name):
    value = request.form.get(
        field_name, ""
    ).strip()

    return float(value) if value else None


def get_active_location(connection):
    row = connection.execute(
        """
        SELECT setting_value
        FROM app_settings
        WHERE setting_key = 'active_location_id'
        """
    ).fetchone()

    if not row or not row["setting_value"]:
        return None

    try:
        location_id = int(row["setting_value"])
    except (TypeError, ValueError):
        return None

    return connection.execute(
        """
        SELECT *
        FROM pothole_locations
        WHERE id = ?
        """,
        (location_id,)
    ).fetchone()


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

        password = request.form.get(
            "password", ""
        )

        connection = get_db()

        admin = connection.execute(
            """
            SELECT *
            FROM admins
            WHERE username = ?
            """,
            (username,)
        ).fetchone()

        connection.close()

        if admin and check_password_hash(
            admin["password_hash"],
            password
        ):

            session.clear()

            session["admin_id"] = admin["id"]

            session["admin_username"] = admin["username"]

            return redirect(
                url_for("admin_panel")
            )

        flash(
            "Incorrect username or password."
        )

    return render_template("login.html")


@app.route("/admin")
@admin_required
def admin_panel():

    connection = get_db()

    locations = connection.execute(
        """
        SELECT *
        FROM pothole_locations
        ORDER BY id DESC
        """
    ).fetchall()

    active_location = get_active_location(
        connection
    )

    connection.close()

    return render_template(
        "admin.html",
        locations=locations,
        active_location_id=(
            active_location["id"]
            if active_location else None
        )
    )


@app.route("/admin/logout", methods=["POST"])
@admin_required
def admin_logout():

    session.clear()

    return redirect(
        url_for("admin_login")
    )


@app.route("/admin/locations/add", methods=["POST"])
@admin_required
def add_pothole_location():

    connection = None

    try:

        name = request.form.get(
            "location_name", ""
        ).strip()

        description = request.form.get(
            "description", ""
        ).strip()

        latitude = optional_number("latitude")

        longitude = optional_number("longitude")

        distance = optional_number("distance")

        status_value = request.form.get(
            "status", ""
        ).strip() or "Needs inspection"

        if len(name) > 120:
            raise ValueError()

        if len(description) > 500:
            raise ValueError()

        if (latitude is None) != (longitude is None):
            raise ValueError()

        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError()

        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError()

        if distance is not None and not 0 < distance <= 400:
            raise ValueError()

        if status_value not in (
            "Possible pothole",
            "Needs inspection",
            "Normal road"
        ):
            raise ValueError()

        connection = get_db()

        connection.execute(
            """
            INSERT INTO pothole_locations
            (
                location_name, description,
                latitude, longitude, distance,
                status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                description,
                latitude,
                longitude,
                distance,
                status_value,
                datetime.now().strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
            )
        )

        connection.commit()

        flash(
            "Device location saved. Select it below when the detector is at this location."
        )

    except (ValueError, TypeError):

        if connection:
            connection.rollback()

        flash(
            "Please check the form. GPS coordinates must be entered together."
        )

    finally:

        if connection:
            connection.close()

    return redirect(
        url_for("admin_panel")
    )


@app.route("/admin/locations/select", methods=["POST"])
@admin_required
def select_active_location():

    raw_id = request.form.get(
        "location_id", ""
    ).strip()

    connection = get_db()

    try:

        if raw_id:

            location = connection.execute(
                """
                SELECT id
                FROM pothole_locations
                WHERE id = ?
                """,
                (raw_id,)
            ).fetchone()

            if not location:

                flash(
                    "That saved location could not be found."
                )

                return redirect(
                    url_for("admin_panel")
                )

            connection.execute(
                """
                INSERT INTO app_settings
                (setting_key, setting_value)
                VALUES ('active_location_id', ?)
                ON CONFLICT(setting_key)
                DO UPDATE SET
                setting_value = excluded.setting_value
                """,
                (str(location["id"]),)
            )

            flash(
                "Active detector location updated."
            )

        else:

            connection.execute(
                """
                DELETE FROM app_settings
                WHERE setting_key = 'active_location_id'
                """
            )

            flash(
                "No active GPS location selected. Sensor detection will still work without map coordinates."
            )

        connection.commit()

    finally:

        connection.close()

    return redirect(
        url_for("admin_panel")
    )


@app.route(
    "/admin/locations/delete/<int:location_id>",
    methods=["POST"]
)
@admin_required
def delete_pothole_location(location_id):

    connection = get_db()

    active = get_active_location(connection)

    connection.execute(
        """
        DELETE FROM pothole_locations
        WHERE id = ?
        """,
        (location_id,)
    )

    if active and active["id"] == location_id:

        connection.execute(
            """
            DELETE FROM app_settings
            WHERE setting_key = 'active_location_id'
            """
        )

    connection.commit()

    connection.close()

    flash(
        "Saved device location deleted. Existing detection records remain."
    )

    return redirect(
        url_for("admin_panel")
    )


@app.route("/admin/publish", methods=["POST"])
@admin_required
def publish_manual_reading():

    connection = None

    try:

        distance = optional_number("distance")

        latitude = optional_number("latitude")

        longitude = optional_number("longitude")

        if distance is not None and not 0 < distance <= 400:
            raise ValueError()

        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError()

        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError()

        if (latitude is None) != (longitude is None):
            raise ValueError()

        status_value = request.form.get(
            "status", "Normal road"
        ).strip() or "Normal road"

        if status_value not in (
            "Normal road",
            "Possible pothole",
            "Needs inspection"
        ):
            raise ValueError()

        location_name = request.form.get(
            "location_name", ""
        ).strip()

        recorded_at = datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        connection = get_db()

        connection.execute(
            """
            INSERT OR REPLACE INTO current_reading
            (
                id, distance, status, source,
                latitude, longitude,
                location_name, updated_at
            )
            VALUES (
                1, ?, ?, 'ADMIN ENTRY',
                ?, ?, ?, ?
            )
            """,
            (
                distance,
                status_value,
                latitude,
                longitude,
                location_name,
                recorded_at
            )
        )

        if distance is not None:

            connection.execute(
                """
                INSERT INTO reading_history
                (
                    distance, status, source,
                    latitude, longitude,
                    location_name, recorded_at
                )
                VALUES (
                    ?, ?, 'ADMIN ENTRY',
                    ?, ?, ?, ?
                )
                """,
                (
                    distance,
                    status_value,
                    latitude,
                    longitude,
                    location_name,
                    recorded_at
                )
            )

        connection.commit()

        flash(
            "Dashboard reading published."
        )

    except (ValueError, TypeError):

        if connection:
            connection.rollback()

        flash(
            "Please check the distance and GPS values."
        )

    finally:

        if connection:
            connection.close()

    return redirect(
        url_for("admin_panel")
    )


@app.route("/admin/clear-reading", methods=["POST"])
@admin_required
def clear_manual_reading():

    connection = get_db()

    connection.execute(
        """
        DELETE FROM current_reading
        WHERE id = 1
        """
    )

    connection.commit()

    connection.close()

    flash(
        "Current dashboard reading cleared. Detection history is preserved."
    )

    return redirect(
        url_for("admin_panel")
    )


# ==========================================================
# ARDUINO USB READING API
# ==========================================================

@app.route("/api/device-reading", methods=["POST"])
def receive_device_reading():

    data = request.get_json(silent=True) or {}

    try:
        distance = float(data.get("distance"))

    except (TypeError, ValueError):

        return jsonify({
            "ok": False,
            "error": "A valid sensor distance is required."
        }), 400

    if not 0 < distance <= 400:

        return jsonify({
            "ok": False,
            "error": "Distance must be between 0 and 400 cm."
        }), 400

    connection = get_db()

    try:

        location = get_active_location(connection)

        latitude = (
            location["latitude"] if location else None
        )

        longitude = (
            location["longitude"] if location else None
        )

        location_id = (
            location["id"] if location else None
        )

        location_name = (
            (
                location["location_name"]
                or f"Device location {location_id}"
            )
            if location else None
        )

        is_pothole = distance > THRESHOLD_CM

        status_value = (
            "Possible pothole"
            if is_pothole
            else "Normal road"
        )

        recorded_at = datetime.now().strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        connection.execute(
            """
            INSERT OR REPLACE INTO current_reading
            (
                id, distance, status, source,
                latitude, longitude,
                location_name, updated_at
            )
            VALUES (
                1, ?, ?, 'ARDUINO USB',
                ?, ?, ?, ?
            )
            """,
            (
                distance,
                status_value,
                latitude,
                longitude,
                location_name,
                recorded_at
            )
        )

        connection.execute(
            """
            INSERT INTO reading_history
            (
                distance, status, source,
                latitude, longitude,
                location_name, recorded_at
            )
            VALUES (
                ?, ?, 'ARDUINO USB',
                ?, ?, ?, ?
            )
            """,
            (
                distance,
                status_value,
                latitude,
                longitude,
                location_name,
                recorded_at
            )
        )

        state = connection.execute(
            """
            SELECT pothole_active
            FROM device_state
            WHERE id = 1
            """
        ).fetchone()

        was_active = (
            bool(state["pothole_active"])
            if state else False
        )

        detection_id = None
        new_detection = False

        if is_pothole and not was_active:

            cursor = connection.execute(
                """
                INSERT INTO pothole_detections
                (
                    location_id, location_name,
                    latitude, longitude,
                    distance, detected_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    location_id,
                    location_name,
                    latitude,
                    longitude,
                    distance,
                    recorded_at
                )
            )

            detection_id = cursor.lastrowid

            new_detection = True

            connection.execute(
                """
                UPDATE device_state
                SET pothole_active = 1
                WHERE id = 1
                """
            )

        elif is_pothole:

            connection.execute(
                """
                UPDATE device_state
                SET pothole_active = 1
                WHERE id = 1
                """
            )

            latest = connection.execute(
                """
                SELECT id
                FROM pothole_detections
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()

            detection_id = (
                latest["id"] if latest else None
            )

        else:

            connection.execute(
                """
                UPDATE device_state
                SET pothole_active = 0
                WHERE id = 1
                """
            )

        connection.commit()

        return jsonify({
            "ok": True,
            "distance": distance,
            "status": (
                "Pothole detected"
                if is_pothole
                else "No pothole detected"
            ),
            "source": "ARDUINO USB",
            "location_name": location_name,
            "latitude": latitude,
            "longitude": longitude,
            "updated_at": recorded_at,
            "detection_id": detection_id,
            "new_detection": new_detection,
            "location_configured": bool(location)
        })

    except sqlite3.Error:

        connection.rollback()

        app.logger.exception(
            "Could not save Arduino reading"
        )

        return jsonify({
            "ok": False,
            "error": "The server could not save this reading."
        }), 500

    finally:

        connection.close()


# ==========================================================
# PUBLIC API
# ==========================================================

@app.route("/api/latest")
def get_latest():

    connection = get_db()

    reading = connection.execute(
        """
        SELECT *
        FROM current_reading
        WHERE id = 1
        """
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
        "device": "Available",
        "source": reading["source"],
        "time": reading["updated_at"],
        "updated_at": reading["updated_at"],
        "latitude": reading["latitude"],
        "longitude": reading["longitude"],
        "location_name": reading["location_name"]
    })


@app.route("/api/detections")
def get_detections():

    connection = get_db()

    rows = connection.execute(
        """
        SELECT
            id, location_name,
            latitude, longitude,
            distance, detected_at
        FROM pothole_detections
        ORDER BY id ASC
        """
    ).fetchall()

    connection.close()

    return jsonify({
        "total": len(rows),
        "detections": [
            dict(row) for row in rows
        ]
    })


# Saved device configurations are not public map markers.
@app.route("/api/locations")
def get_pothole_locations():

    return jsonify({
        "total": 0,
        "locations": []
    })


@app.route("/api/history")
def get_history():

    connection = get_db()

    total = connection.execute(
        "SELECT COUNT(*) FROM reading_history"
    ).fetchone()[0]

    readings = connection.execute(
        """
        SELECT
            id, distance, status, source,
            latitude, longitude,
            location_name, recorded_at
        FROM reading_history
        ORDER BY id DESC
        LIMIT 200
        """
    ).fetchall()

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

    stats = connection.execute(
        """
        SELECT
            COUNT(*) AS total,

            SUM(
                CASE WHEN status = 'Normal road'
                THEN 1 ELSE 0 END
            ) AS normal_count,

            SUM(
                CASE WHEN status = 'Possible pothole'
                THEN 1 ELSE 0 END
            ) AS pothole_count,

            SUM(
                CASE WHEN status = 'Needs inspection'
                THEN 1 ELSE 0 END
            ) AS inspection_count,

            AVG(distance) AS average_distance

        FROM reading_history
        """
    ).fetchone()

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


# Initialize database when the application starts.
init_db()


if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=False
    )
