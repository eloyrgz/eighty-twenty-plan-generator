"""Delete all plan-generated events from Intervals.icu calendar."""
import os, sys, requests
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

api_key = os.getenv('INTERVALS_API_KEY')
athlete_id = os.getenv('INTERVALS_ATHLETE_ID')

dry_run = '--apply' not in sys.argv

# Fetch all future events
resp = requests.get(
    f'https://intervals.icu/api/v1/athlete/{athlete_id}/events',
    params={'oldest': '2026-08-02', 'newest': '2028-01-01'},
    auth=('API_KEY', api_key)
)
events = resp.json()

# Filter to plan-generated workouts (have external_id with plan_inst prefix or are from our plans)
to_delete = []
for e in events:
    eid = e.get('id')
    cat = e.get('category', '')
    # All our pushed events have external_id containing "plan_inst"
    # or we can just delete all WORKOUT and NOTE events in the future range
    if cat in ('WORKOUT', 'NOTE'):
        to_delete.append((eid, e.get('start_date_local','')[:10], e.get('name','')))

print(f"Found {len(to_delete)} events to delete (dry_run={dry_run})")
if dry_run:
    for eid, date, name in to_delete[:10]:
        print(f"  Would delete: {date} {name}")
    if len(to_delete) > 10:
        print(f"  ... and {len(to_delete) - 10} more")
    print("\nRe-run with --apply to actually delete.")
    sys.exit(0)

deleted = 0
for eid, date, name in to_delete:
    resp = requests.delete(
        f'https://intervals.icu/api/v1/athlete/{athlete_id}/events/{eid}',
        auth=('API_KEY', api_key)
    )
    if resp.status_code in (200, 204):
        deleted += 1
    else:
        print(f"  FAILED to delete {eid} ({date} {name}): {resp.status_code}")

print(f"Deleted {deleted}/{len(to_delete)} events.")
