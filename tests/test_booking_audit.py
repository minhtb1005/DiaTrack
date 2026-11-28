from tests.booking_helpers import coordinator, first_slot, headers
from src.care_store import connect


def test_dashboard_is_aggregate_and_low_confidence_goes_to_human(client, make_user):
    patient, token = make_user()
    result, doctor, slot = first_slot(client, token, "không rõ nhu cầu")
    held = client.post("/v1/bookings/hold", json={"specialty": result["specialty_code"], "doctor_id": doctor["doctor_id"], "slot_date": slot["date"], "slot_time": slot["time"], "source": result["source"], "confidence": result["confidence"]}, headers=headers(token))
    assert held.status_code == 200
    _, coord_token = coordinator()
    dashboard = client.get("/v1/bookings/coordination/dashboard", headers=headers(coord_token))
    assert dashboard.status_code == 200
    data = dashboard.json()
    assert data["needs_human"][0]["id"] == held.json()["id"]
    assert "patient_id" not in data["needs_human"][0]
    reviewed = client.post(f"/v1/bookings/{held.json()['id']}/human-review", headers=headers(coord_token))
    assert reviewed.status_code == 200
    assert client.get("/v1/bookings/coordination/dashboard", headers=headers(coord_token)).json()["needs_human"] == []
    with connect() as db:
        assert db.execute("SELECT 1 FROM booking_audit WHERE booking_id=? AND action='human_reviewed'", (held.json()["id"],)).fetchone()
    assert client.get("/v1/bookings/coordination/dashboard", headers=headers(token)).status_code == 403


def test_dashboard_counts_exact_schema_and_routing_accuracy(client, make_user):
    patient, token = make_user()
    _, other_token = make_user()
    _, coord_token = coordinator()

    s_eye, doc_eye, slot_eye = first_slot(client, token, "khám mắt do đái tháo đường")
    b1 = client.post("/v1/bookings/hold", json={"specialty": s_eye["specialty_code"], "doctor_id": doc_eye["doctor_id"], "slot_date": slot_eye["date"], "slot_time": slot_eye["time"], "source": s_eye["source"], "confidence": s_eye["confidence"]}, headers=headers(token)).json()
    client.post(f"/v1/bookings/{b1['id']}/confirm", headers=headers(token))
    client.post(f"/v1/bookings/{b1['id']}/approve", headers=headers(coord_token))

    s_nut, doc_nut, slot_nut = first_slot(client, other_token, "tư vấn dinh dưỡng tiểu đường")
    b2 = client.post("/v1/bookings/hold", json={"specialty": s_nut["specialty_code"], "doctor_id": doc_nut["doctor_id"], "slot_date": slot_nut["date"], "slot_time": slot_nut["time"], "source": s_nut["source"], "confidence": s_nut["confidence"]}, headers=headers(other_token)).json()
    client.post(f"/v1/bookings/{b2['id']}/confirm", headers=headers(other_token))

    s_unclear, doc_u, slot_u = first_slot(client, token, "không rõ nhu cầu")
    client.post("/v1/bookings/hold", json={"specialty": s_unclear["specialty_code"], "doctor_id": doc_u["doctor_id"], "slot_date": slot_u["date"], "slot_time": slot_u["time"], "source": s_unclear["source"], "confidence": s_unclear["confidence"]}, headers=headers(token))

    dash = client.get("/v1/bookings/coordination/dashboard", headers=headers(coord_token)).json()
    assert set(dash.keys()) == {
        "workload", "approved_count", "sourced_specialty_rate",
        "needs_human", "pending", "source", "confidence_rule",
    }
    assert "< 0.6" in dash["confidence_rule"]
    assert dash["workload"] == {"approved": 1, "patient_confirmed": 1, "held": 1}
    assert dash["approved_count"] == 1
    assert dash["sourced_specialty_rate"] == 1.0
    allowed_item = {"id", "specialty", "doctor_id", "slot_date", "slot_time", "status"}
    for row in dash["needs_human"] + dash["pending"]:
        assert set(row.keys()) == allowed_item

    labeled = [
        ("khám mắt do đái tháo đường", "Endocrinology_Complication", False),
        ("kiểm tra thận tiểu đường", "Endocrinology_Complication", False),
        ("tư vấn dinh dưỡng thực đơn", "Nutrition_Lifestyle", False),
        ("khám nội tiết đái tháo đường", "Endocrinology_General", False),
        ("không rõ nhu cầu", "Endocrinology_General", True),
    ]
    for need, expected_code, expected_human in labeled:
        r = client.post("/v1/bookings/suggest", json={"need": need}, headers=headers(token)).json()
        assert (r["specialty_code"], r["needs_human"]) == (expected_code, expected_human)
        assert "needs_human when confidence < 0.6" in r["confidence_rule"]
        assert str(r["confidence"]) in r["confidence_rule"]
