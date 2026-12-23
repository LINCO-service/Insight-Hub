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

VERSION = "v1.4"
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
FILE_RE = re.compile(r"^[\w-]+\.(svg|docx|xlsx|pdf|png|jpg)$")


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
                "lastLogin": u.get("lastLogin", ""), "sys": bool(u.get("sys"))}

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

    @app.get("/files/<name>")
    def files(name):
        if not current_user():
            abort(401, "請先登入")
        if not FILE_RE.match(name) or not os.path.isfile(os.path.join(FILES_DIR, name)):
            abort(404, "找不到檔案")
        if name.endswith((".svg", ".png", ".jpg")):
            return send_from_directory(FILES_DIR, name, max_age=300)
        dl = re.sub(r'[\\/:*?"<>|\r\n]', "", request.args.get("name") or name)[:120] or name
        log("下載附件", name, dl)
        return send_from_directory(FILES_DIR, name, as_attachment=True, download_name=dl)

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
            "%s／%s／%s／%s" % (body.get("name", ""), body.get("dept", ""), body.get("role", ""), body.get("status", "")))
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
