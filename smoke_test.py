
"""Check the demo import and both workout XML formats in a temporary folder."""

from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory


def import_data(folder, *args):
    subprocess.run([sys.executable, str(folder / "parse.py"), *args], cwd=folder, check=True)


def query(database, sql):
    db = sqlite3.connect(database)
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def main():
    source = Path(__file__).resolve().parent
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        for name in ("parse.py", "demo_export.xml"):
            shutil.copy2(source / name, folder / name)
        import_data(folder, "--demo")
        demo = folder / "demo.db"
        assert query(demo, "SELECT count(*) FROM records") == [(1788,)]
        assert query(demo, "SELECT count(*) FROM workouts") == [(29,)]
        assert not (folder / "health.db").exists()
        initial_demo = demo.read_bytes()

        (folder / "export.xml").write_text("""<HealthData>
  <Correlation>
    <Record type="HKQuantityTypeIdentifierBloodPressureSystolic" value="114" unit="mmHg"
            startDate="2026-10-01 07:00:00 +0000" endDate="2026-10-01 07:00:00 +0000"/>
  </Correlation>
  <Workout workoutActivityType="HKWorkoutActivityTypeCycling"
           totalDistance="50" totalDistanceUnit="km"
           totalEnergyBurned="600" totalEnergyBurnedUnit="kcal">
    <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" sum="1.2" unit="km"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceCycling" sum="12.5" unit="km"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" sum="300" unit="kcal"/>
  </Workout>
  <Workout workoutActivityType="HKWorkoutActivityTypeRunning"
           totalDistance="7" totalDistanceUnit="km"
           totalEnergyBurned="450" totalEnergyBurnedUnit="kcal"/>
  <Workout workoutActivityType="HKWorkoutActivityTypeWalking"
           totalDistance="8" totalDistanceUnit="km"
           totalEnergyBurned="500" totalEnergyBurnedUnit="kcal">
    <WorkoutStatistics type="HKQuantityTypeIdentifierDistanceWalkingRunning" sum="3.5" unit="km"/>
    <WorkoutStatistics type="HKQuantityTypeIdentifierActiveEnergyBurned" sum="418.4" unit="kJ"/>
  </Workout>
</HealthData>
""", encoding="utf-8")
        import_data(folder)
        totals = query(folder / "health.db", "SELECT distance, distance_unit, energy, energy_unit FROM workouts ORDER BY rowid")
        assert totals[:2] == [(12.5, "km", 300.0, "kcal"), (7.0, "km", 450.0, "kcal")]
        distance, unit, energy, energy_unit = totals[2]
        assert (distance, unit, energy_unit) == (3.5, "km", "kcal") and abs(energy - 100) < 1e-6
        assert query(folder / "health.db", "SELECT value FROM records") == [(114.0,)]
        assert demo.read_bytes() == initial_demo
    print("Passed: fictional dataset, workout statistics priority and legacy fallback, and database isolation.")


if __name__ == "__main__":
    main()

