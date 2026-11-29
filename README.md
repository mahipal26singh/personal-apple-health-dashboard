# Personal Health Dashboard

A local dashboard for exploring Apple Health data from your iPhone and Apple Watch. See activity, sleep, heart metrics, and logged workouts in your browser, using a database stored on your own computer.

## Why I built it

I wanted one place to look at longer-term trends across the data my watch and phone were already collecting. I wanted to see how my steps and sleep changed over time, then drill into a particular day or compare workouts of the same type without switching between views.

I also wanted the workout comparisons to make sense across activities. Distance is useful when I’m reviewing a run, but it tells me little about a HIIT session. The Workouts tab uses logged minutes to show when and how long I trained, and keeps distance in the individual workout log where it has context.

## What you can explore

| View | What you can do |
| --- | --- |
| **Overview** | See steps, active energy, walking and running distance, logged workout minutes, heart rate, resting heart rate, HRV, VO₂ max, and sleep stages where recorded. |
| **Metric details** | Use the **>** on any Overview card to open a larger chart and daily breakdown in a new tab. Its date controls are independent of Overview. |
| **Workouts** | Filter by activity type. Compare logged time, workout energy, and session heart rate. Use the monthly heat map to see workout minutes by day, or review the separate VO₂ max trend. |
| **Workout log** | Sort individual sessions by date, duration, energy, kcal/min, or heart rate. Open a session to see the details available for that workout. |

Choose **Last 7 days**, **Last 30 days**, **This week**, **Month**, **Year**, or **All time**. The recent ranges use the latest day in the imported data as their reference. The **Data labels** switch shows values directly on charts where space allows. Overview charts also include a dotted average line.

## Why it’s easy to use

- **Two main views.** Start with Overview for daily health trends or go to Workouts to compare logged sessions.
- **Consistent filters.** Pick a date range once to update the dashboard you’re looking at. Open a metric in a separate tab to explore a different period.
- **Runs in a browser.** Setup uses Python and a local database file. There’s no database server, app account, or cloud deployment to configure.

## Try the fictional demo

The included Apple Health–format demo covers all 31 days of October 2026. It includes day-to-day activity, a range of sleep stages, heart and cardio fitness readings, rest days, and multiple workout types with duration, energy, and session heart rate. All records are fictional.

On Windows, double-click `Start Demo.bat`. From a terminal in the project folder, run:

```sh
python app.py
```

Open [localhost:8002](http://localhost:8002) if the browser does not open automatically. The demo opens in the **Month** view. Try switching to **Last 7 days**, opening a metric detail tab, and filtering the workout calendar to **Running** or **High Intensity Interval Training**.

On first launch without a personal database, the app imports the included demo automatically. If you’ve already imported your own data, run `python app.py --demo` to open the demo.

The demo uses `demo_export.xml` and writes to `demo.db`. Stop the demo with **Ctrl+C** before launching your own data on the same port.

## Use your own Apple Health data

You’ll need Python 3, a web browser, and an Apple Health export. The browser needs access to jsDelivr to load Chart.js. The Python application uses standard-library modules.

### 1. Export your Apple Health data

On your iPhone, open **Health**, go to **Summary**, tap your profile picture or initials, and choose **Export All Health Data**. Transfer the export to your computer, unzip it, and put the extracted `export.xml` in the project folder beside `parse.py` and `app.py`. [Apple’s guide to exporting Health data](https://support.apple.com/en-me/guide/iphone/iph5ede58c3d/ios)

### 2. Build the local database

Open a terminal in the project folder and run:

```sh
python parse.py
```

This creates `health.db` from `export.xml`. Wait for the importer to finish before starting the app.

### 3. Open the dashboard

```sh
python app.py
```

On Windows, you can also double-click `Start Dashboard.bat` after importing. The app opens [localhost:8002](http://localhost:8002). Press **Ctrl+C** in the terminal to stop it. Use `python3` if that’s the command your system uses for Python 3.

### Refresh your data

Stop the app, replace `export.xml` with a fresh export, rerun `python parse.py`, and start the app again. The importer rebuilds the dashboard’s database tables each time. Keep a copy of the existing database if you want to preserve that particular import.

## How it works

```text
Apple Health export (export.xml)
        ↓ Python import (parse.py)
Local SQLite database (health.db)
        ↓ Python queries and local HTTP server (app.py)
Browser dashboard (HTML, CSS, JavaScript, and Chart.js)
```

- **Python** imports the XML, prepares chart data, and serves the dashboard on your computer.
- **SQLite** stores the imported records and workouts in a single local file. The app queries it for daily metrics and session details.
- **Chart.js** draws the bars and trends in the browser. The monthly workout heat map uses HTML and CSS.

## How to read the numbers

- **Workout minutes** come from logged workout sessions. **Workout energy** is the energy available for those sessions. **Active energy** on Overview covers activity throughout the day.
- **Overview and Workouts aggregate differently.** Overview’s longer ranges show monthly summaries of daily values. Workouts shows total logged time and recorded workout energy per month in Year and All time.
- **Missing readings depend on the export.** Sleep stages, session heart rate, and VO₂ max are shown where records exist. VO₂ max is a separate trend across recorded readings.

## Privacy

The app serves your dashboard on your own computer. Chart.js loads from a public CDN, while your health records are served by the local Python app. Keep `export.xml`, `health.db`, and any screenshots containing personal readings out of public commits. The included fictional demo can be used for screenshots or recordings you plan to share.

