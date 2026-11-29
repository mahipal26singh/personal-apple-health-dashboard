import argparse, errno, json, re, sqlite3, subprocess, sys, webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

Q = "HKQuantityTypeIdentifier"
SUM_METRICS = {   # key: (type, label, unit; None = take from data)
    "steps":    (Q + "StepCount", "Steps", "steps"),
    "distance": (Q + "DistanceWalkingRunning", "Walking + running", None),
    "energy":   (Q + "ActiveEnergyBurned", "Active energy", None),
    "exercise": (Q + "AppleExerciseTime", "Exercise time", "min"),
    "flights":  (Q + "FlightsClimbed", "Flights climbed", "flights"),
}
AVG_METRICS = {
    "hr":  (Q + "HeartRate", "Heart rate", "bpm"),
    "rhr": (Q + "RestingHeartRate", "Resting heart rate", "bpm"),
    "hrv": (Q + "HeartRateVariabilitySDNN", "HRV", "ms"),
    "vo2": (Q + "VO2Max", "VO2 max", "mL/kg/min"),
}

# One source per hour (Watch preferred, then iPhone), then sum per day.
SUM_SQL = """
WITH hourly AS (
  SELECT day, hour, src_rank, SUM(value) AS v
  FROM records WHERE type = ? AND src_rank < 2
  GROUP BY day, hour, src_rank
), best AS (
  SELECT day, v, ROW_NUMBER() OVER (PARTITION BY hour ORDER BY src_rank) AS rn FROM hourly
)
SELECT day, SUM(v) FROM best WHERE rn = 1 GROUP BY day ORDER BY day
"""
AVG_SQL = """
SELECT day, AVG(value), MIN(value), MAX(value) FROM records
WHERE type = ? AND value IS NOT NULL GROUP BY day ORDER BY day
"""
WIN_SQL = ("FROM records WHERE type = ? AND source = ? AND start >= ? AND start <= ?")


def rnd(x, n):
    return None if x is None else round(x, n)


SLEEP_STAGES = {
    "HKCategoryValueSleepAnalysisAsleepCore": 0,
    "HKCategoryValueSleepAnalysisAsleepDeep": 1,
    "HKCategoryValueSleepAnalysisAsleepREM": 2,
    "HKCategoryValueSleepAnalysisAsleepUnspecified": 3,
    "HKCategoryValueSleepAnalysisAsleep": 3,
}


def sleep_rows(db):
    samples = []
    for start, end, category, rank in db.execute(
        "SELECT start, end, value_text, src_rank FROM records WHERE type = ?",
        ("HKCategoryTypeIdentifierSleepAnalysis",),
    ):
        if category not in SLEEP_STAGES or not start or not end:
            continue
        start, end = (datetime.strptime(x, "%Y-%m-%d %H:%M:%S %z") for x in (start, end))
        if end > start:
            samples.append((start, end, SLEEP_STAGES[category], rank))

    # Group overnight samples across midnight and assign the session to its wake-up date.
    nights = []
    for sample in sorted(samples):
        if not nights or sample[0] - nights[-1][0] > timedelta(hours=3):
            nights.append((sample[1], [sample]))
        else:
            wake, intervals = nights[-1]
            intervals.append(sample)
            nights[-1] = (max(wake, sample[1]), intervals)

    daily = {}
    for wake, intervals in nights:
        totals = daily.setdefault(wake.date().isoformat(), [0.0] * len(set(SLEEP_STAGES.values())))
        edges = sorted({t for start, end, _, _ in intervals for t in (start, end)})
        for left, right in zip(edges, edges[1:]):
            matches = [(stage == 3, rank, stage) for start, end, stage, rank in intervals
                       if start < right and end > left]
            if matches:
                _, _, stage = min(matches)
                totals[stage] += (right - left).total_seconds() / 3600
    return [[day, sum(stages), *stages] for day, stages in sorted(daily.items())]


