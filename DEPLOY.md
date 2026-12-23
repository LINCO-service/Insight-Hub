# 百鮮智庫（Insight-Hub）｜部署說明（固定放這裡，不用回對話找）

- **正式版：v1.7**（2026/12/23 上線）— 正式網址：https://linco-insight-hub-6cjnstq6va-de.a.run.app
- **測試版：v1.11**（2026/12/23，v1.8 客戶資料表下載 PDF、v1.9 所有同仁可查已填表客戶的名稱與統編、v1.10 AI 連線、v1.11 AI 連線說明條目）— 測試網址：https://test---linco-insight-hub-6cjnstq6va-de.a.run.app
- 可以退回的舊版：v1.2（commit a624b02；退回後 DM 公開下載與客戶資料表線上填寫的網址會失效）

**測試版和正式版的關係**
- Claude 每次改版推上 GitHub，只會更新「測試網址」，正式網址不動。Angie 說「上線」後，才把那一版切到正式網址。
- 兩個網址**共用同一份資料**（條目、人員名單、操作記錄），只有程式版本不同。在測試網址改了條目，正式網址也會看到。
- 測試網址是同一個 Cloud Run 服務多出來的一個入口，沒有額外月費。
- 上線的做法：GitHub → Actions → Deploy to Cloud Run → Run workflow → target 選 `prod`（ref 留空＝最新版；填舊版的完整 commit 編號＝退回舊版）。
- 第一次部署時，因為 Cloud Run 規定新服務一定要先有一個接流量的版本，正式網址會先出現 v1.0。這時還沒有人知道正式網址，仍以 Angie 說「上線」為準。

基本資料
- Google Cloud 專案：`my-project-115jul`（與 andon、weiya 同一個）
- Cloud Run 服務名稱：`linco-insight-hub`（asia-east1；沒人使用時不計費，最多開 1 台）
- GitHub repo：`LINCO-service/Insight-Hub`
- 資料庫：Firestore，集合名稱都以 `ih_` 開頭（`ih_entries`、`ih_users`、`ih_logs`），不會碰到其他系統的資料
- LINE：沿用 LINE Login channel「百鮮流程系統」（Channel ID 2010620345）

## 一、平常怎麼更新
Claude 把程式推到 GitHub 的 main → GitHub Actions 先跑自動測試 → 通過才部署到測試網址。
妳只要到 repo 的 **Actions** 頁看是不是綠色勾勾。Claude 看不到 Actions 的結果，需要妳回報。

## 二、第一次要做的設定（只做一次，依序做）

### A. Cloud Shell（開啟 https://shell.cloud.google.com ，用 service@linco-food.com 登入，一段一段貼）

**A-1 允許 Insight-Hub 這個 repo 免金鑰部署**

先看目前允許哪些 repo（只是查看，不會改東西）：
```
gcloud iam workload-identity-pools providers describe github-provider --location=global --workload-identity-pool=github-pool --project=my-project-115jul --format="value(attributeCondition)"
```
輸出應該會列出 sampletrack、andon、weiya。確認後，貼下面這行把 Insight-Hub 加進去（保留原本三個）：
```
gcloud iam workload-identity-pools providers update-oidc github-provider --location=global --workload-identity-pool=github-pool --project=my-project-115jul --attribute-condition="assertion.repository in ['LINCO-service/sampletrack','LINCO-service/andon','LINCO-service/weiya','LINCO-service/Insight-Hub']"
```
> 如果第一行查到的 repo 不是剛好這三個，請先把輸出貼給 Claude，不要直接執行第二行，否則會把其他 repo 的部署權限拿掉。
> repo 名稱的大小寫要和 GitHub 上顯示的完全一樣（Insight-Hub）。

再讓部署帳戶接受來自 Insight-Hub 的請求：
```
gcloud iam service-accounts add-iam-policy-binding github-deployer@my-project-115jul.iam.gserviceaccount.com --project=my-project-115jul --role=roles/iam.workloadIdentityUser --member="principalSet://iam.googleapis.com/projects/335998383755/locations/global/workloadIdentityPools/github-pool/attribute.repository/LINCO-service/Insight-Hub"
```

**A-2 建立這個系統專用的執行帳戶**（系統用它的身分讀寫資料，不需要金鑰檔）
```
gcloud iam service-accounts create insight-hub-run --display-name="Insight-Hub runtime" --project=my-project-115jul
gcloud iam service-accounts add-iam-policy-binding insight-hub-run@my-project-115jul.iam.gserviceaccount.com --project=my-project-115jul --role=roles/iam.serviceAccountUser --member="serviceAccount:github-deployer@my-project-115jul.iam.gserviceaccount.com"
```

**A-3 授權執行帳戶讀寫資料庫**（Firestore 已經在尾牙系統時建好，不用再建）
```
gcloud projects add-iam-policy-binding my-project-115jul --role=roles/datastore.user --member="serviceAccount:insight-hub-run@my-project-115jul.iam.gserviceaccount.com" --condition=None
```

**A-4 三個密鑰（存進 Secret Manager，不會出現在程式或對話裡）**

