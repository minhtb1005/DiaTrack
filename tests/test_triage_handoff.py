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
    assert handoff["rationale"] == _proposal()["rationale"]
    assert handoff["proposed_priority"] == _proposal()["proposed_priority"]
    assert [s["href"] for s in handoff["sources"]] == ["/sources/triage-protocol", "/sources/scope-rules"]
    from pathlib import Path
    import json
    req = json.loads((Path(__file__).resolve().parents[1] / "docs/project_requirements.json").read_text("utf-8"))
    protocol = next(p["problem"] for p in req["projects"] if p["id"] == "258-triage")
    for source, expected in zip(handoff["sources"], (protocol, req["scope_rules"]["safety_thresholds_mgdl"])):
        result = client.get("/v1/triage" + source["href"])
        assert result.status_code == 200
        assert result.json()["content"] == expected
    assert client.get("/v1/triage/sources/unknown").status_code == 404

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
    draft = client.post("/v1/triage", json={"structured": True, "message": "tê bì bàn chân"},
                        headers={"Authorization": f"Bearer {owner_token}"}).json()
    assert client.get(f"/v1/triage/sessions/{draft['session_id']}/handoff",
                      headers={"Authorization": f"Bearer {nurse_token}"}).status_code in (403, 404)
    assert client.get("/v1/triage/sessions/collecting",
                      headers={"Authorization": f"Bearer {nurse_token}"}).status_code == 403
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


def test_collecting_session_is_private_and_submits_once(client, make_user, admin_client, monkeypatch):
    from src.triage.review_queue import get_case
    owner, token = make_user()
    other, other_token = make_user()
    headers = {"Authorization": f"Bearer {token}"}
    foreign = {"Authorization": f"Bearer {other_token}"}
    reviewer = {"Authorization": f"Bearer {admin_client['token']}"}
    base = "/v1/triage"
    from src.triage import triage_nlu
    with monkeypatch.context() as patch:
        patch.setattr(triage_nlu, "parse_triage", lambda _: {"symptoms": [{"code": "retinopathy", "text": "mắt mờ"}]})
        unsupported = client.post(base, json={"structured": True, "message": "xin chào",
                                             "latest_glucose_mgdl": 180, "symptom_onset": "hôm qua"}, headers=headers).json()
        assert unsupported["case_id"] is None and unsupported["proposed_priority"] is None
        form = client.get(f"{base}/sessions/{unsupported['session_id']}/handoff", headers=headers).json()
        assert form["symptoms"] == "xin chào" and form["missing_information"] == ["Triệu chứng"]
    payload = {"message": "", "structured": True}
    draft = client.post(base, json=payload, headers=headers).json()
    sid = draft["session_id"]
    assert sid and draft["case_id"] is None and draft["review_status"] == "collecting"
    path = f"{base}/sessions/{sid}/handoff"
    handoff = client.get(path, headers=headers).json()
    assert handoff == client.get(path, headers=reviewer).json()
    assert handoff["session_id"] == sid and handoff["case_id"] is None
    assert handoff["symptoms"] == "" and handoff["latest_glucose_mgdl"] is None
    assert handoff["missing_information"] == ["Triệu chứng", "Số đo đường huyết gần nhất", "Thời điểm bắt đầu triệu chứng"]
    assert "không phải chẩn đoán" in handoff["notice"]
    assert handoff["proposed_priority"] is None and handoff["rationale"] == "chưa đủ dữ kiện để đề xuất mức ưu tiên"
    assert owner["id"] not in str(handoff) and other["id"] not in str(handoff)
    for attempt in [sid, "unknown"]:
        assert client.get(f"{base}/sessions/{attempt}/handoff", headers=foreign).status_code == 404
        assert client.post(base, json={**payload, "session_id": attempt}, headers=foreign).status_code == 404
    assert client.get(base + "/sessions/collecting", headers=headers).status_code == 403
    payload["session_id"] = sid
    response = client.post(base, json={**payload, "message": "tê bì bàn chân", "latest_glucose_mgdl": 180}, headers=headers).json()
    assert response["session_id"] == sid and response["proposed_priority"] is None
    assert client.get(path, headers=headers).json()["missing_information"] == ["Thời điểm bắt đầu triệu chứng"]
    listed = lambda: [s["id"] for s in client.get(base + "/sessions/collecting", headers=reviewer).json()["sessions"]]
    assert sid in listed()
    completed = client.post(base, json={**payload, "symptom_onset": "hôm qua"}, headers=headers).json()
    case = get_case(completed["case_id"])
    assert case["status"] == "pending" and case["requester_id"] == owner["id"]
    assert (case["message"], case["latest_glucose_mgdl"], case["symptom_onset"]) == ("tê bì bàn chân", 180, "hôm qua")
    assert sid not in listed()
    assert client.get(path, headers=headers).json()["case_id"] == completed["case_id"]
    assert client.post(base, json=payload, headers=headers).status_code == 409


def test_emergency_and_anonymous_do_not_write_sessions(client, make_user, monkeypatch, tmp_path):
    from src.triage.review_queue import _conn
    from contextlib import closing
    monkeypatch.setenv("TRIAGE_AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("TRIAGE_EVENTS_PATH", str(tmp_path / "events.jsonl"))
    _, token = make_user()
    headers = {"Authorization": f"Bearer {token}"}
    client.cookies.clear()
    base = "/v1/triage"
    payload = {"message": "tê bì bàn chân", "structured": True}
    draft = client.post(base, json=payload, headers=headers).json()
    def snapshot():
        with closing(_conn()) as conn:
            return [tuple(row) for row in conn.execute("SELECT * FROM triage_sessions ORDER BY id")]
    before = snapshot()
    anonymous = client.post(base, json=payload).json()
    assert anonymous["session_id"] is None and anonymous["case_id"] is None
    for sid in (None, draft["session_id"], "unknown"):
        emergency = client.post(base, json={**payload, "latest_glucose_mgdl": 310, "session_id": sid}, headers=headers).json()
        assert emergency["emergency"] and emergency["case_id"] is None and emergency["session_id"] is None
    assert snapshot() == before
