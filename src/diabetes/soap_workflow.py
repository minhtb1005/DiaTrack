from __future__ import annotations

import html
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from src.auth.dependencies import get_current_user, require_role
from src.care_store import connect, dump, load, now, row, uid
from src.diabetes.glucose_tracker import get_logs

router = APIRouter(prefix="/v1/soap", tags=["soap-workflow"])
ICD_SOURCE = "https://icd.who.int/browse10/2019/en#/E11"


class DraftIn(BaseModel):
    patient_id: str
    transcript: str = Field(min_length=1, max_length=20000)


class EditIn(BaseModel):
    subjective: str
    objective: str
    assessment: str
    plan: str = ""


def _allowed(note: dict[str, Any], user: dict[str, Any]) -> bool:
    return user["role"] != "user" or note["patient_id"] == user["id"]


def _public(note: dict[str, Any]) -> dict[str, Any]:
    note = dict(note)
    note["missing"] = load(note.pop("missing_json"))
    note["evidence"] = load(note.pop("evidence_json"))
    return note


def _clinical_checks(patient_id: str, transcript: str) -> dict[str, Any]:
    """Compare only recorded facts; absence stays explicit and is never inferred."""
    from src.medications.router import connection as medication_connection

    with medication_connection() as c:
        medicines = [
            load(r["payload"])["medicine"]
            for r in c.execute(
                "SELECT payload FROM plans WHERE patient_id=? AND status='approved'",
                (patient_id,),
            )
        ]
    hba1c = re.search(r"\b(?:hba1c|a1c)\s*(?:là|:|=)?\s*(\d+(?:[.,]\d+)?)\s*%", transcript, re.I)
    from src.labs.store import get_history
    lab = next((obs for obs in reversed(get_history(patient_id, "4548-4")) if obs["unit"] == "%"), None)
    reported = hba1c.group(1).replace(",", ".") + "%" if hba1c else None
    return {
        "approved_medications": medicines,
        "medication_status": "recorded" if medicines else "missing",
        "hba1c": f"{lab['value']:g}%" if lab else reported,
        "hba1c_status": "recorded" if lab else "transcript_only" if reported else "missing",
        "hba1c_report_id": lab["report_id"] if lab else None,
        "hba1c_reported": reported,
        "warning": "Chỉ đối chiếu dữ liệu đã ghi; bác sĩ phải xác minh, không dùng để tự đổi thuốc hoặc chẩn đoán.",
    }


@router.post("/drafts")
def create_draft(payload: DraftIn, user=Depends(get_current_user)):
    if user["role"] == "user" and payload.patient_id != user["id"]:
        raise HTTPException(403, "Forbidden")
    logs = get_logs(payload.patient_id, limit=20, days=90)
    transcript = payload.transcript.strip()
    if not transcript:
        raise HTTPException(422, "Transcript is empty")
    checks = _clinical_checks(payload.patient_id, transcript)
    missing = []
    if not logs:
        missing.append("chỉ số đường huyết")
    if not checks["approved_medications"]:
        missing.append("thuốc đang dùng")
    if checks["hba1c_status"] != "recorded":
        missing.append("HbA1c")
    for field in ("biến chứng", "hạ đường huyết"):
        if field not in transcript.casefold():
            missing.append(field)
    latest = logs[0] if logs else None
    subjective = transcript + " [Transcript]"
    objective = (f"Đường huyết gần nhất {latest['value_mgdl']} mg/dL [Log #{latest['id']}]" if latest else "chưa ghi nhận")
    assessment = "Dữ kiện được ghi nhận để bác sĩ đánh giá; không phải chẩn đoán. [Transcript]"
    evidence = [{"type": "transcript", "text": transcript}] + ([{"type": "glucose_log", "id": latest["id"]}] if latest else [])
    evidence.append({"type": "clinical_checks", "checks": checks})
    note_id = uid()
    created = now()
    with connect() as c:
        c.execute("INSERT INTO soap_notes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            note_id, payload.patient_id, transcript, subjective, objective, assessment, "",
            dump(missing), dump(evidence), "draft", 1, user["id"], None, created, None,
        ))
        c.execute("INSERT INTO soap_audit VALUES(?,?,?,?,?,?,?)", (uid(), note_id, user["id"], "created", None, dump({"subjective": subjective, "objective": objective, "assessment": assessment, "plan": ""}), created))
        note = row(c.execute("SELECT * FROM soap_notes WHERE id=?", (note_id,)).fetchone())
    return _public(note or {})


@router.get("/drafts/{note_id}")
def get_note(note_id: str, user=Depends(get_current_user)):
    with connect() as c:
        note = row(c.execute("SELECT * FROM soap_notes WHERE id=?", (note_id,)).fetchone())
    if not note:
        raise HTTPException(404, "SOAP note not found")
    if not _allowed(note, user):
        raise HTTPException(403, "Forbidden")
    return _public(note)


