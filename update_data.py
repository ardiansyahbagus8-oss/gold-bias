#!/usr/bin/env python3
"""Ambil kalender ekonomi AS dari FMP, hitung bias emas, tulis data.json.

Butuh variabel lingkungan FMP_API_KEY. Untuk uji tanpa internet:
SAMPLE_JSON=contoh.json python update_data.py
"""
import json, os, re, sys, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://financialmodelingprep.com/stable/economic-calendar"

# (pola nama event, jenis, kuat_bila_naik, peran m=utama s=pendukung, grup)
RULES = [
    (r"adp", "tenaga kerja", True, "m", "adp"),
    (r"non.?farm", "tenaga kerja", True, "m", "nfp"),
    (r"unemployment rate", "tenaga kerja", False, "s", "nfp"),
    (r"average hourly earnings", "upah", True, "s", "nfp"),
    (r"jobless claims|unemployment claims", "tenaga kerja", False, "m", "claims"),
    (r"\bcpi\b|consumer price", "inflasi", True, "m", "cpi"),
    (r"\bppi\b|producer price", "inflasi", True, "m", "ppi"),
    (r"\bpce\b", "inflasi", True, "m", "pce"),
    (r"\bgdp\b", "tumbuh", True, "m", "gdp"),
    (r"retail sales", "tumbuh", True, "m", "retail"),
    (r"\bism\b|\bpmi\b", "tumbuh", True, "m", "ism"),
]
NAMES = {"nfp": "NFP", "adp": "ADP", "claims": "Jobless Claims", "cpi": "CPI",
         "ppi": "PPI", "pce": "PCE", "gdp": "GDP", "retail": "Retail Sales", "ism": "ISM PMI"}
WHY = {
    "tenaga kerja": ("pasar kerja lebih kuat dari perkiraan, The Fed punya alasan menahan bunga tinggi, dolar cenderung menguat",
                     "pasar kerja lebih lemah dari perkiraan, peluang pemangkasan bunga naik, dolar cenderung melemah"),
    "upah": ("upah naik lebih cepat dari perkiraan, tekanan inflasi naik, dolar cenderung menguat",
             "upah naik lebih lambat dari perkiraan, tekanan inflasi turun, dolar cenderung melemah"),
    "inflasi": ("inflasi lebih panas dari perkiraan, The Fed sulit menurunkan bunga, dolar dan yield cenderung naik",
                "inflasi lebih dingin dari perkiraan, ruang pelonggaran bunga terbuka, dolar dan yield cenderung turun"),
    "tumbuh": ("ekonomi atau konsumsi lebih kuat dari perkiraan, mendukung dolar dan yield",
               "ekonomi atau konsumsi lebih lemah dari perkiraan, memperkuat ekspektasi pemangkasan bunga"),
}
LABELS = ["bearish kuat", "bearish moderat", "netral", "bullish moderat", "bullish kuat"]


def num(x):
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def classify(name):
    low = name.lower()
    for pat, kind, strong_up, role, grp in RULES:
        if re.search(pat, low):
            return kind, strong_up, role, grp
    return None


def parse_date(s):
    return datetime.fromisoformat(str(s).replace(" ", "T")[:19]).replace(tzinfo=timezone.utc)


def score_row(strong_up, a, f):
    diff = a - f
    base = abs(f) if abs(f) > 1e-4 else 1.0
    pct = abs(diff) / base * 100
    lvl = 0 if pct < 3 else 1 if pct < 15 else 2
    strong = (diff > 0) == strong_up
    return lvl, (not strong), diff, pct


def to_v(s):
    return 2 if s >= 4 else 1 if s >= 1 else -2 if s <= -4 else -1 if s <= -1 else 0


def fmt(x):
    return ("%.3f" % x).rstrip("0").rstrip(".")


