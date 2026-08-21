def test_health_does_not_require_or_call_model(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["frontend_version"] == "2.2.0"
    assert body["model"]["configured"] is False
    assert body["model"]["called"] is False
    assert body["storage"]["database_ready"] is True


def test_frontend_html_and_assets_cannot_stay_on_an_old_runtime(
    client,
    project,
):
    asset = project / "frontend" / "assets" / "user.js"
    asset.write_text("// frontend 2.0 test asset", encoding="utf-8")

    index_response = client.get("/")
    assert index_response.status_code == 200
    assert index_response.headers["cache-control"] == "no-store, max-age=0"
    assert (
        index_response.headers["x-research-agent-frontend-version"]
        == "2.2.0"
    )

    asset_response = client.get("/assets/user.js?v=2.2.0")
    assert asset_response.status_code == 200
    assert asset_response.headers["cache-control"] == (
        "no-cache, max-age=0, must-revalidate"
    )
    assert (
        asset_response.headers["x-research-agent-frontend-version"]
        == "2.2.0"
    )

