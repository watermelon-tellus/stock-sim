# 股票・ETF 模擬器

台股／ETF 持倉與模型名單的紙上模擬器，單一 HTML 檔，資料只存在瀏覽器（localStorage）。

- 實際持股：記錄買進、賣出（FIFO），顯示扣手續費與證交稅後的未實現／已實現損益，自動計入配息。
- 模型月度名單：每月匯入新進／續抱名單，等權記帳，與 0050（含息）比較。
- 停利／停損通知、PWA 可安裝與離線開啟、明暗主題。

## 行情來源
- 即時報價：Cloudflare Worker（`worker/`，部署說明見 `worker/README.md`）。
- 「行情」頁：K 線的近五年日資料由瀏覽器直接向 FinMind 查詢；近日行情優先用本機代理，連不到時也改用 FinMind（只送出股票代號）。
- 收盤價與配息：證交所會擋雲端 IP，請在電腦執行本機代理後以 `http://127.0.0.1:8765/` 開啟：

```
python stock-proxy.py
```

資料來自證交所與櫃買中心公開資訊，僅供個人參考，不構成投資建議。

字型 Chivo Mono 以 SIL Open Font License 1.1 授權（`assets/fonts/OFL.txt`）。
