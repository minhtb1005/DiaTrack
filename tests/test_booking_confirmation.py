from tests.booking_helpers import coordinator, first_slot, headers


def test_hold_confirm_then_coordinator_approves_and_slot_is_unique(client, make_user):
    patient, token = make_user()
    _, other_token = make_user()
    result, doctor, slot = first_slot(client, token)
    payload = {"specialty": result["specialty_code"], "doctor_id": doctor["doctor_id"], "slot_date": slot["date"], "slot_time": slot["time"], "source": result["source"]}
    held = client.post("/v1/bookings/hold", json=payload, headers=headers(token))
    assert held.status_code == 200, held.text
    booking_id = held.json()["id"]
    assert client.post(f"/v1/bookings/{booking_id}/confirm", headers=headers(other_token)).status_code == 404
    conflict_response = client.post("/v1/bookings/hold", json=payload, headers=headers(other_token))
    assert conflict_response.status_code == 409
    conflict = conflict_response.json()["detail"]
    assert all(slot["date"] != payload["slot_date"] or slot["time"] != payload["slot_time"] for doctor in conflict["alternatives"] for slot in doctor["slots"] if doctor["doctor_id"] == payload["doctor_id"])
    assert client.post(f"/v1/bookings/{booking_id}/confirm", headers=headers(token)).status_code == 200
    _, coord_token = coordinator()
    approved = client.post(f"/v1/bookings/{booking_id}/approve", headers=headers(coord_token))
    assert approved.status_code == 200 and approved.json()["status"] == "approved"


def test_concurrent_holds_keep_one_slot(client, make_user):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from src.care_store import connect

    first, first_token = make_user()
    second, second_token = make_user()
    result, doctor, slot = first_slot(client, first_token)
    payload = {"specialty": result["specialty_code"], "doctor_id": doctor["doctor_id"],
               "slot_date": slot["date"], "slot_time": slot["time"], "source": result["source"]}
    barrier = Barrier(2)

    def submit(token):
        barrier.wait(timeout=10)
        return client.post("/v1/bookings/hold", json=payload, headers=headers(token))

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(submit, (first_token, second_token)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    with connect() as db:
        rows = db.execute("SELECT patient_id FROM bookings WHERE doctor_id=? AND slot_date=? AND slot_time=?",
                          (payload["doctor_id"], payload["slot_date"], payload["slot_time"])).fetchall()
    assert len(rows) == 1
    assert rows[0]["patient_id"] in (first["id"], second["id"])


def test_suggest_returns_empty_when_all_slots_occupied(client, make_user):
    _, token = make_user()
    need = "khám mắt do đái tháo đường"
    for _ in range(40):
        res = client.post("/v1/bookings/suggest", json={"need": need}, headers=headers(token))
        assert res.status_code == 200
        body = res.json()
        if not body["suggestions"]:
            break
        for doctor in body["suggestions"]:
            for slot in doctor["slots"]:
                held = client.post(
                    "/v1/bookings/hold",
                    json={
                        "specialty": body["specialty_code"],
                        "doctor_id": doctor["doctor_id"],
                        "slot_date": slot["date"],
                        "slot_time": slot["time"],
                        "source": body["source"],
                    },
                    headers=headers(token),
                )
                assert held.status_code == 200, held.text
    res = client.post("/v1/bookings/suggest", json={"need": need}, headers=headers(token))
    assert res.status_code == 200
    body = res.json()
    assert body["emergency"] is False
    assert body["suggestions"] == []


def test_unauthorized_approve_and_red_flag_hold_rejected(client, make_user, doctor_user):
    _, token = make_user()
    _, other_token = make_user()
    _, coord_token = coordinator()
    result, doctor, slot = first_slot(client, token)
    payload = {"specialty": result["specialty_code"], "doctor_id": doctor["doctor_id"],
               "slot_date": slot["date"], "slot_time": slot["time"], "source": result["source"]}
    assert client.post("/v1/bookings/hold", json=payload, headers=headers(coord_token)).status_code == 403
    held = client.post("/v1/bookings/hold", json=payload, headers=headers(token)).json()
    assert client.post(f"/v1/bookings/{held['id']}/confirm", headers=headers(token)).status_code == 200
    assert client.post(f"/v1/bookings/{held['id']}/approve", headers=headers(other_token)).status_code == 403
    assert client.post(f"/v1/bookings/{held['id']}/approve", headers=headers(doctor_user["token"])).status_code == 403

    red = client.post("/v1/bookings/suggest", json={"need": "đau ngực và lơ mơ"}, headers=headers(token)).json()
    assert red["emergency"] is True and "115" in red["message"] and red["suggestions"] == []
    bad_hold = client.post("/v1/bookings/hold", json={**payload, "doctor_id": "nonexistent_doctor"}, headers=headers(token))
    assert bad_hold.status_code == 422
