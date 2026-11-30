import os
from pathlib import Path

import fitz
import pytest

from src.labs import store as labs


@pytest.fixture(autouse=True)
def isolated_checks(tmp_path, monkeypatch):
    import src.medications.router as medications

    monkeypatch.setattr(labs, "LAB_DB_PATH", tmp_path / "labs.db")
    monkeypatch.setattr(medications, "DB_PATH", tmp_path / "medications.db")


def test_only_signed_note_can_be_exported_as_pdf(client, make_user, doctor_user):
    patient, token = make_user()
    headers = {"Authorization": f"Bearer {token}"}
    doctor_headers = {"Authorization": f"Bearer {doctor_user['token']}"}
    note = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Tái khám đái tháo đường."}, headers=headers).json()
    assert client.get(f"/v1/soap/drafts/{note['id']}/export", headers=doctor_headers).status_code == 400
    note["plan"] = "Kế hoạch đã ký do bác sĩ nhập"
    assert client.put(f"/v1/soap/drafts/{note['id']}", json={key: note[key] for key in ("subjective", "objective", "assessment", "plan")}, headers=doctor_headers).status_code == 200
    signed = client.post(f"/v1/soap/drafts/{note['id']}/sign", headers=doctor_headers).json()
    exported = client.get(f"/v1/soap/drafts/{note['id']}/export", headers=doctor_headers)
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/pdf"
    assert exported.headers["content-disposition"].endswith('.pdf"')
    assert exported.content.startswith(b"%PDF-")
    with fitz.open(stream=exported.content, filetype="pdf") as pdf:
        text = "".join(page.get_text(flags=fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_PRESERVE_LIGATURES) for page in pdf)
    for key in ("id", "patient_id", "subjective", "objective", "assessment", "plan", "signed_by", "signed_at"):
        assert signed[key] in " ".join(text.split())
    assert client.get(f"/v1/soap/drafts/{note['id']}/export", headers=headers).status_code == 403


def test_missing_fields_match_transcript_and_db_facts(client, make_user, doctor_user):
    from datetime import datetime, timedelta, timezone

    patient, token = make_user()
    headers = {"Authorization": f"Bearer {token}"}
    doctor_headers = {"Authorization": f"Bearer {doctor_user['token']}"}

    bare = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Bệnh nhân thấy mệt nhẹ."}, headers=headers).json()
    assert set(bare["missing"]) == {"chỉ số đường huyết", "thuốc đang dùng", "HbA1c", "biến chứng", "hạ đường huyết"}
    bare_review = client.get(f"/v1/soap/drafts/{bare['id']}/review", headers=doctor_headers).json()
    assert bare_review["clinical_checks"]["medication_status"] == "missing"
    assert bare_review["clinical_checks"]["hba1c_status"] == "missing"

    client.post("/v1/glucose", json={"user_id": patient["id"], "value_mgdl": 135, "context": "fasting"}, headers=headers)
    today = datetime.now(timezone(timedelta(hours=7))).date().isoformat()
    plan = client.post("/v1/medications/plans", json={
        "patient_id": patient["id"], "medicine": "Metformin", "prescribed_dose": "theo đơn",
        "prescription_reference": "RX-TEST", "times": ["08:00"], "start_date": today, "end_date": today,
    }, headers=doctor_headers).json()
    client.post(f"/v1/medications/plans/{plan['id']}/approve", headers=doctor_headers)

    labs.create_report("LAB", patient["id"], today)
    labs.add_observation("LAB", "4548-4", "HbA1c", 7.2, "%")
    complete = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Đang dùng thuốc metformin, HbA1c 6.8%."}, headers=headers).json()
    assert complete["missing"] == ["biến chứng", "hạ đường huyết"]
    complete_review = client.get(f"/v1/soap/drafts/{complete['id']}/review", headers=doctor_headers).json()
    assert complete_review["clinical_checks"]["medication_status"] == "recorded"
    assert "Metformin" in complete_review["clinical_checks"]["approved_medications"]
    assert complete_review["clinical_checks"]["hba1c"] == "7.2%"
    assert complete_review["clinical_checks"]["hba1c_reported"] == "6.8%"

    base = f"/v1/soap/drafts/{complete['id']}"
    assert client.post(base + "/sign", headers=doctor_headers).status_code == 400
    fields = {key: complete[key] for key in ("subjective", "objective", "assessment", "plan")}
    fields["plan"] = "Theo dõi theo kế hoạch bác sĩ."
    assert client.put(base, headers=doctor_headers, json=fields).is_success
    assert client.post(base + "/sign", headers=doctor_headers).is_success
    labs.create_report("NEW", patient["id"], today + "T12:00")
    labs.add_observation("NEW", "4548-4", "HbA1c", 9.1, "%")
    with fitz.open(stream=client.get(base + "/export", headers=doctor_headers).content) as pdf:
        text = " ".join(" ".join(page.get_text(flags=fitz.TEXTFLAGS_TEXT & ~fitz.TEXT_PRESERVE_LIGATURES) for page in pdf).split())
    assert "Thuốc đã duyệt: Metformin" in text and "HbA1c xét nghiệm: 7.2%" in text
    assert "9.1%" not in text


def test_real_visit_audio_transcript(client, doctor_user):
    if not os.environ.get("VOICE_STT_MODEL"):
        pytest.skip("Set VOICE_STT_MODEL to a local Vietnamese Whisper model for real STT")
    audio = Path(__file__).with_name("fixtures") / "soap-visit-vi.wav"
    response = client.post("/v1/voice/transcribe?require_real=true",
                           files={"audio": (audio.name, audio.read_bytes(), "audio/wav")},
                           headers={"Authorization": f"Bearer {doctor_user['token']}"})
    assert response.is_success, response.text
    text = response.json()["text"].casefold()
    assert "khát nước" in text and "buổi sáng tôi thấy mệt" in text
