"""Check actual durations on Intervals.icu calendar for instance 57 week 1."""
import os, sys, requests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), '.env'))

api_key = os.getenv('INTERVALS_API_KEY')
athlete_id = os.getenv('INTERVALS_ATHLETE_ID')

# Fetch first 2 weeks of events
resp = requests.get(
    f'https://intervals.icu/api/v1/athlete/{athlete_id}/events',
    params={'oldest': '2027-08-02', 'newest': '2027-08-16'},
    auth=('API_KEY', api_key)
)
events = resp.json()

print(f"{'Date':<12} {'Name':<45} {'moving':>7} {'doc_dur':>8} {'load':>5}")
print("-" * 80)
for e in sorted(events, key=lambda x: x.get('start_date_local','')):
    cat = e.get('category', '')
    if cat == 'NOTE':
        continue
    name = e.get('name','')
    doc = e.get('workout_doc') or {}
    doc_dur = doc.get('duration', 0) / 60 if doc.get('duration') else 0
    moving = (e.get('moving_time') or 0) / 60
    load = e.get('icu_training_load') or 0
    date = e.get('start_date_local', '')[:10]
    print(f"{date:<12} {name:<45} {moving:>6.0f}m {doc_dur:>7.0f}m {load:>5}")
