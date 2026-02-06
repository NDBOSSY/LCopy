from flask import Flask, request, jsonify
import sqlite3
import time
import os
import traceback
from flask_cors import CORS

# ---------- Configuration ----------
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "licenses_v2.db")

# Duration mappings in seconds
DURATION_MAPPING = {
    "7_days_trial": 7 * 24 * 3600,
    "1_month": 30 * 24 * 3600,
    "3_months": 90 * 24 * 3600,
    "lifetime": 100 * 365 * 24 * 3600,  # 10 years as "lifetime"
}


# ---------- Utilities ----------
def now_ts():
    return int(time.time())


def format_time(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts))
    except:
        return str(ts)


def ensure_db_directory():
    """Ensure the database directory exists and is writable"""
    db_dir = os.path.dirname(DB_PATH)

    if not db_dir or db_dir == "":
        db_dir = "."

    if not os.path.exists(db_dir):
        try:
            os.makedirs(db_dir, exist_ok=True)
            print(f"✅ Created directory: {db_dir}")
        except Exception as e:
            print(f"❌ Failed to create directory {db_dir}: {e}")
            return False

    # Test write permissions
    test_file = os.path.join(db_dir, ".write_test")
    try:
        with open(test_file, "w") as f:
            f.write("test")
        os.remove(test_file)
        return True
    except Exception as e:
        print(f"❌ Directory {db_dir} is not writable: {e}")
        return False


# ---------- Database & Migration ----------
def init_db():
    try:
        print(f"🔄 Initializing database at: {DB_PATH}")

        # Ensure directory exists and is writable
        if not ensure_db_directory():
            print("❌ Cannot access database directory")
            return False

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Base licenses table
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS licenses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner TEXT,
                code TEXT UNIQUE,
                ea_name TEXT,
                max_accounts INTEGER DEFAULT 1,
                expiry INTEGER,
                active INTEGER DEFAULT 1,
                duration_type TEXT,
                created_at INTEGER DEFAULT (strftime('%s','now'))
            )
        """
        )

        # license_accounts table
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS license_accounts(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                license_id INTEGER,
                account_number TEXT,
                account_name TEXT,
                server TEXT,
                balance REAL,
                equity REAL,
                last_seen INTEGER,
                created_at INTEGER DEFAULT (strftime('%s','now')),
                FOREIGN KEY (license_id) REFERENCES licenses(id),
                UNIQUE(license_id, account_number)
            )
        """
        )

        conn.commit()
        conn.close()
        print("✅ Database initialized successfully")
        return True
    except Exception as e:
        print(f"❌ Database initialization failed: {e}")
        traceback.print_exc()
        return False


# ---------- DB Helpers ----------
def ensure_db_initialized():
    """Ensure database tables exist before any operation"""
    try:
        if not os.path.exists(DB_PATH):
            print("📦 Database file missing, initializing...")
            return init_db()

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='licenses'"
        )
        if not c.fetchone():
            conn.close()
            print("📦 Database tables missing, initializing...")
            return init_db()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ Database check failed: {e}")
        return init_db()


def get_license_by_code(code):
    """Get license information by code"""
    if not ensure_db_initialized():
        return None
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT id, owner, code, ea_name, max_accounts, expiry, active, duration_type FROM licenses WHERE code=?",
            (code,),
        )
        row = c.fetchone()
        conn.close()
        return row
    except Exception as e:
        print(f"❌ Error getting license: {e}")
        return None