def build(events, now):
    by = {}
    for ev in events:
        if ev.get("currency") != "USD" and ev.get("country") not in ("US", "United States"):
            continue
        c = classify(ev.get("event", ""))
        if not c or not ev.get("date"):
            continue
        by.setdefault(c[3], []).append((ev, c))
    groups = {}
    for g, items in by.items():
        done = [(e, c) for e, c in items if num(e.get("actual")) is not None and num(e.get("estimate")) is not None]
        nxt = [parse_date(e["date"]) for e, c in items if num(e.get("actual")) is None and parse_date(e["date"]) > now]
        if not done:
            continue
        d0 = max(parse_date(e["date"]) for e, c in done)
        rows, sums = [], {"m": 0, "s": 0}
        cnt = {"m": 0, "s": 0}
        for e, (kind, strong_up, role, _) in done:
            if abs((parse_date(e["date"]) - d0).days) > 1:
                continue
            a, f = num(e["actual"]), num(e["estimate"])
            lvl, gold_up, diff, pct = score_row(strong_up, a, f)
            w = 2 if str(e.get("impact", "")).lower() == "high" else 1
            cnt[role] += 1
            if lvl:
                sums[role] += (1 if gold_up else -1) * lvl * w
            strong = not gold_up
            why = ("sesuai perkiraan, reaksi biasanya terbatas" if not lvl
                   else WHY[kind][0 if strong else 1])
            rows.append({"event": e["event"], "role": role, "impact": e.get("impact", ""),
                         "forecast": fmt(f), "previous": fmt(num(e.get("previous")) or 0) if e.get("previous") is not None else "-",
                         "actual": fmt(a), "bias": "netral" if not lvl else ("bullish" if gold_up else "bearish"),
                         "lvl": lvl, "weight": w, "why": why})
        mv, pv = to_v(sums["m"]), to_v(sums["s"])
        den = ((3 if cnt["m"] else 0) + (2 if cnt["s"] else 0)) * 2
        net = ((mv * 3 if cnt["m"] else 0) + (pv * 2 if cnt["s"] else 0)) / den * 100 if den else 0
        label = "campuran atau netral" if abs(net) < 20 else ("condong bullish" if net > 0 else "condong bearish") + (" kuat" if abs(net) >= 50 else " moderat")
        movers = sorted([r for r in rows if r["lvl"]], key=lambda r: -r["lvl"] * r["weight"])
        reasons = ["%s: Actual %s vs Forecast %s, artinya %s." % (r["event"], r["actual"], r["forecast"], r["why"]) for r in movers]
        if not reasons:
            reasons = ["Semua angka sesuai perkiraan, jadi tidak ada pemicu arah yang jelas."]
        groups[g] = {"name": NAMES[g], "released": d0.isoformat(), "next": min(nxt).isoformat() if nxt else None,
                     "verdict": {"label": label, "score": round(net),
                                 "main": LABELS[mv + 2] if cnt["m"] else None, "support": LABELS[pv + 2] if cnt["s"] else None},
                     "rows": rows, "reasons": reasons}
    return groups


def fetch(now):
    if os.environ.get("SAMPLE_JSON"):
        return json.load(open(os.environ["SAMPLE_JSON"], encoding="utf-8"))
    key = os.environ.get("FMP_API_KEY")
    if not key:
        sys.exit("FMP_API_KEY belum diisi")
    q = urllib.parse.urlencode({"from": (now - timedelta(days=45)).date().isoformat(),
                                "to": (now + timedelta(days=14)).date().isoformat(), "apikey": key})
    req = urllib.request.Request(BASE + "?" + q, headers={"User-Agent": "gold-news-tool"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    now = datetime.now(timezone.utc)
    try:
        events = fetch(now)
        if not isinstance(events, list):
            sys.exit("Respons tidak terduga dari sumber data: %s" % str(events)[:200])
    except Exception as e:  # jangan timpa data.json lama kalau gagal
        sys.exit("Gagal mengambil data: %s" % e)
    groups = build(events, now)
    if not groups:
        sys.exit("Tidak ada berita yang cocok. Cek nama event dari sumber data.")
    out = {"updated": now.isoformat(), "source": "Financial Modeling Prep", "groups": groups}
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("OK:", ", ".join(groups))


if __name__ == "__main__":
    main()
