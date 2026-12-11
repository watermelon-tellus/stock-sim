# 行情代理：部署到 Cloudflare Workers

`worker.js` 和本機的 `stock-proxy.py` 提供相同的 `/api/*`，讓放在 GitHub Pages 的網頁在電腦關機時也能取得報價、收盤價與配息。

## 1. 產生存取金鑰
在 PowerShell 執行，複製輸出的那串字（之後要貼兩個地方）：

```powershell
-join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
```

## 2. 建立 Worker（在瀏覽器操作，不需安裝任何東西）
1. 登入 <https://dash.cloudflare.com/> → 左側 **Workers & Pages** → **Create** → **Create Worker**（Hello World 範本）。
2. 名稱填 `stock-proxy`，按 **Deploy**。
3. 按 **Edit code**，把編輯器內容全部刪掉，貼上 `worker.js` 全文，按 **Deploy**。
4. 回到該 Worker → **Settings** → **Variables and Secrets** → **Add**：
   - `ACCESS_KEY`，類型 **Secret**，值＝第 1 步的金鑰
   - `ALLOWED_ORIGINS`，類型 **Text**，值＝`http://127.0.0.1:8765`（之後有 GitHub Pages 網址再加上，用逗號分隔，例如 `http://127.0.0.1:8765,https://帳號.github.io`）
5. 記下 Worker 網址：`https://stock-proxy.<你的子網域>.workers.dev`

## 3. 驗證
- 瀏覽器開 `https://stock-proxy.<子網域>.workers.dev/api/health` → 應看到 `{"ok":true,"keyRequired":true}`
- 網頁 → 設定 → **行情代理**：填 Worker 網址與金鑰 → **測試連線**，看到「成功：0050 …」即可。

## 已知限制（免費方案）
- 每天 10 萬次請求；每次請求最多 50 個子請求 → 配息一次最多查 20 個月（網頁會自動分段）。
- 每次請求 CPU 10 ms：全市場收盤價（月度名單用）解析較重，若出現 `Error 1102` 或 503，改由 GitHub Actions 每日產生收盤價檔案。
- 證交所可能限制雲端 IP：若測試連線出現「交易所回應不是 JSON」或 HTTP 403，代表被擋，請告訴 Claude 改用備案。