def add_or_update_account(
    license_id,
    account_number,
    account_name=None,
    server=None,
    balance=None,
    equity=None,
):
    """Add or update an account for a license"""
    if not ensure_db_initialized():
        return False

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # First check if license is active
        c.execute("SELECT active FROM licenses WHERE id=?", (license_id,))
        row = c.fetchone()
        if not row or row[0] == 0:
            conn.close()
            return "LICENSE_DEACTIVATED"

        now = now_ts()

        # Check if account already exists
        c.execute(
            "SELECT id FROM license_accounts WHERE license_id=? AND account_number=?",
            (license_id, account_number),
        )
        row = c.fetchone()

        if row:
            # Update existing account
            acct_id = row[0]
            c.execute(
                """
                UPDATE license_accounts
                   SET last_seen=?, account_name=COALESCE(?, account_name),
                       server=COALESCE(?, server),
                       balance=COALESCE(?, balance),
                       equity=COALESCE(?, equity)
                 WHERE id=?
            """,
                (now, account_name, server, balance, equity, acct_id),
            )
        else:
            # Check max accounts before adding new
            c.execute(
                "SELECT COUNT(*) FROM license_accounts WHERE license_id=?",
                (license_id,),
            )
            used_count = c.fetchone()[0]
            c.execute("SELECT max_accounts FROM licenses WHERE id=?", (license_id,))
            r = c.fetchone()
            max_acc = r[0] if r else 1

            if used_count >= max_acc:
                conn.close()
                return "MAX_EXCEEDED"

            # Insert new account
            c.execute(
                """
                INSERT INTO license_accounts(license_id, account_number, account_name, server, balance, equity, last_seen)
                VALUES (?,?,?,?,?,?,?)
            """,
                (
                    license_id,
                    account_number,
                    account_name,
                    server,
                    balance,
                    equity,
                    now,
                ),
            )

        conn.commit()
        conn.close()
        return "SUCCESS"
    except Exception as e:
        print(f"❌ Error adding/updating account: {e}")
        traceback.print_exc()
        return False


def list_licenses():
    """List all licenses with their accounts"""
    if not ensure_db_initialized():
        return []

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "SELECT id, owner, code, ea_name, max_accounts, expiry, active, duration_type FROM licenses ORDER BY expiry ASC"
        )
        rows = c.fetchall()
        licenses = []

        for (
            lic_id,
            owner,
            code,
            ea_name,
            max_acc,
            expiry,
            active,
            duration_type,
        ) in rows:
            # Get active accounts
            c.execute(
                """
                SELECT account_number, account_name, server, balance, equity, last_seen
                  FROM license_accounts
                 WHERE license_id=?
                 ORDER BY last_seen DESC
            """,
                (lic_id,),
            )
            accounts = [
                {
                    "account": a,
                    "account_name": n,
                    "server": s,
                    "balance": b,
                    "equity": q,
                    "last_seen": format_time(ls),
                }
                for a, n, s, b, q, ls in c.fetchall()
            ]

            # Calculate status
            now = now_ts()
            status = "active"

            if not active:
                status = "deactivated"
            elif expiry and now > expiry:
                status = "expired"
            elif not accounts:
                status = "inactive"
            elif expiry and expiry - now < 259200:  # 3 days
                status = "expiring"

            # Format duration type for display
            duration_display = (
                duration_type.replace("_", " ").title() if duration_type else "Unknown"
            )

            licenses.append(
                {
                    "owner": owner,
                    "code": code,
                    "ea": ea_name or "",
                    "max_accounts": max_acc or 1,
                    "expiry": expiry,
                    "expiry_human": format_time(expiry) if expiry else None,
                    "active": bool(active),
                    "duration_type": duration_type,
                    "duration_display": duration_display,
                    "status": status,
                    "active_accounts": len(accounts),
                    "accounts": accounts,
                }
            )
        conn.close()
        return licenses
    except Exception as e:
        print(f"❌ Error listing licenses: {e}")
        traceback.print_exc()
        return []


def store_license(owner, code, ea_name, max_accounts, duration_type):
    """Store license with selected duration"""
    if not ensure_db_initialized():
        return False

    try:
        # Calculate expiry based on duration type
        if duration_type not in DURATION_MAPPING:
            print(f"❌ Invalid duration type: {duration_type}")
            return False

        duration_seconds = DURATION_MAPPING[duration_type]
        expiry = now_ts() + duration_seconds

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Add license
        c.execute(
            """INSERT OR REPLACE INTO licenses(owner, code, ea_name, max_accounts, expiry, active, duration_type)
                     VALUES (?,?,?,?,?,?,?)""",
            (owner, code, ea_name, max_accounts, expiry, 1, duration_type),
        )

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ Error storing license: {e}")
        traceback.print_exc()
        return False


