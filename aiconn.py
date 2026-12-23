"""給同仁自己的 AI（Claude、ChatGPT、Gemini…）連進智庫的入口（MCP 連接器，只能讀）。

- 網址：/mcp/<個人金鑰>。金鑰就是通行證，只存雜湊值；本人可重新產生或停用，管理員取消「允許 AI 連線」或停用人員後立即失效。
- AI 只能：搜尋條目、讀條目、列出條目、查某客戶是否已填過資料表（只有名稱、統編、業務、日期、狀態）。
- AI 讀不到：個人備註、同仁建議、人員名單、操作記錄、客戶資料表的其他欄位。
- 內部備註預設不給；AI 要另外指定 include_internal 才拿得到，而且會標明不可寫進給客戶的訊息（Angie 2026-12-23）。
"""
import hashlib
import json
import re
import secrets
import time
from datetime import datetime

from flask import abort, jsonify, request

PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
CAT_NAMES = {"company": "公司背景", "service": "服務項目", "respond": "客戶需求應對", "faq": "客戶常見問題",
             "system": "系統與表單", "guide": "新人須知"}
INTERNAL_MARK = "【內部資訊｜僅供同仁參考，不可寫進給客戶的訊息，也不可轉述給客戶】"
INSTRUCTIONS = (
    "這是百鮮企業有限公司（LINCO）的內部知識庫「百鮮智庫」，使用者是百鮮的業務或業務助理。\n"
    "回答公司、產品、服務、報價規則、流程相關問題時，先用 search 找條目，再用 fetch 讀內容，依條目內容回答；"
    "條目沒寫的不要自行推測，請使用者向條目上的「可以問」對象或主管確認。\n"
    "重要規則：\n"
    "1. 使用者請你撰寫、修改或回覆要給客戶的訊息（LINE、Email、報價說明等）時，fetch 一律不要帶 include_internal，"
    "訊息裡只能用條目的對外內容。\n"
    "2. 內部備註只在同仁自己要了解內部規則時才讀取（include_internal=true）。引用時要明確標示這是內部資訊、不可直接轉給客戶；"
    "絕對不可以把內部備註的內容寫進任何給客戶的訊息草稿。若有需要提醒同仁的內部注意事項，寫在訊息草稿之外、另起一段「給同仁的提醒」。\n"
    "3. 條目標示「待確認」時，提醒使用者這段內容尚未經主管確認，回覆客戶前要先確認。\n"
    "4. 牌價、搭贈、付款條件等以條目為準，不可自行換算或給優惠；特殊優惠要請示主管。\n"
    "5. 客戶名單只可提條目中明列可公開的客戶。\n"
    "6. 接觸新客戶前可用 check_customer 查該客戶是否已填過客戶基本資料表，避免和其他業務重複。"
)
TOOLS = [
    {"name": "search", "title": "搜尋智庫條目",
     "description": "用關鍵字搜尋百鮮智庫的條目（公司背景、服務項目、客戶需求應對、常見問題、系統與表單、新人須知）。回傳符合的條目編號、標題、分類與摘要；要看完整內容請再用 fetch。",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "關鍵字，可用空白分隔多個詞，例如「打樣 費用」"}},
                     "required": ["query"]}},
    {"name": "fetch", "title": "讀取條目內容",
     "description": "讀取一則條目的完整對外內容。預設不含內部備註。只有在同仁自己要了解內部規則時才把 include_internal 設為 true；"
                    "撰寫或回覆要給客戶的訊息時一律不要設。",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "條目編號（由 search 或 list_entries 取得）"},
         "include_internal": {"type": "boolean", "description": "是否一併回傳內部備註。寫給客戶的訊息時必須為 false。", "default": False}},
         "required": ["id"]}},
    {"name": "list_entries", "title": "列出條目",
     "description": "列出智庫所有條目的編號與標題，可指定分類。",
     "inputSchema": {"type": "object", "properties": {"category": {"type": "string", "description": "分類名稱（可不填）",
                                                                   "enum": list(CAT_NAMES.values())}}}},
    {"name": "check_customer", "title": "查客戶是否已填資料表",
     "description": "用客戶名稱或統一編號查這個客戶是否已經填過客戶基本資料表，回傳客戶名稱、統一編號、百鮮業務窗口、填寫日期、是否已建檔。用來避免多位業務重複接觸同一客戶。",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "客戶名稱的一部分或統一編號"}},
                     "required": ["query"]}},
]
for _t in TOOLS:
    _t["annotations"] = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}


def token_hash(tok):
    return hashlib.sha256(("ih-ai:" + tok).encode()).hexdigest()


