# 後端 API 說明：如何把監控數據送進儀表板

儀表板（`dashboard.py`）的資料全部來自後端 `backend.py`。
只要你的資料來源（VM 上的 Agent、Zabbix 轉接腳本、排程程式等）依本文件格式定期呼叫 `POST /api/metrics`，
儀表板就會出現主機、偵測事件並做降噪歸因。

- 預設位址：`http://127.0.0.1:8000`（互動式文件：`http://127.0.0.1:8000/docs`）
- 資料只存在記憶體：後端重啟後，主機資料、事件與 Change 都會清空（監控門檻會回到預設值）
- 時間基準：台北時間（`Asia/Taipei`）。未帶時區的時間一律視為台北時間

---

## 1. 整體流程

```
資料來源（Agent）──POST /api/metrics（每 3 秒）──▶ backend.py ──GET──▶ dashboard.py（值班總覽）
        ▲                                             │  ▲
        └──── Response 夾帶控制指令（隔離／重啟）◀────┘  └── POST /api/changes ◀── ITSM／變更管理系統
```

1. Agent 每個週期回報一次主機的最新狀態（建議 3 秒，與儀表板刷新頻率一致）。
2. 後端比對最新兩筆回報與群組門檻，偵測事件；再依「目前生效中的 Change」判定事件是計畫內異動還是真正異常。
3. 透過 `POST /api/control` 下達「隔離」或「重啟」時，指令會排進佇列，在該主機**下一次回報的 Response** 中送回 Agent（儀表板的操作介面之後加入）。

---

## 2. 回報主機數據（必要）

### `POST /api/metrics`：單台回報

```json
{
  "host": "PROD01",
  "cpu": 35.2,
  "memory": 61.0,
  "disk": 48.5,
  "connections": 820,
  "processes": [
    {"pid": 1234, "name": "java", "cpu": 12.5, "memory": 20.1},
    {"pid": 2201, "name": "nginx", "cpu": 3.0, "memory": 1.2}
  ],
  "log": "[INFO] System operating normally.",
  "timestamp": "2026-12-01T14:30:00+08:00",
  "status": "running"
}
```

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `host` | string | ✔ | 主機名稱，不分大小寫，後端一律轉為大寫（`prod01` 與 `PROD01` 視為同一台）。**開頭的英文字母即為群組**：`PROD01` → `PROD`、`DB03` → `DB`。監控門檻依群組套用 |
| `cpu` / `memory` | number | ✔ | 使用率（%） |
| `disk` | number | | 磁碟使用率（%），預設 0 |
| `connections` | int | | 目前網路連線數。**回報 0 會被判定為主機離線（網路中斷）**；沒有此數據就不要帶這個欄位 |
| `processes` | array | | 主要程序清單（`pid`、`name`、`cpu`%、`memory`%）。進階偵測（程序暴走、程序重啟、服務崩潰）使用 |
| `log` | string | ✔ | 本週期最具代表性的一行 Log，用於網路中斷與維護特徵判斷 |
| `timestamp` | string | ✔ | ISO 8601 字串，僅供顯示；事件時間以後端收到的時間為準 |
| `status` | string | | `running`（預設）／`rebooting`（重開機中）／`isolated`（已隔離） |

**Response**

```json
{"ok": true, "commands": ["isolate"]}
```

`commands` 是值班人員下達、待該主機執行的指令（取出後即從佇列移除），沒有指令時為空陣列：

| 指令 | Agent 應執行的動作 | 之後回報的 `status` |
|---|---|---|
| `reboot` | 重新開機 | 重開期間回報 `rebooting`，完成後回 `running` |
| `isolate` | 切斷對外服務（例如從 Load Balancer 摘除） | `isolated`（隔離期間事件會凍結，不新增也不解除） |
| `unisolate` | 恢復對外服務 | `running` |

### `POST /api/metrics/batch`：多台一次回報

Body 是上述物件的陣列，適合由一支轉接程式代表多台主機回報。Response 只列出有指令的主機：

```json
{"ok": true, "commands": {"PROD01": ["reboot"]}}
```

### 最小範例（Python）

```python
import time
from datetime import datetime
import requests

while True:
    r = requests.post("http://127.0.0.1:8000/api/metrics", json={
        "host": "PROD01", "cpu": 35.2, "memory": 61.0, "disk": 48.5, "connections": 820,
        "processes": [], "log": "[INFO] ok", "timestamp": datetime.now().astimezone().isoformat(),
    }, timeout=3)
    for cmd in r.json()["commands"]:
        print("收到指令：", cmd)  # 在這裡實作 reboot / isolate / unisolate
    time.sleep(3)
```