def update_expiry(code, new_expiry):
    """Update license expiry date"""
    if not ensure_db_initialized():
        return False
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE licenses SET expiry=? WHERE code=?", (new_expiry, code))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ Error updating expiry: {e}")
        return False


def delete_license(code):
    """Delete a license and all associated data"""
    if not ensure_db_initialized():
        return False
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Get license ID
        c.execute("SELECT id FROM licenses WHERE code=?", (code,))
        r = c.fetchone()

        if r:
            lic_id = r[0]
            # Delete related records
            c.execute("DELETE FROM license_accounts WHERE license_id=?", (lic_id,))

        # Delete license
        c.execute("DELETE FROM licenses WHERE code=?", (code,))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ Error deleting license: {e}")
        traceback.print_exc()
        return False


def edit_license(code, owner=None, ea_name=None, max_accounts=None):
    """Edit license information"""
    if not ensure_db_initialized():
        return False

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # Update license info
        updates = []
        params = []
        if owner is not None:
            updates.append("owner=?")
            params.append(owner)
        if ea_name is not None:
            updates.append("ea_name=?")
            params.append(ea_name)
        if max_accounts is not None:
            updates.append("max_accounts=?")
            params.append(max_accounts)

        if updates:
            params.append(code)
            sql = f"UPDATE licenses SET {', '.join(updates)} WHERE code=?"
            c.execute(sql, params)

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ Error editing license: {e}")
        traceback.print_exc()
        return False


def toggle_license_active(code, active=None):
    """Activate or deactivate a license"""
    if not ensure_db_initialized():
        return False

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        # If active is not specified, toggle it
        if active is None:
            c.execute("SELECT active FROM licenses WHERE code=?", (code,))
            row = c.fetchone()
            if row:
                new_active = 0 if row[0] == 1 else 1
                c.execute(
                    "UPDATE licenses SET active=? WHERE code=?", (new_active, code)
                )
            else:
                conn.close()
                return False
        else:
            # Set specific active state
            c.execute(
                "UPDATE licenses SET active=? WHERE code=?", (1 if active else 0, code)
            )

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"❌ Error toggling license active state: {e}")
        traceback.print_exc()
        return False


# ---------- Flask App ----------
app = Flask(__name__)
CORS(app)  # Enable CORS for all routes

# Initialize database when app starts
print("🚀 Starting License Server V2...")
print(f"✅ Database path: {DB_PATH}")
print(f"✅ Duration options: {list(DURATION_MAPPING.keys())}")
init_db()


@app.route("/")
def health_check():
    try:
        if ensure_db_initialized():
            return jsonify(
                {
                    "status": "healthy",
                    "service": "license-server-v2",
                    "timestamp": now_ts(),
                    "message": "Server is running successfully",
                    "db_path": DB_PATH,
                }
            )
        else:
            return (
                jsonify({"status": "error", "error": "Database initialization failed"}),
                500,
            )
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500


@app.route("/check")
def check():
    """Check license validity and register account"""
    if not ensure_db_initialized():
        return jsonify({"valid": False, "reason": "Database not available"}), 500

    code = request.args.get("code", "")
    ea_name = request.args.get("ea", "")
    account_number = request.args.get("account", "")
    server_name = request.args.get("server", "")
    account_name = request.args.get("name", "")
    balance = request.args.get("balance")
    equity = request.args.get("equity")

    try:
        balance_val = float(balance) if balance else None
    except:
        balance_val = None
    try:
        equity_val = float(equity) if equity else None
    except:
        equity_val = None

    if not code:
        return jsonify({"valid": False, "reason": "Missing code"}), 400

    row = get_license_by_code(code)
    if not row:
        return jsonify({"valid": False, "reason": "License not found"})

    lic_id, owner, db_code, lic_ea, max_acc, expiry, active, duration_type = row
    now = now_ts()

    # Check if license is active
    if not active:
        return jsonify(
            {
                "valid": False,
                "reason": "License deactivated",
                "expiry": expiry,
                "expiry_human": format_time(expiry) if expiry else None,
            }
        )

    # Check expiry
    if expiry and now > expiry:
        return jsonify(
            {
                "valid": False,
                "reason": "License expired",
                "expiry": expiry,
                "expiry_human": format_time(expiry),
            }
        )

    # Check EA name
    if ea_name and lic_ea and lic_ea not in ("", ea_name):
        return jsonify(
            {"valid": False, "reason": f"License not valid for EA {ea_name}"}
        )

    # Register or update account if provided
    if account_number:
        result = add_or_update_account(
            lic_id,
            account_number,
            account_name=account_name,
            server=server_name,
            balance=balance_val,
            equity=equity_val,
        )

        if result == "MAX_EXCEEDED":
            return jsonify({"valid": False, "reason": "Maximum accounts exceeded"})
        elif result == "LICENSE_DEACTIVATED":
            return jsonify({"valid": False, "reason": "License is deactivated"})
        elif result != "SUCCESS":
            return jsonify({"valid": False, "reason": "Account registration failed"})

    # Format duration for display
    duration_display = (
        duration_type.replace("_", " ").title() if duration_type else "Unknown"
    )

    return jsonify(
        {
            "valid": True,
            "owner": owner,
            "ea": lic_ea or "",
            "max_accounts": max_acc or 1,
            "expiry": expiry,
            "expiry_human": format_time(expiry) if expiry else None,
            "active": bool(active),
            "duration_type": duration_type,
            "duration_display": duration_display,
        }
    )