@router.put("/drafts/{note_id}")
def edit_note(note_id: str, payload: EditIn, user=Depends(require_role("doctor", "admin"))):
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        before = row(c.execute("SELECT * FROM soap_notes WHERE id=?", (note_id,)).fetchone())
        if not before:
            raise HTTPException(404, "SOAP note not found")
        if before["status"] != "draft":
            raise HTTPException(409, "Signed SOAP note is immutable")
        after = payload.model_dump()
        c.execute("UPDATE soap_notes SET subjective=?,objective=?,assessment=?,plan=?,version=version+1 WHERE id=?", (*after.values(), note_id))
        c.execute("INSERT INTO soap_audit VALUES(?,?,?,?,?,?,?)", (uid(), note_id, user["id"], "edited", dump({k: before[k] for k in after}), dump(after), now()))
    return get_note(note_id, user)


@router.post("/drafts/{note_id}/sign")
def sign_note(note_id: str, user=Depends(require_role("doctor", "admin"))):
    signed = now()
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        note = row(c.execute("SELECT * FROM soap_notes WHERE id=?", (note_id,)).fetchone())
        if not note:
            raise HTTPException(404, "SOAP note not found")
        if note["status"] != "draft":
            raise HTTPException(409, "SOAP note already signed")
        if not note["plan"].strip():
            raise HTTPException(400, "Doctor plan is required")
        c.execute("UPDATE soap_notes SET status='signed',signed_by=?,signed_at=? WHERE id=?", (user["id"], signed, note_id))
        c.execute("INSERT INTO soap_audit VALUES(?,?,?,?,?,?,?)", (uid(), note_id, user["id"], "signed", None, dump({"signed_at": signed}), signed))
    return get_note(note_id, user)


def _snapshot_checks(note):
    for item in note["evidence"]:
        if item["type"] == "clinical_checks":
            return item["checks"]
    # Older notes have no contemporaneous lab/medication snapshot.
    return {"approved_medications": [], "hba1c": None,
            "medication_status": "unknown", "hba1c_status": "unknown",
            "warning": "Hồ sơ cũ chưa lưu dữ kiện đối chiếu."}


@router.get("/drafts/{note_id}/review")
def review_note(note_id: str, user=Depends(require_role("doctor", "admin"))):
    note = get_note(note_id, user)
    with connect() as c:
        audit = [dict(r) for r in c.execute("SELECT actor_id,action,before_json,after_json,created_at FROM soap_audit WHERE note_id=? ORDER BY created_at", (note_id,))]
    for item in audit:
        item["before"] = load(item.pop("before_json")) if item["before_json"] else None
        item["after"] = load(item.pop("after_json")) if item["after_json"] else None
    created = next((item["after"] for item in audit if item["action"] == "created"), {})
    fields = ("subjective", "objective", "assessment", "plan")
    diff = [{"field": key, "before": created.get(key, ""), "after": note[key]} for key in fields if created.get(key, "") != note[key]]
    checks = _snapshot_checks(note)
    return {
        "note": note,
        "icd_suggestions": [{"code": "E11.x", "label": "Đái tháo đường týp 2 — chỉ tham khảo, bác sĩ kiểm chứng; không tự thêm vào SOAP", "source": ICD_SOURCE}],
        "clinical_checks": checks,
        "diff": diff,
        "audit": audit,
    }


@router.get("/drafts/{note_id}/export")
def export_note(note_id: str, user=Depends(require_role("doctor", "admin"))):
    note = get_note(note_id, user)
    if note["status"] != "signed":
        raise HTTPException(400, "Only signed SOAP notes can be exported")
    if user["role"] != "admin" and user["id"] != note["signed_by"]:
        raise HTTPException(403, "Forbidden")
    try:
        import fitz
    except ImportError as exc:  # pragma: no cover - deployment dependency guard
        raise HTTPException(503, "PDF export is unavailable") from exc
    checks = _snapshot_checks(note)
    parts = ["<h1>SOAP BÀN GIAO</h1>"]
    fields = [
        ("Hồ sơ", note_id), ("Mã bệnh nhân", note["patient_id"]),
        *((key.title(), note[key]) for key in ("subjective", "objective", "assessment", "plan")),
        ("Thuốc đã duyệt", ", ".join(checks["approved_medications"]) or "chưa ghi nhận"),
        ("HbA1c xét nghiệm", checks["hba1c"] if checks["hba1c_status"] == "recorded" else "chưa ghi nhận"),
        ("HbA1c theo transcript", checks.get("hba1c_reported") or "chưa ghi nhận"),
        ("Thiếu", ", ".join(note["missing"]) or "không"),
        ("Ký bởi", note["signed_by"]), ("Thời điểm ký", note["signed_at"]),
    ]
    for label, value in fields:
        escaped = html.escape(value).replace("\n", "<br>")
        if label in ("Hồ sơ", "Mã bệnh nhân", "Ký bởi", "Thời điểm ký"):
            escaped = f"<code>{escaped}</code>"
        parts.append(f"<p><b>{label}:</b> {escaped}</p>")
    with fitz.open("html", "".join(parts).encode("utf-8")) as document:
        document.layout(width=595, height=842)
        content = document.convert_to_pdf()
    return Response(content, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="soap-{note_id}.pdf"'})
