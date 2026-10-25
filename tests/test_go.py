"""0047：外链启动页 /go——倒数自动打开、只放行外部 http(s)。"""

from fastapi.testclient import TestClient

from seven_deck.main import create_app


def client():
    return TestClient(create_app(mcp_token=""))


def test_go_renders_countdown():
    c = client()
    r = c.get("/go", params={"url": "https://chat.deepseek.com/", "name": "DeepSeek"})
    assert r.status_code == 200
    assert "10" in r.text and "chat.deepseek.com" in r.text
    assert "立即打开" in r.text and "停住" in r.text


def test_go_rejects_private_and_bad_scheme():
    c = client()
    for bad in [
        "http://192.168.31.231:9100/",
        "http://localhost:8765",
        "http://127.0.0.1/x",
        "javascript:alert(1)",
        "https://my-deck.lan/admin",
        "",
    ]:
        assert c.get("/go", params={"url": bad}).status_code == 400, bad


def test_go_public_ip_is_rejected_but_domain_ok():
    c = client()
    assert c.get("/go", params={"url": "http://17.142.160.59/"}).status_code == 400
    assert c.get("/go", params={"url": "https://sou-yun.cn/x"}).status_code == 200
