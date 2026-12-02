"""無介面批次評估：以固定隨機種子注入情境 A–D，比較三種告警處理方式的降噪與歸因表現。

直接呼叫 backend.py 的核心函式（ingest / register_change），以模擬時鐘推進，不需啟動任何服務。
情境腳本與 GUI 產生器共用 sim_core.py，兩者注入的故障完全一致。

執行：python eval_runner.py --seed 42 --incidents 300
"""
import argparse
import csv
import random
from collections import Counter, deque
from datetime import datetime, timedelta

import backend as be
from sim_core import INITIAL_GROUPS, INTERVAL, SCENARIOS, TZ, VM, fx, maintenance_noise

CAUSES = ["planned_change", "unexpected_anomaly", "suspected_unregistered"]
CAUSE_SHORT = {"planned_change": "計畫內噪點", "unexpected_anomaly": "非日常異常", "suspected_unregistered": "疑似未登記"}
VIOLATION_KINDS = {"host_reboot", "network_down"}  # 情境 C 中違反 Change 聲明的事件
RESERVE_CYCLES = 15  # 每個情境占用主機的週期數（涵蓋效果持續與事件解除），結束後 Change 視為結案
START_TIME = datetime(2026, 1, 5, 9, 0, tzinfo=TZ)  # 固定的模擬起始時間，確保結果可重現

# 評估需要完整偵測能力：開啟所有進階偵測項目（門檻沿用各群組設定），情境 C、D 才偵測得到
for _rule in [be.DEFAULT_RULE, *be.config["rules"].values()]:
    for _item in be.ADVANCED_ITEMS:
        _rule[_item]["enabled"] = True

# 評估用的困難變體（貼近實務但本系統無法完美判定的情況），比例由 --hard-ratio 控制
HARD_VARIANTS = {
    "A": ("A-overrun", "維護超出時間窗：Change 只登記 1 個週期，第 2 週期起的程序重載落在時間窗外"),
    "D": ("D-silent", "無維護特徵的偷跑異動：CPU 升高與程序重載，但沒有任何維護 Log"),
}


def scenario_script(vm: VM, variant: str) -> list:
    """回傳情境的效果排程；A–D 直接沿用 GUI 的 SCENARIOS。"""
    if variant == "A-overrun":
        return maintenance_noise(vm.main)
    if variant == "D-silent":
        return [(0, fx("cpu", 6, range=(82, 90))), (2, fx("restart", 1, proc=vm.main))]
    code, _, sub = variant.partition("-")
    return SCENARIOS[code](vm, sub or "reboot")


def ground_truth(variant: str | None, kind: str) -> str:
    """依注入的情境定義每個事件的正確歸因。"""
    if variant is None:
        return "none"  # 未注入任何情境的主機卻產生事件：屬於偵測誤報
    code = variant[0]
    if code == "A":
        return "planned_change"
    if code == "B":
        return "unexpected_anomaly"
    if code == "C":
        return "unexpected_anomaly" if kind in VIOLATION_KINDS else "planned_change"
    return "suspected_unregistered"


def build_plan(n: int, ratio: dict[str, float], hard_ratio: float, rng: random.Random) -> list[str]:
    """依比例產生情境清單（含 C 的重開機／斷線變體與困難變體），並打散順序。"""
    total = sum(ratio.values())
    counts = {c: round(n * w / total) for c, w in ratio.items()}
    counts[max(counts, key=counts.get)] += n - sum(counts.values())  # 四捨五入誤差補給最大宗
    plan = []
    for code, cnt in counts.items():
        for _ in range(cnt):
            if code == "C":
                plan.append(rng.choice(["C-reboot", "C-network"]))
            elif code in HARD_VARIANTS and rng.random() < hard_ratio:
                plan.append(HARD_VARIANTS[code][0])
            else:
                plan.append(code)
    rng.shuffle(plan)
    return plan


