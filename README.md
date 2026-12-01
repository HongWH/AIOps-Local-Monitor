# AIOps 值班降噪儀表板

協助值班人員區分「計畫內異動（Change）造成的告警」與「真正需要處置的異常」，減少無效告警。

- **事件偵測**：依群組門檻偵測 CPU、記憶體、磁碟、網路、程序暴走、記憶體緩升、服務崩潰、重開機等事件，並標記來源層（iLO／Zabbix／ELK）。
- **三態歸因**：依已註冊 Change 的預期影響邊界，把每個事件判定為計畫內異動、疑似未登記維護或非預期異常，並附一行證據。
- **跨層關聯**：同一主機同時出現底層（iLO）與應用層（ELK）異常時特別標註。
- **值班處置**：在儀表板直接對異常主機下達隔離／重啟，指令經由 Agent 回報通道送達。

資料全部存於記憶體，不需要資料庫。

## 架構

| 服務 | 檔案 | Port | 說明 |
|---|---|---|---|
| 後端 API | `backend.py` | 8000 | 接收主機數據、偵測事件、三態歸因、Change 與控制指令 |
| 值班儀表板 | `dashboard.py` + `app_pages/` | 8501 | 值班總覽（異常分群、主機健康、主機詳細與處置）、監控門檻設定 |

**如何把你的監控數據送進來：請見 [docs/API.md](docs/API.md)。**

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
│   └── common.py           # 共用設定與 API 呼叫
├── docs/API.md             # 數據介接 API 說明
├── requirements.txt
└── .streamlit/config.toml  # 主題與選單設定
```

時間基準統一為台北時間（`Asia/Taipei`）。