第一個是系統自己用的隨機字串，直接貼：
```
openssl rand -hex 32 | tr -d '\n' | gcloud secrets create ih-secret-key --data-file=- --project=my-project-115jul
```
下面兩個，請把「」裡的字換成實際內容再貼（引號保留）：
```
printf '%s' '「LINE 的 Channel secret」' | gcloud secrets create ih-line-channel-secret --data-file=- --project=my-project-115jul
printf '%s' '「系統帳號 Admin 的密碼」' | gcloud secrets create ih-sys-password --data-file=- --project=my-project-115jul
```
- Channel secret 在 LINE Developers Console → 「百鮮流程系統」這個 LINE Login channel → Basic settings 頁。
- 系統帳號的帳號是 `Admin`。這個帳號可以從網際網路上任何地方登入、權限最高，**密碼請用 12 個字以上、不容易猜的**；
  太短或常見的密碼很容易被猜中。連續輸入錯誤 5 次會鎖 15 分鐘，每次登入與失敗都會留操作記錄。

最後授權執行帳戶讀這三個密鑰：
```
for s in ih-secret-key ih-line-channel-secret ih-sys-password; do gcloud secrets add-iam-policy-binding $s --project=my-project-115jul --role=roles/secretmanager.secretAccessor --member="serviceAccount:insight-hub-run@my-project-115jul.iam.gserviceaccount.com"; done
```
> 之後要改系統帳號密碼：`printf '%s' '新密碼' | gcloud secrets versions add ih-sys-password --data-file=- --project=my-project-115jul`，再請 Claude 重新部署一次。改完後，用舊密碼登入中的畫面會自動被登出。

### B. LINE Developers Console
「百鮮流程系統」LINE Login channel → **LINE Login** 頁：
1. 確認 **Web app** 是開啟的。
2. **Callback URL** 加上這兩行（原本有的保留，一行一個）：
   ```
   https://linco-insight-hub-6cjnstq6va-de.a.run.app/auth/line/callback
   https://test---linco-insight-hub-6cjnstq6va-de.a.run.app/auth/line/callback
   ```

### C. 讓 Claude 重新部署
A、B 做完後跟 Claude 說一聲，Claude 會再推一次。到 repo 的 Actions 頁看到綠色勾勾，就可以開測試網址。
> 如果 Actions 的「Health check」印出的 `service url` 和上面寫的正式網址不一樣，請把那一行貼給 Claude，網址要跟著改。

## 三、第一次使用
1. 開測試網址 → 登入頁下方「系統帳號登入（管理者）」→ 帳號 `Admin`、密碼是 A-4 設的那一個。
2. 右上角「人員管理」→「匯入名單」：從 Excel 貼上 工號、姓名、部門、角色。
3. 同事開網址 → 用 LINE 登入 → 輸入自己的工號與姓名（要和名單相同）→ 綁定完成。
4. 名單裡預設已有 A021 林奕君（管理員），妳也可以用 LINE 登入後以 A021 綁定，之後就不必用系統帳號。

## 四、角色
| 角色 | 查詢、複製、下載附件 | 提供建議、寫自己的備註 | 新增、修改條目 | 刪除條目、只看待確認 | 人員管理、同仁建議、操作記錄 | 查看全部備註 |
|---|---|---|---|---|---|---|
| 檢視者 | 可以 | 可以 | 不行 | 不行 | 不行 | 不行 |
| 編輯者 | 可以 | 可以 | 可以 | 不行 | 不行 | 不行 |
| 管理員 | 可以 | 可以 | 可以 | 可以 | 可以 | 不行 |
| 最高管理員（系統帳號 Admin） | 可以 | 可以 | 可以 | 可以 | 可以 | 可以 |

- 待確認的條目所有人都看得到，只有「只看待確認」這個篩選是管理員專用。
- 個人備註只有本人看得到；只有用系統帳號登入的最高管理員能查看全部備註，每次查看都留操作記錄。

- 把人員狀態改成「停用」，那個人下一次操作就會被登出。
- 同事換手機或換 LINE 帳號：在人員名單按「解除綁定」，請他重新登入綁定。

## 五、附件與流程圖
流程圖（svg）與表單（docx）放在 repo 的 `files/` 資料夾，只有登入的人能開。要換檔或新增附件，把檔案給 Claude，由 Claude 放進去後部署。

## 六、不用登入就能開的網址（上線後才會在正式網址生效）
- DM／型錄：`正式網址/dl/檔名.pdf`，只有 `app.py` 的 `PUBLIC_FILES` 列出的檔案是公開的，檔案放在 `files/public/`。要新增或更換 DM，把檔案給 Claude。
- 客戶基本資料表線上填寫：`正式網址/form/customer`。客戶送出的資料存在資料庫，登入後在右上角「客戶資料表」查看（編輯者以上），檢視者看不到。
- 其他頁面與附件（NDA、流程圖等）仍然要登入才能看。
- AI 連線：`正式網址/mcp/個人金鑰`。金鑰由同仁在智庫右上角「AI 連線」自己產生（要先在人員名單勾「AI 連線」），網址就是通行證，沒有金鑰或金鑰失效一律拒絕。AI 只能讀條目，並可查客戶名稱與統編。