def simulate(args) -> tuple[list[dict], Counter]:
    """執行模擬，回傳每個事件的明細與各情境注入次數。"""
    random.seed(args.seed)  # sim_core 的 VM 使用全域 random
    rng = random.Random(args.seed)
    be.reset_state()
    be.events, be.raw_stream = deque(), deque()  # 評估時保留全部事件，不受記憶體上限影響
    vms = {f"{g}{i:02d}": VM(f"{g}{i:02d}", g, procs)
           for g, procs in INITIAL_GROUPS.items() for i in range(1, args.hosts_per_group + 1)}
    plan = build_plan(args.incidents, args.ratio, args.hard_ratio, rng)
    injected = Counter(plan)
    active: dict[str, dict] = {}  # 主機 -> 進行中的情境實例
    event_owner: dict[str, dict | None] = {}  # 事件 id -> 情境實例（None 表示未注入）
    now, cycle = START_TIME, 0

    while plan or active:
        for host in [h for h, inst in active.items() if cycle >= inst["release"]]:  # 情境結束：Change 結案
            inst = active.pop(host)
            if inst["change_id"]:
                ch = be.changes[inst["change_id"]]
                ch["end_at"] = min(ch["end_at"], now - timedelta(seconds=1))  # 結案於本週期之前，避免邊界重疊
        idle = [h for h in vms if h not in active]
        rng.shuffle(idle)
        for host in idle[:args.per_cycle]:
            if not plan:
                break
            variant = plan.pop()
            vm = vms[host]
            change_id = None
            if variant[0] in ("A", "C"):  # 與 GUI 相同：程序升級、無須重開機、無網路疑慮
                minutes = INTERVAL / 60 if variant == "A-overrun" else args.change_minutes
                c = be.ChangeIn(host=host, change_type="process_upgrade", start_at=now,
                                end_at=now + timedelta(minutes=minutes), note=f"評估情境 {variant}")
                change_id = be.register_change(c, now)["id"]
            vm.clear()
            vm.schedule(scenario_script(vm, variant))
            active[host] = {"variant": variant, "host": host, "change_id": change_id,
                            "release": cycle + RESERVE_CYCLES}
        for host, vm in vms.items():
            before = len(be.events)
            be.ingest(be.Metric(**vm.step()), now)
            for i in range(before, len(be.events)):
                event_owner[be.events[i]["event_id"]] = active.get(host)
        now += timedelta(seconds=INTERVAL)
        cycle += 1

    rows = []
    for ev in be.events:
        inst = event_owner[ev["event_id"]]
        variant = inst["variant"] if inst else None
        b2_suppress = be.active_change(ev["host"], ev["started_at"]) is not None
        rows.append({
            "event_id": ev["event_id"], "scenario": variant or "（未注入）", "host": ev["host"],
            "kind": ev["kind"], "source_layer": ev["source_layer"],
            "started_at": ev["started_at"].isoformat(timespec="seconds"), "raw_alarms": ev["raw_count"],
            "ground_truth": ground_truth(variant, ev["kind"]),
            "baseline1": "unexpected_anomaly",
            "baseline2": "planned_change" if b2_suppress else "unexpected_anomaly",
            "system": ev["likely_cause"], "cross_layer": ev["cross_layer"], "evidence": ev["evidence"],
        })
    return rows, injected


def evaluate(rows: list[dict], method: str) -> dict:
    """計算單一方法的指標（僅計入有注入情境的事件）。"""
    rs = [r for r in rows if r["ground_truth"] != "none"]
    alarms = sum(r["raw_alarms"] for r in rs)
    suppressed = sum(r["raw_alarms"] for r in rs if r[method] == "planned_change")
    real = [r for r in rs if r["ground_truth"] != "planned_change"]
    missed = [r for r in real if r[method] == "planned_change"]
    noisy = [r for r in rs if r["ground_truth"] == "planned_change" and r[method] != "planned_change"]
    c_viol = [r for r in rs if r["scenario"].startswith("C") and r["ground_truth"] == "unexpected_anomaly"]
    return {
        "alarm_reduction": suppressed / alarms * 100 if alarms else 0.0,
        "notified": sum(1 for r in rs if r[method] != "planned_change"),
        "missed": len(missed), "real": len(real),
        "miss_rate": len(missed) / len(real) * 100 if real else 0.0,
        "c_missed": sum(1 for r in c_viol if r[method] == "planned_change"), "c_total": len(c_viol),
        "noise_left": len(noisy),
        "accuracy": sum(1 for r in rs if r[method] == r["ground_truth"]) / len(rs) * 100 if rs else 0.0,
        "confusion": Counter((r["ground_truth"], r[method]) for r in rs),
    }


def md_table(header: list[str], body: list[list]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    return "\n".join(lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in body])


