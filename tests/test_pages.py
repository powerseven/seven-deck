"""0048：发布页（/pub/<slug>/）——只新建/覆盖、不删；隔离源；公开开关。"""

from fastapi.testclient import TestClient

from seven_deck.main import create_app


def _client():
    return TestClient(create_app(mcp_token=""))


def _login_cookie():
    from seven_deck import users

    users.add_user("seven", "x" * 12, role="admin") if not users.list_users() else None
    u = users.list_users()[0]
    return {"deck_session": users.make_session(str(u["id"]), users.session_epoch(u))}


def test_publish_and_serve_public():
    from seven_deck import pages

    out = pages.publish("weekly-report", "<html><body><h1>hi</h1></body></html>",
                        title="周报", public=True, actor="seven")
    assert out["ok"] and out["url"] == "/pub/weekly-report/"
    page = pages.get_page("weekly-report")
    assert page and page["public"] and "<h1>hi</h1>" in page["html"]
    assert any(p["slug"] == "weekly-report" for p in pages.list_pages())

    c = _client()
    r = c.get("/pub/weekly-report/")
    assert r.status_code == 200 and "<h1>hi</h1>" in r.text
    csp = r.headers.get("content-security-policy", "")
    assert "sandbox" in csp and "allow-same-origin" not in csp   # 隔离源


def test_private_page_needs_login():
    from seven_deck import pages

    pages.publish("secret-page", "<div>private</div>", title="私页", public=False)
    c = _client()
    assert c.get("/pub/secret-page/").status_code == 401
    assert c.get("/pub/secret-page/", cookies=_login_cookie()).status_code == 200


def test_routes_and_gate():
    c = _client()
    assert c.get("/pub/nope/").status_code == 404
    assert c.get("/api/pages").status_code == 401
    assert c.post("/api/pages", json={"html": "<div>x</div>"}).status_code == 401


def test_publish_api_and_overwrite():
    from seven_deck import pages

    c = _client()
    ck = _login_cookie()
    r = c.post("/api/pages", cookies=ck, json={
        "title": "Daily", "slug": "daily", "html": "<div>v1</div>", "public": True})
    assert r.status_code == 200 and r.json()["slug"] == "daily"
    r2 = c.post("/api/pages", cookies=ck, json={
        "title": "Daily", "slug": "daily", "html": "<div>v2</div>", "public": True})
    assert r2.json()["replaced"] is True
    assert "v2" in pages.get_page("daily")["html"]
    rows = c.get("/api/pages", cookies=ck).json()["pages"]
    assert any(p["slug"] == "daily" for p in rows)


def test_validate_rules():
    from seven_deck import pages

    assert "地址名" in pages.validate("有中文", "<div>x</div>")
    assert "HTML 是空的" in pages.validate("ok-name", "  ")
    assert "不像一段 HTML" in pages.validate("ok-name", "just text")
    assert pages.validate("ok-name", "<div>x</div>") == ""
    assert pages.suggest_slug("周报 2026").startswith("page-")
    assert pages.suggest_slug("Family Weekly") == "family-weekly"


def test_publish_multipart_file_upload():
    c = _client()
    ck = _login_cookie()
    r = c.post("/api/publish", cookies=ck,
               data={"title": "Upload Demo", "slug": "upload-demo", "public": "true"},
               files={"file": ("demo.html", b"<html><body>uploaded</body></html>", "text/html")})
    assert r.status_code == 200
    j = r.json()
    assert j["slug"] == "upload-demo" and j["abs_url"].endswith("/pub/upload-demo/")
    from seven_deck import pages
    assert "uploaded" in pages.get_page("upload-demo")["html"]


def test_publish_with_token_header():
    from seven_deck.main import create_app

    c = TestClient(create_app(mcp_token="secret-token"))
    r = c.post("/api/publish",
               headers={"Authorization": "Bearer secret-token"},
               json={"title": "", "slug": "agent-page", "html": "<div>from agent</div>"})
    assert r.status_code == 200 and r.json()["ok"]
    assert c.post("/api/publish", headers={"Authorization": "Bearer wrong"},
                  json={"html": "<div>x</div>"}).status_code == 401


