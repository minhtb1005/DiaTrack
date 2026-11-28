def test_review_has_reference_checks_diff_and_audit(client, make_user, doctor_user, admin_client):
    import uuid
    import src.care_store as store

    patient, token = make_user()
    nurse_reg = client.post("/v1/auth/register", json={"username": f"rev_rn_{uuid.uuid4().hex[:6]}", "password": "Nurse@123", "role": "nurse"}, headers={"Authorization": f"Bearer {admin_client['token']}"})
    assert nurse_reg.status_code in (200, 201), nurse_reg.text
    nurse_token = client.post("/v1/auth/login-json", json={"username": nurse_reg.json()["username"], "password": "Nurse@123"}).json()["access_token"]

    made = client.post("/v1/soap/drafts", json={"patient_id": patient["id"], "transcript": "Đang dùng metformin, HbA1c chưa có."}, headers={"Authorization": f"Bearer {token}"}).json()
    before_note = client.get(f"/v1/soap/drafts/{made['id']}", headers={"Authorization": f"Bearer {doctor_user['token']}"}).json()
    review = client.get(f"/v1/soap/drafts/{made['id']}/review", headers={"Authorization": f"Bearer {doctor_user['token']}"})
    assert review.status_code == 200
    body = review.json()
    assert body["icd_suggestions"][0]["code"] == "E11.x"
    assert body["icd_suggestions"][0]["source"].startswith("https://icd.who.int/")
    assert body["clinical_checks"]["hba1c_status"] == "missing"
    assert body["clinical_checks"]["medication_status"] == "missing"
    assert body["diff"] == []
    assert body["audit"][0]["action"] == "created"
    assert body["audit"][0]["after"]["plan"] == ""
    after_review_note = client.get(f"/v1/soap/drafts/{made['id']}", headers={"Authorization": f"Bearer {doctor_user['token']}"}).json()
    assert after_review_note == before_note
    assert "E11.x" not in after_review_note["assessment"]

    edited = client.put(
        f"/v1/soap/drafts/{made['id']}",
        json={
            "subjective": "Đang dùng metformin [Transcript]",
            "objective": made["objective"],
            "assessment": "Bác sĩ rà soát [Transcript]",
            "plan": "Tiếp tục theo dõi theo phác đồ",
        },
        headers={"Authorization": f"Bearer {doctor_user['token']}"},
    )
    assert edited.status_code == 200
    reviewed_after_edit = client.get(f"/v1/soap/drafts/{made['id']}/review", headers={"Authorization": f"Bearer {doctor_user['token']}"}).json()
    assert any(item["field"] == "plan" and item["before"] == "" and item["after"] == "Tiếp tục theo dõi theo phác đồ" for item in reviewed_after_edit["diff"])
    edited_audit = [entry for entry in reviewed_after_edit["audit"] if entry["action"] == "edited"]
    assert len(edited_audit) == 1
    assert edited_audit[0]["actor_id"] == doctor_user["user"]["id"]
    assert edited_audit[0]["before"]["plan"] == ""
    assert edited_audit[0]["after"]["plan"] == "Tiếp tục theo dõi theo phác đồ"

    with store.connect() as c:
        db_audit = [dict(r) for r in c.execute("SELECT actor_id,action,before_json,after_json FROM soap_audit WHERE note_id=? ORDER BY created_at", (made["id"],))]
    assert len(db_audit) == len(reviewed_after_edit["audit"])
    assert db_audit[-1]["actor_id"] == doctor_user["user"]["id"]
    assert store.load(db_audit[-1]["before_json"]) == edited_audit[0]["before"]
    assert store.load(db_audit[-1]["after_json"]) == edited_audit[0]["after"]

    assert client.get(f"/v1/soap/drafts/{made['id']}/review", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert client.get(f"/v1/soap/drafts/{made['id']}/review", headers={"Authorization": f"Bearer {nurse_token}"}).status_code == 403
