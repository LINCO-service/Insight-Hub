"""資料層。

- MemoryStore：本機示範與自動測試用，資料只在記憶體。
- FirestoreStore：正式環境（Google Firestore）。所有集合名稱都以 ih_ 開頭，
  不會碰到同一個 GCP 專案裡其他系統（weiya_ 等）的資料。

三種資料：
- entries：智庫條目，文件 ID＝條目編號
- users：人員名單，文件 ID＝工號（大寫）
- notes：個人備註，文件 ID＝工號__條目編號（只有本人與系統帳號看得到）
- sugs：同仁對條目的建議／說明，給管理員參考後編修條目
- forms：客戶線上填寫的「客戶基本資料表」
- logs：操作記錄
"""
import copy
import threading
import time


class MemoryStore:
    backend = "memory"

    def __init__(self):
        self._lock = threading.Lock()
        self._d = {"entries": {}, "users": {}, "notes": {}, "sugs": {}, "forms": {}, "logs": []}

    # ---- 通用 ----
    def all(self, kind):
        with self._lock:
            return [dict(copy.deepcopy(v), id=k) for k, v in self._d[kind].items()]

    def get(self, kind, key):
        with self._lock:
            v = self._d[kind].get(key)
            return dict(copy.deepcopy(v), id=key) if v is not None else None

    def put(self, kind, key, data):
        data = {k: v for k, v in data.items() if k != "id"}
        with self._lock:
            self._d[kind][key] = copy.deepcopy(data)

    def delete(self, kind, key):
        with self._lock:
            self._d[kind].pop(key, None)

    def count(self, kind):
        with self._lock:
            return len(self._d[kind])

    # ---- 操作記錄 ----
    def add_log(self, row):
        with self._lock:
            self._d["logs"].append(dict(row))

    def logs(self, limit=500):
        with self._lock:
            return list(reversed(self._d["logs"][-limit:]))


class FirestoreStore:
    backend = "firestore"
    PREFIX = "ih_"
    TTL = 15  # 秒：條目與人員的讀取快取，只影響「直接在資料庫手動改資料」多久後生效

    def __init__(self):
        from google.cloud import firestore
        self._fs = firestore
        self.db = firestore.Client()
        self._lock = threading.Lock()
        self._cache = {}

    def _col(self, kind):
        return self.db.collection(self.PREFIX + kind)

    def _load(self, kind):
        with self._lock:
            hit = self._cache.get(kind)
            if hit and time.time() - hit[0] < self.TTL:
                return hit[1]
        rows = {d.id: d.to_dict() or {} for d in self._col(kind).stream()}
        with self._lock:
            self._cache[kind] = (time.time(), rows)
        return rows

    def _touch(self, kind, key, data):
        with self._lock:
            hit = self._cache.get(kind)
            if hit:
                if data is None:
                    hit[1].pop(key, None)
                else:
                    hit[1][key] = data

    def all(self, kind):
        return [dict(copy.deepcopy(v), id=k) for k, v in self._load(kind).items()]

    def get(self, kind, key):
        v = self._load(kind).get(key)
        return dict(copy.deepcopy(v), id=key) if v is not None else None

    def put(self, kind, key, data):
        data = {k: v for k, v in data.items() if k != "id"}
        self._col(kind).document(key).set(data)
        self._touch(kind, key, copy.deepcopy(data))

    def delete(self, kind, key):
        self._col(kind).document(key).delete()
        self._touch(kind, key, None)

    def count(self, kind):
        return len(self._load(kind))

    def add_log(self, row):
        self._col("logs").add(dict(row))

    def logs(self, limit=500):
        q = self._col("logs").order_by("at", direction=self._fs.Query.DESCENDING).limit(limit)
        return [d.to_dict() for d in q.stream()]


def make_store(backend):
    return FirestoreStore() if backend == "firestore" else MemoryStore()
