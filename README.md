# AIOps 值班降噪儀表板

協助值班人員區分「計畫內異動（Change）造成的告警」與「真正需要處置的異常」，減少無效告警。

- **事件偵測**：預設監控 CPU、記憶體與主機離線（重開機、網路中斷、超時未回報）；磁碟、程序、服務崩潰等進階偵測可依群組開啟。
- **燈號分類**：依已註冊 Change 的預期影響，把每個異常標成 🔴 需處理、🟠 需確認（疑似未登記的維護）、🔵 可不理（計畫內維護，自動排除），並附一行說明。
- **跨層關聯**：同一主機同時出現底層（iLO）與應用層（ELK）異常時特別標註。

資料全部存於記憶體，不需要資料庫。

## 架構

| 服務 | 檔案 | Port | 說明 |
|---|---|---|---|
| 後端 API | `backend.py` | 8000 | 接收主機數據、偵測事件、三態歸因、Change 與控制指令 |
| 值班儀表板 | `dashboard.py` + `app_pages/` | 8501 | 值班總覽（燈號異常清單、主機健康、主機詳細狀態）、監控門檻設定、主機清單管理（Excel 匯入） |

**如何把你的監控數據送進來：請見 [docs/API.md](docs/API.md)。**

要監控的主機清單可用 Excel 批次匯入，範本：[templates/server_list_template.xlsx](templates/server_list_template.xlsx)，填寫參考：[templates/server_list_example.xlsx](templates/server_list_example.xlsx)（儀表板「主機清單管理」頁也能下載）。監控門檻設定頁依清單中的群組列出規則。

## 安裝與啟動

```bash
python -m venv aiops_env
source aiops_env/bin/activate
pip install -r requirements.txt
```

開 2 個終端機分頁：

```bash
# 終端機 1：後端
source aiops_env/bin/activate
python -m uvicorn backend:app --port 8000
```
```bash
# 終端機 2：值班儀表板
source aiops_env/bin/activate
python -m streamlit run dashboard.py
```

- 儀表板：http://localhost:8501
- API 互動文件：http://127.0.0.1:8000/docs

後端啟動後要有資料來源依 [docs/API.md](docs/API.md) 回報數據，儀表板才會出現主機。
計畫內異動（Change）目前透過 API 註冊（見 [docs/API.md](docs/API.md) 第 4 節）。

## 檔案結構

```
├── backend.py              # 後端 API
├── dashboard.py            # 儀表板入口（頁面導覽）
├── app_pages/
│   ├── oncall.py           # 值班總覽
│   ├── monitor_rules.py    # 監控門檻設定
│   ├── inventory.py        # 主機清單管理（Excel 匯入）
│   ├── inventory_io.py     # Excel 範本產生與格式檢查
│   └── common.py           # 共用設定與 API 呼叫
├── docs/API.md             # 數據介接 API 說明
├── templates/
│   ├── server_list_template.xlsx  # 主機清單 Excel 範本（空白）
│   └── server_list_example.xlsx   # 範例檔（9 台示範主機，可直接匯入）
├── requirements.txt
└── .streamlit/config.toml  # 主題與選單設定
```

時間基準統一為台北時間（`Asia/Taipei`）。