def report(rows: list[dict], injected: Counter, args) -> None:
    methods = [("baseline1", "Baseline 1：傳統靜態門檻（全部通報）"),
               ("baseline2", "Baseline 2：維護時段全面靜音（Exclude）"),
               ("system", "本系統：Targeted 影響邊界＋三態歸因")]
    results = {m: evaluate(rows, m) for m, _ in methods}
    scored = [r for r in rows if r["ground_truth"] != "none"]
    false_alarms = len(rows) - len(scored)

    print(f"# AIOps 降噪評估報告\n\n- 隨機種子：{args.seed}｜注入情境：{sum(injected.values())} 個"
          f"｜主機：{len(INITIAL_GROUPS) * args.hosts_per_group} 台｜困難變體比例：{args.hard_ratio:.0%}")
    print("- 注入分布：" + "、".join(f"{k} × {v}" for k, v in sorted(injected.items())))
    print(f"- 偵測到事件：{len(rows)} 筆（傳統告警 {sum(r['raw_alarms'] for r in scored)} 封）"
          f"｜未注入主機的誤報事件：{false_alarms} 筆\n")

    print("## 方法比較\n")
    print(md_table(
        ["方法", "告警降噪率", "需值班處置事件", "真實異常漏報（誤壓）", "漏報率", "情境 C 違反事件漏報",
         "未被降噪的噪點", "三態歸因準確率"],
        [[name, f"{r['alarm_reduction']:.1f}%", r["notified"], f"{r['missed']} / {r['real']}",
          f"{r['miss_rate']:.1f}%", f"{r['c_missed']} / {r['c_total']}", r["noise_left"],
          "—（不歸因）" if m == "baseline1" else f"{r['accuracy']:.1f}%"]
         for (m, name), r in ((x, results[x[0]]) for x in methods)]))

    print("\n註：Baseline 1 不做歸因（每封告警都通報）；Baseline 2 只有「靜音／通報」兩態，"
          "通報者記為非日常異常，因此無法輸出「疑似未登記」。")
    for m, name in methods[1:]:
        print(f"\n## 混淆矩陣：{name}\n\n列＝真實歸因（Ground Truth），欄＝判定結果\n")
        conf = results[m]["confusion"]
        print(md_table(["真實 \\ 判定"] + [CAUSE_SHORT[c] for c in CAUSES],
                       [[CAUSE_SHORT[g]] + [conf.get((g, p), 0) for p in CAUSES] for g in CAUSES]))

    print("\n## 本系統分情境明細\n")
    body = []
    for variant in sorted(injected):
        rs = [r for r in scored if r["scenario"] == variant]
        hit = sum(1 for r in rs if r["system"] == r["ground_truth"])
        body.append([variant, injected[variant], len(rs), f"{hit / len(rs) * 100:.1f}%" if rs else "—",
                     sum(1 for r in rs if r["ground_truth"] != "planned_change" and r["system"] == "planned_change")])
    print(md_table(["情境", "注入次數", "事件數", "歸因準確率", "誤壓（漏報）"], body))
    if args.hard_ratio:
        print("\n困難變體說明：" + "；".join(f"{v[0]}＝{v[1]}" for v in HARD_VARIANTS.values()))


def parse_ratio(text: str) -> dict[str, float]:
    ratio = {k.strip().upper(): float(v) for k, v in (p.split("=") for p in text.split(","))}
    if set(ratio) - set("ABCD") or not ratio:
        raise argparse.ArgumentTypeError("格式範例：A=70,B=10,C=10,D=10")
    return ratio


def main() -> None:
    p = argparse.ArgumentParser(description="AIOps 降噪批次評估（無需啟動任何服務）")
    p.add_argument("--seed", type=int, default=42, help="隨機種子（相同種子結果完全相同）")
    p.add_argument("--incidents", type=int, default=300, help="注入的情境總數")
    p.add_argument("--ratio", type=parse_ratio, default=parse_ratio("A=70,B=10,C=10,D=10"),
                   help="情境比例，預設 A=70,B=10,C=10,D=10（日常維護噪點占大宗）")
    p.add_argument("--hard-ratio", type=float, default=0.1,
                   help="A、D 情境中改用困難變體的比例（0 表示只跑標準情境）")
    p.add_argument("--hosts-per-group", type=int, default=10, help="每個群組的主機數（共 7 群組）")
    p.add_argument("--per-cycle", type=int, default=3, help="每個週期最多注入的情境數")
    p.add_argument("--change-minutes", type=float, default=10, help="Change 時間窗長度（分鐘）")
    p.add_argument("--out", default="eval_results.csv", help="明細 CSV 輸出路徑")
    args = p.parse_args()

    rows, injected = simulate(args)
    report(rows, injected, args)
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig：Excel 開啟不亂碼
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["event_id"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n明細已匯出：{args.out}（{len(rows)} 筆）")


if __name__ == "__main__":
    main()
