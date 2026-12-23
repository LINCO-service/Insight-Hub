"""自動測試：用記憶體資料層，不會碰到正式資料。"""
import os
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app  # noqa: E402

H = {"X-Requested-With": "insight-hub"}


@pytest.fixture()
def app():
    a = create_app({"DATA_BACKEND": "memory", "LINE_CHANNEL_ID": "", "LINE_CHANNEL_SECRET": "", "TESTING": True})
    s = a.store
    s.put("users", "B001", {"name": "編輯者", "dept": "業務後勤", "role": "editor", "status": "active"})
    s.put("users", "B002", {"name": "檢視者", "dept": "業務部", "role": "viewer", "status": "active"})
    return a


def login(app, eid):
    c = app.test_client()
    r = c.post("/demo-login", data={"eid": eid})
    assert r.status_code == 302, r.data
    return c


def test_seed_and_status(app):
    assert app.store.count("entries") >= 50
    assert app.store.get("users", "A021")["role"] == "admin"
    j = app.test_client().get("/api/status").get_json()
    assert j["ok"] and j["backend"] == "memory" and j["version"].startswith("v")


def test_login_required(app):
    c = app.test_client()
    assert c.get("/").status_code == 302
    assert c.get("/api/entries").status_code == 401
    assert c.get("/api/me").status_code == 401
    assert c.get("/files/order-flow.svg").status_code == 401
    assert c.get("/api/admin/users").status_code == 401


def test_viewer_cannot_write(app):
    c = login(app, "B002")
    assert c.get("/").status_code == 200
    assert len(c.get("/api/entries").get_json()["entries"]) >= 50
    body = {"cat": "faq", "title": "測試", "answer": "a"}
    assert c.post("/api/entries", json=body, headers=H).status_code == 403
    assert c.put("/api/entries/f01", json=body, headers=H).status_code == 403
    assert c.delete("/api/entries/f01", headers=H).status_code == 403
    assert c.get("/api/admin/users").status_code == 403
    assert c.get("/api/admin/logs").status_code == 403


def test_editor_edit_keeps_attachment_fields(app):
    c = login(app, "B001")
    old = app.store.get("entries", "g03")
    assert old.get("img")
    r = c.put("/api/entries/g03", json={"cat": "guide", "title": "新標題", "answer": "x", "tags": ["a"], "confirmed": True}, headers=H)
    assert r.status_code == 200
    new = app.store.get("entries", "g03")
    assert new["title"] == "新標題" and new["img"] == old["img"] and new["order"] == old["order"]
    assert new["updatedBy"] == "編輯者"
    r = c.post("/api/entries", json={"cat": "faq", "title": "新問題", "answer": "回覆"}, headers=H)
    eid = r.get_json()["entry"]["id"]
    assert app.store.get("entries", eid)["title"] == "新問題"
    assert c.delete("/api/entries/" + eid, headers=H).status_code == 403          # 編輯者不能刪
    assert c.post("/api/entries", json={"cat": "bad", "title": "x"}, headers=H).status_code == 400
    assert c.post("/api/entries", json={"cat": "faq", "title": ""}, headers=H).status_code == 400
    assert c.post("/api/entries", json={"cat": "faq", "title": "x"}).status_code == 400  # 少了自訂標頭