def test_publish_bad_content_type_and_empty():
    c = _client()
    ck = _login_cookie()
    assert c.post("/api/publish", cookies=ck, content=b"raw",
                  headers={"Content-Type": "text/plain"}).status_code == 415
    r = c.post("/api/publish", cookies=ck, json={"html": ""})
    assert r.status_code == 400 and "空" in r.json()["error"]["message"]


# ── 发布专用令牌（0049）─────────────────────────────────────────

def test_publish_token_scope():
    from seven_deck.main import create_app

    c = TestClient(create_app(mcp_token="global-token"))
    ck = _login_cookie()
    made = c.post("/api/publish-tokens", cookies=ck, json={"label": "claude"})
    assert made.status_code == 200
    tok = made.json()["token"]
    assert tok.startswith("pub_")

    # 只在 /api/publish 有效
    r = c.post("/api/publish", headers={"Authorization": f"Bearer {tok}"},
               json={"title": "t", "slug": "tok-page", "html": "<div>via token</div>"})
    assert r.status_code == 200 and r.json()["ok"]

    # 读别的接口：不认
    assert c.get("/api/pages", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    assert c.get("/api/publish-tokens", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    assert c.post("/api/ask", headers={"Authorization": f"Bearer {tok}"},
                  json={"text": "hi"}).status_code == 401

    # 清单里看不到明文
    rows = c.get("/api/publish-tokens", cookies=ck).json()["tokens"]
    assert rows and "token" not in rows[0] and "hash" not in rows[0]


def test_publish_token_revoke_and_verify():
    from seven_deck import publish_tokens

    made = publish_tokens.create("tmp")
    assert publish_tokens.verify(made["token"])
    assert not publish_tokens.verify("pub_deadbeef")
    assert not publish_tokens.verify("random")
    assert publish_tokens.revoke(made["id"])
    assert not publish_tokens.verify(made["token"])
    assert not publish_tokens.revoke(made["id"])
    assert publish_tokens.list_tokens() == []


def test_ghost_page_rows_are_not_listed_and_get_does_not_write():
    """评审 P2-2：没有 index.html 的 DB 行不列出；GET 不写库。"""
    from seven_deck import pages
    from seven_deck.repository import library as lib_repo

    lib_repo.page_upsert(
        {"slug": "ghost", "title": "幽灵", "public": False,
         "created": 1, "bytes": 1, "updated": 1}
    )
    assert all(p["slug"] != "ghost" for p in pages.list_pages())

    d = pages.pages_dir() / "legacy-dir"
    d.mkdir(parents=True)
    (d / "index.html").write_text("<div>old</div>", encoding="utf-8")
    (d / "meta.json").write_text('{"title": "旧页", "public": true}', encoding="utf-8")
    got = pages.get_page("legacy-dir")
    assert got and got["title"] == "旧页"
    # GET 不再顺手 page_upsert
    assert lib_repo.page_get("legacy-dir") is None
    # 有 HTML 的老页仍能从目录兜底出现在列表里
    assert any(p["slug"] == "legacy-dir" for p in pages.list_pages())


def test_pages_data_dir_matches_db_absolute_dir(tmp_path, monkeypatch):
    """相对 DECK_DATA_DIR 下，pages/ 与 DB/备份必须落在同一绝对目录（评审 P2-2）。"""
    from seven_deck import audit, db, pages

    db.reset_cache()
    monkeypatch.setenv("DECK_DATA_DIR", ".data")
    monkeypatch.chdir(tmp_path)
    expected = (tmp_path / ".data").resolve()
    assert db.data_dir() == expected
    assert audit.data_dir() == expected
    assert pages.pages_dir() == expected / "pages"
    assert pages.pages_dir().is_dir()
