"""
Local MySQL Bridge for Analytics AI
-----------------------------------
Bridges browser HTTP requests from index.html to your local MySQL Workbench server.

Install dependencies once:
    pip install flask flask-cors mysql-connector-python

Run in VS Code terminal:
    python mysql_bridge.py
"""

from datetime import date, datetime
from decimal import Decimal
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import mysql.connector
import ai_engine

app = Flask(__name__)
# Allow requests from localhost:8000 / Live Server / GitHub Pages
CORS(app)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SYSTEM_DBS = {"information_schema", "mysql", "performance_schema", "sys"}
CLICKHOUSE_SYSTEM_DBS = {"INFORMATION_SCHEMA", "information_schema", "system"}
CLICKHOUSE_DEFAULT_URL = os.environ.get("CLICKHOUSE_URL", "http://localhost:8123").rstrip("/")
OLLAMA_DEFAULT_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")


def serialize_value(val):
    """Convert MySQL types (Decimal, datetime, bytes) into JSON-safe values."""
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def get_connection(cred, database=None):
    """Create a MySQL connection from credentials or backend environment defaults."""
    cred = cred or {}
    password = cred.get("pass")
    if password in (None, ""):
        password = os.environ.get("MYSQL_PASSWORD", "")
    kwargs = {
        "host": cred.get("host") or os.environ.get("MYSQL_HOST", "127.0.0.1"),
        "port": int(cred.get("port") or os.environ.get("MYSQL_PORT", 3306)),
        "user": cred.get("user") or os.environ.get("MYSQL_USER", "root"),
        "password": password,
        "connection_timeout": 10,
    }
    if database:
        kwargs["database"] = database
    return mysql.connector.connect(**kwargs)


@app.route("/", methods=["GET"])
def serve_index():
    """Serve the Analytics AI frontend directly from the same server."""
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/health", methods=["GET"])
def health():
    """Simple health check endpoint."""
    return jsonify({"status": "ok", "service": "Analytics AI Backend Bridge"})


@app.route("/databases", methods=["POST"])
def list_databases():
    """Return all user databases from SHOW DATABASES."""
    cred = request.get_json(silent=True) or {}
    conn = None
    try:
        conn = get_connection(cred)
        cur = conn.cursor(buffered=True)
        cur.execute("SHOW DATABASES")
        dbs = [row[0] for row in cur.fetchall() if row[0] not in SYSTEM_DBS]
        cur.close()
        return jsonify({"databases": dbs})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        if conn and conn.is_connected():
            conn.close()