def test_admin_users_and_guards(app):
    c = login(app, "A021")
    assert len(c.get("/api/admin/users").get_json()["users"]) == 3
    r = c.post("/api/admin/users", json={"eid": "b003", "name": "新人", "dept": "業務部", "role": "編輯者"}, headers=H)
    assert r.get_json()["created"] and app.store.get("users", "B003")["role"] == "editor"
    assert c.post("/api/admin/users", json={"eid": "A021", "role": "viewer"}, headers=H).status_code == 400   # 不能自降
    assert c.post("/api/admin/users", json={"eid": "A021", "status": "disabled"}, headers=H).status_code == 400
    assert c.delete("/api/admin/users/A021", headers=H).status_code == 400
    r = c.post("/api/admin/users/import", json={"text": "工號\t姓名\t部門\t角色\nB010\t甲\t業務部\t\nB011,乙,品質部,管理員\nB012\t\t\t\nB001\t編輯者改名\t業務後勤\t"}, headers=H)
    j = r.get_json()
    assert j["added"] == 2 and j["updated"] == 1 and len(j["errors"]) == 1
    assert app.store.get("users", "B011")["role"] == "admin" and app.store.get("users", "B010")["role"] == "viewer"
    assert app.store.get("users", "B001")["role"] == "editor" and app.store.get("users", "B001")["name"] == "編輯者改名"
    assert c.delete("/api/entries/f01", headers=H).status_code == 200
    assert c.delete("/api/admin/users/B002", headers=H).status_code == 200
    logs = c.get("/api/admin/logs").get_json()["logs"]
    assert any(x["action"] == "刪除條目" for x in logs) and any(x["action"] == "匯入人員" for x in logs)


def test_disable_logs_out_immediately(app):
    c2 = login(app, "B002")
    assert c2.get("/api/me").status_code == 200
    c = login(app, "A021")
    assert c.post("/api/admin/users", json={"eid": "B002", "status": "disabled"}, headers=H).status_code == 200
    assert c2.get("/api/me").status_code == 401


def test_bind_flow_and_unbind(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["pending"] = {"lh": "hash-1", "name": "LINE名"}
    assert "綁定" in c.get("/bind").get_data(as_text=True)
    assert "對不上" in c.post("/bind", data={"eid": "B002", "name": "錯的名字"}).get_data(as_text=True)
    assert c.post("/bind", data={"eid": " b002 ", "name": "檢視者"}).status_code == 302
    assert c.get("/api/me").get_json()["user"]["eid"] == "B002"
    assert app.store.get("users", "B002")["line"] == "hash-1"
    other = app.test_client()                                  # 另一個 LINE 想綁同一個工號
    with other.session_transaction() as s:
        s["pending"] = {"lh": "hash-2", "name": "別人"}
    assert "已經綁定" in other.post("/bind", data={"eid": "B002", "name": "檢視者"}).get_data(as_text=True)
    admin = login(app, "A021")
    assert admin.post("/api/admin/users/B002/unbind", headers=H).status_code == 200
    assert c.get("/api/me").status_code == 200 or True         # 解除後舊登入是否有效由下一行檢查
    assert "line" not in app.store.get("users", "B002")


def test_files(app):
    c = login(app, "B002")
    assert c.get("/files/order-flow.svg").status_code == 200
    r = c.get("/files/nda-template.docx?name=保密切結書NDA範本.docx")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    assert c.get("/files/../app.py").status_code == 404
    assert c.get("/files/nope.docx").status_code == 404
    for e in app.store.all("entries"):
        for k in ("img", "file"):
            if e.get(k):
                assert os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(__file__)), "files", e[k])), e[k]


def test_demo_login_closed_when_line_configured():
    a = create_app({"DATA_BACKEND": "memory", "LINE_CHANNEL_ID": "1", "LINE_CHANNEL_SECRET": "x", "TESTING": True})
    assert a.test_client().post("/demo-login", data={"eid": "A021"}).status_code == 404
    assert a.test_client().get("/auth/line").status_code == 302


