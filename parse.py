import argparse, sqlite3, time
from pathlib import Path
from datetime import datetime, timedelta
import xml.etree.ElementTree as ET

t0 = time.time()
FMT = "%Y-%m-%d %H:%M:%S %z"
CUM = {
    "HKQuantityTypeIdentifierStepCount",
    "HKQuantityTypeIdentifierDistanceWalkingRunning",
    "HKQuantityTypeIdentifierActiveEnergyBurned",
    "HKQuantityTypeIdentifierFlightsClimbed",
    "HKQuantityTypeIdentifierDistanceCycling",
}

cli = argparse.ArgumentParser(description="Import an Apple Health XML export into SQLite.")
cli.add_argument("--demo", action="store_true", help="Import fictional data into its separate database.")
args = cli.parse_args()
folder = Path(__file__).resolve().parent
xml_path = folder / ("demo_export.xml" if args.demo else "export.xml")
db_path = folder / ("demo.db" if args.demo else "health.db")
if not xml_path.is_file():
    cli.exit(1, f"Missing {xml_path.name}. Put it beside parse.py before importing.\n")

db = sqlite3.connect(db_path)
db.executescript("""
DROP TABLE IF EXISTS records;
DROP TABLE IF EXISTS workouts;
CREATE TABLE records (
  type TEXT, source TEXT, src_rank INTEGER,
  start TEXT, end TEXT, day TEXT, hour TEXT,
  value REAL, value_text TEXT, unit TEXT
);
CREATE TABLE workouts (
  type TEXT, source TEXT, start TEXT, end TEXT, day TEXT,
  duration REAL, duration_unit TEXT,
  distance REAL, distance_unit TEXT,
  energy REAL, energy_unit TEXT
);
""")

def rank(src):
    s = (src or "").lower()
    if "watch" in s: return 0
    if "iphone" in s: return 1
    return 2

def num(x):
    try: return float(x)
    except (TypeError, ValueError): return None

def pieces(st, en, v):
    """Split a sample at local midnight, proportional to time (like Apple Health)."""
    try:
        a = datetime.strptime(st, FMT); b = datetime.strptime(en, FMT)
    except (TypeError, ValueError):
        return [(st, en, v)]
    if v is None or b <= a or a.date() == b.date():
        return [(st, en, v)]
    total = (b - a).total_seconds()
    spans, cur = [], a
    while cur.date() < b.date():
        mid = datetime.combine(cur.date() + timedelta(days=1),
                               datetime.min.time(), tzinfo=cur.tzinfo)
        spans.append((cur, mid)); cur = mid
    spans.append((cur, b))
    return [(x.strftime(FMT), y.strftime(FMT), v * (y - x).total_seconds() / total)
            for x, y in spans]

rec_buf, wk_buf, n = [], [], 0
for _, el in ET.iterparse(xml_path, events=("end",)):
    if el.tag == "Record":
        a = el.attrib
        typ, src = a.get("type"), a.get("sourceName")
        st, en = a.get("startDate", ""), a.get("endDate", "")
        v = num(a.get("value"))
        parts = pieces(st, en, v) if typ in CUM else [(st, en, v)]
        for s, e, val in parts:
            rec_buf.append((typ, src, rank(src), s, e, s[:10], s[:13],
                            val, a.get("value"), a.get("unit")))
        n += 1
        el.clear()
    elif el.tag == "Workout":
        a = el.attrib
        st = a.get("startDate", "")
        wk_buf.append((a.get("workoutActivityType"), a.get("sourceName"), st,
                       a.get("endDate"), st[:10],
                       num(a.get("duration")), a.get("durationUnit"),
                       num(a.get("totalDistance")), a.get("totalDistanceUnit"),
                       num(a.get("totalEnergyBurned")), a.get("totalEnergyBurnedUnit")))
        el.clear()
    if len(rec_buf) >= 50000:
        db.executemany("INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?)", rec_buf)
        rec_buf = []
        print(n, "records...")

db.executemany("INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?)", rec_buf)
db.executemany("INSERT INTO workouts VALUES (?,?,?,?,?,?,?,?,?,?,?)", wk_buf)
db.execute("CREATE INDEX idx_rec ON records(type, hour, src_rank)")
db.commit()

print("\nrecords read:", n)
print("rows stored:", db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
print("workouts:", db.execute("SELECT COUNT(*) FROM workouts").fetchone()[0])
print("date range:", db.execute("SELECT MIN(day), MAX(day) FROM records").fetchone())
print("done in", round(time.time() - t0), "sec")