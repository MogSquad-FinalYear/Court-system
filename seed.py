"""Seed Indian Family Court resources (judges, courtrooms, holidays) for local development."""
import sys
sys.path.insert(0, ".")
from app.db import cursor, init_db
from app.config import COURT_ID

init_db()
JUDGES = [
    ("j-anand",  "Hon'ble Judge Anand Rao, Principal Family Court", "10:30", "16:30"),
    ("j-fatima", "Hon'ble Judge Fatima Khan, Additional Family Court", "11:00", "17:00"),
]
ROOMS = [
    ("cr-1", "Family Court Hall 1", 30, 1),
    ("cr-2", "Family Court Hall 2", 25, 0),
]
HOLIDAYS = [("2026-12-25", "Christmas"), ("2026-01-26", "Republic Day")]

with cursor() as cur:
    for jid, name, s, e in JUDGES:
        cur.execute("INSERT INTO judges (id,name,court_id,sitting_start,sitting_end) "
                    "VALUES (?,?,?,?,?) ON CONFLICT (id) DO UPDATE SET "
                    "name=EXCLUDED.name, court_id=EXCLUDED.court_id, "
                    "sitting_start=EXCLUDED.sitting_start, sitting_end=EXCLUDED.sitting_end",
                    (jid, name, COURT_ID, s, e))
    for rid, name, cap, vid in ROOMS:
        cur.execute("INSERT INTO courtrooms (id,name,court_id,capacity,video_link) "
                    "VALUES (?,?,?,?,?) ON CONFLICT (id) DO UPDATE SET "
                    "name=EXCLUDED.name, court_id=EXCLUDED.court_id, "
                    "capacity=EXCLUDED.capacity, video_link=EXCLUDED.video_link",
                    (rid, name, COURT_ID, cap, vid))
    for day, reason in HOLIDAYS:
        cur.execute("INSERT INTO court_holidays (court_id,day,reason) "
                    "VALUES (?,?,?) ON CONFLICT (court_id,day) DO UPDATE SET "
                    "reason=EXCLUDED.reason", (COURT_ID, day, reason))
print(f"seeded {len(JUDGES)} judges, {len(ROOMS)} courtrooms, {len(HOLIDAYS)} holidays")