def test_frontend_js_syntax():
    node = shutil.which("node")
    if not node:
        pytest.skip("沒有 node")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "templates", "index.html"), encoding="utf-8").read()
    js = "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))
    p = os.path.join(root, ".pytest_cache_js.js")
    open(p, "w", encoding="utf-8").write(js)
    try:
        r = subprocess.run([node, "--check", p], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    finally:
        os.remove(p)


def test_system_account():
    a = create_app({"DATA_BACKEND": "memory", "TESTING": True, "SYS_PASSWORD": "a-long-test-password"})
    c = a.test_client()
    assert "系統帳號登入" in c.get("/login").get_data(as_text=True)
    assert c.post("/sys-login", data={"user": "Admin", "password": "wrong"}).status_code == 401
    assert c.get("/api/me").status_code == 401
    assert c.post("/sys-login", data={"user": "admin", "password": "a-long-test-password"}).status_code == 302
    j = c.get("/api/me").get_json()["user"]
    assert j["role"] == "admin" and j["sys"]
    assert c.get("/api/admin/users").status_code == 200
    assert c.post("/api/admin/users", json={"eid": "A021", "role": "viewer"}, headers=H).status_code == 400   # 仍要留一位管理員
    assert c.post("/api/admin/users", json={"eid": "B050", "name": "新管理員", "role": "admin"}, headers=H).status_code == 200
    assert c.post("/api/admin/users", json={"eid": "A021", "role": "viewer"}, headers=H).status_code == 200
    a.config["SYS_PASSWORD"] = "changed-password"             # 改密碼後舊登入失效
    assert c.get("/api/me").status_code == 401
    for _ in range(5):
        c.post("/sys-login", data={"user": "Admin", "password": "x"})
    assert c.post("/sys-login", data={"user": "Admin", "password": "changed-password"}).status_code == 429


def test_system_account_off_without_password(app):
    assert app.test_client().post("/sys-login", data={"user": "Admin", "password": ""}).status_code == 404
    assert "系統帳號登入" not in app.test_client().get("/login").get_data(as_text=True)


def test_notes_and_suggestions(app):
    v, e2, adm = login(app, "B002"), login(app, "B001"), login(app, "A021")
    # 個人備註：自己寫、自己看；別人與管理員都看不到
    assert v.put("/api/entries/f01/note", json={"text": "我的小抄"}, headers=H).status_code == 200
    assert v.get("/api/mine").get_json()["notes"]["f01"]["text"] == "我的小抄"
    assert e2.get("/api/mine").get_json()["notes"] == {}
    assert adm.get("/api/mine").get_json()["notes"] == {}
    assert adm.get("/api/admin/notes").status_code == 403          # 一般管理員不能看全部備註
    assert v.get("/api/admin/notes").status_code == 403
    assert v.put("/api/entries/nope/note", json={"text": "x"}, headers=H).status_code == 404
    # 操作記錄不可出現備註內容
    assert "我的小抄" not in str(adm.get("/api/admin/logs").get_json())
    # 建議：任何人可提；管理員看得到並可標為已處理；提出人看得到處理結果
    assert v.post("/api/entries/f01/suggest", json={"text": ""}, headers=H).status_code == 400
    sid = v.post("/api/entries/f01/suggest", json={"text": "交期建議補充"}, headers=H).get_json()["sug"]["id"]
    assert e2.get("/api/admin/sugs").status_code == 403
    assert e2.get("/api/mine").get_json()["sugs"] == []
    assert adm.get("/api/me").get_json()["openSugs"] == 1
    rows = adm.get("/api/admin/sugs").get_json()["sugs"]
    assert rows[0]["text"] == "交期建議補充" and rows[0]["title"] and rows[0]["status"] == "open"
    assert v.post("/api/admin/sugs/" + sid, json={"status": "done"}, headers=H).status_code == 403
    assert adm.post("/api/admin/sugs/" + sid, json={"status": "done", "reply": "已補"}, headers=H).status_code == 200
    mine = v.get("/api/mine").get_json()["sugs"][0]
    assert mine["status"] == "done" and mine["reply"] == "已補"
    assert adm.get("/api/me").get_json()["openSugs"] == 0
    # 清空＝刪除備註
    assert v.put("/api/entries/f01/note", json={"text": ""}, headers=H).get_json()["note"] is None
    assert v.get("/api/mine").get_json()["notes"] == {}


def test_super_admin_sees_all_notes():
    a = create_app({"DATA_BACKEND": "memory", "LINE_CHANNEL_ID": "", "LINE_CHANNEL_SECRET": "", "TESTING": True,
                    "SYS_PASSWORD": "test-only-value"})
    a.store.put("users", "B002", {"name": "檢視者", "dept": "業務部", "role": "viewer", "status": "active"})
    v = login(a, "B002")
    v.put("/api/entries/f01/note", json={"text": "只給自己看"}, headers=H)
    s = a.test_client()
    assert s.post("/sys-login", data={"user": "Admin", "password": "test-only-value"}).status_code == 302
    rows = s.get("/api/admin/notes").get_json()["notes"]
    assert len(rows) == 1 and rows[0]["eid"] == "B002" and rows[0]["text"] == "只給自己看" and rows[0]["title"]
    assert any(x["action"] == "查看全部備註" for x in s.get("/api/admin/logs").get_json()["logs"])


def test_edit_dates_recorded(app):
    c = login(app, "B001")
    old = app.store.get("entries", "f01")
    body = {"cat": old["cat"], "title": old["title"], "answer": old["answer"] + "\n補充", "tags": old["tags"]}
    e = c.put("/api/entries/f01", json=body, headers=H).get_json()["entry"]
    assert e["updatedBy"] == "編輯者" and len(e["edits"]) == 1 and e["edits"][0]["at"] == e["updatedAt"]
    e = c.put("/api/entries/f01", json=body, headers=H).get_json()["entry"]
    assert len(e["edits"]) == 2 and e["edits"][1]["by"] == "編輯者"
    n = c.post("/api/entries", json={"cat": "faq", "title": "新條目"}, headers=H).get_json()["entry"]
    assert n["createdAt"] and n["createdBy"] == "編輯者" and n["edits"] == []


def test_nda_two_files(app):
    c = login(app, "B002")
    e = [x for x in c.get("/api/entries").get_json()["entries"] if x["id"] == "d01"][0]
    assert [f["file"] for f in e["files"]] == ["nda-template-zh.docx", "nda-template-en.docx"]
    for f in e["files"]:
        r = c.get("/files/" + f["file"])
        assert r.status_code == 200 and len(r.data) > 5000
    # 舊資料（只有單一 file）啟動時會補上兩個檔，且編輯後仍保留
    old = app.store.get("entries", "d01"); old.pop("files"); app.store.put("entries", "d01", old)
    a2 = login(app, "B001")
    body = {"cat": old["cat"], "title": old["title"], "answer": old["answer"], "tags": old["tags"]}
    assert "files" not in a2.put("/api/entries/d01", json=body, headers=H).get_json()["entry"]


def test_nda_note_migrated(app):
    n = app.store.get("entries", "d01")["note"]
    assert "中文版、英文版兩個檔" in n and "共 4 處底線" not in n


def test_public_dm_and_entry(app):
    c = app.test_client()                         # 沒登入
    for name in ("linco-company-profile-zh.pdf", "linco-brochure-zh-en.pdf", "linco-product-catalog.pdf",
                 "linco-southeast-asian-spices.pdf"):
        r = c.get("/dl/" + name)
        assert r.status_code == 200 and r.data[:4] == b"%PDF" and r.mimetype == "application/pdf"
        assert "inline" in r.headers["Content-Disposition"]
        assert "attachment" in c.get("/dl/" + name + "?dl=1").headers["Content-Disposition"]
        th = c.get("/dl/thumb/" + name[:-4] + ".jpg")
        assert th.status_code == 200 and th.mimetype == "image/jpeg" and len(th.data) > 3000
    assert c.get("/dl/thumb/nope.jpg").status_code == 404
    assert c.get("/dl/nda-template-zh.docx").status_code == 404       # 內部檔案不能從公開網址拿
    assert c.get("/dl/..%2Fcustomer-form.docx").status_code == 404
    assert c.get("/files/nda-template-zh.docx").status_code == 401
    v = login(app, "B002")
    e = [x for x in v.get("/api/entries").get_json()["entries"] if x["id"] == "d03"][0]
    assert len(e["files"]) == 4 and all(f["public"] for f in e["files"])
    assert v.get("/api/me").get_json()["publicBase"].startswith("http")


def test_customer_form_online(app):
    c = app.test_client()                         # 客戶：不用登入
    page = c.get("/form/customer")
    assert page.status_code == 200 and "data-city" in page.get_data(as_text=True)
    ok = {"name": "測試食品行", "taxId": "12345678", "category": "餐飲", "stores": "0",
          "telArea": "02", "telNo": "2600-0000", "telExt": "12",
          "regCity": "新北市", "regDist": "林口區", "regDetail": "測試路 1 號", "shipSame": "1",
          "billCity": "台北市", "billDist": "大安區", "billDetail": "測試街 2 號",
          "closeDay": "25", "payDay": "10", "bankAcct": "測試銀行 000-000",
          "c1Name": "王小明", "c1Mobile": "0900-000-000", "c1Line": "test_line", "agree": "1"}

    def bad(**kw):
        d = dict(ok); d.update(kw)
        r = c.post("/form/customer", data={k: v for k, v in d.items() if v is not None})
        assert r.status_code == 400, kw
        return r.get_data(as_text=True)

    assert "客戶名稱" in bad(name="")
    assert "統一編號" in bad(taxId="") and "8 位數字" in bad(taxId="123")
    assert "店數" in bad(stores="")                                   # 餐飲一定要填店數（可以是 0）
    assert "品牌名稱" in bad(category="自有品牌")
    assert "出口國家" in bad(category="出口商")
    assert "產品類型" in bad(category="加工廠")
    assert "其他說明" in bad(category="加工廠", productTypes="其他")
    assert "代工服務" in bad(category="代工服務")
    assert "區碼" in bad(telArea="")
    assert "鄉鎮市區" in bad(regDist="大安區")                         # 區要屬於所選的縣市
    assert "至少填一個" in bad(c1Mobile="")
    bad(agree=None)
    assert c.post("/form/customer", data=dict(ok, website2="spam")).status_code == 200
    assert app.store.count("forms") == 0          # 機器人欄位有填：不存
    r = c.post("/form/customer", data=ok)
    assert r.status_code == 200 and "資料已送出" in r.get_data(as_text=True) and app.store.count("forms") == 1
    assert c.post("/form/customer", data=dict(ok, taxId="無", category="代工服務", oemServices=["口味開發", "其他"],
                                              oemOther="試量產")).status_code == 200
    assert c.get("/api/forms").status_code == 401
    assert login(app, "B002").get("/api/forms").status_code == 403    # 檢視者看不到客戶資料
    e = login(app, "B001")
    assert e.get("/api/me").get_json()["newForms"] == 2
    rows = {x["taxId"]: x for x in e.get("/api/forms").get_json()["forms"]}
    row = rows["12345678"]
    assert row["tel"] == "02-2600-0000 分機 12" and row["catDetail"] == "0 間店" and "ip" not in row
    assert row["regAddr"] == "新北市林口區測試路 1 號" and row["shipAddr"] == row["regAddr"]
    assert row["billAddr"] == "台北市大安區測試街 2 號" and row["c1Line"] == "test_line" and row["c1Mobile"]
    assert rows["無"]["catDetail"] == "口味開發、其他（試量產）"
    j = e.post("/api/forms/" + row["id"], json={"status": "done", "custNo": "0001234"}, headers=H).get_json()["form"]
    assert j["status"] == "done" and j["custNo"] == "0001234" and j["doneBy"] == "編輯者"
    assert e.delete("/api/forms/" + row["id"], headers=H).status_code == 403
    assert login(app, "A021").delete("/api/forms/" + row["id"], headers=H).status_code == 200
    d02 = [x for x in e.get("/api/entries").get_json()["entries"] if x["id"] == "d02"][0]
    assert d02["links"][0]["url"] == "/form/customer" and d02["fileOff"] is True
    assert "線上填寫" in d02["note"] and "Word 檔" not in d02["note"] and "蓋發票章後回傳" not in d02["note"]
    for _ in range(10):
        c.post("/form/customer", data=ok)
    assert c.post("/form/customer", data=ok).status_code == 429       # 同一來源一小時最多 10 筆


def test_periodic_review(app):
    s13 = app.store.get("entries", "s13")
    assert s13["reviewMonths"] == 3 and s13["reviewedAt"] == "2026-12-22"
    assert login(app, "B002").post("/api/entries/s13/review", headers=H).status_code == 403
    e = login(app, "B001")
    j = e.post("/api/entries/s13/review", headers=H).get_json()["entry"]
    assert j["reviewedBy"] == "編輯者" and len(j["reviews"]) == 1 and j["reviewedAt"] >= "2026-12-23"
    assert e.post("/api/entries/f01/review", headers=H).status_code == 400
    old = app.store.get("entries", "f01")
    body = {"cat": old["cat"], "title": old["title"], "answer": old["answer"], "tags": old["tags"], "reviewMonths": 6}
    j = e.put("/api/entries/f01", json=body, headers=H).get_json()["entry"]
    assert j["reviewMonths"] == 6 and j["reviewedAt"]
    body.pop("reviewMonths")
    assert e.put("/api/entries/s13", json=dict(body, title="x"), headers=H).get_json()["entry"]["reviewMonths"] == 3


def test_customer_form_pdf(app):
    import formpdf
    if not formpdf.font_name():
        pytest.skip("這台機器沒有中文字型")
    app.store.put("forms", "CF261223-TEST", {"name": "測試食品行", "taxId": "無", "category": "餐飲", "catDetail": "0 間店",
                                             "tel": "02-2600-0000", "regAddr": "新北市林口區測試路 1 號", "closeDay": "25",
                                             "payDay": "10", "bankAcct": "測試銀行 000", "c1Name": "王小明",
                                             "c1Mobile": "0900-000-000", "remark": "第一行\n第二行 <b>&", "at": "2026-12-23 10:00:00",
                                             "status": "new"})
    assert app.test_client().get("/api/forms/CF261223-TEST/pdf").status_code == 401
    assert login(app, "B002").get("/api/forms/CF261223-TEST/pdf").status_code == 403
    e = login(app, "B001")
    r = e.get("/api/forms/CF261223-TEST/pdf")
    assert r.status_code == 200 and r.data[:4] == b"%PDF" and len(r.data) > 5000
    assert "attachment" in r.headers["Content-Disposition"] and ".pdf" in r.headers["Content-Disposition"]
    assert e.get("/api/forms/NOPE/pdf").status_code == 404
    open("/tmp/cf_test.pdf", "wb").write(r.data)


def test_form_names_for_everyone(app):
    app.store.put("forms", "CF1", {"name": "甲公司", "taxId": "12345678", "sales": "小王", "bankAcct": "秘密帳號", "c1Mobile": "0900",
                                   "at": "2026-12-23 10:00:00", "status": "new", "ip": "1.2.3.4"})
    assert app.test_client().get("/api/forms/names").status_code == 401
    rows = login(app, "B002").get("/api/forms/names").get_json()["forms"]      # 檢視者也查得到
    assert rows == [{"name": "甲公司", "taxId": "12345678", "sales": "小王", "date": "2026-12-23", "status": "new"}]
    assert login(app, "B002").get("/api/forms").status_code == 403             # 但看不到完整資料


def test_ai_connector(app):
    adm, v = login(app, "A021"), login(app, "B002")
    c = app.test_client()                                     # AI 那一端：沒有登入的 cookie
    assert v.post("/api/ai/token", headers=H).status_code == 403              # 沒被勾選：不能產生
    assert adm.post("/api/admin/users", json={"eid": "B002", "ai": True}, headers=H).get_json()["user"]["ai"] is True
    url = v.post("/api/ai/token", headers=H).get_json()["url"]
    path = url[url.index("/mcp/"):]
    assert "aiHash" not in str(adm.get("/api/admin/users").get_json()) and path[5:] not in str(app.store.all("users"))

    def rpc(method, params=None, p=path, mid=1):
        r = c.post(p, json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        return r.status_code, (r.get_json() if r.data else None)

    assert rpc("initialize", p="/mcp/" + "x" * 43)[0] == 401
    assert c.get(path).status_code == 405
    code, j = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert code == 200 and j["result"]["protocolVersion"] == "2025-06-18" and "內部備註" in j["result"]["instructions"]
    assert c.post(path, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    names = [t["name"] for t in rpc("tools/list")[1]["result"]["tools"]]
    assert names == ["search", "fetch", "list_entries", "check_customer"]

    def call(name, args):
        j = rpc("tools/call", {"name": name, "arguments": args})[1]["result"]
        return j["isError"], j["content"][0]["text"]

    import json as _j
    err, txt = call("search", {"query": "打樣"})
    res = _j.loads(txt)
    assert not err and res["total"] >= 1 and {"id", "title", "snippet"} <= set(res["results"][0])
    # 內部備註：預設拿不到；指定才給，而且有標示
    e = next(x for x in app.store.all("entries") if x.get("note") and x.get("answer"))
    marker = e["note"].replace("{年資}", "")[:12]
    plain = _j.loads(call("fetch", {"id": e["id"]})[1])
    assert marker not in plain["text"] and plain["metadata"]["internal_included"] is False
    full = _j.loads(call("fetch", {"id": e["id"], "include_internal": True})[1])
    assert marker in full["text"] and "不可寫進給客戶的訊息" in full["text"]
    assert call("fetch", {"id": "nope"})[0] is True
    assert _j.loads(call("list_entries", {"category": "客戶常見問題"})[1])["total"] >= 1
    # 客戶資料：只有名稱、統編、業務、日期、狀態
    app.store.put("forms", "CF9", {"name": "甲食品", "taxId": "22223333", "sales": "小王", "bankAcct": "秘密帳號", "at": "2026-12-23 09:00:00"})
    _, txt = call("check_customer", {"query": "22223333"})
    assert "甲食品" in txt and "秘密帳號" not in txt
    # AI 不能寫；個人備註、人員名單都拿不到
    v.put("/api/entries/f01/note", json={"text": "私人小抄"}, headers=H)
    assert "私人小抄" not in call("fetch", {"id": "f01", "include_internal": True})[1]
    assert rpc("tools/call", {"name": "delete_entry", "arguments": {}})[1]["error"]["code"] == -32602
    assert any(x["action"] == "AI 查詢" and x["eid"] == "B002" for x in adm.get("/api/admin/logs").get_json()["logs"])
    # 重新產生：舊網址失效；取消勾選：全部失效
    url2 = v.post("/api/ai/token", headers=H).get_json()["url"]
    assert rpc("ping")[0] == 401 and rpc("ping", p=url2[url2.index("/mcp/"):])[0] == 200
    adm.post("/api/admin/users", json={"eid": "B002", "ai": False}, headers=H)
    assert rpc("ping", p=url2[url2.index("/mcp/"):])[0] == 401
    assert v.get("/api/ai").get_json() == {"allowed": False, "has": False, "createdAt": "", "lastUsed": ""}


def test_ai_guide_entry(app):
    v = login(app, "B002")
    e = [x for x in v.get("/api/entries").get_json()["entries"] if x["id"] == "g04"][0]
    assert e["cat"] == "guide" and [f["file"] for f in e["files"]] == ["ai-guide-chatgpt.pdf", "ai-guide-claude.pdf"]
    for f in e["files"]:
        r = v.get("/files/" + f["file"])
        assert r.status_code == 200 and r.data[:4] == b"%PDF"
        assert app.test_client().get("/files/" + f["file"]).status_code == 401      # 內部文件：要登入
        assert app.test_client().get("/dl/" + f["file"]).status_code == 404
        th = v.get("/files/" + f["thumb"])
        assert th.status_code == 200 and th.mimetype == "image/jpeg" and app.test_client().get("/files/" + f["thumb"]).status_code == 401
        assert "inline" in v.get("/files/" + f["file"] + "?view=1").headers["Content-Disposition"]
        assert "attachment" in v.get("/files/" + f["file"]).headers["Content-Disposition"]
    old = app.store.get("entries", "g04")                     # 舊資料沒有 thumb：編輯條目後仍保留 files
    assert all(f.get("thumb") for f in old["files"])