def init(app, store, now_iso, log_as, need):
    hits = {}

    def base():
        return app.config["BASE_URL"] or request.host_url.rstrip("/")

    def fill(t):
        return str(t or "").replace("{年資}", str(datetime.now().year - 1988))

    def user_by_token(tok):
        if not re.fullmatch(r"[A-Za-z0-9_-]{30,80}", tok or ""):
            return None
        h = token_hash(tok)
        for u in store.all("users"):
            if u.get("aiHash") and secrets.compare_digest(u["aiHash"], h):
                return u if (u.get("status") == "active" and u.get("ai")) else None
        return None

    def entry_text(e, internal):
        parts = ["# " + fill(e.get("title")), "分類：" + CAT_NAMES.get(e.get("cat"), e.get("cat", ""))]
        if not e.get("confirmed"):
            parts.append("狀態：待確認（內容尚未經主管確認，回覆客戶前請先確認）")
        if e.get("owner"):
            parts.append("有疑問可以問：" + e["owner"])
        if e.get("updatedAt"):
            parts.append("最後編修：" + str(e["updatedAt"])[:10])
        parts.append("")
        parts.append(fill(e.get("answer")) or "（這則條目沒有對外內容）")
        for f in (e.get("files") or []):
            if f.get("public"):
                parts.append("可傳給客戶的下載網址：%s － %s/dl/%s" % (f.get("name", ""), base(), f.get("file", "")))
        for l in (e.get("links") or []):
            parts.append("可傳給客戶的網址：%s － %s%s" % (l.get("label", ""), base(), l.get("url", "")))
        if internal and e.get("note"):
            parts += ["", INTERNAL_MARK, fill(e["note"]), "【內部資訊結束】"]
        elif e.get("note"):
            parts += ["", "（這則條目另有內部備註，未包含在此。只有同仁自己要了解內部規則時，才用 include_internal=true 讀取；不可用於給客戶的訊息。）"]
        return "\n".join(parts)

    def t_search(a):
        """多個關鍵字用「符合越多排越前」，不要求全部都有；整句找不到時改用兩個字一組去比對（中文沒有空白）。"""
        q = str(a.get("query") or "").strip().lower()[:100]
        words = [w for w in re.split(r"[\s,，、。？?！!]+", q) if w]
        entries = sorted(store.all("entries"), key=lambda x: (x.get("cat", ""), x.get("order", 0)))

        def run(ws):
            out = []
            for e in entries:
                title = fill(e.get("title", "")).lower()
                body = fill(" ".join([e.get("answer", ""), " ".join(e.get("tags") or [])])).lower()
                score = sum((3 if w in title else 0) + (1 if w in body else 0) for w in ws)
                if score or not ws:
                    out.append((score, e))
            out.sort(key=lambda x: -x[0])
            return out

        hits_ = run(words)
        if words and not hits_:
            grams = list(dict.fromkeys(w[k:k + 2] for w in words for k in range(max(1, len(w) - 1))))
            hits_ = [h for h in run(grams) if h[0] >= 2]
            words = grams
        res = []
        for score, e in hits_[:25]:
            body = fill(e.get("answer", "")).replace("\n", " ")
            pos = [body.lower().find(w) for w in words if w in body.lower()]
            i = max(0, (min(pos) if pos else 0) - 30)
            res.append({"id": e["id"], "title": fill(e.get("title")), "category": CAT_NAMES.get(e.get("cat"), ""),
                        "pending": not e.get("confirmed"), "snippet": body[i:i + 140], "url": base() + "/"})
        return {"results": res, "total": len(hits_)}

    def t_fetch(a):
        e = store.get("entries", str(a.get("id") or "").strip()[:40])
        if not e:
            raise ValueError("找不到這個條目編號，請先用 search 或 list_entries 取得編號。")
        return {"id": e["id"], "title": fill(e.get("title")), "url": base() + "/",
                "text": entry_text(e, bool(a.get("include_internal"))),
                "metadata": {"category": CAT_NAMES.get(e.get("cat"), ""), "pending": not e.get("confirmed"),
                             "internal_included": bool(a.get("include_internal") and e.get("note"))}}

    def t_list(a):
        want = str(a.get("category") or "").strip()
        rows = [{"id": e["id"], "title": fill(e.get("title")), "category": CAT_NAMES.get(e.get("cat"), ""), "pending": not e.get("confirmed")}
                for e in sorted(store.all("entries"), key=lambda x: (x.get("cat", ""), x.get("order", 0)))
                if not want or CAT_NAMES.get(e.get("cat")) == want]
        return {"entries": rows, "total": len(rows)}

    def t_customer(a):
        q = re.sub(r"\s", "", str(a.get("query") or "")).lower()[:60]
        if len(q) < 2:
            raise ValueError("請提供至少 2 個字的客戶名稱或統一編號。")
        rows = [{"name": x.get("name", ""), "taxId": x.get("taxId", ""), "sales": x.get("sales", ""),
                 "date": (x.get("at") or "")[:10], "status": "已建檔" if x.get("status") == "done" else "未建檔"}
                for x in store.all("forms")
                if q in re.sub(r"\s", "", x.get("name", "")).lower() or q == str(x.get("taxId", "")).lower()]
        return {"matches": rows[:20], "note": "只包含客戶線上填寫過資料表的客戶；查不到不代表沒有其他業務接觸過，仍請向業務助理確認。"}

    IMPL = {"search": t_search, "fetch": t_fetch, "list_entries": t_list, "check_customer": t_customer}

    def handle(msg, u):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if "id" not in msg:                       # 通知（例如 notifications/initialized）：不用回
            return None

        def ok(result):
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def err(code, text):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

        if method == "initialize":
            pv = params.get("protocolVersion")
            return ok({"protocolVersion": pv if pv in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "linco-insight-hub", "title": "百鮮智庫", "version": app.config.get("APP_VERSION", "1")},
                       "instructions": INSTRUCTIONS})
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method in ("resources/list", "prompts/list", "resources/templates/list"):
            return ok({method.split("/")[0] if method != "resources/templates/list" else "resourceTemplates": []})
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            if name not in IMPL or not isinstance(args, dict):
                return err(-32602, "沒有這個工具：%s" % name)
            try:
                data = IMPL[name](args)
                log_as(u, "AI 查詢", name, json.dumps(args, ensure_ascii=False)[:200])
                return ok({"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "isError": False})
            except ValueError as e:
                return ok({"content": [{"type": "text", "text": str(e)}], "isError": True})
        return err(-32601, "不支援的方法：%s" % method)

    @app.route("/mcp/<tok>", methods=["POST", "GET", "DELETE"])
    def mcp(tok):
        u = user_by_token(tok)
        if not u:
            return jsonify(error="這個 AI 連線網址無效或已停用，請到百鮮智庫重新產生。"), 401
        if request.method != "POST":
            return ("", 405, {"Allow": "POST"})
        now = time.time()
        h = hits.setdefault(u["id"], [])
        h[:] = [x for x in h if now - x < 3600]
        if len(h) >= 300:
            return jsonify(error="這個小時的查詢次數已達上限，請稍後再試。"), 429
        h.append(now)
        body = request.get_json(silent=True)
        if body is None:
            return jsonify(jsonrpc="2.0", id=None, error={"code": -32700, "message": "不是正確的 JSON"}), 400
        if not u.get("aiLast") or str(u.get("aiLast"))[:13] != now_iso()[:13]:    # 最後使用時間：每小時最多寫一次
            x = dict(u); x.pop("id", None); x["aiLast"] = now_iso(); store.put("users", u["id"], x)
        if isinstance(body, list):
            out = [r for r in (handle(m, u) for m in body if isinstance(m, dict)) if r is not None]
            return (jsonify(out), 200) if out else ("", 202)
        if not isinstance(body, dict):
            return jsonify(jsonrpc="2.0", id=None, error={"code": -32600, "message": "請求格式不正確"}), 400
        r = handle(body, u)
        return (jsonify(r), 200) if r is not None else ("", 202)

    # ---- 同仁自己管理連線網址（要先由管理員勾「允許 AI 連線」）
    def ai_state(u):
        return {"allowed": bool(u.get("ai")) and not u.get("sys"), "has": bool(u.get("aiHash")), "createdAt": u.get("aiAt", ""),
                "lastUsed": u.get("aiLast", "")}

    @app.get("/api/ai")
    @need("viewer")
    def ai_get(u):
        return jsonify(ai_state(u))

    @app.post("/api/ai/token")
    @need("viewer")
    def ai_new(u):
        if u.get("sys") or not u.get("ai"):
            abort(403, "您還沒有被開放 AI 連線，請向管理員申請")
        tok = secrets.token_urlsafe(32)
        x = dict(store.get("users", u["id"])); x.pop("id", None)
        x.update(aiHash=token_hash(tok), aiAt=now_iso(), aiLast="")
        store.put("users", u["id"], x)
        log_as(u, "產生 AI 連線網址", u["id"], "舊的網址同時失效")
        host = request.host                        # 連線網址跟著目前開的網站（測試網址產生的就連測試版，方便上線前試）
        here = ("http://" if host.startswith(("localhost", "127.0.0.1")) else "https://") + host
        return jsonify(url="%s/mcp/%s" % (here, tok), **ai_state(store.get("users", u["id"])))

    @app.delete("/api/ai/token")
    @need("viewer")
    def ai_del(u):
        if u.get("sys"):
            abort(400, "系統帳號沒有 AI 連線")
        x = dict(store.get("users", u["id"])); x.pop("id", None)
        for k in ("aiHash", "aiAt", "aiLast"):
            x.pop(k, None)
        store.put("users", u["id"], x)
        log_as(u, "停用 AI 連線網址", u["id"])
        return jsonify(ai_state(store.get("users", u["id"])))