@app.route("/list")
def list_all():
    """List all licenses"""
    try:
        if not ensure_db_initialized():
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Database not initialized",
                        "licenses": [],
                    }
                ),
                500,
            )

        licenses = list_licenses()
        return jsonify(
            {
                "success": True,
                "licenses": licenses,
                "count": len(licenses),
                "timestamp": now_ts(),
            }
        )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e), "licenses": []}), 500


@app.route("/add", methods=["POST"])
def add_license():
    """Add a new license"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    if not data:
        return jsonify({"success": False, "error": "No JSON received"}), 400

    owner = data.get("owner")
    code = data.get("code")
    ea_name = data.get("ea_name", "")
    max_accounts = data.get("max_accounts", 1)
    duration_type = data.get("duration_type")

    if not owner or not code or not duration_type:
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Missing required fields (owner, code, duration_type)",
                }
            ),
            400,
        )

    # Validate duration type
    if duration_type not in DURATION_MAPPING:
        return (
            jsonify(
                {
                    "success": False,
                    "error": f"Invalid duration type. Must be one of: {list(DURATION_MAPPING.keys())}",
                }
            ),
            400,
        )

    try:
        success = store_license(owner, code, ea_name, max_accounts, duration_type)
        if success:
            return jsonify({"success": True, "message": "License added successfully"})
        else:
            return jsonify({"success": False, "error": "Failed to store license"}), 500
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/update", methods=["POST"])
def update_license():
    """Update license expiry"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    code = data.get("code")
    new_expiry = data.get("new_expiry")

    if not code or new_expiry is None:
        return jsonify({"success": False, "error": "Missing fields"}), 400

    try:
        update_expiry(code, new_expiry)
        return jsonify({"success": True, "message": "License updated successfully"})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/delete", methods=["POST"])
def delete_license_route():
    """Delete a license"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    code = data.get("code")

    if not code:
        return jsonify({"success": False, "error": "Missing code"}), 400

    try:
        delete_license(code)
        return jsonify({"success": True, "message": "License deleted successfully"})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/edit", methods=["POST"])
def edit_license_route():
    """Edit license information"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    if not data:
        return jsonify({"success": False, "error": "No JSON received"}), 400

    code = data.get("code")
    if not code:
        return jsonify({"success": False, "error": "Missing code"}), 400

    owner = data.get("owner")
    ea_name = data.get("ea_name")
    max_accounts = data.get("max_accounts")

    try:
        success = edit_license(
            code,
            owner=owner,
            ea_name=ea_name,
            max_accounts=max_accounts,
        )
        if success:
            return jsonify({"success": True, "message": "License updated successfully"})
        else:
            return jsonify({"success": False, "error": "Failed to update license"}), 500
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/activate", methods=["POST"])
def activate_license():
    """Activate a license"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    code = data.get("code")

    if not code:
        return jsonify({"success": False, "error": "Missing code"}), 400

    try:
        success = toggle_license_active(code, active=True)
        if success:
            return jsonify(
                {"success": True, "message": "License activated successfully"}
            )
        else:
            return (
                jsonify({"success": False, "error": "Failed to activate license"}),
                500,
            )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/deactivate", methods=["POST"])
def deactivate_license():
    """Deactivate a license"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    code = data.get("code")

    if not code:
        return jsonify({"success": False, "error": "Missing code"}), 400

    try:
        success = toggle_license_active(code, active=False)
        if success:
            return jsonify(
                {"success": True, "message": "License deactivated successfully"}
            )
        else:
            return (
                jsonify({"success": False, "error": "Failed to deactivate license"}),
                500,
            )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/toggle_active", methods=["POST"])
