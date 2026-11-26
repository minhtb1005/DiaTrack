from pathlib import Path


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_doctor_edits_signs_and_final_is_immutable(client, make_user, doctor_user, admin_client, monkeypatch, tmp_path):
    import uuid
    import src.care_store as store
    monkeypatch.setattr(store, "DB_PATH", Path(tmp_path / "care.db"))
    store.init_db()
    patient, patient_token = make_user()
    _, other_patient_token = make_user()
    nurse_reg = client.post("/v1/auth/register", json={"username": f"soap_rn_{uuid.uuid4().hex[:6]}", "password": "Nurse@123", "role": "nurse"}, headers=_headers(admin_client["token"]))
    assert nurse_reg.status_code in (200, 201), nurse_reg.text
    nurse_token = client.post("/v1/auth/login-json", json={"username": nurse_reg.json()["username"], "password": "Nurse@123"}).json()["access_token"]
    client.post("/v1/glucose", json={"user_id": patient["id"], "value_mgdl": 142, "context": "fasting"}, headers=_headers(patient_token))

    assert client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "x"}, headers=_headers(other_patient_token)).status_code == 403
    made = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Tôi hay khát nước."}, headers=_headers(patient_token))
    assert made.status_code == 200, made.text
    note = made.json()
    assert note["plan"] == "" and "thuốc đang dùng" in note["missing"]
    assert note["evidence"][0]["type"] == "transcript"
    assert client.get(f"/v1/soap/drafts/{note['id']}", headers=_headers(other_patient_token)).status_code == 403
    assert client.put(f"/v1/soap/drafts/{note['id']}", json={"subjective": "x", "objective": "x", "assessment": "x", "plan": "x"}, headers=_headers(patient_token)).status_code == 403
    assert client.put(f"/v1/soap/drafts/{note['id']}", json={"subjective": "x", "objective": "x", "assessment": "x", "plan": "x"}, headers=_headers(nurse_token)).status_code == 403

    edited = client.put(f"/v1/soap/drafts/{note['id']}", json={"subjective": "Khát nước [Transcript]", "objective": note["objective"], "assessment": "Bác sĩ đánh giá", "plan": "Kế hoạch do bác sĩ nhập"}, headers=_headers(doctor_user["token"]))
    assert edited.status_code == 200
    assert client.post(f"/v1/soap/drafts/{note['id']}/sign", headers=_headers(nurse_token)).status_code == 403
    signed = client.post(f"/v1/soap/drafts/{note['id']}/sign", headers=_headers(doctor_user["token"]))
    assert signed.status_code == 200
    signed_data = signed.json()
    assert signed_data["status"] == "signed"
    assert signed_data["signed_by"] == doctor_user["user"]["id"]
    assert signed_data["signed_at"]
    assert client.put(f"/v1/soap/drafts/{note['id']}", json={"subjective": "x", "objective": "x", "assessment": "x", "plan": "x"}, headers=_headers(doctor_user["token"])).status_code == 409
    assert client.post(f"/v1/soap/drafts/{note['id']}/sign", headers=_headers(patient_token)).status_code == 403
    with store.connect() as c:
        row = c.execute("SELECT actor_id, after_json FROM soap_audit WHERE note_id=? AND action='signed'", (note["id"],)).fetchone()
    assert row is not None and row["actor_id"] == doctor_user["user"]["id"]
    assert store.load(row["after_json"])["signed_at"] == signed_data["signed_at"]
