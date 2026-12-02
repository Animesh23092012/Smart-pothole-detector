            "Normal road",
            "Possible pothole",
            "Needs inspection"
        ]

        if status_value not in allowed_statuses:
            raise ValueError("Invalid road status.")

        location_name = request.form.get(
            "location_name", ""
        ).strip()

        recorded_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        connection = get_db()

        connection.execute("""
            INSERT OR REPLACE INTO current_reading
            (id, distance, status, source, latitude,
             longitude, location_name, updated_at)
            VALUES (1, ?, ?, 'MANUAL DEMO', ?, ?, ?, ?)
        """, (
            distance, status_value, latitude,
            longitude, location_name, recorded_at
        ))

        connection.execute("""
            INSERT INTO reading_history
            (distance, status, source, latitude,
             longitude, location_name, recorded_at)
            VALUES (?, ?, 'MANUAL DEMO', ?, ?, ?, ?)
        """, (
            distance, status_value, latitude,
            longitude, location_name, recorded_at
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

    flash("Current reading cleared. History is preserved.")

    return redirect(url_for("admin_panel"))


@app.route("/api/latest")
def get_latest():
    connection = get_db()
    reading = connection.execute(
        "SELECT * FROM current_reading WHERE id = 1"
    ).fetchone()
    settings = read_app_settings(connection)
    connection.close()

    demo_enabled = bool(settings["demo_location_enabled"])

    if reading is None:
        return jsonify({
            "distance": None,
            "status": "Waiting for device",
            "device": "Offline",
            "source": "NO DATA",
            "time": "--",
            "updated_at": None,
            "latitude": settings["demo_latitude"] if demo_enabled else None,
            "longitude": settings["demo_longitude"] if demo_enabled else None,
            "location_name": settings["demo_location_name"] if demo_enabled else "",
            "demo_location": demo_enabled
        })

    return jsonify({
        "distance": reading["distance"],
        "status": reading["status"],
        "device": "Manual entry",
        "source": reading["source"],
        "time": reading["updated_at"],
        "updated_at": reading["updated_at"],
        "latitude": settings["demo_latitude"] if demo_enabled else reading["latitude"],
        "longitude": settings["demo_longitude"] if demo_enabled else reading["longitude"],
        "location_name": settings["demo_location_name"] if demo_enabled else reading["location_name"],
        "demo_location": demo_enabled
    })


@app.route("/api/serial-ingest", methods=["POST"])
def serial_ingest():
    global SERIAL_LAST_SEEN

    expected_token = os.environ.get("SERIAL_INGEST_TOKEN", "").strip()
    supplied_token = request.headers.get("X-Serial-Token", "")
    if not expected_token or not secrets.compare_digest(supplied_token, expected_token):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    payload = request.get_json(silent=True) or {}
    line = str(payload.get("line", "")).strip()
    if not line:
        return jsonify({"ok": False, "error": "Empty serial line"}), 400

    line = line[:500]
    received_at = datetime.now().strftime("%H:%M:%S")
    with SERIAL_LOCK:
        SERIAL_LINES.append({"time": received_at, "line": line})
        SERIAL_LAST_SEEN = datetime.now().timestamp()

    return jsonify({"ok": True})


@app.route("/api/serial")
def serial_status():
    with SERIAL_LOCK:
        lines = list(SERIAL_LINES)
        last_seen = SERIAL_LAST_SEEN

    bridge_online = (
        last_seen is not None and (datetime.now().timestamp() - last_seen) < 15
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