```bash
# curl 快速測試
curl -X POST http://127.0.0.1:8000/api/metrics -H 'Content-Type: application/json' \
  -d '{"host":"PROD01","cpu":95,"memory":60,"disk":40,"connections":500,"log":"[INFO] ok","timestamp":"2026-12-01T14:30:00+08:00"}'
```

---

## 3. 後端會偵測哪些事件

偵測項目依群組設定（儀表板「監控門檻設定」頁，或 `POST /api/config`），分成預設與進階兩類。

### 預設項目（預設啟用）

| 事件類型 | 中文名稱 | 來源層 | 判定方式 |
|---|---|---|---|
| `cpu_high` | CPU 飆高 | Zabbix | `cpu` > 門檻（預設 80%） |
| `memory_high` | 記憶體飆高 | Zabbix | `memory` > 門檻（預設 80%） |
| `host_reboot` | 主機重開機 | iLO | 主機離線：回報 `status` 為 `rebooting` |
| `network_down` | 網路中斷 | iLO | 主機離線：`connections` 為 0，或 Log 含 `link down`、`network unreachable` |
| `no_report` | 失聯（未收到回報） | iLO | 主機離線：超過 N 秒沒有收到回報（預設 15 秒）。收到下一筆回報後自動解除 |

後三種同屬「主機離線」項目，一起開關。主機失聯時，`GET /api/metrics` 中該主機的 `status` 會顯示為 `offline`。

### 進階項目（預設關閉）

| 事件類型 | 中文名稱 | 來源層 | 判定方式 |
|---|---|---|---|
| `disk_high` | 磁碟使用率過高 | Zabbix | `disk` > 門檻（預設 85%） |
| `memory_leak` | 記憶體持續緩升 | Zabbix | 連續 5 筆遞增且累計上升 ≥ 門檻（預設 8%） |
| `process_hog` | 程序暴走 | Zabbix | 單一程序 CPU > 50% 或 MEM > 40%（維護程序除外） |
| `process_restart` | 程序重啟／重載 | ELK | 同名程序 PID 與前一筆不同 |
| `service_crash` | 服務崩潰 | ELK | 程序消失，或 Log 含 `FATAL`、`crash`、`segfault`、`core dumped`、`OutOfMemory` |
| `maintenance_log` | 維護行為 Log | ELK | Log 或高負載程序符合維護特徵：`apt-get`、`yum`、`unattended-upgrade`、`WindowsUpdate`、`TiWorker.exe`、`package-update`、`Scheduled Reboot`、`systemctl reload`、`Deploy:` |

### 用 API 設定群組規則

`POST /api/config` 只覆寫有傳入的群組，未傳入的欄位套用預設值：

```json
{
  "rules": {
    "PROD": {
      "cpu": {"enabled": true, "threshold": 75},
      "memory": {"enabled": true, "threshold": 80},
      "offline": {"enabled": true, "timeout": 15},
      "disk": {"enabled": true, "threshold": 90}
    }
  }
}
```

- 進階項目的欄位：`disk`（`threshold`）、`memory_leak`（`rise`）、`process`（`cpu`、`memory`）、`service`、`maintenance`，各自以 `enabled` 開關。

每個事件會被歸到三種原因之一（`likely_cause`），並附一行中文證據（`evidence`）：

| `likely_cause` | 意義 | 儀表板燈號 |
|---|---|---|
| `unexpected_anomaly` | 沒有 Change，或超出／違反 Change 聲明 | 需處理（紅） |
| `suspected_unregistered` | 沒有 Change，但行為符合標準維護特徵 | 需確認（橘） |
| `planned_change` | 落在已註冊 Change 的預期影響範圍內 | 可不理（藍）（自動排除） |

同一台主機同時有未排除的 iLO 層與 ELK 層事件時，證據會附註「跨層關聯」。

---

## 4. 註冊 Change（讓計畫內異動自動降噪）

由 ITSM／變更管理系統在異動前呼叫，宣告這次異動的時間窗與預期影響範圍。

### `POST /api/changes`

```json
{
  "hosts": ["PROD01", "PROD02"],
  "change_type": "os_update",
  "reboot_required": true,
  "network_impact": false,
  "start_at": "2026-12-01T22:00:00+08:00",
  "end_at": "2026-12-01T23:00:00+08:00",
  "note": "每月例行更新"
}
```

