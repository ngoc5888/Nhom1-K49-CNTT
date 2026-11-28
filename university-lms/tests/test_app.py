def test_home_redirects_to_login(client):
    res = client.get("/")
    assert res.status_code == 302
    assert "/login" in res.headers.get("Location", "")


def test_login_page_renders(client):
    res = client.get("/login")
    assert res.status_code == 200
    assert "Đăng nhập" in res.get_data(as_text=True)


def test_health_endpoint(client):
    res = client.get("/api/v1/system/health")
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["success"] is True
    assert payload["data"]["status"] == "UP"
