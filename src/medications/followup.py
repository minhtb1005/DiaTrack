"""Persistent follow-up for clinician-approved type 2 medication schedules."""
import json
import uuid

from src.auth import db as auth_db
from src.shared.text import unaccent
from src.triage.red_flag import check_red_flag

WARNING = "Gọi 115 hoặc đến cơ sở y tế ngay. Không chờ bác sĩ phản hồi. Không tự đổi liều hoặc ngưng thuốc/insulin."

SCHEMA = """
CREATE TABLE IF NOT EXISTS symptoms (
 id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, actor_id TEXT NOT NULL, assigned_to TEXT NOT NULL,
 symptoms TEXT NOT NULL, emergency INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS schedule_changes (
 id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, actor_id TEXT NOT NULL, before_json TEXT NOT NULL,
 proposed_json TEXT NOT NULL, after_json TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
 reviewer TEXT, decided_at TEXT, effective_date TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS pending_change ON schedule_changes(plan_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS family_permissions (
 plan_id TEXT NOT NULL, kind TEXT NOT NULL, recipient TEXT, actor_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS family_plan ON family_permissions(plan_id,kind);
CREATE TABLE IF NOT EXISTS family_decisions (
 plan_id TEXT NOT NULL, event TEXT NOT NULL, outcome TEXT NOT NULL, recipient TEXT, created_at TEXT NOT NULL,
 PRIMARY KEY(plan_id,event));
CREATE TABLE IF NOT EXISTS daily_reports (
 plan_id TEXT NOT NULL, day TEXT NOT NULL, version INTEGER NOT NULL, before_json TEXT, snapshot TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(plan_id,day,version));
"""


def start_delivery(conn):
    conn.execute("ATTACH DATABASE ? AS accounts", (str(auth_db.AUTH_DB_PATH),))
    conn.execute("BEGIN IMMEDIATE")


def notify(conn, recipient, kind, title, body, stamp):
    conn.execute("""INSERT INTO accounts.notifications
        (id,user_id,type,title,body,created_at) VALUES (?,?,?,?,?,?)""",
                 (uuid.uuid4().hex, recipient, kind, title, body, stamp))


def family_settings(conn, plan_id):
    result = {"consent": None, "permission": None}
    for row in conn.execute("SELECT kind,recipient FROM family_permissions WHERE plan_id=? ORDER BY rowid", (plan_id,)):
        result[row["kind"]] = row["recipient"]
    return result


def alert_family(conn, plan, event, stamp):
    settings = family_settings(conn, plan["id"])
    recipient = settings["consent"]
    outcome = "missing_consent"
    if recipient:
        allowed = recipient == settings["permission"] and conn.execute(
            "SELECT 1 FROM accounts.users WHERE id=? AND role='user' AND is_active=1",
            (recipient,)).fetchone()
        outcome = "sent" if allowed else "missing_permission"
        if allowed:
            notify(conn, recipient, "medication_family", "Người thân cần hỗ trợ",
                   "Vui lòng liên hệ người thân đã đồng ý nhận hỗ trợ.", stamp)
    conn.execute("INSERT INTO family_decisions VALUES (?,?,?,?,?)",
                 (plan["id"], event, outcome, recipient if outcome == "sent" else None, stamp))


def urgent(symptoms, severe):
    plain = " ".join(unaccent(symptoms.lower()).split())
    return severe or check_red_flag(symptoms)["emergency"] or any(word in plain for word in (
        "ha duong huyet nang", "ha duong mau nang", "ha duong huyet nghiem trong",
        "tut duong huyet nang", "tut duong mau nang", "ha duong huyet rat nang",
        "phan ve", "kho tho", "khong tho duoc", "ngat", "sung luoi", "sung moi", "sung hong",
        "phu mach", "khong nuot duoc", "bat tinh", "soc thuoc",
        "mat y thuc", "khong tinh", "tac dung phu nghiem trong", "severe hypoglycemia",
        "anaphylaxis", "unconscious", "seizure"))


def changes(conn, plan_id):
    result = []
    for row in conn.execute("SELECT * FROM schedule_changes WHERE plan_id=? ORDER BY rowid", (plan_id,)):
        item = dict(row)
        for key in ("before", "proposed", "after"):
            raw = item.pop(key + "_json")
            item[key] = json.loads(raw) if raw else None
        result.append(item)
    return result


def report(conn, plan_id):
    def rows(query):
        return [dict(r) for r in conn.execute(query, (plan_id,))]
    return {
        "changes": changes(conn, plan_id),
        "symptoms": rows("SELECT * FROM symptoms WHERE plan_id=? ORDER BY rowid DESC"),
        "family": family_settings(conn, plan_id),
        "family_decisions": rows("SELECT * FROM family_decisions WHERE plan_id=? ORDER BY rowid"),
        "reminders": rows("SELECT due_at,kind,created_at FROM reminder_events WHERE plan_id=? ORDER BY rowid"),
        "daily": [{**json.loads(r["snapshot"]), "version": r["version"], "created_at": r["created_at"],
                   "before": json.loads(r["before_json"]) if r["before_json"] else None}
                  for r in rows("SELECT * FROM daily_reports WHERE plan_id=? ORDER BY day,version")],
    }