def build(database):
    db = sqlite3.connect(database)
    db.execute("CREATE INDEX IF NOT EXISTS idx_rec_start ON records(type, start)")
    db.commit()
    metrics = {}
    for key, (typ, label, unit) in SUM_METRICS.items():
        rows = [[d, round(v or 0, 2)] for d, v in db.execute(SUM_SQL, (typ,))]
        if unit is None:
            r = db.execute("SELECT unit FROM records WHERE type = ? LIMIT 1", (typ,)).fetchone()
            unit = r[0] if r else ""
        metrics[key] = {"label": label, "unit": unit, "kind": "sum", "rows": rows}
    for key, (typ, label, unit) in AVG_METRICS.items():
        rows = [[d, round(a, 2), round(lo, 2), round(hi, 2)] for d, a, lo, hi in db.execute(AVG_SQL, (typ,))]
        metrics[key] = {"label": label, "unit": unit, "kind": "avg", "rows": rows}

    # Workouts: use the workout's own totals, else fill from the Watch samples during the session.
    workouts = []
    logged_minutes = {}
    wrows = db.execute(
        "SELECT day, start, end, source, type, duration, duration_unit, distance, distance_unit, energy "
        "FROM workouts ORDER BY start").fetchall()
    for day, st, en, src, typ, dur, du, dist, dunit, energy in wrows:
        name = re.sub(r"^HKWorkoutActivityType", "", typ or "Workout")
        name = re.sub(r"(?<!^)(?=[A-Z])", " ", name)
        if dur is not None and du == "sec":
            dur = dur / 60
        elif dur is not None and du == "hr":
            dur = dur * 60
        hr = db.execute("SELECT AVG(value), MAX(value) " + WIN_SQL, (Q + "HeartRate", src, st, en)).fetchone()
        if energy is None:
            energy = db.execute("SELECT SUM(value) " + WIN_SQL, (Q + "ActiveEnergyBurned", src, st, en)).fetchone()[0]
        if dist is None:
            dt = Q + ("DistanceCycling" if "Cycling" in name else "DistanceWalkingRunning")
            r = db.execute("SELECT SUM(value), MAX(unit) " + WIN_SQL, (dt, src, st, en)).fetchone()
            dist, dunit = r[0], r[1]
        if not dist:
            dist = None
        if not energy:
            energy = None
        if dur is not None:
            logged_minutes[day] = logged_minutes.get(day, 0) + dur
        workouts.append([day, st[11:16], name, rnd(dur, 1), rnd(dist, 2), dunit,
                         rnd(energy, 0), rnd(hr[0], 0), rnd(hr[1], 0)])
    sleep = sleep_rows(db)
    start, end = db.execute("SELECT MIN(day), MAX(day) FROM records").fetchone()
    bounds = [d for d in (start, end, *(w[0] for w in workouts), *(r[0] for r in sleep)) if d]
    if bounds:
        start, end = min(bounds), max(bounds)

    workout_days = []
    if start and end:
        first = date.fromisoformat(start)
        for offset in range((date.fromisoformat(end) - first).days + 1):
            day = (first + timedelta(days=offset)).isoformat()
            workout_days.append([day, logged_minutes.get(day, 0)])
    metrics["workout_minutes"] = {"unit": "min", "kind": "sum", "rows": workout_days}
    metrics["sleep"] = {"unit": "h", "kind": "sleep", "rows": sleep}
    db.close()
    return {"start": start, "end": end, "metrics": metrics, "workouts": workouts}


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Personal Health Dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
:root{--bg:#f6f7fb;--card:#fff;--ink:#0f172a;--mute:#64748b;--line:#eceef3;--acc:#4f46e5}
*{box-sizing:border-box}
body{margin:0;background:#f4f5fa;color:#171a27;
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:28px 20px 60px}
h1{margin:0;font-size:clamp(24px,4vw,42px);line-height:1.08;font-weight:730;letter-spacing:-.045em}
.sub{color:var(--mute);font-size:13px;margin-top:4px}
.top{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:16px;
  padding:clamp(16px,3vw,30px);margin-bottom:12px;border:1px solid #dfe5f7;border-radius:24px;
  background:radial-gradient(ellipse at 88% 5%,#e9e1fc 0%,transparent 65%),linear-gradient(112deg,#edf5ff,#f1f1fc);
  box-shadow:0 2px 7px #27345e08}
.top #nav{background:#ffffff7d;border:1px solid #ffffffc0}
.top #nav button.on{background:#fff;color:#202c50;box-shadow:0 1px 4px #27345e20}
.ctl{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:20px;
  padding:8px 12px;background:#fff;border:1px solid #e3e7f1;border-radius:16px;
  box-shadow:0 2px 6px #27345e07}
#seg{background:#f3f5fa;max-width:100%}
#seg button{white-space:nowrap;padding-inline:12px}
#seg button.on{background:#e1ecff;color:#214578;box-shadow:none}
.ctl .chk{min-height:34px}
.ctl input[type="checkbox"]{accent-color:#3265bb}
.ctl select{background:#fbfcff;border-color:#e1e6ef}
#workout-controls{margin-left:auto;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
#workout-controls[hidden],#overview-controls[hidden]{display:none}
#overview-controls{margin-left:auto}
.overview-section + .overview-section{margin-top:30px}
.overview-section h2{font-size:21px;margin:0 0 12px;letter-spacing:-.025em}
.overview-section .metric-title{margin:0;font-size:15px;letter-spacing:normal}
.sleep-legend{display:flex;gap:6px 14px;flex-wrap:wrap;margin-top:8px;color:#626269;font-size:11px}
.sleep-legend span{display:inline-flex;align-items:center;gap:5px}
.sleep-legend i{width:8px;height:8px;border-radius:50%}
button:focus-visible,select:focus-visible,a:focus-visible,input:focus-visible{outline:2px solid #007aff;outline-offset:2px}
.overview-period{color:#626269;font-size:13px;margin:0 0 14px;font-variant-numeric:tabular-nums}
.overview-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.overview-grid-wide{grid-template-columns:minmax(0,1fr)}
.metric-card{background:#fff;border-radius:22px;padding:20px 22px 16px;min-width:0;box-shadow:0 1px 2px #1c1c1e09}
.metric-title{display:flex;align-items:center;gap:8px;margin:0;font-size:15px;font-weight:650}
.metric-dot{height:9px;width:9px;border-radius:50%;background:var(--metric-color);flex:none}
.metric-summary{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:8px 16px;margin:8px 0 14px}
.metric-value{font-size:34px;letter-spacing:-.045em;font-weight:720;font-variant-numeric:tabular-nums}
.metric-unit{font-size:13px;font-weight:550;color:#626269;margin-left:7px}
.metric-detail{font-size:12px;color:#626269;margin-top:2px}
.metric-summary .dl{margin:0;font-variant-numeric:tabular-nums}
.metric-summary .up{color:#18733b}
.metric-summary .down{color:#b42325}
.metric-chart{height:174px;position:relative}
.metric-chart .empty{display:grid;place-items:center;border-top:1px solid #eeeef2}
@media(max-width:760px){
  .overview-grid{grid-template-columns:1fr}
  .wrap{padding:16px 12px 48px}
  .top{border-radius:20px}
  #seg{flex-wrap:wrap}
  #seg button{padding-inline:9px}
  .ctl{gap:6px 10px}
  .metric-card{padding-inline:16px}
}
.seg{display:inline-flex;background:#e8eaf1;border-radius:12px;padding:4px}
.seg button{border:0;background:none;padding:8px 14px;border-radius:9px;font-size:13px;color:var(--mute);cursor:pointer;font-weight:500}
.seg button.on{background:#fff;color:var(--ink);box-shadow:0 1px 3px rgba(15,23,42,.12)}
select{padding:9px 12px;border-radius:10px;border:1px solid #dfe2ea;background:#fff;font-size:13px;color:var(--ink)}
.chk{font-size:13px;color:var(--mute);display:inline-flex;align-items:center;gap:6px;cursor:pointer}
.dl{font-size:12px;font-weight:700;margin-top:8px}
.dl span{display:block;font-weight:500;color:var(--mute);margin-top:2px}
.up{color:#16a34a}
.down{color:#dc2626}
.flat{color:var(--mute)}
.chead{margin-bottom:14px;display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:10px}
.empty{position:absolute;inset:0;display:none;align-items:center;justify-content:center;color:var(--mute);font-size:14px}
.tbl{max-height:440px;overflow:auto}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;color:var(--mute);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.05em;position:sticky;top:0;background:#fff}
td,th{padding:10px 8px;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:0}

.workout-summary,.workout-grid{display:grid;gap:16px;margin-bottom:16px}
.workout-summary{grid-template-columns:repeat(3,minmax(0,1fr))}
.workout-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
.calendar-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:5px}
.calendar-weekday{font-size:11px;color:#626269;text-align:center;padding-bottom:3px}
.calendar-day{min-width:0;min-height:38px;padding:5px 2px;border-radius:7px;text-align:center;
  font-size:12px;font-variant-numeric:tabular-nums;display:grid;place-content:center;gap:2px}
.calendar-outside{background:#f9f9fc;color:#787880}
.calendar-minutes{font-size:10px;white-space:nowrap}
.calendar-legend{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px;font-size:11px}
.calendar-legend span{padding:3px 7px;border-radius:5px}
.heat-0{background:#edf0f3;color:#3d464d}
.heat-1{background:#d5f1df;color:#17482c}
.heat-2{background:#a6ddb9;color:#103f25}
.heat-3{background:#429e69;color:#102d1a}
.heat-4{background:#17603c;color:#fff}
.workout-log .chead{margin-bottom:8px}
.workout-note{margin:4px 0 12px;color:#626269;font-size:13px}
.workout-plot{height:205px}
.workout-mix{max-height:205px;overflow:auto}
.mix-item{display:grid;width:100%;grid-template-columns:1fr auto;gap:5px 12px;text-align:left;
  border:0;background:transparent;color:inherit;padding:7px 5px;border-radius:8px;cursor:pointer;font-size:13px}
.mix-item:hover,.mix-item[aria-pressed="true"]{background:#f0f2f6}
.mix-item span:nth-child(2){color:#626269;font-variant-numeric:tabular-nums}
.mix-track{grid-column:1/-1;background:#edf0f4;border-radius:7px;height:7px;overflow:hidden}
.mix-fill{height:100%;display:block;background:#30a46c;border-radius:7px}
.session-link,.detail-close{color:#005dbb;background:none;border:0;padding:0;font:inherit;cursor:pointer;text-align:left}
.session-link:hover,.detail-close:hover{text-decoration:underline}
#workout-detail{width:min(430px,calc(100% - 32px));border:0;border-radius:22px;padding:24px;color:inherit}
#workout-detail::backdrop{background:#1c1c1e66}
#workout-detail form{display:flex;justify-content:flex-end}
#workout-detail h2{margin:8px 0 0}
#workout-detail-values{display:grid;grid-template-columns:1fr auto;gap:10px;margin-bottom:0;font-size:14px}
#workout-detail-values dd{margin:0;text-align:right}
@media(max-width:760px){
  .workout-grid{grid-template-columns:1fr}
  .workout-summary{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
  #workout-controls{margin-left:0}
}

.metric-card-heading{display:flex;align-items:center;justify-content:space-between;gap:8px}
.metric-details-link{display:inline-grid;place-items:center;width:32px;height:32px;border-radius:8px;
  color:#005dbb;text-decoration:none;font-size:21px;line-height:1}
.metric-details-link:hover,.metric-details-link:focus-visible{background:#eef5ff}
.metric-page .metric-chart{height:clamp(230px,38vh,380px)}
.metric-page .tbl{max-height:410px;margin-top:16px}
.metric-page tr.selected td{background:#e8f2ff}
.metric-page td{white-space:nowrap}
.dashboard-link{color:#005dbb;text-decoration:none;padding:7px 12px;font-size:13px}
.dashboard-link:hover{text-decoration:underline}
</style></head><body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>Personal Health Dashboard</h1>
      <p class="sub" id="demo-notice" hidden>Demo · Fictional data · October 2026</p>
    </div>
    <nav class="seg" id="nav" aria-label="Dashboard"></nav>
  </header>
  <div class="ctl" id="controls" role="group" aria-label="Dashboard filters">
    <div class="seg" id="seg"></div><select id="sel" aria-label="Select month or year"></select>
    <label class="chk" id="overview-controls"><input type="checkbox" id="overview-labels"> Data labels</label>
    <div id="workout-controls">
      <label class="chk">Workout type <select id="wtype"></select></label>
      <label class="chk"><input type="checkbox" id="lbl"> Data labels</label>
    </div>
  </div>

  <main id="ov">
    <p class="overview-period" id="overview-period" aria-live="polite"></p>
    <div id="overview-grid"></div>
  </main>
  <main id="metric-page" class="metric-card metric-page" hidden aria-labelledby="metric-page-title">
    <h2 id="metric-page-title"></h2>
    <p class="overview-period" id="metric-page-period"></p>
    <div id="metric-page-content"></div>
  </main>

  <main id="wk" hidden>
    <p class="overview-period" id="workout-period" aria-live="polite"></p>
    <div class="workout-summary" id="workout-summary"></div>
    <div class="workout-grid">
      <section class="metric-card">
        <h2 class="metric-title">Workout time over time</h2>
        <p class="workout-note" id="workout-time-unit"></p>
        <div class="metric-chart workout-plot" id="workout-time"></div>
      </section>
      <section class="metric-card">
        <h2 class="metric-title">Time by workout type</h2>
        <p class="workout-note">Share of logged workout time across all types</p>
        <div class="workout-mix" id="workout-mix"></div>
      </section>
      <section class="metric-card">
        <h2 class="metric-title">Workout energy over time</h2>
        <p class="workout-note" id="workout-energy-unit"></p>
        <div class="metric-chart workout-plot" id="workout-energy"></div>
      </section>
      <section class="metric-card">
        <h2 class="metric-title">Workout heart rate</h2>
        <p class="workout-note">Average bpm per session · Hover or tap for peak</p>
        <div class="metric-chart workout-plot" id="workout-heart"></div>
      </section>
    </div>

    <div class="workout-grid">
      <section class="metric-card">
        <div class="chead">
          <div><h2 class="metric-title">Monthly workout heat map</h2>
            <p class="workout-note">Logged workout minutes by day</p></div>
          <label class="chk">Calendar month <select id="workout-calendar-month"></select></label>
        </div>
        <div class="calendar-grid" id="workout-calendar" role="list" aria-label="Daily workout minutes"></div>
        <div class="calendar-legend" aria-label="Color scale in workout minutes">
          <span class="heat-0">0 min</span><span class="heat-1">1–29</span><span class="heat-2">30–59</span>
          <span class="heat-3">60–89</span><span class="heat-4">90+</span>
        </div>
      </section>
      <section class="metric-card">
        <h2 class="metric-title">Cardio fitness · VO₂ max</h2>
        <p class="workout-note" id="workout-vo2-note"></p>
        <div class="metric-chart workout-plot" id="workout-vo2"></div>
      </section>
    </div>
    <section class="metric-card workout-log">
      <div class="chead">
        <div><h2 class="metric-title">Workout log</h2><p class="workout-note" id="wsum"></p></div>
        <label class="chk">Sort by
          <select id="workout-sort">
            <option value="recent">Newest first</option>
            <option value="oldest">Oldest first</option>
            <option value="duration">Longest duration</option>
            <option value="energy">Highest energy</option>
            <option value="rate">Highest kcal/min</option>
            <option value="avgHr">Highest average heart rate</option>
            <option value="peakHr">Highest peak heart rate</option>
          </select>
        </label>
      </div>
      <div class="tbl"><table><thead><tr><th>Date</th><th>Type</th><th>Duration</th><th>Energy</th><th>kcal/min</th><th>Distance</th><th>Avg HR</th><th>Peak HR</th></tr></thead>
      <tbody id="wbody"></tbody></table></div>
    </section>
    <dialog id="workout-detail" aria-labelledby="workout-detail-title">
      <form method="dialog"><button class="detail-close">Close</button></form>
      <h2 id="workout-detail-title"></h2>
      <p id="workout-detail-date" class="workout-note"></p>
      <dl id="workout-detail-values"></dl>
    </dialog>
  </main>
</div>
<script>
const OVERVIEW = [
  {key:"steps", label:"Steps", color:"#007aff", type:"bar", decimals:0, good:1},
  {key:"energy", label:"Active energy", color:"#ff9500", type:"bar", decimals:0, good:1},
  {key:"distance", label:"Walking + running distance", color:"#30a46c", type:"bar", decimals:1, good:1},
  {key:"workout_minutes", label:"Workout minutes", color:"#5e9e18", type:"bar", decimals:0, good:1},
  {key:"sleep", label:"Time asleep", color:"#5856d6", type:"sleep", decimals:1, good:0},
  {key:"hr", label:"Heart rate", color:"#ff2d55", type:"range", decimals:0, good:0},
  {key:"rhr", label:"Resting heart rate", color:"#ff3b30", type:"line", decimals:0, good:-1},
  {key:"vo2", label:"VO₂ max", color:"#008b8b", type:"line", decimals:1, good:1},
  {key:"hrv", label:"Heart rate variability", color:"#af52de", type:"line", decimals:0, good:0}
];
const SLEEP_STAGES = [
  {label:"Core", color:"#477be8"}, {label:"Deep", color:"#423aa3"},
  {label:"REM", color:"#37b3d6"}, {label:"Unspecified", color:"#a4a3be"}
];
const RANGES = [["7d","Last 7 days"],["30d","Last 30 days"],["week","This week"],["month","Month"],["year","Year"],["all","All time"]];
const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const DOW = ["Sun","Mon","Tue","Wed","Thu","Fri","Sat"];
const DAY = 86400000;
let D, charts = {}, state = {tab:"overview", range:"7d", month:null, year:null,
                             labels:false, overviewLabels:false, wtype:"", wsort:"recent", calendarMonth:null, calendarRange:null};

const query = new URLSearchParams(window.location.search);
const detailMetric = OVERVIEW.find(metric => metric.key === query.get("metric"));
let detailDay = query.get("day");

const $ = id => document.getElementById(id);
const pad = n => String(n).padStart(2, "0");
const mondayOffset = t => (new Date(t).getUTCDay() + 6) % 7;
const parse = s => Date.parse(s + "T00:00:00Z");
const iso = t => new Date(t).toISOString().slice(0, 10);
const fmt = (n, d) => n == null ? "-" : Number(n).toLocaleString("en-IN", {minimumFractionDigits:d||0, maximumFractionDigits:d||0});
const nice = t => new Date(t).toLocaleDateString("en-GB", {day:"numeric", month:"short", year:"numeric", timeZone:"UTC"});
const fmtDur = minutes => {
  const m = Math.round(minutes);
  return m >= 60 ? Math.floor(m / 60) + "h " + m % 60 + "m" : m + " min";
};

Chart.register({id:"pointValues", afterDatasetsDraw(chart){
  const options = chart.options.plugins.pointValues;
  if (!options || !options.enabled) return;
  const {ctx, chartArea, scales} = chart;
  const points = chart.getDatasetMeta(0).data;
  const stride = Math.max(1, Math.ceil(points.length * 48 / chartArea.width));
  ctx.save();
  ctx.font = "600 10px Segoe UI, sans-serif";
  ctx.fillStyle = "#505057";
  ctx.textAlign = "center";
  ctx.textBaseline = "bottom";
  points.forEach((point, index) => {
    const value = options.values[index];
    if (index % stride || value == null) return;
    const text = fmt(value, options.decimals);
    const halfWidth = ctx.measureText(text).width / 2;
    const x = Math.max(chartArea.left + halfWidth, Math.min(point.x, chartArea.right - halfWidth));
    const y = scales.y.getPixelForValue(value) - 5;
    if (Number.isFinite(x) && y >= 11) ctx.fillText(text, x, y);
  });
  ctx.restore();
}});

Chart.register({id:"metricAverage", beforeDatasetsDraw(chart){
  const mean = chart.options.plugins.metricAverage?.value;
  if (mean == null) return;
  const {ctx, chartArea, scales} = chart;
  const y = scales.y.getPixelForValue(mean);
  if (!Number.isFinite(y) || y < chartArea.top || y > chartArea.bottom) return;
  ctx.save();
  ctx.strokeStyle = "#737580";
  ctx.setLineDash([2, 4]);
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(chartArea.left, y);
  ctx.lineTo(chartArea.right, y);
  ctx.stroke();
  ctx.restore();
}});

function getRange(){
  const end = parse(D.end), r = state.range;
  if (r === "7d") return {kind:"day", from:end - 6*DAY, to:end};
  if (r === "30d") return {kind:"day", from:end - 29*DAY, to:end};
  if (r === "week"){ const from = end - mondayOffset(end)*DAY; return {kind:"day", from:from, to:from + 6*DAY}; }
  if (r === "month"){ const p = state.month.split("-").map(Number);
    return {kind:"day", from:Date.UTC(p[0], p[1]-1, 1), to:Date.UTC(p[0], p[1], 0)}; }
  if (r === "year") return {kind:"month", from:Date.UTC(state.year, 0, 1), to:Date.UTC(state.year, 11, 31)};
  const s = D.start.split("-").map(Number);
  return {kind:"month", from:Date.UTC(s[0], s[1]-1, 1), to:end};
}

// The period right before the selected one, same length (used for the +/- on tiles).
function prevRange(R){
  const r = state.range;
  if (r === "all") return null;
  if (r === "month"){ const p = state.month.split("-").map(Number);
    return {kind:"day", from:Date.UTC(p[0], p[1]-2, 1), to:Date.UTC(p[0], p[1]-1, 0), label:"prev month"}; }
  if (r === "year") return {kind:"month", from:Date.UTC(state.year-1, 0, 1), to:Date.UTC(state.year-1, 11, 31), label:"prev year"};
  const len = Math.round((R.to - R.from) / DAY) + 1;
  const lab = {"7d":"prev 7 days", "30d":"prev 30 days", "week":"prev week"}[r];
  return {kind:"day", from:R.from - len*DAY, to:R.from - DAY, label:lab};
}

function buckets(R){
  const out = [];
  if (R.kind === "day"){ for (let t = R.from; t <= R.to; t += DAY) out.push(iso(t)); return out; }
  let y = new Date(R.from).getUTCFullYear(), m = new Date(R.from).getUTCMonth();
  while (Date.UTC(y, m, 1) <= R.to){ out.push(y + "-" + pad(m+1)); m++; if (m > 11){ m = 0; y++; } }
  return out;
}

function labelFor(k, R){
  if (R.kind === "month"){ const p = k.split("-").map(Number);
    return state.range === "all" ? [MON[p[1]-1], String(p[0])] : MON[p[1]-1]; }
  const d = new Date(parse(k));
  if (state.range === "month") return String(d.getUTCDate());
  if (state.range === "30d") return d.getUTCDate() + " " + MON[d.getUTCMonth()];
  return [DOW[d.getUTCDay()], d.getUTCDate() + " " + MON[d.getUTCMonth()]];
}

function fullFor(k, R){
  if (R.kind === "month")
    return new Date(parse(k + "-01")).toLocaleDateString("en-GB", {month:"long", year:"numeric", timeZone:"UTC"});
  return new Date(parse(k)).toLocaleDateString("en-GB", {weekday:"short", day:"numeric", month:"short", year:"numeric", timeZone:"UTC"});
}

function series(key, R, keys){
  const M = D.metrics[key], len = R.kind === "day" ? 10 : 7, g = {};
  for (const r of M.rows){ const k = r[0].slice(0, len); (g[k] = g[k] || []).push(r); }
  const v = [], lo = [], hi = [], stages = SLEEP_STAGES.map(() => []);
  for (const k of keys){
    const rs = g[k];
    if (!rs){
      v.push(null); lo.push(null); hi.push(null);
      if (M.kind === "sleep") stages.forEach(values => values.push(null));
      continue;
    }
    v.push(rs.reduce((a, r) => a + r[1], 0) / rs.length);
    if (M.kind === "sleep") stages.forEach((values, i) =>
      values.push(rs.reduce((a, row) => a + row[i + 2], 0) / rs.length));
    if (M.kind === "avg"){ lo.push(Math.min(...rs.map(r => r[2]))); hi.push(Math.max(...rs.map(r => r[3]))); }
  }
  return {v, lo, hi, stages};
}

function stats(key, R){
  const M = D.metrics[key], a = iso(R.from), b = iso(R.to);
  const rs = M.rows.filter(r => r[0] >= a && r[0] <= b);
  if (!rs.length) return null;
  const mean = rs.reduce((s, r) => s + r[1], 0) / rs.length;
  if (M.kind === "sleep") return {main:mean};
  if (M.kind === "sum"){
    const total = rs.reduce((s, r) => s + r[1], 0);
    return {main:mean, total:total, best:Math.max(...rs.map(r => r[1]))};
  }
  return {main:mean, lo:Math.min(...rs.map(r => r[2])), hi:Math.max(...rs.map(r => r[3]))};
}

// +/- versus the previous period. good: 1 = higher is better, -1 = lower is better, 0 = neutral.
function deltaHtml(cur, prev, d, good, label, unit){
  if (!label) return "";
  if (cur == null || prev == null) return '<div class="dl flat">no data<span>for ' + label + '</span></div>';
  const diff = cur - prev;
  if (Math.abs(diff) < Math.pow(10, -(d || 0)) / 2) return '<div class="dl flat">No change<span>vs ' + label + '</span></div>';
  const sign = diff > 0 ? "+" : "-";
  const pct = prev !== 0 ? " (" + sign + fmt(Math.abs(diff / prev * 100), 1) + "%)" : "";
  const cls = good === 0 ? "flat" : (diff * good > 0 ? "up" : "down");
  const arrow = diff > 0 ? "&#9650;" : "&#9660;";
  return '<div class="dl ' + cls + '">' + arrow + " " + sign + fmt(Math.abs(diff), d) + (unit || "") + pct +
         '<span>vs ' + label + "</span></div>";
}

function renderNav(){
  const n = $("nav"); n.innerHTML = "";
  if (detailMetric){
    const link = document.createElement("a");
    link.href = "/";
    link.className = "dashboard-link";
    link.textContent = "Overview";
    n.appendChild(link);
    return;
  }
  [["overview","Overview"],["workouts","Workouts"]].forEach(x => {
    const b = document.createElement("button");
    b.textContent = x[1]; b.className = state.tab === x[0] ? "on" : "";
    b.setAttribute("aria-pressed", String(state.tab === x[0]));
    b.onclick = () => { state.tab = x[0]; render(); };
    n.appendChild(b);
  });
}

function renderControls(){
  const seg = $("seg"); seg.innerHTML = "";
  for (const x of RANGES){
    const b = document.createElement("button");
    b.textContent = x[1]; b.className = state.range === x[0] ? "on" : "";
    b.setAttribute("aria-pressed", String(state.range === x[0]));
    b.onclick = () => { state.range = x[0]; render(); };
    seg.appendChild(b);
  }
  $("lbl").checked = state.labels;
  const sel = $("sel");
  if (state.range === "month"){
    sel.style.display = "";
    sel.innerHTML = D.months.map(m => { const p = m.split("-");
      return '<option value="' + m + '"' + (m === state.month ? " selected" : "") + '>' + MON[p[1]-1] + " " + p[0] + "</option>"; }).join("");
    sel.onchange = () => { state.month = sel.value; render(); };
  } else if (state.range === "year"){
    sel.style.display = "";
    sel.innerHTML = D.years.map(y => '<option value="' + y + '"' + (y === state.year ? " selected" : "") + '>' + y + "</option>").join("");
    sel.onchange = () => { state.year = Number(sel.value); render(); };
  } else sel.style.display = "none";
}

function renderOverview(R){
  const previous = prevRange(R);
  $("overview-period").textContent = nice(R.from) + " – " + nice(R.to) +
    (R.kind === "month" ? " · Monthly summaries" : " · Daily summaries");

  const grid = $("overview-grid");
  for (const metric of OVERVIEW){
    const id = "metric-" + metric.key;
    if (charts[id]){
      charts[id].destroy();
      delete charts[id];
    }
  }
  grid.replaceChildren();
  const sections = {};
  for (const name of ["Activity", "Heart & fitness", "Sleep"]){
    const section = document.createElement("section");
    section.className = "overview-section";
    const title = document.createElement("h2");
    title.textContent = name;
    const cards = document.createElement("div");
    cards.className = name === "Sleep" ? "overview-grid overview-grid-wide" : "overview-grid";
    section.appendChild(title);
    section.appendChild(cards);
    grid.appendChild(section);
    sections[name] = cards;
  }

  for (const metric of OVERVIEW){
    const {key, label, color, type, decimals, good} = metric;
    const M = D.metrics[key];
    const current = stats(key, R);
    const prior = previous ? stats(key, previous) : null;
    const id = "metric-" + key;
    const heading = current ? fmt(current.main, decimals) : "—";
    const unit = M.unit + (M.kind === "sum" ? " / day" : type === "sleep" ? " / night" : " avg");
    let detail = "";
    if (current && M.kind === "avg"){
      detail = "Recorded range " + fmt(current.lo, decimals) + "–" + fmt(current.hi, decimals) + " " + M.unit;
    }
    const comparison = current && prior
      ? deltaHtml(current.main, prior.main, decimals, good, previous.label, "") : "";
    const card = document.createElement("section");
    card.className = "metric-card";
    card.style.setProperty("--metric-color", color);
    card.setAttribute("aria-labelledby", id + "-title");
    card.innerHTML = '<div class="metric-card-heading"><h3 class="metric-title" id="' + id +
      '-title"><span class="metric-dot" aria-hidden="true"></span>' + label +
      '</h3></div><div class="metric-summary"><div><span class="metric-value">' + heading +
      '</span><span class="metric-unit"></span><div class="metric-detail"></div></div>' + comparison +
      '</div><div class="metric-chart"></div>';
    card.querySelector(".metric-unit").textContent = unit;
    card.querySelector(".metric-detail").textContent = detail;
    const link = document.createElement("a");
    link.className = "metric-details-link";
    link.textContent = ">";
    link.setAttribute("aria-label", "Open " + label + " details in a new tab");
    link.href = metricUrl(key);
    link.target = "_blank";
    link.rel = "noopener";
    card.querySelector(".metric-card-heading").appendChild(link);
    sections[M.kind === "sum" ? "Activity" : type === "sleep" ? "Sleep" : "Heart & fitness"].appendChild(card);
    drawOverviewMetric(card, card.querySelector(".metric-chart"), id, metric, R, current,
      bucket => window.open(metricUrl(key, bucket), "_blank", "noopener"));
  }
}

function drawOverviewMetric(card, plot, id, metric, R, current, onBucket){
  const {key, label, color, type, decimals} = metric;
  const M = D.metrics[key];
  if (!current){
    plot.innerHTML = '<div class="empty">No data in this period</div>';
    return;
  }
  const keys = buckets(R);
  const labels = keys.map(key => labelFor(key, R));
  const dates = keys.map(key => fullFor(key, R));
  const canvas = document.createElement("canvas");
  canvas.id = id;
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", label + (type === "range" ? " recorded low, high and average" : " trend"));
  plot.appendChild(canvas);
  const values = series(key, R, keys);
  const bar = {type:"bar", backgroundColor:color, borderRadius:5, borderSkipped:false, maxBarThickness:27};
  const line = {type:"line", borderColor:color, backgroundColor:color, borderWidth:2,
    pointRadius:keys.length > 35 ? 2 : 3.5, pointHoverRadius:5, spanGaps:false};
  let datasets;
  if (type === "range"){
    const bounds = values.lo.map((low, i) => low == null ? null : [low, values.hi[i]]);
    datasets = [
      {...line, label:"Average", data:values.v, showLine:false, order:0},
      {...bar, label:"Recorded range", data:bounds, backgroundColor:color + "55", maxBarThickness:9, order:1}
    ];
  } else if (type === "sleep"){
    const legend = document.createElement("div");
    legend.className = "sleep-legend";
    datasets = SLEEP_STAGES.flatMap((stage, i) => {
      if (!values.stages[i].some(value => value > 0)) return [];
      const key = document.createElement("span");
      key.innerHTML = '<i aria-hidden="true" style="background:' + stage.color + '"></i>' + stage.label;
      legend.appendChild(key);
      return [{...bar, label:stage.label, backgroundColor:stage.color, borderRadius:3, data:values.stages[i]}];
    });
    card.appendChild(legend);
  } else {
    datasets = [{...(type === "bar" ? bar : line), label, data:values.v}];
  }

  charts[id] = new Chart(canvas, {
    data:{labels, datasets},
    options:{
      responsive:true, maintainAspectRatio:false, animation:false,
      interaction:{mode:"index", intersect:false},
      onClick:onBucket ? (_event, points) => {
        if (points.length) onBucket(keys[points[0].index]);
      } : undefined,
      layout:{padding:{top:state.overviewLabels ? 19 : 5, right:8}},
      plugins:{legend:{display:false}, metricAverage:{value:current.main}, pointValues:{enabled:state.overviewLabels, values:values.v, decimals},
        tooltip:{filter:item => type !== "sleep" || item.raw > 0, callbacks:{
        title:items => dates[items[0].dataIndex],
        footer:items => type === "sleep" && items.length ? "Time asleep: " + fmt(values.v[items[0].dataIndex], decimals) + " h" : "",

        label:item => {
          const value = Array.isArray(item.raw)
            ? item.raw.map(n => fmt(n, decimals)).join("–") : fmt(item.raw, decimals);
          return item.dataset.label + ": " + value + " " + M.unit;
        }
      }}},
      scales:{
        x:{offset:true, stacked:type === "sleep", grid:{display:false}, border:{display:false},
           ticks:{autoSkip:true, maxTicksLimit:7, maxRotation:0, color:"#626269", font:{size:11}}},
        y:{stacked:type === "sleep", beginAtZero:type === "bar" || type === "sleep", grace:type === "bar" ? 0 : "6%", grid:{color:"#eeeef2", drawTicks:false},
           border:{display:false}, ticks:{maxTicksLimit:4, padding:8, color:"#626269", font:{size:11}}}
      }
    }
  });
}

function metricUrl(key, bucket){
  const params = new URLSearchParams({metric:key, range:state.range, month:state.month, year:state.year});
  if (bucket?.length === 7){
    params.set("range", "month");
    params.set("month", bucket);
  } else if (bucket){
    params.set("day", bucket);
  }
  if (state.overviewLabels) params.set("labels", "1");
  return "/?" + params.toString();
}

function renderMetricPage(range){
  const {key, label, type, decimals} = detailMetric;
  const M = D.metrics[key];
  const current = stats(key, range);
  const id = "metric-page-chart";
  if (charts[id]){
    charts[id].destroy();
    delete charts[id];
  }
  const content = $("metric-page-content");
  content.replaceChildren();
  $("metric-page-title").textContent = label;
  $("metric-page-period").textContent = nice(range.from) + " – " + nice(range.to);
  const from = iso(range.from), to = iso(range.to);
  const rows = M.rows.filter(row => row[0] >= from && row[0] <= to);
  if (current){
    const summary = document.createElement("p");
    summary.className = "overview-period";
    const coverage = type === "sleep" ? "nights with sleep data" : key === "workout_minutes" ?
      "days with logged workout time" : "days with recorded data";
    const count = key === "workout_minutes" ? rows.filter(row => row[1] > 0).length : rows.length;
    summary.textContent = fmt(count) + " " + coverage;
    if (["steps","energy","distance"].includes(key)){
      const best = rows.reduce((highest, row) => row[1] > highest[1] ? row : highest);
      summary.textContent += " · Highest day " + nice(parse(best[0])) + " · " + fmt(best[1], decimals) + " " + M.unit;
    }
    content.appendChild(summary);
  }
  const plot = document.createElement("div");
  plot.className = "metric-chart";
  content.appendChild(plot);
  drawOverviewMetric(content, plot, id, detailMetric, range, current, bucket => {
    if (range.kind === "month"){
      state.range = "month";
      state.month = bucket;
      detailDay = null;
      render();
    } else {
      detailDay = bucket;
      renderMetricPage(range);
    }
  });
  if (!rows.length) return;

  const columns = ["Date", type === "sleep" ? "Time asleep" : "Value"];
  if (M.kind === "avg") columns.push("Recorded low", "Recorded high");
  if (type === "sleep") columns.push(...SLEEP_STAGES.map(stage => stage.label));
  const sessions = new Map();
  if (key === "workout_minutes"){
    columns.push("Logged workouts");
    for (const session of D.workouts){
      if (session[0] < from || session[0] > to) continue;
      if (!sessions.has(session[0])) sessions.set(session[0], []);
      sessions.get(session[0]).push(session[2] + (session[3] == null ? "" : " · " + fmtDur(session[3])));
    }
  }

  const table = document.createElement("table");
  const head = table.createTHead().insertRow();
  for (const title of columns){
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = title;
    head.appendChild(cell);
  }
  const body = table.createTBody();
  const wrapper = document.createElement("div");
  wrapper.className = "tbl";
  wrapper.tabIndex = 0;
  wrapper.setAttribute("aria-label", label + " daily breakdown");
  wrapper.appendChild(table);
  content.appendChild(wrapper);
  let selectedRow;
  for (const [day, ...values] of rows.slice().reverse()){
    const row = body.insertRow();
    if (day === detailDay){
      selectedRow = row;
      row.className = "selected";
      row.setAttribute("aria-current", "date");
    }
    row.insertCell().textContent = nice(parse(day));
    for (const value of values) row.insertCell().textContent = fmt(value, decimals) + " " + M.unit;
    if (key === "workout_minutes"){
      row.insertCell().textContent = (sessions.get(day) || []).join(" / ") || "—";
    }
  }
  if (selectedRow) wrapper.scrollTop = selectedRow.offsetTop - body.offsetTop;
}

function workoutRate(w){
  return w[6] != null && w[3] > 0 ? w[6] / w[3] : null;
}

function workoutPlot(id, config){
  if (charts[id]){
    charts[id].destroy();
    delete charts[id];
  }
  const plot = $(id);
  plot.replaceChildren();
  if (!config.values.some(value => value != null)){
    plot.innerHTML = '<div class="empty">No recorded data in this period</div>';
    return;
  }
  const canvas = document.createElement("canvas");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", config.label);
  plot.appendChild(canvas);
  const bars = config.type === "bar";
  charts[id] = new Chart(canvas, {
    type:config.type,
    data:{labels:config.labels, datasets:[{
      label:config.label, data:config.values, backgroundColor:config.color, borderColor:config.color,
      borderRadius:6, borderSkipped:false, maxBarThickness:30,
      showLine:config.showLine, spanGaps:false, pointRadius:config.values.length > 40 ? 2 : 4,
      borderWidth:bars ? 0 : 2
    }]},
    options:{
      responsive:true, maintainAspectRatio:false, animation:false,
      layout:{padding:{top:state.labels ? 19 : 5, right:8}},
      interaction:{mode:"index", intersect:false},
      onClick:config.sessions ? (_event, points) => {
        if (points.length) showWorkout(config.sessions[points[0].index]);
      } : undefined,
      plugins:{legend:{display:false}, pointValues:{enabled:state.labels, values:config.values, decimals:config.decimals},
        tooltip:{callbacks:{
          title:items => config.dates[items[0].dataIndex],
          label:item => fmt(item.raw, config.decimals) + " " + config.unit,
          afterLabel:item => config.extra ? config.extra(item.dataIndex) : ""
        }}},
      scales:{
        x:{offset:true, grid:{display:false}, border:{display:false},
          ticks:{autoSkip:true, maxTicksLimit:7, maxRotation:0, color:"#626269", font:{size:11}}},
        y:{beginAtZero:bars, grace:bars ? 0 : "6%", grid:{color:"#eeeef2", drawTicks:false},
          border:{display:false}, ticks:{maxTicksLimit:5, padding:8, color:"#626269", font:{size:11}}}
      }
    }
  });
}

function showWorkout(w){
  $("workout-detail-title").textContent = w[2];
  $("workout-detail-date").textContent = nice(parse(w[0])) + " · " + w[1];
  const fields = [
    ["Duration", w[3] == null ? "—" : fmtDur(w[3])],
    ["Workout energy", w[6] == null ? "—" : fmt(w[6]) + " kcal"],
    ["Energy per minute", workoutRate(w) == null ? "—" : fmt(workoutRate(w), 1) + " kcal/min"],
    ["Distance", w[4] == null ? "—" : fmt(w[4], 2) + " " + (w[5] || "")],
    ["Average heart rate", w[7] == null ? "—" : fmt(w[7]) + " bpm"],
    ["Peak heart rate", w[8] == null ? "—" : fmt(w[8]) + " bpm"]
  ];
  const list = $("workout-detail-values");
  list.replaceChildren();
  for (const [label, value] of fields){
    const term = document.createElement("dt"), detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value;
    list.append(term, detail);
  }
  $("workout-detail").showModal();
}

function renderWorkoutCalendar(R, selected){
  const latest = Math.min(R.to, parse(D.end));
  const months = buckets({kind:"month", from:R.from, to:Math.max(R.from, latest)});
  const rangeId = R.from + ":" + R.to;
  if (state.calendarRange !== rangeId || !months.includes(state.calendarMonth)){
    state.calendarRange = rangeId;
    state.calendarMonth = months[months.length - 1];
  }

  const picker = $("workout-calendar-month");
  picker.replaceChildren(...months.map(month => new Option(fullFor(month, {kind:"month"}), month)));
  picker.value = state.calendarMonth;
  picker.disabled = months.length === 1;
  picker.onchange = () => { state.calendarMonth = picker.value; renderWorkoutCalendar(R, selected); picker.focus(); };

  const calendar = $("workout-calendar");
  calendar.replaceChildren();
  for (const weekday of [...DOW.slice(1), DOW[0]]){
    const heading = document.createElement("span");
    heading.className = "calendar-weekday";
    heading.setAttribute("aria-hidden", "true");
    heading.textContent = weekday;
    calendar.appendChild(heading);
  }

  const selectedDays = new Map();
  for (const workout of selected){
    const day = workout[0], duration = workout[3];
    if (duration != null) selectedDays.set(day, (selectedDays.get(day) || 0) + duration);
    else if (!selectedDays.has(day)) selectedDays.set(day, null);
  }

  const [year, month] = state.calendarMonth.split("-").map(Number);
  const first = Date.UTC(year, month - 1, 1);
  const last = Date.UTC(year, month, 0);
  for (let i = 0; i < mondayOffset(first); i++){
    const spacer = document.createElement("span");
    spacer.setAttribute("aria-hidden", "true");
    calendar.appendChild(spacer);
  }
  for (let day = first; day <= last; day += DAY){
    const inRange = day >= R.from && day <= latest;
    const key = iso(day);
    const raw = selectedDays.has(key) ? selectedDays.get(key) : 0;
    const minutes = raw == null ? null : Math.round(raw);
    const level = minutes >= 90 ? 4 : minutes >= 60 ? 3 : minutes >= 30 ? 2 : minutes > 0 ? 1 : 0;
    const description = !inRange ? "Outside the selected data range" :
      minutes == null ? "Workout duration unavailable" : minutes + " workout min";
    const cell = document.createElement("div");
    cell.className = "calendar-day " + (inRange && minutes != null ? "heat-" + level : "calendar-outside");
    cell.setAttribute("role", "listitem");
    cell.setAttribute("aria-label", nice(day) + " · " + description);
    cell.title = nice(day) + " · " + description;
    const number = document.createElement("span");
    number.textContent = new Date(day).getUTCDate();
    cell.appendChild(number);
    if (state.labels && inRange && minutes > 0){
      const label = document.createElement("span");
      label.className = "calendar-minutes";
      label.textContent = minutes + "m";
      cell.appendChild(label);
    }
    calendar.appendChild(cell);
  }
}

function renderWorkouts(R){
  const from = iso(R.from), to = iso(R.to);
  const all = D.workouts.filter(w => w[0] >= from && w[0] <= to);
  const types = [...new Set(D.workouts.map(w => w[2]))].sort();
  const picker = $("wtype");
  picker.replaceChildren(new Option("All types", ""), ...types.map(type => new Option(type, type)));
  picker.value = state.wtype;
  picker.onchange = () => { state.wtype = picker.value; renderWorkouts(R); };
  const selected = all.filter(w => !state.wtype || w[2] === state.wtype);
  $("workout-period").textContent = nice(R.from) + " – " + nice(R.to) +
    (state.wtype ? " · " + state.wtype : "");

  const sum = (rows, field) => {
    const values = rows.map(w => w[field]).filter(value => value != null);
    return values.length ? values.reduce((a, b) => a + b, 0) : null;
  };
  const minutes = sum(selected, 3);
  const measured = selected.filter(w => w[3] != null).length;
  const energy = sum(selected, 6);
  const summary = [
    ["Total workout time", minutes == null ? "—" : fmtDur(minutes)],
    ["Average session length", measured ? fmtDur(minutes / measured) : "—"],
    ["Total workout energy", energy == null ? "—" : fmt(energy) + " kcal"]
  ];
  $("workout-summary").innerHTML = summary.map(([label, value]) =>
    '<div class="metric-card"><h2 class="metric-title">' + label + '</h2><div class="metric-value">' + value + '</div></div>').join("");

  const mix = $("workout-mix");
  mix.replaceChildren();
  const byType = new Map();
  for (const w of all){
    if (w[3] != null) byType.set(w[2], (byType.get(w[2]) || 0) + w[3]);
  }
  const total = sum(all, 3);
  if (!total) mix.textContent = "No workout time recorded";
  else for (const [type, duration] of [...byType].sort((a,b) => b[1] - a[1])){
    if (duration <= 0) continue;
    const share = duration / total * 100;
    const button = document.createElement("button");
    button.className = "mix-item";
    button.setAttribute("aria-pressed", String(state.wtype === type));
    const name = document.createElement("span");
    name.textContent = type;
    button.appendChild(name);
    button.insertAdjacentHTML("beforeend", "<span>" + fmtDur(duration) + " · " + fmt(share, 1) +
      '%</span><span class="mix-track"><i class="mix-fill" style="width:' + share + '%"></i></span>');
    button.onclick = () => { state.wtype = state.wtype === type ? "" : type; renderWorkouts(R); };
    mix.appendChild(button);
  }

  const keys = buckets(R), monthly = R.kind === "month";
  const labels = keys.map(key => labelFor(key, R));
  const dates = keys.map(key => fullFor(key, R));
  const grouped = new Map();
  for (const w of selected){
    const key = monthly ? w[0].slice(0,7) : w[0];
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(w);
  }
  $("workout-time-unit").textContent = monthly ? "Total hours per month" : "Total minutes per day";
  $("workout-energy-unit").textContent = monthly ? "Recorded workout kcal per month" : "Recorded workout kcal per day";
  workoutPlot("workout-time", {type:"bar", label:"Workout duration", color:"#30a46c",
    values:keys.map(key => {
      const value = sum(grouped.get(key) || [], 3);
      return value == null ? null : monthly ? value / 60 : value;
    }),
    labels, dates, decimals:monthly ? 1 : 0, unit:monthly ? "h" : "min"});
  workoutPlot("workout-energy", {type:"bar", label:"Workout energy", color:"#ff9500",
    values:keys.map(key => sum(grouped.get(key) || [], 6)), labels, dates, decimals:0, unit:"kcal"});
  const heart = selected;
  workoutPlot("workout-heart", {type:"line", label:"Average workout heart rate", color:"#ff2d55",
    sessions:heart, showLine:false, values:heart.map(w => w[7]), labels:heart.map(w => labelFor(w[0], {kind:"day"})),
    dates:heart.map(w => nice(parse(w[0])) + " " + w[1] + " · " + w[2]), decimals:0, unit:"bpm avg",
    extra:i => heart[i][8] == null ? "" : "Peak: " + heart[i][8] + " bpm"});
  $("workout-vo2-note").textContent = (monthly ? "Monthly averages" : "Daily readings") + " · All recorded VO₂ max values";
  workoutPlot("workout-vo2", {type:"line", label:"VO₂ max across all records", color:"#008b8b",
    showLine:true, values:series("vo2", R, keys).v, labels, dates, decimals:1, unit:D.metrics.vo2.unit});

  renderWorkoutCalendar(R, selected);

  const sort = $("workout-sort");
  sort.value = state.wsort;
  sort.onchange = () => { state.wsort = sort.value; renderWorkoutLog(selected); };
  renderWorkoutLog(selected);
}

function renderWorkoutLog(selected){
  const sortValue = {
    duration:w => w[3], energy:w => w[6], rate:workoutRate, avgHr:w => w[7], peakHr:w => w[8]
  }[state.wsort];
  const rows = state.wsort === "oldest" ? selected.slice() : selected.slice().reverse();
  if (sortValue) rows.sort((a,b) => (sortValue(b) ?? -Infinity) - (sortValue(a) ?? -Infinity));
  $("wsum").textContent = rows.length ? "Select a session to see its details" : "No workouts in this period";
  const tbody = $("wbody");
  tbody.replaceChildren();
  for (const w of rows){
    const row = document.createElement("tr");
    const values = [
      nice(parse(w[0])) + ", " + w[1], w[2], w[3] == null ? "—" : fmtDur(w[3]),
      w[6] == null ? "—" : fmt(w[6]) + " kcal",
      workoutRate(w) == null ? "—" : fmt(workoutRate(w), 1),
      w[4] == null ? "—" : fmt(w[4], 2) + " " + (w[5] || ""), fmt(w[7]), fmt(w[8])
    ];
    values.forEach((value, i) => {
      const cell = document.createElement("td");
      if (i === 1){
        const button = document.createElement("button");
        button.className = "session-link";
        button.textContent = value;
        button.onclick = () => showWorkout(w);
        cell.appendChild(button);
      } else cell.textContent = value;
      row.appendChild(cell);
    });
    tbody.appendChild(row);
  }
}

function render(){
  const R = getRange();
  $("workout-controls").hidden = !!detailMetric || state.tab === "overview";
  $("overview-controls").hidden = !detailMetric && state.tab !== "overview";
  $("overview-labels").checked = state.overviewLabels;
  renderNav(); renderControls();
  $("ov").hidden = !!detailMetric || state.tab !== "overview";
  $("wk").hidden = !!detailMetric || state.tab !== "workouts";
  $("metric-page").hidden = !detailMetric;
  if (detailMetric) renderMetricPage(R);
  else if (state.tab === "overview") renderOverview(R);
  else renderWorkouts(R);
}

$("overview-labels").onchange = () => { state.overviewLabels = $("overview-labels").checked; render(); };
$("lbl").onchange = () => { state.labels = $("lbl").checked; render(); };

fetch("/api/all").then(r => r.json()).then(data => {
  D = data;
  if (D.demo){
    $("demo-notice").hidden = false;
    state.range = "month";
  }
  const s = D.start.split("-").map(Number), e = D.end.split("-").map(Number);
  D.months = []; D.years = [];
  for (let y = e[0], m = e[1]; y > s[0] || (y === s[0] && m >= s[1]); ){
    D.months.push(y + "-" + pad(m)); m--; if (m < 1){ m = 12; y--; }
  }
  for (let y = e[0]; y >= s[0]; y--) D.years.push(y);
  state.month = D.months[0]; state.year = D.years[0];
  if (detailMetric){
    const range = query.get("range");
    const month = query.get("month");
    const year = Number(query.get("year"));
    if (RANGES.some(([key]) => key === range)) state.range = range;
    if (D.months.includes(month)) state.month = month;
    if (D.years.includes(year)) state.year = year;
    state.overviewLabels = query.get("labels") === "1";
    document.title = detailMetric.label + " | Personal Health Dashboard";
  }
  render();
});
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/api/all":
            body, ctype = DATA, "application/json"
        elif path == "/":
            body, ctype = PAGE.encode("utf-8"), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def port_number(value):
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("use a port number from 1 to 65535") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("use a port number from 1 to 65535")
    return port


def serve(parser, port):
    url = f"http://localhost:{port}"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as error:
        if error.errno in (errno.EADDRINUSE, 10048) or getattr(error, "winerror", None) == 10048:
            parser.exit(1, f"Port {port} is already in use. Stop the other app or run python app.py --port 8003.\n")
        raise
    with server:
        print(f"Dashboard running at {url}  (Ctrl+C to stop)")
        webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the local Personal Health Dashboard.")
    parser.add_argument("--demo", action="store_true", help="Use the fictional demo database.")
    parser.add_argument("--port", type=port_number, default=8002, help="Local HTTP port (default: 8002).")
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent
    personal_db = folder / "health.db"
    demo = args.demo or not personal_db.is_file()
    database = folder / "demo.db" if demo else personal_db
    if demo and not database.is_file():
        print("Preparing fictional demo data...", flush=True)
        result = subprocess.run([sys.executable, str(folder / "parse.py"), "--demo"])
        if result.returncode:
            parser.exit(result.returncode, "Could not prepare the demo database.\n")

    print("Loading " + ("fictional demo data..." if demo else "your local data..."))
    data = build(database)
    data["demo"] = demo
    DATA = json.dumps(data).encode()
    serve(parser, args.port)
