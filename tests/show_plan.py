"""Quick script to display a generated plan instance."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), '.env'))

import psycopg2

instance_id = int(sys.argv[1]) if len(sys.argv) > 1 else 56

conn = psycopg2.connect(os.getenv('SUPABASE_DB_URI'))
cur = conn.cursor()

# Show constraints to confirm engine type
cur.execute("""
SELECT constraints FROM plan_gen.plan_instances WHERE id = %s
""", (instance_id,))
row = cur.fetchone()
if row:
    print(f"Instance {instance_id} constraints: {row[0]}")
print()

# Show the generated plan workouts
cur.execute("""
SELECT pw.week_number, pw.day_name, pw.workout_uid, pw.notes, 
       wl.workout_name, wl.duration_minutes
FROM plan_gen.plan_instance_workouts pw
LEFT JOIN plan_gen.workout_library wl ON wl.workout_uid = pw.workout_uid
WHERE pw.plan_instance_id = %s
ORDER BY pw.week_number, 
    CASE pw.day_name WHEN 'Mon' THEN 1 WHEN 'Tue' THEN 2 WHEN 'Wed' THEN 3 
         WHEN 'Thu' THEN 4 WHEN 'Fri' THEN 5 WHEN 'Sat' THEN 6 WHEN 'Sun' THEN 7 END
""", (instance_id,))

current_week = None
week_total = 0.0
for r in cur.fetchall():
    wk, day, uid, notes, name, dur = r
    if wk != current_week:
        if current_week is not None:
            print(f"  [Total: {week_total:.0f}m = {week_total/60:.1f}h]")
        print(f"\n=== Week {wk} ===")
        current_week = wk
        week_total = 0.0
    name_str = name or uid
    dur_val = float(dur) if dur else 0
    week_total += dur_val
    dur_str = f"{dur_val:.0f}m" if dur else "?m"
    print(f"  {day}: {name_str} ({dur_str}) [{notes}]")

if current_week is not None:
    print(f"  [Total: {week_total:.0f}m = {week_total/60:.1f}h]")

conn.close()
