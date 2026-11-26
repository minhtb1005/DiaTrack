def test_only_signed_note_can_be_exported_as_pdf(client, make_user, doctor_user):
    patient, token = make_user()
    headers = {"Authorization": f"Bearer {token}"}
    doctor_headers = {"Authorization": f"Bearer {doctor_user['token']}"}
    note = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Tái khám đái tháo đường."}, headers=headers).json()
    assert client.get(f"/v1/soap/drafts/{note['id']}/export", headers=doctor_headers).status_code == 409
    note["plan"] = "Kế hoạch đã ký do bác sĩ nhập"
    assert client.put(f"/v1/soap/drafts/{note['id']}", json={key: note[key] for key in ("subjective", "objective", "assessment", "plan")}, headers=doctor_headers).status_code == 200
    assert client.post(f"/v1/soap/drafts/{note['id']}/sign", headers=doctor_headers).status_code == 200
    exported = client.get(f"/v1/soap/drafts/{note['id']}/export", headers=doctor_headers)
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/pdf"
    assert exported.headers["content-disposition"].endswith('.pdf"')
    assert exported.content.startswith(b"%PDF")
    import fitz
    with fitz.open(stream=exported.content, filetype="pdf") as pdf:
        text = "".join(page.get_text() for page in pdf)
    assert "SOAP BÀN GIAO" in text and "Kế hoạch đã ký do bác sĩ nhập" in text
    assert client.get(f"/v1/soap/drafts/{note['id']}/export", headers=headers).status_code == 403


def test_missing_fields_match_transcript_and_db_facts(client, make_user, doctor_user):
    from datetime import datetime, timedelta, timezone

    patient, token = make_user()
    headers = {"Authorization": f"Bearer {token}"}
    doctor_headers = {"Authorization": f"Bearer {doctor_user['token']}"}

    bare = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Bệnh nhân thấy mệt nhẹ."}, headers=headers).json()
    assert set(bare["missing"]) == {"chỉ số đường huyết", "thuốc đang dùng", "HbA1c"}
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

    complete = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Đang dùng thuốc metformin, HbA1c 6.8%."}, headers=headers).json()
    assert complete["missing"] == []
    complete_review = client.get(f"/v1/soap/drafts/{complete['id']}/review", headers=doctor_headers).json()
    assert complete_review["clinical_checks"]["medication_status"] == "recorded"
    assert "Metformin" in complete_review["clinical_checks"]["approved_medications"]
    assert complete_review["clinical_checks"]["hba1c"] == "6.8%"
