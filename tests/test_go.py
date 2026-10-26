"""0047：外链启动页 /go——倒数自动打开、只放行外部 http(s)。"""

import html as html_mod
import re

from fastapi.testclient import TestClient

from seven_deck.main import create_app


def client():
    return TestClient(create_app(mcp_token=""))


def test_go_renders_countdown():
    c = client()
    r = c.get("/go", params={"url": "https://chat.deepseek.com/", "name": "DeepSeek"})
    assert r.status_code == 200
    # 钉住那个数字元素本身：只搜 "10" 会被 CSS 里的 padding:10px 蒙混过去
    assert '<div class="cnt" id="n">5</div>' in r.text
    assert "chat.deepseek.com" in r.text
    assert "立即打开" in r.text and "停住" in r.text


def test_go_url_in_href_is_escaped():
    """引号能打断 href 属性就是反射型 XSS（0051）。

    `/go` 没有登录门，deck 源上也没有 CSP 兜底，这一处转义是唯一的防线。
    """
    c = client()
    evil = 'https://evil.example/" onmouseover="alert(document.domain)'
    r = c.get("/go", params={"url": evil, "name": "x"})
    assert r.status_code == 200
    assert 'onmouseover="alert' not in r.text        # 属性没被打断成事件处理器
    # 而且链接本身没被改坏：把实体解回来，就是原来那个 url
    m = re.search(r'<a class="g" href="([^"]*)"', r.text)
    assert m is not None
    assert html_mod.unescape(m.group(1)) == evil


def test_go_url_cannot_break_out_into_a_tag():
    c = client()
    r = c.get("/go", params={"url": 'https://a.example/"><script>alert(1)</script>'})
    assert r.status_code == 200
    assert "<script>alert(1)</script>" not in r.text


def test_go_normal_url_with_query_survives_escaping():
    """转义不能把正常网址弄坏：& 在属性里本来就该写成 &amp;。"""
    c = client()
    url = "https://sou-yun.cn/search.aspx?type=poem&q=%E4%B8%89%E4%BD%93&a=1&b=2"
    r = c.get("/go", params={"url": url})
    assert r.status_code == 200
    m = re.search(r'<a class="g" href="([^"]*)"', r.text)
    assert m is not None
    assert html_mod.unescape(m.group(1)) == url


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


# ── 「打开 X」意图（0047 勘误）─────────────────────────────────────

def test_intent_open_and_reply(monkeypatch):
    from seven_deck import ask as m

    assert m.parse_intent("打开 Kimi")["kind"] == "open"
    assert m.parse_intent("打开 DeepSeek")["kind"] == "open"
    assert m.parse_intent("看一下状态")["kind"] != "open"

    import seven_deck.bookmarks as bm

    fake = [
        {"name": "DeepSeek", "url": "https://chat.deepseek.com/", "desc": "对话"},
        {"name": "Kimi", "url": "https://www.kimi.com/", "desc": "长文"},
    ]
    monkeypatch.setattr(bm, "builtin", lambda: fake)
    out = m._reply_open("deepseek")
    assert out["ok"] and "/go?url=https%3A%2F%2Fchat.deepseek.com%2F" in out["reply"]
    out2 = m._reply_open("不存在的站")
    assert out2["ok"] and "收藏里没有" in out2["reply"]


def test_style_hint_tells_bots_the_launcher():
    from seven_deck.adapters import hermes_agents

    assert "/go?url=" in hermes_agents._STYLE_HINT
    assert "Chromium" in hermes_agents._STYLE_HINT


def test_go_sec_param_clamps():
    c = client()
    assert 'id="n">1<' in c.get("/go", params={"url": "https://a.com/", "sec": 0}).text
    assert 'id="n">60<' in c.get("/go", params={"url": "https://a.com/", "sec": 999}).text
    assert 'id="n">5<' in c.get("/go", params={"url": "https://a.com/"}).text


def test_open_reply_mentions_autogo(monkeypatch):
    from seven_deck import ask as m
    import seven_deck.bookmarks as bm

    monkeypatch.setattr(bm, "builtin", lambda: [
        {"name": "Kimi", "url": "https://www.kimi.com/", "desc": ""}])
    out = m._reply_open("Kimi")
    assert "5 秒" in out["reply"] and "停住" in out["reply"]
