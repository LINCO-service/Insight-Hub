"""百鮮智庫（Insight-Hub）— 給業務助理與新進業務查詢的內部知識庫。

Flask + Firestore + LINE Login。登入的人必須在人員名單裡，並以工號＋姓名綁定自己的 LINE。
角色三級：管理員（admin）／編輯者（editor）／檢視者（viewer）；另有系統帳號＝最高管理員。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlencode

import requests
from flask import (Flask, abort, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)

from store import make_store
from twdata import AREA_CODES, AREA_OF, OVERSEAS, TW

VERSION = "v1.12"
APP_NAME = "百鮮智庫"
HERE = os.path.dirname(os.path.abspath(__file__))
FILES_DIR = os.path.join(HERE, "files")
TPE = timezone(timedelta(hours=8))

LINE_AUTH = "https://access.line.me/oauth2/v2.1/authorize"
LINE_TOKEN = "https://api.line.me/oauth2/v2.1/token"
LINE_VERIFY = "https://api.line.me/oauth2/v2.1/verify"

CATS = ["company", "service", "respond", "faq", "system", "guide"]
ROLES = {"admin": "管理員", "editor": "編輯者", "viewer": "檢視者"}
ROLE_ALIAS = {"管理員": "admin", "管理者": "admin", "最高管理員": "admin", "admin": "admin",
              "編輯者": "editor", "編輯": "editor", "editor": "editor",
              "檢視者": "viewer", "檢視": "viewer", "一般": "viewer", "viewer": "viewer", "": "viewer"}
RANK = {"viewer": 1, "editor": 2, "admin": 3}
PUBLIC_DIR = os.path.join(HERE, "files", "public")
# 可以不登入直接下載、傳給客戶的 DM／型錄（只有這裡列出的檔案是公開的）
PUBLIC_FILES = {
    "linco-company-profile-zh.pdf": "百鮮企業_公司簡介DM（中文）.pdf",
    "linco-brochure-zh-en.pdf": "百鮮企業_公司型錄（中英文）.pdf",
    "linco-product-catalog.pdf": "百鮮企業_常規產品型錄.pdf",
    "linco-southeast-asian-spices.pdf": "百鮮企業_東南亞香料系列DM.pdf",
}
# 客戶基本資料表（線上版）：存進資料庫的欄位（代號、名稱），也是後台與列印的顯示順序
CF_FIELDS = [
    ("name", "客戶名稱（中文）"), ("taxId", "統一編號"), ("category", "客戶分類"), ("catDetail", "分類補充"),
    ("invoiceTitle", "發票抬頭"), ("owner", "負責人"), ("tel", "公司電話"), ("fax", "傳真"),
    ("regAddr", "營利登記地址"), ("billAddr", "發票／帳單寄送地址"), ("shipAddr", "送貨地址"), ("shipTel", "收貨電話"),
    ("closeDay", "每月結帳日期"), ("payDay", "每月匯款日期"), ("bankAcct", "匯款銀行帳號"),
    ("website", "公司網址"), ("email", "E-mail"), ("founded", "設立日期"), ("capital", "資本額"),
    ("c1Name", "聯絡人"), ("c1Title", "聯絡人職稱"), ("c1Tel", "聯絡人電話"), ("c1Mobile", "聯絡人手機"),
    ("c1Line", "聯絡人 LINE ID"), ("c1Email", "聯絡人 E-mail"),
    ("c2Name", "帳款／財務人員"), ("c2Title", "帳款／財務人員職稱"), ("c2Tel", "帳款／財務人員電話"),
    ("c2Email", "帳款／財務人員 E-mail"), ("sales", "百鮮業務窗口"), ("remark", "備註"),
]
CF_CATS = ["加工廠", "代工服務", "餐飲", "自有品牌", "盤商", "出口商", "其他"]
CF_PROD_TYPES = ["調理食品", "冷凍食品", "零食餅乾", "調味醬料", "肉品加工", "烘焙食品", "麵食／米製品",
                 "飲品／沖泡品", "保健／機能食品", "其他"]
CF_OEM = ["口味開發", "品牌代工", "混料分裝", "造粒／噴霧乾燥", "其他"]
FILE_RE = re.compile(r"^[\w-]+\.(svg|docx|xlsx|pdf|png|jpg)$")


DM_ENTRY = {
    "cat": "system", "order": 5, "owner": "業務助理", "confirmed": False,
    "title": "DM／型錄下載（可傳給客戶）",
    "answer": "百鮮的 DM 與型錄 PDF，可直接下載，也可以把下載網址傳給客戶（客戶不用登入就能開啟）：\n\n"
              "・公司簡介：公司簡介 DM（中文，8 頁）— 公司簡介、服務項目、六大優勢、產品與口味研發範例\n"
              "・公司型錄：公司型錄（中英文，23 頁）— 國際認證、ODM／OEM 客製服務、包裝型式、廠房設備、各系列產品\n"
              "・產品型錄：常規產品型錄（2 頁）— 湯頭、素食、辛香料調味、御膳系列的品項與包裝規格\n"
              "・東南亞：東南亞香料系列 DM（1 頁）— 泰式辣椒、薑黃粉、咖哩粉、南薑片等，規格旁留有報價欄",
    "note": "點小圖後按「複製網址給客戶」，可把網址貼到 LINE 或 Email 給客戶。這些檔案是公開的，拿到網址的人都能開啟。\n"
            "報價仍依牌價與主管核定，DM 上的報價欄填寫前請先確認。",
    "tags": ["DM", "型錄", "公司簡介", "產品型錄", "下載", "PDF", "東南亞", "EDM"],
    "files": [{"file": k, "name": v, "public": True} for k, v in PUBLIC_FILES.items()],
}
AI_ENTRY = {
    "cat": "guide", "order": 4, "owner": "系統管理員", "confirmed": False,
    "title": "用自己的 AI 連到智庫（ChatGPT／Claude 連線說明）",
    "answer": "把智庫加進自己的 AI 之後，可以直接問 AI 公司介紹、服務項目、報價規則，AI 會先查智庫的條目再回答。下方有 ChatGPT 與 Claude 的圖文說明可以下載。\n\n"
              "【怎麼開始】\n"
              "1. 先請管理員在人員名單幫你勾選「AI 連線」。\n"
              "2. 按智庫右上角的「AI 連線」，產生並複製自己的連線網址。\n"
              "3. 照下方說明，把網址加到自己的 ChatGPT 或 Claude。\n\n"
              "【使用時請記得】\n"
              "・通行證：連線網址等於你的通行證，不要傳給別人，也不要貼到群組；懷疑外流就按「重新產生」。\n"
              "・客戶訊息：AI 寫給客戶的訊息，送出前一定要自己看過一遍；內部備註不可以出現在給客戶的訊息裡。\n"
              "・查不到：條目沒寫到的事請向主管確認，不要讓 AI 猜。",
    "note": "AI 只能讀取條目，不能修改；讀不到個人備註與客戶的詳細資料。每次 AI 查詢都會留操作記錄。\n兩家 AI 的畫面會隨版本調整，說明圖是示意，按鈕名稱不同時請截圖問系統管理員。",
    "tags": ["AI", "ChatGPT", "Claude", "連線", "連接器", "MCP", "說明", "海報"],
    "files": [{"file": "ai-guide-chatgpt.pdf", "name": "百鮮智庫_ChatGPT連線說明.pdf", "thumb": "ai-guide-chatgpt-thumb.jpg"},
              {"file": "ai-guide-claude.pdf", "name": "百鮮智庫_Claude連線說明.pdf", "thumb": "ai-guide-claude-thumb.jpg"}],
}
CF_NOTE_OLD_TAIL = "線上填寫沒有蓋發票章；需要用印時，請改用下方的 Word 檔。"
CF_NOTE_NEW_TAIL = "線上填寫沒有蓋發票章；需要用印時，在「客戶資料表」打開該筆資料按「列印」，請客戶蓋章後回傳。"
CF_NOTE = "客戶可以直接線上填寫：把「線上填寫」的網址傳給客戶，客戶送出後，資料會出現在本系統右上角的「客戶資料表」，由業務助理在 NetSuite 建檔後標為已建檔。\n線上填寫沒有蓋發票章；需要用印時，請改用下方的 Word 檔。\n\n"


def now_iso():
    return datetime.now(TPE).strftime("%Y-%m-%d %H:%M:%S")


def norm_eid(s):
    return re.sub(r"\s+", "", str(s or "")).upper()[:20]


def create_app(test_config=None):
    app = Flask(__name__, static_folder=None)
    env = os.environ
    app.config.update(
        SECRET_KEY=env.get("SECRET_KEY", ""),
        LINE_CHANNEL_ID=env.get("LINE_CHANNEL_ID", ""),
        LINE_CHANNEL_SECRET=env.get("LINE_CHANNEL_SECRET", ""),
        DATA_BACKEND=env.get("DATA_BACKEND", "memory"),
        BASE_URL=env.get("BASE_URL", "").rstrip("/"),
        RELEASE=env.get("RELEASE", "test"),
        ADMIN_IDS=env.get("ADMIN_IDS", "A021"),
        ADMIN_NAME=env.get("ADMIN_NAME", "林奕君"),
        SYS_USER=env.get("SYS_USER", "Admin"),          # 系統帳號（設定與救援用），密碼只放 Secret Manager
        SYS_PASSWORD=env.get("SYS_PASSWORD", ""),
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        JSON_AS_ASCII=False,
    )
    if test_config:
        app.config.update(test_config)
    prod = app.config["DATA_BACKEND"] == "firestore"
    if not app.config["SECRET_KEY"]:
        if prod:
            raise RuntimeError("正式環境必須設定 SECRET_KEY")
        app.config["SECRET_KEY"] = secrets.token_hex(32)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=prod, SESSION_COOKIE_NAME="ih_session",
                      PERMANENT_SESSION_LIFETIME=timedelta(days=30))
    store = make_store(app.config["DATA_BACKEND"])
    app.store = store
    bind_tries = {}
    sys_fails = []
    SYS_ID = "ADMIN"

    def sys_ready():
        return bool(app.config["SYS_PASSWORD"])

    def sys_stamp():
        return hmac.new(app.config["SECRET_KEY"].encode(), ("sys:" + app.config["SYS_PASSWORD"]).encode(),
                        hashlib.sha256).hexdigest()[:24]

    # ------------------------------------------------------------ 共用
    def line_ready():
        return bool(app.config["LINE_CHANNEL_ID"] and app.config["LINE_CHANNEL_SECRET"])

    def base_url():
        return app.config["BASE_URL"] or request.host_url.rstrip("/")

    def sub_hash(sub):
        return hmac.new(app.config["SECRET_KEY"].encode(), ("line:" + sub).encode(), hashlib.sha256).hexdigest()[:40]

    def current_user():
        eid = session.get("eid")
        if not eid:
            return None
        if session.get("sys"):                  # 系統帳號：不在人員名單裡；改了密碼後舊的登入就失效
            if sys_ready() and hmac.compare_digest(session.get("sys", ""), sys_stamp()):
                return {"id": SYS_ID, "name": "系統管理員", "dept": "系統帳號", "role": "admin", "status": "active", "sys": True}
            return None
        u = store.get("users", eid)
        if not u or u.get("status") != "active":
            return None
        if u.get("line") and session.get("lh") != u.get("line"):
            return None                     # 被解除綁定或換了 LINE：這個登入失效
        return u

    def log(action, target="", detail=""):
        u = current_user()
        try:
            store.add_log({"at": now_iso(), "eid": (u or {}).get("id", session.get("eid", "")),
                           "name": (u or {}).get("name", ""), "action": action,
                           "target": str(target)[:200], "detail": str(detail)[:500]})
        except Exception as e:              # 操作記錄失敗不可以擋住使用者
            print("log failed:", type(e).__name__, e)

    def need(role):
        def deco(fn):
            @wraps(fn)
            def wrapped(*a, **k):
                u = current_user()
                if not u:
                    return jsonify(error="請先登入", code="login"), 401
                if RANK.get(u.get("role"), 0) < RANK[role]:
                    return jsonify(error="您的權限不能做這個動作"), 403
                if request.method not in ("GET", "HEAD") and request.headers.get("X-Requested-With") != "insight-hub":
                    return jsonify(error="請重新整理頁面後再試一次"), 400
                return fn(u, *a, **k)
            return wrapped
        return deco

    def user_out(u):
        return {"eid": u["id"], "name": u.get("name", ""), "dept": u.get("dept", ""),
                "role": u.get("role", "viewer"), "roleName": ROLES.get(u.get("role"), "檢視者"),
                "status": u.get("status", "active"), "bound": bool(u.get("line")),
                "lineName": u.get("lineName", ""), "boundAt": u.get("boundAt", ""),
                "lastLogin": u.get("lastLogin", ""), "sys": bool(u.get("sys")),
                "ai": bool(u.get("ai")), "aiOn": bool(u.get("aiHash")), "aiLast": u.get("aiLast", "")}

    def active_admins(exclude=None):
        return [u for u in store.all("users")
                if u.get("role") == "admin" and u.get("status") == "active" and u["id"] != exclude]

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        if request.path.startswith("/api/") or request.path == "/":
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(Exception)
    def on_error(e):
        code = getattr(e, "code", 500)
        if not isinstance(code, int):
            code = 500
        if code >= 500:
            print("ERROR", request.path, type(e).__name__, e)
        msg = getattr(e, "description", None) if code < 500 else "系統發生錯誤，請稍後再試（%s）" % now_iso()
        if request.path.startswith("/api/"):
            return jsonify(error=msg or "發生錯誤"), code
        return render_template("page.html", app_name=APP_NAME, title="發生錯誤", message=msg or "發生錯誤"), code

    # ------------------------------------------------------------ 頁面與登入
    @app.get("/")
    def home():
        if not current_user():
            return redirect(url_for("login"))
        return send_from_directory(os.path.join(HERE, "templates"), "index.html")

    @app.get("/login")
    def login():
        if current_user():
            return redirect(url_for("home"))
        return render_template("page.html", app_name=APP_NAME, mode="login", line_ready=line_ready(),
                               demo=not prod and not line_ready(), channel=app.config["RELEASE"], version=VERSION,
                               sys_ready=sys_ready())

    @app.post("/sys-login")
    def sys_login():
        """系統帳號登入（帳號＋密碼）。連續輸入錯誤會暫時鎖住，避免被人猜密碼。"""
        if not sys_ready():
            abort(404)
        now = time.time()
        sys_fails[:] = [x for x in sys_fails if now - x < 900]

        def page(msg, code):
            return render_template("page.html", app_name=APP_NAME, mode="login", line_ready=line_ready(), demo=False,
                                   channel=app.config["RELEASE"], version=VERSION, sys_ready=True, sys_open=True,
                                   error=msg), code
        if len(sys_fails) >= 5:
            return page("輸入錯誤次數太多，請 15 分鐘後再試。", 429)
        user = (request.form.get("user") or "").strip()
        pw = request.form.get("password") or ""
        ok = hmac.compare_digest(user.lower().encode(), app.config["SYS_USER"].lower().encode()) \
            and hmac.compare_digest(pw.encode(), app.config["SYS_PASSWORD"].encode())
        if not ok:
            sys_fails.append(now)
            time.sleep(0 if app.config.get("TESTING") else 1)
            store.add_log({"at": now_iso(), "eid": "", "name": "", "action": "系統帳號登入失敗",
                           "target": user[:40], "detail": request.headers.get("X-Forwarded-For", request.remote_addr or "")[:80]})
            return page("帳號或密碼不正確。", 401)
        session.clear()
        session.permanent = True
        session["eid"], session["sys"] = SYS_ID, sys_stamp()
        log("系統帳號登入", SYS_ID, request.headers.get("X-Forwarded-For", request.remote_addr or "")[:80])
        return redirect(url_for("home"))

    @app.get("/auth/line")
    def auth_line():
        if not line_ready():
            return render_template("page.html", app_name=APP_NAME, title="LINE 登入尚未設定",
                                   message="系統還沒有填入 LINE Login 的 Channel ID 與 Channel secret，請依部署說明設定。"), 503
        state = secrets.token_urlsafe(24)
        session["oauth_state"] = state
        q = urlencode({"response_type": "code", "client_id": app.config["LINE_CHANNEL_ID"],
                       "redirect_uri": base_url() + "/auth/line/callback", "state": state, "scope": "profile openid"})
        return redirect(LINE_AUTH + "?" + q)

    @app.get("/auth/line/callback")
    def line_callback():
        state = session.pop("oauth_state", None)
        if request.args.get("error"):
            return render_template("page.html", app_name=APP_NAME, title="沒有完成登入",
                                   message="您取消了 LINE 登入，請回首頁再試一次。", back=True), 400
        if not state or not hmac.compare_digest(state, request.args.get("state", "")):
            abort(400, "登入逾時，請回首頁重新登入")
        try:
            tok = requests.post(LINE_TOKEN, timeout=10, data={
                "grant_type": "authorization_code", "code": request.args.get("code", ""),
                "redirect_uri": base_url() + "/auth/line/callback",
                "client_id": app.config["LINE_CHANNEL_ID"], "client_secret": app.config["LINE_CHANNEL_SECRET"]})
            tok.raise_for_status()
            ver = requests.post(LINE_VERIFY, timeout=10, data={
                "id_token": tok.json().get("id_token", ""), "client_id": app.config["LINE_CHANNEL_ID"]})
            ver.raise_for_status()
            info = ver.json()
            sub = info["sub"]
        except Exception:
            abort(400, "LINE 登入失敗，請回首頁再試一次")
        return finish_login(sub_hash(sub), (info.get("name") or "").strip()[:40])

    def finish_login(lh, line_name):
        session.clear()
        session.permanent = True
        for u in store.all("users"):
            if u.get("line") == lh:
                if u.get("status") != "active":
                    return render_template("page.html", app_name=APP_NAME, title="帳號已停用",
                                           message="您的帳號目前是停用狀態，請聯絡管理員。"), 403
                u["lastLogin"] = now_iso()
                u["lineName"] = line_name or u.get("lineName", "")
                store.put("users", u["id"], u)
                session["eid"], session["lh"] = u["id"], lh
                return redirect(url_for("home"))
        session["pending"] = {"lh": lh, "name": line_name}
        return redirect(url_for("bind"))

    @app.route("/bind", methods=["GET", "POST"])
    def bind():
        p = session.get("pending")
        if not p:
            return redirect(url_for("login"))
        err = ""
        if request.method == "POST":
            t = bind_tries.setdefault(p["lh"], [])
            t[:] = [x for x in t if time.time() - x < 3600]
            eid, name = norm_eid(request.form.get("eid")), (request.form.get("name") or "").strip()
            u = store.get("users", eid) if eid else None
            if len(t) >= 8:
                err = "嘗試次數太多，請一小時後再試，或聯絡管理員。"
            elif not u or u.get("name", "").strip() != name or u.get("status") != "active":
                t.append(time.time())
                err = "工號與姓名對不上人員名單，或帳號尚未開通。請確認後再試，或聯絡管理員。"
            elif u.get("line") and u["line"] != p["lh"]:
                t.append(time.time())
                err = "這個工號已經綁定另一個 LINE 帳號。如果是您換了 LINE，請聯絡管理員解除綁定。"
            else:
                u.update(line=p["lh"], lineName=p.get("name", ""), boundAt=now_iso(), lastLogin=now_iso())
                store.put("users", eid, u)
                session.pop("pending", None)
                session["eid"], session["lh"] = eid, p["lh"]
                log("綁定 LINE", eid, p.get("name", ""))
                return redirect(url_for("home"))
        return render_template("page.html", app_name=APP_NAME, mode="bind", line_name=p.get("name", ""), error=err)

    @app.post("/demo-login")
    def demo_login():
        """本機示範用：沒有設定 LINE、也不是正式資料庫時，才可以直接用工號進入。"""
        if prod or line_ready():
            abort(404)
        eid = norm_eid(request.form.get("eid"))
        u = store.get("users", eid)
        if not u or u.get("status") != "active":
            return render_template("page.html", app_name=APP_NAME, mode="login", demo=True, line_ready=False,
                                   error="人員名單裡沒有這個工號", channel=app.config["RELEASE"], version=VERSION), 400
        session.clear()
        session.permanent = True
        session["eid"], session["lh"] = eid, u.get("line", "")
        return redirect(url_for("home"))

    @app.get("/favicon.ico")
    def favicon():
        return ("", 204)

    @app.get("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ------------------------------------------------------------ API：一般
    @app.get("/api/status")
    def status():
        return jsonify(ok=True, version=VERSION, backend=store.backend, channel=app.config["RELEASE"],
                       line_ready=line_ready(), sys_ready=sys_ready(), callback_url=base_url() + "/auth/line/callback")

    @app.get("/api/me")
    @need("viewer")
    def me(u):
        out = dict(user=user_out(u), version=VERSION, channel=app.config["RELEASE"], roles=ROLES)
        if u.get("role") == "admin":
            out["openSugs"] = sum(1 for x in store.all("sugs") if x.get("status") != "done")
        if RANK.get(u.get("role"), 0) >= RANK["editor"]:
            out["newForms"] = sum(1 for x in store.all("forms") if x.get("status") != "done")
        out["publicBase"] = app.config["BASE_URL"] or request.host_url.rstrip("/")
        return jsonify(out)

    @app.get("/api/entries")
    @need("viewer")
    def entries(u):
        return jsonify(entries=store.all("entries"))

    def clean_entry(body, old=None):
        title = str(body.get("title") or "").strip()
        if not title:
            abort(400, "請填寫標題")
        cat = body.get("cat")
        if cat not in CATS:
            abort(400, "分類不正確")
        tags = body.get("tags") or []
        if not isinstance(tags, list):
            abort(400, "關鍵字格式不正確")
        e = dict(old or {})
        e.pop("id", None)
        e.update(cat=cat, title=title[:200], answer=str(body.get("answer") or "").strip()[:20000],
                 note=str(body.get("note") or "").strip()[:20000], owner=str(body.get("owner") or "")[:40],
                 tags=[str(t).strip()[:40] for t in tags if str(t).strip()][:30],
                 confirmed=bool(body.get("confirmed")))
        if "reviewMonths" in body:                # 定期確認：0＝不需要；3／6／12 個月
            try:
                m = int(body.get("reviewMonths") or 0)
            except (TypeError, ValueError):
                m = 0
            e["reviewMonths"] = m if m in (3, 6, 12) else 0
            if e["reviewMonths"] and not e.get("reviewedAt"):
                e["reviewedAt"] = now_iso()[:10]
        if old is None:
            e["order"] = time.time() * 1000
        return e

    @app.post("/api/entries")
    @need("editor")
    def entry_new(u):
        e = clean_entry(request.get_json(silent=True) or {})
        e.update(updatedAt=now_iso(), updatedBy=u.get("name", ""))
        e.update(createdAt=e["updatedAt"], createdBy=e["updatedBy"], edits=[])
        eid = "e" + secrets.token_hex(5)
        store.put("entries", eid, e)
        log("新增條目", eid, e["title"])
        return jsonify(entry=dict(e, id=eid))

    @app.put("/api/entries/<eid>")
    @need("editor")
    def entry_edit(u, eid):
        old = store.get("entries", eid)
        if not old:
            abort(404, "找不到這筆條目，可能已被刪除")
        e = clean_entry(request.get_json(silent=True) or {}, old)
        e.update(updatedAt=now_iso(), updatedBy=u.get("name", ""))
        e["edits"] = (old.get("edits") or [])[-49:] + [{"at": e["updatedAt"], "by": e["updatedBy"]}]   # 每次編修都留日期與編修人
        store.put("entries", eid, e)
        log("修改條目", eid, e["title"])
        return jsonify(entry=dict(e, id=eid))

    @app.post("/api/entries/<eid>/review")
    @need("editor")
    def entry_review(u, eid):
        """定期確認：按下表示「已逐項確認內容仍然正確」，重新起算下一次確認日。"""
        e = store.get("entries", eid)
        if not e:
            abort(404, "找不到這筆條目，可能已被刪除")
        if not e.get("reviewMonths"):
            abort(400, "這個條目沒有設定定期確認")
        e.pop("id", None)
        e.update(reviewedAt=now_iso()[:10], reviewedBy=u.get("name", ""))
        e["reviews"] = (e.get("reviews") or [])[-19:] + [{"at": now_iso(), "by": u.get("name", "")}]
        store.put("entries", eid, e)
        log("定期確認條目", eid, e.get("title", ""))
        return jsonify(entry=dict(e, id=eid))

    @app.delete("/api/entries/<eid>")
    @need("admin")
    def entry_del(u, eid):
        old = store.get("entries", eid)
        if not old:
            abort(404, "找不到這筆條目，可能已被刪除")
        store.delete("entries", eid)
        log("刪除條目", eid, old.get("title", ""))
        return jsonify(ok=True)

    # ------------------------------------------------------------ API：個人備註與建議（所有登入的人）
    def note_key(uid, entry_id):
        return "%s__%s" % (uid, entry_id)

    def sug_out(x, titles=None):
        o = {k: x.get(k, "") for k in ("id", "entry", "eid", "name", "text", "at", "status", "reply", "doneBy", "doneAt")}
        o["status"] = o["status"] or "open"
        if titles is not None:
            o["title"] = titles.get(x.get("entry"), "（條目已刪除）")
        return o

    @app.get("/api/mine")
    @need("viewer")
    def mine(u):
        """我的備註（只有自己看得到）與我提過的建議。"""
        notes = {x["entry"]: {"text": x.get("text", ""), "at": x.get("at", "")}
                 for x in store.all("notes") if x.get("eid") == u["id"]}
        sugs = sorted((sug_out(x) for x in store.all("sugs") if x.get("eid") == u["id"]), key=lambda x: x["at"])
        return jsonify(notes=notes, sugs=sugs)

    @app.put("/api/entries/<eid>/note")
    @need("viewer")
    def note_save(u, eid):
        if not store.get("entries", eid):
            abort(404, "找不到這筆條目，可能已被刪除")
        text = str((request.get_json(silent=True) or {}).get("text") or "").strip()[:5000]
        key = note_key(u["id"], eid)
        if not text:
            store.delete("notes", key)
            log("刪除個人備註", eid)                      # 操作記錄只記動作，不記備註內容
            return jsonify(note=None)
        row = {"eid": u["id"], "name": u.get("name", ""), "entry": eid, "text": text, "at": now_iso()}
        store.put("notes", key, row)
        log("寫個人備註", eid)
        return jsonify(note={"text": text, "at": row["at"]})

    @app.post("/api/entries/<eid>/suggest")
    @need("viewer")
    def suggest(u, eid):
        e = store.get("entries", eid)
        if not e:
            abort(404, "找不到這筆條目，可能已被刪除")
        text = str((request.get_json(silent=True) or {}).get("text") or "").strip()[:5000]
        if not text:
            abort(400, "請填寫建議或說明")
        sid = "g" + secrets.token_hex(6)
        row = {"entry": eid, "eid": u["id"], "name": u.get("name", ""), "text": text, "at": now_iso(), "status": "open"}
        store.put("sugs", sid, row)
        log("提出建議", eid, e.get("title", ""))
        return jsonify(sug=sug_out(dict(row, id=sid)))

    @app.get("/api/admin/sugs")
    @need("admin")
    def sugs_all(u):
        titles = {e["id"]: e.get("title", "") for e in store.all("entries")}
        rows = sorted((sug_out(x, titles) for x in store.all("sugs")), key=lambda x: x["at"], reverse=True)
        return jsonify(sugs=rows)

    @app.post("/api/admin/sugs/<sid>")
    @need("admin")
    def sug_set(u, sid):
        x = store.get("sugs", sid)
        if not x:
            abort(404, "找不到這筆建議")
        body = request.get_json(silent=True) or {}
        if body.get("status") not in ("open", "done"):
            abort(400, "狀態不正確")
        x["status"] = body["status"]
        x["reply"] = str(body.get("reply") or "").strip()[:2000]
        x["doneBy"], x["doneAt"] = (u.get("name", ""), now_iso()) if x["status"] == "done" else ("", "")
        store.put("sugs", sid, x)
        log("建議標為已處理" if x["status"] == "done" else "建議改回待處理", x.get("entry", ""), x.get("name", ""))
        titles = {e["id"]: e.get("title", "") for e in store.all("entries")}
        return jsonify(sug=sug_out(store.get("sugs", sid), titles))

    @app.get("/api/admin/notes")
    @need("admin")
    def notes_all(u):
        """全部同仁的個人備註：只有系統帳號（最高管理員）可以看，一般管理員不行。"""
        if not u.get("sys"):
            abort(403, "只有最高管理員可以查看全部備註")
        titles = {e["id"]: e.get("title", "") for e in store.all("entries")}
        rows = [{"eid": x.get("eid", ""), "name": x.get("name", ""), "entry": x.get("entry", ""),
                 "title": titles.get(x.get("entry"), "（條目已刪除）"), "text": x.get("text", ""), "at": x.get("at", "")}
                for x in store.all("notes")]
        log("查看全部備註", "", "%d 筆" % len(rows))
        return jsonify(notes=sorted(rows, key=lambda x: x["at"], reverse=True))

    # ------------------------------------------------------------ AI 連線（MCP 連接器，只能讀）
    def log_as(u, action, target="", detail=""):
        try:
            store.add_log({"at": now_iso(), "eid": u.get("id", ""), "name": u.get("name", ""), "action": action,
                           "target": str(target)[:200], "detail": str(detail)[:500]})
        except Exception as e:
            print("log failed:", type(e).__name__, e)

    import aiconn
    app.config["APP_VERSION"] = VERSION
    aiconn.init(app, store, now_iso, log_as, need)

    # ------------------------------------------------------------ 公開：DM 下載、客戶基本資料表線上填寫（不用登入）
    @app.get("/dl/<name>")
    def public_file(name):
        if name not in PUBLIC_FILES or not os.path.isfile(os.path.join(PUBLIC_DIR, name)):
            abort(404, "找不到檔案")
        resp = send_from_directory(PUBLIC_DIR, name, max_age=3600, as_attachment=bool(request.args.get("dl")),
                                   download_name=PUBLIC_FILES[name])
        return resp

    @app.get("/dl/thumb/<name>")
    def public_thumb(name):
        """公開 DM 的第一頁縮圖（給智庫裡的小圖預覽用）。"""
        base = name[:-4] if name.endswith(".jpg") else ""
        if base + ".pdf" not in PUBLIC_FILES or not os.path.isfile(os.path.join(PUBLIC_DIR, "thumbs", name)):
            abort(404, "找不到檔案")
        return send_from_directory(os.path.join(PUBLIC_DIR, "thumbs"), name, max_age=3600)

    form_hits = {}

    def cf_page(values=None, errors=None, done=None, code=200):
        from werkzeug.datastructures import MultiDict
        return render_template("custform.html", cats=CF_CATS, prod_types=CF_PROD_TYPES, oem=CF_OEM, tw=TW, area_of=AREA_OF,
                               area_codes=AREA_CODES, overseas=OVERSEAS, v=values if values is not None else MultiDict(),
                               errors=errors or [], done=done), code

    @app.get("/form/customer")
    def cust_form():
        return cf_page()

    def cf_clean(f):
        """把客戶送出的表單整理成要存的資料；回傳 (資料, 錯誤清單)。"""
        errors = []

        def g(k, n=80):
            return re.sub(r"[\x00-\x08\x0b-\x1f]", "", (f.get(k) or "")).strip()[:n]

        def need_(val, label):
            if not val:
                errors.append("請填寫「%s」" % label)
            return val

        def phone(prefix, label, required=False):
            area, no, ext = g(prefix + "Area", 6), g(prefix + "No", 20), g(prefix + "Ext", 8)
            if not no:
                if required:
                    errors.append("請填寫「%s」" % label)
                return ""
            if not re.fullmatch(r"[0-9+\-() #]{5,20}", no):
                errors.append("「%s」的號碼格式不正確" % label)
            if area and area not in AREA_CODES and area != "其他":
                errors.append("「%s」的區碼不正確" % label)
            if not area:
                errors.append("請選擇「%s」的區碼" % label)
            out = no if area in ("", "其他") else "%s-%s" % (area, no)
            return out + (" 分機 " + ext if ext else "")

        def addr(prefix, label):
            city, dist, detail = g(prefix + "City", 10), g(prefix + "Dist", 10), g(prefix + "Detail", 100)
            if not city and not detail:
                return ""
            if city == OVERSEAS:
                if not detail:
                    errors.append("請填寫「%s」的詳細地址" % label)
                return detail
            if city not in TW:
                errors.append("請選擇「%s」的縣市" % label)
                return detail
            if dist not in TW[city]:
                errors.append("請選擇「%s」的鄉鎮市區" % label)
            if not detail:
                errors.append("請填寫「%s」的詳細地址（路名、門牌）" % label)
            return city + dist + detail

        d = {"name": need_(g("name"), "客戶名稱（中文）")}
        d["taxId"] = need_(g("taxId", 12), "統一編號")
        if d["taxId"] and d["taxId"] != "無" and not re.fullmatch(r"\d{8}", d["taxId"]):
            errors.append("統一編號應為 8 位數字；尚未設立公司請填「無」")
        cat = d["category"] = g("category", 20)
        detail = ""
        if cat not in CF_CATS:
            errors.append("請選擇「客戶分類」")
        elif cat == "餐飲":
            n = g("stores", 6)
            if not re.fullmatch(r"\d{1,5}", n):
                errors.append("餐飲業請填寫店數（尚未成立請寫 0）")
            detail = "%s 間店" % n
        elif cat == "自有品牌":
            detail = "品牌：" + need_(g("brand", 60), "品牌名稱")
        elif cat == "出口商":
            detail = "出口國家：" + need_(g("exportCountries", 100), "出口國家")
        elif cat == "其他":
            detail = need_(g("categoryOther", 60), "其他分類說明")
        elif cat in ("加工廠", "代工服務"):
            key, opts, other, label = (("productTypes", CF_PROD_TYPES, "productTypeOther", "產品類型") if cat == "加工廠"
                                       else ("oemServices", CF_OEM, "oemOther", "需要的代工服務"))
            picked = [x for x in f.getlist(key) if x in opts]
            if not picked:
                errors.append("請勾選「%s」（可複選）" % label)
            if "其他" in picked:
                o = need_(g(other, 60), label + "的其他說明")
                picked = [x for x in picked if x != "其他"] + ["其他（%s）" % o]
            detail = "、".join(picked)
        d["catDetail"] = detail
        for k, n in (("invoiceTitle", 80), ("owner", 40), ("website", 120), ("email", 80), ("founded", 20), ("capital", 30),
                     ("c1Title", 40), ("c1Mobile", 20), ("c1Line", 40), ("c1Email", 80), ("c2Name", 40), ("c2Title", 40),
                     ("c2Email", 80), ("sales", 40), ("remark", 500)):
            d[k] = g(k, n)
        d["tel"] = phone("tel", "公司電話", required=True)
        d["fax"] = phone("fax", "傳真")
        d["shipTel"] = phone("shipTel", "收貨電話")
        d["regAddr"] = addr("reg", "營利登記地址")
        d["billAddr"] = d["regAddr"] if f.get("billSame") else addr("bill", "發票／帳單寄送地址")
        d["shipAddr"] = d["regAddr"] if f.get("shipSame") else addr("ship", "送貨地址")
        d["closeDay"] = need_(g("closeDay", 10), "每月結帳日期")
        d["payDay"] = need_(g("payDay", 10), "每月匯款日期")
        d["bankAcct"] = need_(g("bankAcct", 60), "匯款銀行帳號")
        d["c1Name"] = need_(g("c1Name", 40), "聯絡人")
        d["c1Tel"] = phone("c1Tel", "聯絡人電話")
        d["c2Tel"] = phone("c2Tel", "帳款／財務人員電話")
        if not d["c1Tel"] and not d["c1Mobile"]:
            errors.append("聯絡人的電話或手機請至少填一個")
        if d["c1Mobile"] and not re.fullmatch(r"[0-9+\-() ]{8,20}", d["c1Mobile"]):
            errors.append("聯絡人手機的格式不正確")
        if not f.get("agree"):
            errors.append("請勾選確認以上資料正確")
        return d, errors

    @app.post("/form/customer")
    def cust_form_submit():
        ip = (request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0]).strip()[:60]
        now = time.time()
        hits = form_hits.setdefault(ip, [])
        hits[:] = [x for x in hits if now - x < 3600]
        f = request.form
        if f.get("website2"):                        # 機器人才會填的隱藏欄位：假裝成功，不存
            return cf_page(done="—")
        if len(hits) >= 10:
            return cf_page(f, ["送出次數太多，請稍後再試，或直接與百鮮業務聯絡。"], code=429)
        v, errors = cf_clean(f)
        if errors:
            return cf_page(f, errors, code=400)
        hits.append(now)
        fid = "CF" + datetime.now(TPE).strftime("%y%m%d") + "-" + secrets.token_hex(2).upper()
        store.put("forms", fid, dict(v, at=now_iso(), status="new", ip=ip))
        store.add_log({"at": now_iso(), "eid": "", "name": "（客戶線上填寫）", "action": "客戶基本資料表送出",
                       "target": fid, "detail": v["name"][:80]})
        return cf_page(done=fid)

    def form_out(x):
        o = {k: x.get(k, "") for k, _ in CF_FIELDS}
        o.update(id=x["id"], at=x.get("at", ""), status=x.get("status") or "new", custNo=x.get("custNo", ""),
                 doneBy=x.get("doneBy", ""), doneAt=x.get("doneAt", ""))
        return o

    @app.get("/api/forms/names")
    @need("viewer")
    def forms_names(u):
        """給所有登入的人查：哪些客戶已經填過資料表（只有名稱、統編、業務窗口、日期、是否建檔），避免多位業務重複接觸同一個客戶。"""
        rows = [{"name": x.get("name", ""), "taxId": x.get("taxId", ""), "sales": x.get("sales", ""),
                 "date": (x.get("at") or "")[:10], "status": x.get("status") or "new"} for x in store.all("forms")]
        return jsonify(forms=sorted(rows, key=lambda x: x["date"], reverse=True))

    @app.get("/api/forms")
    @need("editor")
    def forms_list(u):
        rows = sorted((form_out(x) for x in store.all("forms")), key=lambda x: x["at"], reverse=True)
        return jsonify(forms=rows, fields=[[k, label] for k, label in CF_FIELDS])

    @app.post("/api/forms/<fid>")
    @need("editor")
    def form_set(u, fid):
        x = store.get("forms", fid)
        if not x:
            abort(404, "找不到這筆資料")
        body = request.get_json(silent=True) or {}
        if body.get("status") not in ("new", "done"):
            abort(400, "狀態不正確")
        x["status"] = body["status"]
        x["custNo"] = str(body.get("custNo") or "").strip()[:30]
        x["doneBy"], x["doneAt"] = (u.get("name", ""), now_iso()) if x["status"] == "done" else ("", "")
        store.put("forms", fid, x)
        log("客戶資料表標為已建檔" if x["status"] == "done" else "客戶資料表改回未建檔", fid, x.get("name", ""))
        return jsonify(form=form_out(store.get("forms", fid)))

    @app.get("/api/forms/<fid>/pdf")
    @need("editor")
    def form_pdf(u, fid):
        """一位客戶一個 PDF 檔。"""
        x = store.get("forms", fid)
        if not x:
            abort(404, "找不到這筆資料")
        import formpdf
        pdf = formpdf.build(x)
        if pdf is None:
            abort(503, "伺服器缺少中文字型，暫時無法產生 PDF，請先用「列印」")
        log("下載客戶資料表 PDF", fid, x.get("name", ""))
        fname = re.sub(r'[\\/:*?"<>|\r\n]', "", "客戶基本資料表_%s_%s.pdf" % (x.get("name", ""), fid))[:120]
        resp = app.response_class(pdf, mimetype="application/pdf")
        from urllib.parse import quote
        resp.headers["Content-Disposition"] = "attachment; filename*=UTF-8\'\'" + quote(fname)
        return resp

    @app.delete("/api/forms/<fid>")
    @need("admin")
    def form_del(u, fid):
        x = store.get("forms", fid)
        if not x:
            abort(404, "找不到這筆資料")
        store.delete("forms", fid)
        log("刪除客戶資料表", fid, x.get("name", ""))
        return jsonify(ok=True)

    @app.get("/files/<name>")
    def files(name):
        if not current_user():
            abort(401, "請先登入")
        if not FILE_RE.match(name) or not os.path.isfile(os.path.join(FILES_DIR, name)):
            abort(404, "找不到檔案")
        if name.endswith((".svg", ".png", ".jpg")):
            return send_from_directory(FILES_DIR, name, max_age=300)
        dl = re.sub(r'[\\/:*?"<>|\r\n]', "", request.args.get("name") or name)[:120] or name
        view = bool(request.args.get("view")) and name.endswith(".pdf")       # PDF 可以直接在瀏覽器開啟
        log("開啟附件" if view else "下載附件", name, dl)
        return send_from_directory(FILES_DIR, name, as_attachment=not view, download_name=dl)

    # ------------------------------------------------------------ API：人員管理（管理員）
    @app.get("/api/admin/users")
    @need("admin")
    def users(u):
        return jsonify(users=sorted((user_out(x) for x in store.all("users")), key=lambda x: x["eid"]))

    def save_user(eid, body, me_id):
        eid = norm_eid(eid)
        if not eid:
            abort(400, "請填寫工號")
        old = store.get("users", eid)
        x = dict(old or {"status": "active", "role": "viewer"})
        x.pop("id", None)
        if "name" in body:
            x["name"] = str(body.get("name") or "").strip()[:40]
        if "dept" in body:
            x["dept"] = str(body.get("dept") or "").strip()[:40]
        if "role" in body and body.get("role") not in (None, ""):
            r = ROLE_ALIAS.get(str(body["role"]).strip().lower(), ROLE_ALIAS.get(str(body["role"]).strip()))
            if not r:
                abort(400, "角色只能是 管理員／編輯者／檢視者")
            x["role"] = r
        if "status" in body and body.get("status"):
            if body["status"] not in ("active", "disabled"):
                abort(400, "狀態不正確")
            x["status"] = body["status"]
        if "ai" in body:                          # 允許 AI 連線；取消時連線網址一併作廢
            x["ai"] = bool(body.get("ai"))
            if not x["ai"]:
                for k in ("aiHash", "aiAt", "aiLast"):
                    x.pop(k, None)
        if not x.get("name"):
            abort(400, "請填寫姓名（%s）" % eid)
        if old and eid == me_id and (x.get("role") != "admin" or x.get("status") != "active"):
            abort(400, "不能把自己降級或停用，請由另一位管理員操作")
        if old and old.get("role") == "admin" and old.get("status") == "active" \
                and (x.get("role") != "admin" or x.get("status") != "active") and not active_admins(exclude=eid):
            abort(400, "至少要保留一位啟用中的管理員")
        store.put("users", eid, x)
        return eid, old is None

    @app.post("/api/admin/users")
    @need("admin")
    def user_save(u):
        body = request.get_json(silent=True) or {}
        eid, new = save_user(body.get("eid"), body, u["id"])
        log("新增人員" if new else "修改人員", eid,
            "%s／%s／%s／%s%s" % (body.get("name", ""), body.get("dept", ""), body.get("role", ""), body.get("status", ""),
                              ("／AI 連線：" + ("允許" if body.get("ai") else "取消")) if "ai" in body else ""))
        return jsonify(user=user_out(store.get("users", eid)), created=new)

    @app.post("/api/admin/users/<eid>/unbind")
    @need("admin")
    def user_unbind(u, eid):
        x = store.get("users", norm_eid(eid))
        if not x:
            abort(404, "找不到這個人員")
        if x["id"] == u["id"]:
            abort(400, "不能解除自己的綁定")
        for k in ("line", "lineName", "boundAt"):
            x.pop(k, None)
        store.put("users", x["id"], x)
        log("解除綁定", x["id"], x.get("name", ""))
        return jsonify(user=user_out(store.get("users", x["id"])))

    @app.delete("/api/admin/users/<eid>")
    @need("admin")
    def user_del(u, eid):
        x = store.get("users", norm_eid(eid))
        if not x:
            abort(404, "找不到這個人員")
        if x["id"] == u["id"]:
            abort(400, "不能刪除自己")
        if x.get("role") == "admin" and x.get("status") == "active" and not active_admins(exclude=x["id"]):
            abort(400, "至少要保留一位啟用中的管理員")
        store.delete("users", x["id"])
        log("刪除人員", x["id"], x.get("name", ""))
        return jsonify(ok=True)

    @app.post("/api/admin/users/import")
    @need("admin")
    def user_import(u):
        """從 Excel 複製貼上：每列 工號、姓名、部門、角色（部門與角色可省略）。有表頭列會自動略過。"""
        text = str((request.get_json(silent=True) or {}).get("text") or "")
        added = updated = 0
        errors = []
        for n, line in enumerate(text.splitlines(), 1):
            cells = [c.strip() for c in re.split(r"\t|,|，", line)]
            if not any(cells):
                continue
            if cells[0] in ("工號", "員工編號", "編號"):
                continue
            cells += [""] * (4 - len(cells))
            body = {"name": cells[1], "dept": cells[2]}
            if cells[3]:
                body["role"] = cells[3]
            try:
                eid, new = save_user(cells[0], body, u["id"])
                added, updated = added + (1 if new else 0), updated + (0 if new else 1)
            except Exception as e:
                errors.append("第 %d 列：%s" % (n, getattr(e, "description", str(e))))
        log("匯入人員", "", "新增 %d、更新 %d、失敗 %d" % (added, updated, len(errors)))
        return jsonify(added=added, updated=updated, errors=errors[:50])

    @app.get("/api/admin/logs")
    @need("admin")
    def logs(u):
        return jsonify(logs=store.logs(500))

    # ------------------------------------------------------------ 啟動時補資料（只在空的時候）
    def seed():
        if store.count("entries") == 0:
            path = os.path.join(HERE, "seed", "entries.json")
            for e in json.load(open(path, encoding="utf-8")):
                eid = e.pop("id")
                store.put("entries", eid, e)
            print("seeded entries:", store.count("entries"))
        if store.count("users") == 0:
            for eid in [norm_eid(x) for x in app.config["ADMIN_IDS"].split(",") if norm_eid(x)]:
                store.put("users", eid, {"name": app.config["ADMIN_NAME"], "dept": "總經理室",
                                         "role": "admin", "status": "active"})
            print("seeded admin:", app.config["ADMIN_IDS"])

    def migrate():
        """一次性資料補正（只補缺的欄位，不覆蓋已編修的內容）。"""
        e = store.get("entries", "d01")          # v1.4：NDA 範本拆成中文版、英文版兩個檔
        if e and e.get("file") == "nda-template.docx" and not e.get("files"):
            e["files"] = [{"file": "nda-template-zh.docx", "name": "保密切結書NDA範本（中文版）.docx"},
                          {"file": "nda-template-en.docx", "name": "NDA Template (English).docx"}]
            store.put("entries", "d01", e)
            print("migrated d01 files")
        if not store.get("entries", "d03"):      # v1.5：DM／型錄下載（公開網址可傳給客戶）
            store.put("entries", "d03", dict(DM_ENTRY, updatedAt=now_iso(), updatedBy="系統", createdAt=now_iso(), edits=[]))
            print("migrated d03")
        dm = store.get("entries", "d03")         # v1.7：DM 改小圖預覽，說明文字的按鈕名稱跟著改
        if dm and "按「複製客戶下載網址」可把網址貼到 LINE 或 Email 給客戶。" in (dm.get("note") or ""):
            dm["note"] = dm["note"].replace("按「複製客戶下載網址」可把網址貼到 LINE 或 Email 給客戶。", "點小圖後按「複製網址給客戶」，可把網址貼到 LINE 或 Email 給客戶。")
            store.put("entries", "d03", dm)
            print("migrated d03 note")
        if not store.get("entries", "g04"):      # v1.11：AI 連線說明（兩張圖文海報）
            store.put("entries", "g04", dict(AI_ENTRY, updatedAt=now_iso(), updatedBy="系統", createdAt=now_iso(), edits=[]))
            print("migrated g04")
        g4 = store.get("entries", "g04")         # v1.12：AI 連線說明改小圖預覽（只補 thumb，不動其他內容）
        if g4 and any(f.get("file", "").startswith("ai-guide-") and not f.get("thumb") for f in (g4.get("files") or [])):
            for f in g4["files"]:
                if f.get("file", "").startswith("ai-guide-") and not f.get("thumb"):
                    f["thumb"] = f["file"][:-4] + "-thumb.jpg"
            store.put("entries", "g04", g4)
            print("migrated g04 thumbs")
        c = store.get("entries", "d02")          # v1.5：客戶基本資料表多一個線上填寫的網址
        if c and not c.get("links"):
            c["links"] = [{"url": "/form/customer", "label": "線上填寫客戶基本資料表"}]
            if "線上填寫" not in (c.get("note") or ""):
                c["note"] = CF_NOTE + (c.get("note") or "")
            store.put("entries", "d02", c)
            print("migrated d02 links")
        if c and not c.get("fileOff"):           # v1.6：線上表單取代 Word 檔，下載按鈕取消（檔案與 file 欄位留著，舊版程式還在用）
            c["fileOff"] = True
            c["note"] = (c.get("note") or "").replace(CF_NOTE_OLD_TAIL, CF_NOTE_NEW_TAIL).replace(
                "用途：新客戶需請客戶填寫這張表，填妥並蓋發票章後回傳。", "用途：新客戶需請客戶線上填寫這張表。")
            store.put("entries", "d02", c)
            print("migrated d02 fileOff")
        pl = store.get("entries", "s13")         # v1.5：常規庫存品價格表每 3 個月要確認一次（Angie 2026-12-23）
        if pl and "reviewMonths" not in pl:
            pl.update(reviewMonths=3, reviewedAt="2026-12-22", reviewedBy="林奕君")
            store.put("entries", "s13", pl)
            print("migrated s13 review")
        if e:                                    # 說明文字跟著改（只換這兩句原文，已被改寫過就不動）
            note = e.get("note") or ""
            for old, new in (("範本為中英文對照的「保密切結書」", "範本為「保密切結書」，分中文版、英文版兩個檔"),
                             ("1. 下載範本，填入客戶公司中英文名稱（共 4 處底線）", "1. 下載需要的語言版本，填入客戶公司名稱（每個檔 2 處底線）")):
                note = note.replace(old, new)
            if note != (e.get("note") or ""):
                e["note"] = note
                store.put("entries", "d01", e)
                print("migrated d01 note")

    try:
        seed()
        migrate()
    except Exception as e:
        print("seed failed:", type(e).__name__, e)
        if not prod:
            raise
    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), debug=False)