def toggle_active_license():
    """Toggle license active state"""
    if not ensure_db_initialized():
        return jsonify({"success": False, "error": "Database not available"}), 500

    data = request.get_json()
    code = data.get("code")

    if not code:
        return jsonify({"success": False, "error": "Missing code"}), 400

    try:
        success = toggle_license_active(code)
        if success:
            return jsonify(
                {
                    "success": True,
                    "message": "License active state toggled successfully",
                }
            )
        else:
            return (
                jsonify(
                    {"success": False, "error": "Failed to toggle license active state"}
                ),
                500,
            )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/duration_options")
def get_duration_options():
    """Get available duration options"""
    options = []
    for key, seconds in DURATION_MAPPING.items():
        days = seconds // (24 * 3600)
        if key == "lifetime":
            display = "Lifetime"
        elif key == "7_days_trial":
            display = "7 Days Free Trial"
        elif key == "1_month":
            display = "1 Month"
        elif key == "3_months":
            display = "3 Months"
        else:
            display = key.replace("_", " ").title()

        options.append({"value": key, "display": display, "days": days})

    return jsonify({"success": True, "options": options, "mapping": DURATION_MAPPING})


@app.route("/status")
def status():
    """Server status and statistics"""
    try:
        if not ensure_db_initialized():
            return (
                jsonify({"status": "error", "error": "Database not initialized"}),
                500,
            )

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()

        c.execute("SELECT COUNT(*) FROM licenses")
        license_count = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM license_accounts")
        account_count = c.fetchone()[0]

        now = now_ts()
        c.execute(
            "SELECT COUNT(*) FROM licenses WHERE expiry IS NULL OR expiry > ?", (now,)
        )
        active_licenses = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM licenses WHERE active = 1")
        enabled_licenses = c.fetchone()[0]

        # Count by duration type
        c.execute("SELECT duration_type, COUNT(*) FROM licenses GROUP BY duration_type")
        duration_counts = {row[0]: row[1] for row in c.fetchall()}

        conn.close()

        return jsonify(
            {
                "status": "healthy",
                "server_time": format_time(now),
                "database": "initialized",
                "db_path": DB_PATH,
                "statistics": {
                    "total_licenses": license_count,
                    "total_accounts": account_count,
                    "active_licenses": active_licenses,
                    "enabled_licenses": enabled_licenses,
                    "duration_counts": duration_counts,
                },
            }
        )
    except Exception as e:
        traceback.print_exc()
        return jsonify({"status": "error", "error": str(e)}), 500


# ---------- Error Handlers ----------
@app.errorhandler(404)
def not_found(error):
    return jsonify({"success": False, "error": "Endpoint not found"}), 404


@app.errorhandler(500)
def internal_error(error):
    return jsonify({"success": False, "error": "Internal server error"}), 500


# ---------- Main ----------
if __name__ == "__main__":
    print("🚀 Starting License Server V2...")
    print(f"✅ Database path: {DB_PATH}")
    print("📋 Available duration options:")
    for key, seconds in DURATION_MAPPING.items():
        days = seconds // (24 * 3600)
        print(f"   • {key}: {days} days")

    init_db()

    # Get port from Railway environment variable, default to 8001 for local
    port = int(os.environ.get("PORT", 8001))
    print(f"📡 Server configured for port {port}")

    # Railway needs 0.0.0.0 to accept external connections
    app.run(host="0.0.0.0", port=port, debug=False)