@app.route("/schema", methods=["POST"])
def get_schema():
    """Inspect real tables, columns, foreign-key relationships, and views for a selected database."""
    body = request.get_json(silent=True) or {}
    cred = body.get("cred") or body
    database = body.get("database") or cred.get("db")
    if not database:
        return jsonify({"error": "Database name is required"}), 400

    conn = None
    try:
        conn = get_connection(cred, database=database)
        cur = conn.cursor(dictionary=True, buffered=True)
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, COLUMN_KEY
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = %s
            ORDER BY TABLE_NAME, ORDINAL_POSITION
            """,
            (database,),
        )
        schema = {}
        for row in cur.fetchall():
            t = row["TABLE_NAME"]
            key = "PK" if row["COLUMN_KEY"] == "PRI" else ("FK" if row["COLUMN_KEY"] == "MUL" else None)
            col = {"name": row["COLUMN_NAME"], "type": row["DATA_TYPE"].upper()}
            if key:
                col["key"] = key
            schema.setdefault(t, []).append(col)

        # Fetch foreign-key relationships for automatic multi-table JOIN generation
        cur.execute(
            """
            SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
            FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
            WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL
            """,
            (database,),
        )
        relationships = [
            {
                "leftTable": r["TABLE_NAME"],
                "leftCol": r["COLUMN_NAME"],
                "rightTable": r["REFERENCED_TABLE_NAME"],
                "rightCol": r["REFERENCED_COLUMN_NAME"],
            }
            for r in cur.fetchall()
        ]

        # Fetch views
        cur.execute(
            """
            SELECT TABLE_NAME
            FROM INFORMATION_SCHEMA.VIEWS
            WHERE TABLE_SCHEMA = %s
            """,
            (database,),
        )
        views = [r["TABLE_NAME"] for r in cur.fetchall()]

        cur.close()
        return jsonify({
            "database": database,
            "schema": schema,
            "relationships": relationships,
            "views": views,
        })
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        if conn and conn.is_connected():
            conn.close()


@app.route("/query", methods=["POST"])
def run_query():
    """Execute a read-only SQL query and return rows as JSON."""
    body = request.get_json(silent=True) or {}
    cred = body.get("cred") or {}
    database = body.get("database") or cred.get("db")
    sql = (body.get("sql") or "").strip().rstrip(";")

    if not sql:
        return jsonify({"error": "SQL query is required"}), 400

    # Basic safety guard: allow read-only analytics queries
    first_word = sql.split()[0].upper()
    if first_word not in {"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "WITH"}:
        return jsonify({"error": "Only read-only queries (SELECT, SHOW, DESCRIBE, EXPLAIN, WITH) are allowed."}), 403

    conn = None
    try:
        conn = get_connection(cred, database=database)
        cur = conn.cursor(dictionary=True, buffered=True)
        cur.execute(sql)
        raw_rows = cur.fetchmany(200)
        rows = [{k: serialize_value(v) for k, v in r.items()} for r in raw_rows]
        cur.close()
        return jsonify({"rows": rows})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    finally:
        if conn and conn.is_connected():
            conn.close()


def execute_clickhouse_http(cred, sql, database=None):
    """Execute a read-only query against ClickHouse HTTP API using backend config."""
    base_url = (cred.get("url") or CLICKHOUSE_DEFAULT_URL).rstrip("/")
    params = {}
    if cred.get("user"):
        params["user"] = cred["user"]
    if cred.get("pass"):
        params["password"] = cred["pass"]
    if database:
        params["database"] = database

    query_str = urllib.parse.urlencode(params)
    full_url = f"{base_url}/?{query_str}" if query_str else f"{base_url}/"
    payload = f"{sql.strip().rstrip(';')} FORMAT JSON".encode("utf-8")

    req = urllib.request.Request(full_url, data=payload, method="POST")
    req.add_header("Content-Type", "text/plain; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            return parsed.get("data", [])
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(err_body.strip() or f"ClickHouse HTTP {exc.code}")
    except Exception as exc:
        raise RuntimeError(f"ClickHouse connection failed: {exc}")


@app.route("/clickhouse/databases", methods=["POST"])
def list_clickhouse_databases():
    """Return available ClickHouse databases."""
    cred = request.get_json(silent=True) or {}
    try:
        rows = execute_clickhouse_http(cred, "SHOW DATABASES")
        dbs = [r.get("name") for r in rows if r.get("name") and r.get("name") not in CLICKHOUSE_SYSTEM_DBS]
        return jsonify({"databases": dbs})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/clickhouse/schema", methods=["POST"])
def get_clickhouse_schema():
    """Discover ClickHouse tables, columns, and views in the background."""
    body = request.get_json(silent=True) or {}
    cred = body.get("cred") or body
    database = body.get("database") or cred.get("db")
    if not database:
        return jsonify({"error": "Database name is required"}), 400

    safe_db = database.replace("'", "''")
    try:
        col_rows = execute_clickhouse_http(
            cred,
            f"SELECT table, name, type, is_in_primary_key FROM system.columns WHERE database = '{safe_db}' ORDER BY table, position",
            database=database,
        )
        schema = {}
        for r in col_rows:
            t = r["table"]
            col = {"name": r["name"], "type": str(r["type"]).upper()}
            if r.get("is_in_primary_key"):
                col["key"] = "PK"
            schema.setdefault(t, []).append(col)

        view_rows = execute_clickhouse_http(
            cred,
            f"SELECT name FROM system.tables WHERE database = '{safe_db}' AND engine LIKE '%View%'",
            database=database,
        )
        views = [r["name"] for r in view_rows if r.get("name")]

        return jsonify({"database": database, "schema": schema, "relationships": [], "views": views})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/clickhouse/query", methods=["POST"])
def run_clickhouse_query():
    """Execute a read-only ClickHouse SQL query and return rows as JSON."""
    body = request.get_json(silent=True) or {}
    cred = body.get("cred") or {}
    database = body.get("database") or cred.get("db")
    sql = (body.get("sql") or "").strip().rstrip(";")

    if not sql:
        return jsonify({"error": "SQL query is required"}), 400

    first_word = sql.split()[0].upper()
    if first_word not in {"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "WITH"}:
        return jsonify({"error": "Only read-only queries (SELECT, SHOW, DESCRIBE, EXPLAIN, WITH) are allowed."}), 403

    try:
        rows = execute_clickhouse_http(cred, sql, database=database)
        return jsonify({"rows": rows[:200]})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


# =========================================================================
# LOCAL AI (OLLAMA), see ai_engine.py
# =========================================================================
@app.route("/ai/models", methods=["GET"])
def list_ollama_models():
    """Check local Ollama status and return all installed local models."""
    base = (request.args.get("url") or OLLAMA_DEFAULT_URL).rstrip("/")
    try:
        req = urllib.request.Request(f"{base}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = [m.get("name") for m in data.get("models", []) if m.get("name")]
            return jsonify({"online": True, "url": base, "models": models, "default": OLLAMA_DEFAULT_MODEL})
    except Exception as exc:
        return jsonify({"online": False, "url": base, "models": [], "default": OLLAMA_DEFAULT_MODEL, "error": str(exc)})


def make_runner(engine, cred, database):
    """Read-only query runner used by the AI to profile data and test its SQL."""
    def run(sql, max_rows):
        if engine != "mysql":
            return execute_clickhouse_http(cred, sql, database=database)[:max_rows]
        conn = get_connection(cred, database=database)
        try:
            cur = conn.cursor(dictionary=True, buffered=True)
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            try:
                cur.execute("SET SESSION max_execution_time = 8000")
            except mysql.connector.Error:
                pass  # MariaDB and MySQL before 5.7.8
            cur.execute(sql)
            return [{k: serialize_value(v) for k, v in r.items()} for r in cur.fetchmany(max_rows)]
        finally:
            conn.close()
    return run


def handle_ai(body, **extra):
    engine = body.get("engine", "mysql")
    database = body.get("database", "")
    try:
        return jsonify(ai_engine.generate(
            make_runner(engine, body.get("cred") or {}, database),
            engine, database, (body.get("requirement") or "").strip(),
            body.get("schema") or {}, body.get("relationships"), body.get("views"),
            model=body.get("model"), **extra,
        ))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/ai/generate", methods=["POST"])
def generate_sql_local():
    body = request.get_json(silent=True) or {}
    if not (body.get("requirement") or "").strip():
        return jsonify({"error": "Requirement is required"}), 400
    return handle_ai(body)


@app.route("/ai/fix", methods=["POST"])
def fix_sql_local():
    body = request.get_json(silent=True) or {}
    return handle_ai(body, broken_sql=body.get("sql") or "", error=body.get("error") or "")


if __name__ == "__main__":
    print("Analytics AI running on http://127.0.0.1:8000")
    app.run(host="0.0.0.0", port=8000, debug=False, threaded=True)