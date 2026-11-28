from src.triage.review_queue import create_case, handoff_for


def _proposal():
    return {
        "proposed_priority": "soon",
        "rationale": "Có triệu chứng cần nhân viên y tế xem xét. Đây chỉ là đề xuất phân luồng, không phải chẩn đoán.",
        "source": "docs/project_requirements.json#projects[258-triage].problem (protocol mô phỏng); docs/project_requirements.json#scope_rules",
    }


def test_handoff_preserves_session_data_and_marks_missing(client, make_user, admin_client):
    owner, owner_token = make_user(role="user")
    other, other_token = make_user(role="user")
    case_id = create_case(owner["id"], "Tê chân từ sáng", 180, None, _proposal())

    handoff = handoff_for(case_id)
    assert handoff["symptoms"] == "Tê chân từ sáng"
    assert handoff["latest_glucose_mgdl"] == 180
    assert handoff["missing_information"] == ["Thời điểm bắt đầu triệu chứng"]
    assert handoff["notice"].startswith("Phiếu bàn giao không phải chẩn đoán")
    assert len(handoff["sources"]) == 2

    path = f"/v1/triage/reviews/{case_id}/handoff"
    assert client.get(path, headers={"Authorization": f"Bearer {owner_token}"}).status_code == 200
    admin_headers = {"Authorization": f"Bearer {admin_client['token']}"}
    assert client.get(path, headers=admin_headers).status_code == 200
    assert client.get(path, headers={"Authorization": f"Bearer {other_token}"}).status_code == 404
    assert other["id"] not in client.get(path, headers=admin_headers).text


def test_unverified_nurse_and_other_patient_cannot_read_or_decide(client, make_user):
    import uuid
    from src.auth.db import create_user
    from src.auth.security import create_access_token, hash_password
    from src.triage.review_queue import get_case

    owner, owner_token = make_user(role="user")
    _, other_token = make_user(role="user")
    case_id = create_case(owner["id"], "Tê chân từ sáng", 180, None, _proposal())
    nurse = create_user(f"unverified_nurse_{uuid.uuid4().hex[:8]}", None,
                        hash_password("Test@123"), None, "nurse", is_verified=False)
    nurse_token = create_access_token({"sub": nurse["id"], "role": "nurse"})
    decision = {"decision": "approved", "message": "Vui lòng liên hệ cơ sở y tế để được hỗ trợ."}
    path = f"/v1/triage/reviews/{case_id}"

    for token in (other_token, nurse_token):
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get(path, headers=headers).status_code in (403, 404)
        assert client.get(path + "/handoff", headers=headers).status_code in (403, 404)
        assert client.post(path + "/decide", json=decision, headers=headers).status_code == 403
    assert client.get("/v1/triage/reviews/pending", headers={"Authorization": f"Bearer {nurse_token}"}).status_code == 403
    assert get_case(case_id)["status"] == "pending"
    assert client.get(path, headers={"Authorization": f"Bearer {owner_token}"}).status_code == 200
