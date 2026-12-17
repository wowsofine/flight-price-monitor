"""从 SQLite 导出最近一次抓取结果为标准 JSON（供 GitHub Pages 使用）。"""
import argparse
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/prices.db")
    ap.add_argument("--out", default="docs/data/latest.json")
    ap.add_argument("--window-minutes", type=int, default=30,
                    help="把最近 N 分钟的抓取视为\"同一轮\"")
    args = ap.parse_args()

    db = Path(args.db)
    if not db.exists():
        print("DB not found, skipping export")
        return

    con = sqlite3.connect(str(db))
    # 找最新的 fetched_at
    latest_ts = con.execute("SELECT MAX(fetched_at) FROM flight_prices").fetchone()[0]
    if not latest_ts:
        print("NO_RESULTS: no prices returned this round")
        latest_ts = datetime.utcnow().isoformat(sep=" ", timespec="seconds")

    cutoff = (datetime.fromisoformat(latest_ts) - timedelta(minutes=args.window_minutes)).isoformat(sep=" ")
    # 旧数据库只有普通报价。
    has_bags = any(r[1] == "checked_kg" for r in con.execute("PRAGMA table_info(flight_prices)"))
    kg_column = "checked_kg" if has_bags else "0"
    rows = con.execute(
        "SELECT platform, from_city, to_city, depart_date, price, airline, "
        f"flight_no, depart_time, arrive_time, fetched_at, {kg_column} "
        "FROM flight_prices WHERE fetched_at >= ? ORDER BY fetched_at",
        (cutoff,),
    ).fetchall()

    # 历史走势（近7天）
    hist_rows = con.execute(
        "SELECT from_city, to_city, depart_date, platform, price, fetched_at "
        f"FROM flight_prices WHERE {kg_column}=0 AND fetched_at >= datetime('now','-7 days') ORDER BY fetched_at"
    ).fetchall()
    con.close()

    quotes = [
        {
            "platform": r[0], "from": r[1], "to": r[2], "date": r[3],
            "price": r[4], "airline": r[5], "flight_no": r[6],
            "depart_time": r[7], "arrive_time": r[8], "fetched_at": r[9],
            **({"checked_kg": r[10]} if r[10] else {}),
        }
        for r in rows
    ]

    results = [r for r in quotes if "checked_kg" not in r]
    checked = {}
    for r in quotes:
        if "checked_kg" in r:
            key = (r["from"], r["to"], r["date"])
            prev = checked.get(key)
            if not prev or (r["price"], -r["checked_kg"]) < (prev["price"], -prev["checked_kg"]):
                checked[key] = r

    # 汇总 summary
    routes: dict = {}
    for r in results:
        key = (r["from"], r["to"], r["date"])
        routes.setdefault(key, []).append(r)
    summary = []
    for (fc, tc, d), items in sorted(routes.items()):
        best = min(items, key=lambda x: x["price"])
        summary.append({
            "from": fc, "to": tc, "date": d,
            "per_platform": {i["platform"]: i["price"] for i in items},
            "min_price": best["price"],
            "checked_bag": checked.get((fc, tc, d)),
            "best_platform": best["platform"],
            "best_flight": f"{best['airline']}{best['flight_no']}",
            "best_depart_time": best["depart_time"],
            "best_arrive_time": best["arrive_time"],
        })

    if not summary and not Path("config.yaml").is_file():
        print("No results in latest window")
        return

    # 优先使用本轮配置，避免从无序的城市集合推断往返方向。
    first = summary[0] if summary else {"from": "", "to": ""}
    query = {
        "from": {"code": first["from"], "name": first["from"]},
        "to": {"code": first["to"], "name": first["to"]},
        "depart_dates": [r["date"] for r in summary if r["from"] == first["from"]],
        "return_dates": [r["date"] for r in summary if r["from"] == first["to"]],
        "platforms": sorted({r["platform"] for r in results}),
        "threshold": 0,
        "query_time": latest_ts,
    }
    if Path("config.yaml").is_file():
        import yaml

        config = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
        outbound, *others = config["routes"]
        query.update({
            "from": {"code": outbound["from"], "name": outbound["from_name"]},
            "to": {"code": outbound["to"], "name": outbound["to_name"]},
            "depart_dates": outbound["dates"],
            "return_dates": others[0]["dates"] if others else [],
            "platforms": config["platforms"],
            "threshold": outbound["alert_threshold"],
        })
        summary.sort(key=lambda r: (r["from"] != outbound["from"], r["date"]))

    # 历史 trend_data
    trend: dict = {}
    for fc, tc, d, p, price, ts in hist_rows:
        trend.setdefault(d, {}).setdefault(p, []).append({"t": ts, "v": float(price)})

    payload = {
        "ok": True,
        "data": {
            "query": query,
            "results": results,
            "summary": summary,
            "trend": trend,
            "generated_at": datetime.utcnow().isoformat() + "Z",
        },
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Exported {len(results)} regular quotes, {len(checked)} with checked baggage → {out}")


if __name__ == "__main__":
    main()
