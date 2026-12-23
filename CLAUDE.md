# 百鮮智庫（Insight-Hub）— 給 Claude 的維護規則

## 這是什麼
給業務助理與新進業務查詢的內部知識庫：公司背景、服務項目、客戶需求應對、常見問題、系統與表單、新人須知。
2026-12 先在 claude.ai artifact 做到測試版 v0.11，之後搬到公司雲端（本 repo），版本從 v1.0 起算。

## 架構
- `app.py` Flask（`create_app()`）；`templates/index.html` 單檔前端（原生 JS、沒有任何 CDN 或外連）；`templates/page.html` 登入／綁定／訊息頁
- `store.py` 資料層：MemoryStore（本機、測試）／FirestoreStore（正式，集合 `ih_entries`、`ih_users`、`ih_logs`，15 秒讀取快取，Cloud Run max-instances=1）
- `seed/entries.json`：資料庫是空的時候才會匯入的初始條目。**正式資料以 Firestore 為準**，上線後改條目內容是在系統裡改，不是改這個檔
- `files/`：流程圖與表單附件，經 `/files/<檔名>` 登入後讀取；條目用 `img`／`imgw`／`file`／`fileName` 欄位指向它們（編輯條目時這四欄會保留）
- 登入：LINE Login 網頁授權（channel 2010620345「百鮮流程系統」）＋工號與姓名綁定；另有系統帳號 `Admin`（密碼在 Secret Manager 的 `ih-sys-password`，**絕不寫進 repo 或對話**）
- 機密只放 Secret Manager：`ih-secret-key`、`ih-line-channel-secret`、`ih-sys-password`
- 角色：viewer 檢視者／editor 編輯者／admin 管理員（`need()` 裝飾器在後端擋，前端只是隱藏按鈕）；系統帳號（`u["sys"]`）＝最高管理員
- 待確認（`confirmed=false`）的條目所有人都看得到、卡片有「待確認」標記；左側「只看待確認」篩選只給管理員（Angie 2026-12-22）
- 同仁建議（`ih_sugs`）：任何登入的人可對條目提建議，管理員在「管理→同仁建議」看、編修條目、標為已處理（可留回覆），提出人在條目上看得到處理結果；紅點＝待處理件數
- 個人備註（`ih_notes`，文件 ID＝工號__條目編號）：只有本人看得到；一般管理員**不可**看（`/api/admin/notes` 只給系統帳號，且每次查看都寫操作記錄）；操作記錄只記「寫／刪個人備註」，不記內容
- 條目 s13「百鮮自有品牌／常規庫存品」的品項、規格、牌價、搭贈以 Angie 提供的「20260310 產品價格表」為準，不要用 NetSuite 品名改寫
- 所有寫入 API 都要帶 `X-Requested-With: insight-hub`（前端一律走 `api()`），並呼叫 `log()` 留操作記錄

## 條目內容的顯示規則（前端 `renderAns`）
- `{年資}` → 當年年份減 1988
- `【標題】` 獨立一行 → 粗體段落標題
- `・類別：內容`（類別 5 個字以內）→ 類別變色塊
- 連續以 `|` 開頭的行 → 表格（第一列是表頭，可點欄位排序、表頭凍結）；第一欄表頭是「分類／類別／品類」時，該欄依值上色
- 網址自動變成連結（http 會改走 https）

## Angie 的規則
- 新功能先到測試網址，她說「上線」才切正式版；每次改版都要告訴她版本號（正式版／測試版），並更新 `DEPLOY.md` 最上面的版本資訊
- 部署步驟只寫在 `DEPLOY.md`，不要在對話裡重貼
- 條目裡她親口定的規則（打樣費、MOQ、付款條件、簽核流程、可公開客戶等）不可自行改寫；我自己補的句子要告訴她
- 客戶名單只有她確認過的才能寫進條目；其他客戶不留文字
- Claude 連不到 Cloud Run 網址，但可用 `gh run list -R LINCO-service/Insight-Hub` 看 Actions 結果；上線用 `gh api repos/LINCO-service/Insight-Hub/actions/workflows/deploy.yml/dispatches -X POST -f ref=main -f 'inputs[target]=prod'`（她說「上線」才可執行）。Actions 成功不等於畫面正常，實際登入要請她確認

## 改版流程
1. 改完更新 `app.py` 的 `VERSION` 與下方版本紀錄
2. `python -m pytest -q tests` 必須全過（含前端 JS 語法檢查）
3. push 到 main → 自動部署到測試網址
4. 她說上線 → Actions 手動執行，target 選 prod

## 版本紀錄
- v1.0（2026-12-22）搬到公司雲端的第一版：58 筆條目、兩張流程圖、兩份表單；LINE 登入＋工號綁定、系統帳號、三級角色、人員管理（新增、匯入、角色、停用、解除綁定）、操作記錄；條目表格與分類色塊
- v1.1（2026-12-22）「只看待確認」只給管理員；每個條目可提供建議（管理員在同仁建議頁處理）與寫個人備註（只有本人與最高管理員看得到）；條目裡的表格改為用滿寬度；常規庫存品改依 20260310 產品價格表
- v1.1.1（2026-12-22）條目表格欄寬：規格、牌價加寬不換行，備註縮小（依表頭文字判斷，`colWidths()`）
- v1.2（2026-12-22）每個條目顯示最後編修日期與編修人，並保留每次編修的日期記錄（條目的 `edits`，最多 50 筆；`createdAt`／`createdBy`）
- 2026-12-22 Angie 說「上線」：v1.2 成為第一個正式版
- v1.3（2026-12-23）打樣流程的流程圖只顯示預覽，點一下展開全版圖（`PREVIEW_IMGS`；其他流程圖維持原樣，她說要才加）
- v1.4（2026-12-23）條目可掛多個附件（`files:[{file,name}]`，沒有時退回單一 `file`／`fileName`；編輯條目時保留）；NDA 範本拆成 `nda-template-zh.docx`、`nda-template-en.docx`（由原本中英對照的檔拆開，內容未改），`migrate()` 啟動時替 d01 補上並改兩句說明。舊的 `nda-template.docx` 要留著：正式版 v1.2 還在用單一 `file`
