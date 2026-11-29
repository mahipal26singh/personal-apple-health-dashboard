# Personal Apple Health Dashboard

A dashboard for Apple Health data from your iPhone and Apple Watch. Use it to see your steps, sleep, heart metrics, and workouts in one place. It runs in a browser on your own computer.

[See the screenshots](#see-the-dashboard) · [Try the demo](#try-the-demo) · [Use your own data](#use-your-own-apple-health-data)

## Why I built it

I wanted an easier way to see patterns in the data my phone and watch were already collecting. I wanted to see how my sleep and activity changed over time, then check the details for one day or compare workouts of the same kind.

Distance is useful for a run, but it tells me very little about a HIIT session. I use workout minutes on the calendar so I can see both kinds of training in the same view. Distance is still available in the workout log when it was recorded.

## See the dashboard

These screenshots show the fictional October 2026 demo.

### Overview

See activity, heart metrics, and sleep for the selected dates.

![Overview showing daily activity, heart metrics, and sleep stages](screenshots/overview.png)

### Workouts

See workout time and energy, the monthly calendar, and the sortable workout log.

![Workouts showing charts, a monthly heat map, and the workout log](screenshots/workouts.png)

## Try the demo

The project includes fictional data for all 31 days of October 2026. You can try every view before importing your own health data.

1. Install [Python 3](https://www.python.org/downloads/) if it is missing.
2. On the GitHub project page, choose **Code → Download ZIP**. Unzip the file.
3. Open Command Prompt or Terminal in the extracted folder. On Windows, open the folder in File Explorer, type `cmd` in the address bar, and press **Enter**.
4. Run:

   ```sh
   python app.py
   ```

5. Wait for the demo to open in your browser. If it does not open, go to [localhost:8002](http://localhost:8002) while the app is running. This address opens the app on your computer.

On the first run, the app reads `demo_export.xml` and creates a local SQLite file called `demo.db`. You can also double-click `Start Demo.bat` on Windows. If your computer uses `python3`, use that in place of `python`.

If you have already imported personal data, run `python app.py --demo` to open the fictional demo again. To stop the app, press **Ctrl+C** in the terminal. If port 8002 is busy, use `python app.py --port 8003` and open [localhost:8003](http://localhost:8003).

## What you can do

- **Overview.** See steps, active energy, walking and running distance, logged workout minutes, heart rate, resting heart rate, heart rate variability (HRV), VO₂ max, and time asleep with sleep stages where available.
- **Daily details.** Select the **>** on an Overview card to open that metric in a new browser tab. You can change its dates and see the daily values without changing your main dashboard.
- **Workouts.** Filter by activity type, such as Running or HIIT. See workout time, energy, and heart rate. Use the monthly heat map to see how many minutes you logged each day. VO₂ max has its own chart.
- **Workout log.** Sort sessions by date, duration, energy, energy per minute, or heart rate. Select a session to see the details Apple Health recorded for it.

Use the date filters to switch between **Last 7 days**, **Last 30 days**, **This week**, **Month**, **Year**, and **All time**. Recent ranges use the latest date in your imported data. Weeks start on Monday. Turn on **Data labels** to show values where there is room. Dotted lines on Overview show the average for the selected dates.

## Use your own Apple Health data

1. On your iPhone, open **Health → Summary**. Tap your profile picture or initials and choose **Export All Health Data**. [Apple’s export guide](https://support.apple.com/en-me/guide/iphone/iph5ede58c3d/ios)
2. Move the export to your computer and unzip it. Put `export.xml` in the same folder as `app.py` and `parse.py`.
3. Stop the demo if it is running. Then run these commands from the project folder:

   ```sh
   python parse.py
   python app.py
   ```

4. Open [localhost:8002](http://localhost:8002). The import creates `health.db` for your own data. The demo keeps using its separate `demo.db`.

To refresh your data, stop the app, replace `export.xml`, and run the two commands again. The import rebuilds the tables in `health.db`. Keep a backup if you want to save an earlier import.

## How it works

| Tool | What it does |
| --- | --- |
| Python | Reads the Apple Health XML file, prepares data for the charts, and runs the local app. |
| SQLite | Stores your imported records and workouts in a database file on your computer. |
| Chart.js | Draws the charts in your browser. The browser needs internet access to load it from jsDelivr. |

**Active energy** on Overview covers activity throughout the day. **Workout energy** covers logged sessions. In Year and All time, Overview summarizes daily values by month. The Workouts charts show monthly totals for logged time and energy. Sleep stages, heart rate, and VO₂ max depend on what your export contains.

## How I used AI

I built this project with help from AI. I chose the questions I wanted the dashboard to answer, shaped the design, and gave feedback as it changed. I used AI to help write and revise the code, create fictional demo data, test the dashboard, and write the documentation.

## Privacy

Your health data stays in local files. Keep your real `export.xml`, `health.db`, and any screenshots with personal readings out of public commits. Use the fictional demo for screenshots and recordings you want to share.

## Run the smoke test

Run `python smoke_test.py` to check that the demo imports correctly and that the importer can read both workout XML formats. The test uses a temporary folder.

