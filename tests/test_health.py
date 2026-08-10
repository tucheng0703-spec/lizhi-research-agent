def test_health_does_not_require_or_call_model(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["model"]["configured"] is False
    assert body["model"]["called"] is False
    assert body["storage"]["database_ready"] is True

