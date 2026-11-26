def test_expert_approves_and_meal_log_links_only_explicit_glucose(client, make_user, doctor_user):
    import src.care_store as store

    patient, token = make_user()
    other, other_token = make_user()
    ph = {"Authorization": f"Bearer {token}"}
    dh = {"Authorization": f"Bearer {doctor_user['token']}"}
    plan = client.post("/v1/nutrition/meal-plans", json={"patient_id": patient["id"], "foods": [{"food_id": "BEV002", "grams": 100}]}, headers=ph).json()
    assert client.post(f"/v1/nutrition/meal-plans/{plan['id']}/approve", headers=ph).status_code == 403
    edited = client.put(f"/v1/nutrition/meal-plans/{plan['id']}", json={"foods": [{"food_id": "BEV002", "grams": 150}]}, headers=dh).json()
    assert edited["version"] == 2 and edited["meals"][0]["grams"] == 150
    assert client.post(f"/v1/nutrition/meal-plans/{plan['id']}/approve", headers=dh).status_code == 200
    meal = client.post("/v1/nutrition/meal-logs", json={"patient_id": patient["id"], "foods": [{"food_id": "BEV002", "grams": 100}], "eaten_at": "2026-11-04T08:00:00+07:00"}, headers=ph).json()
    assert meal["glucose_log_id"] is None and "không chứng minh" in meal["interpretation"]
    listed = client.get(f"/v1/nutrition/meal-logs/{patient['id']}", headers=ph).json()
    assert listed["logs"][0]["id"] == meal["id"] and listed["logs"][0]["foods"][0]["source"]
    rejected = client.post("/v1/nutrition/meal-logs", json={"patient_id": patient["id"], "foods": [{"food_id": "BEV002", "grams": 100}], "eaten_at": "2026-11-04T10:00:00+07:00", "glucose_log_id": 999999}, headers=ph)
    assert rejected.status_code == 422

    post_meal = client.post("/v1/glucose", json={"user_id": patient["id"], "value_mgdl": 165, "context": "post_meal_2h", "measured_at": "2026-11-04T10:00:00+07:00"}, headers=ph)
    assert post_meal.status_code == 200
    glucose_id = post_meal.json()["id"]
    linked_res = client.post("/v1/nutrition/meal-logs", json={
        "patient_id": patient["id"], "foods": [{"food_id": "BEV002", "grams": 150}],
        "eaten_at": "2026-11-04T08:00:00+07:00", "plan_id": plan["id"], "glucose_log_id": glucose_id,
    }, headers=ph)
    assert linked_res.status_code == 200, linked_res.text
    linked = linked_res.json()
    assert linked["glucose_log_id"] == glucose_id
    assert "không chứng minh" in linked["interpretation"]
    with store.connect() as c:
        row = c.execute("SELECT patient_id, plan_id, eaten_at, glucose_log_id FROM meal_logs WHERE id=?", (linked["id"],)).fetchone()
    assert row is not None and (row["patient_id"], row["plan_id"], row["eaten_at"], row["glucose_log_id"]) == (
        patient["id"], plan["id"], "2026-11-04T08:00:00+07:00", glucose_id
    )
    other_glucose = client.post("/v1/glucose", json={"user_id": other["id"], "value_mgdl": 150, "context": "post_meal_2h"}, headers={"Authorization": f"Bearer {other_token}"}).json()
    assert client.post("/v1/nutrition/meal-logs", json={"patient_id": patient["id"], "foods": [{"food_id": "BEV002", "grams": 100}], "eaten_at": "2026-11-04T08:00:00+07:00", "glucose_log_id": other_glucose["id"]}, headers=ph).status_code == 422