| `change_type` | 名稱 | 預期影響範圍（時間窗內視為計畫內） |
|---|---|---|
| `process_upgrade` | 程序升級 | 程序重啟、CPU 飆高、記憶體飆高、維護 Log |
| `os_update` | OS 更新 | 程序重啟、CPU 飆高、磁碟過高、維護 Log |
| `db_maintenance` | DB 維護 | 程序重啟、CPU 飆高、記憶體飆高、磁碟過高、維護 Log |
| `app_deploy` | App 部署 | 程序重啟、CPU 飆高、記憶體飆高、維護 Log |

- `reboot_required: true` 會把「主機重開機」與「失聯」加入影響範圍；`network_impact: true` 會加入「網路中斷」與「失聯」。
- 時間窗內超出範圍的事件（例如服務崩潰，或聲明不重開機卻重開機）會被判定為 `unexpected_anomaly`。
- 回傳的物件含 `id`（`CHG-001`）、`allowed_kinds` 與 `state`（`scheduled`／`active`／`expired`）。

其他 Change API：`GET /api/changes`（清單，新到舊）、`DELETE /api/changes/{id}`（結案並移除）。

---

## 5. 匯入主機清單（Excel）

在儀表板「主機清單管理」頁下載範本（也可直接使用 repo 內的 `templates/server_list_template.xlsx`），填寫後上傳。
填寫方式可參考範例檔 `templates/server_list_example.xlsx`（9 台示範主機，可直接匯入試用）。
匯入後，「監控門檻設定」頁會依清單中的群組列出監控規則。
系統會先檢查格式，任一列有錯就整份不匯入，並列出錯誤的列號。

| 欄位 | 必填 | 格式 |
|---|---|---|
| 主機名稱 | ✔ | 英文字母開頭，可含英數字、`-`、`_`，最多 40 字；需與 Agent 回報的 `host` 相同（不分大小寫，匯入與回報都轉為大寫） |
| 群組 | | 留白時取主機名稱開頭的英文字母；填寫時以此為準（監控門檻依群組套用） |
| IP 位址 | | IPv4 或 IPv6 |
| 作業系統 | | `Windows`／`Linux`／`其他` |
| 用途說明、負責人 | | 文字（最多 200／50 字） |

清單中的主機都會被監控。
匯入後尚未回報的主機狀態為 `pending`（尚未回報）；超過失聯門檻仍未回報就產生 `no_report` 事件。

也可以直接呼叫 API：

```json
POST /api/inventory
{
  "mode": "merge",
  "hosts": [
    {"host": "PROD01", "group": "", "ip": "10.1.2.11", "os": "Linux", "description": "訂單服務 API", "owner": "王小明"}
  ]
}
```

- `mode`：`merge`（新增或更新）或 `replace`（以本次清單為準，移除未列出的主機；已回報的數據會保留）。
- `GET /api/inventory`：清單內容與回報狀況（`reported`、`last_seen`）。
- `DELETE /api/inventory/{host}`：從清單移除單台主機。
- `POST /api/reset` 不會清除主機清單。

---

## 6. 儀表板讀取用的 API（參考）

| 方法與路徑 | 用途 |
|---|---|
| `GET /api/metrics` | 每台主機最新數值、`status`（含 `offline` 失聯）、健康狀態（`normal`／`maintenance`／`suspected`／`anomaly`／`offline`）與降噪統計 |
| `GET /api/events?raw_limit=150&event_limit=400` | 傳統告警流、事件清單（含歸因與證據）與統計 |
| `GET /api/hosts/{host}` | 單機詳細：歷史回報（最近 20 筆）、程序、近期事件、健康狀態 |
| `GET /api/hosts/{host}/screenshot` | VM 畫面：有真實截圖時回傳 `image`（base64 PNG），否則回傳模擬工作管理員所需的數據 |
| `POST /api/control` | 下達指令 `{"host": "PROD01", "action": "reboot" \| "isolate" \| "unisolate"}` |
| `DELETE /api/hosts/{host}` | 移除主機 |
| `GET /api/config`／`POST /api/config` | 讀取／更新群組監控門檻（`{"rules": {"PROD": {...}}}`） |
| `GET /api/meta` | 異動項目、事件類型與來源層的中文名稱 |
| `POST /api/reset` | 清空主機、事件、告警流與 Change（門檻保留） |

> 真實截圖的預留位置在 `backend.py` 的 `capture_real_screenshot()`，函式說明中有建議的 Agent 實作流程。
