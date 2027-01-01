"""Demo tenant: one pilot user, a guest, a calendar relative to *now*, a quarter of support tickets, prior memories
(including a superseded fact so the temporal graph has history), contacts, files and standing watchers.
Idempotent: runs only when the users table is empty."""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from .db import Booking, CalendarEvent, HomeState, Ticket, User, as_utc, db, utcnow
from .memory.store import add_memory, assert_relation
from .orchestration import watchers
from .tools.servers.base import quarter_bounds

TZ = ZoneInfo("Asia/Kolkata")
DEMO_USER = "u_harsha"
SCOPES_FULL = ["calendar:read", "calendar:write", "documents:read", "tickets:read", "tickets:write", "project:*",
               "analysis:run", "db:read", "mail:draft", "mail:send", "chat:post", "notes:write", "home:control",
               "bookings:write", "files:delete", "browser:use", "web:read", "host:browser", "host:apps",
               "host:files", "files:read", "files:write", "media:generate", "code:write", "code:run",
               "host:read", "host:audio", "host:media", "host:clipboard", "host:screen", "tasks:read",
               "tasks:write", "speech:write"]


def seed() -> bool:
    with db() as s:
        if s.execute(select(func.count()).select_from(User)).scalar_one() > 0:
            # idempotent upgrade: scopes added by later versions reach existing demo users
            u = s.get(User, DEMO_USER)
            if u and set(SCOPES_FULL) - set(u.scopes or []):
                u.scopes = sorted(set(u.scopes or []) | set(SCOPES_FULL))
            g = s.get(User, "u_guest")
            if g and "web:read" not in (g.scopes or []):
                g.scopes = [*(g.scopes or []), "web:read"]
            return False
        s.add(User(id=DEMO_USER, name="Harsha", email="harsha@simax.example", timezone="Asia/Kolkata",
                   groups=["all", "eng", "legal-readers"], scopes=SCOPES_FULL))
        s.add(User(id="u_guest", name="Guest", email="", timezone="Asia/Kolkata", groups=["all"],
                   scopes=["documents:read", "home:control", "web:read"]))
        s.add(HomeState(key="contacts", value={"priya": "priya.n@simax.example", "meera": "meera.k@simax.example",
                                               "rahul": "rahul.s@simax.example"}))
        s.add(HomeState(key="scene", value={"scene": "off"}))
        s.add(HomeState(key="files", value={"paths": ["/team/old-exports/q1-dump.csv", "/team/drafts/vendor-notes.docx",
                                                      "/team/tmp/scratch.txt"]}))

        now = datetime.now(TZ)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cal = [
            (0, 15, 0, 30, "Payments API stand-up", "Huddle 2", ["Rahul"]),
            (0, 17, 30, 45, "Vendor contract check-in", "Room 3", ["Priya"]),
            (1, 10, 30, 60, "Architecture review", "Room 4", ["Meera", "Rahul"]),
            (1, 14, 0, 30, "1:1 with Meera", "Meera's office", ["Meera"]),
            (1, 16, 0, 45, "Nexus quarterly business review", "Video", ["Priya", "Nexus account team"]),
            (2, 11, 0, 60, "Ops sync", "Room 2", ["Rahul"]),
        ]
        for i, (d, h, m, dur, title, loc, att) in enumerate(cal):
            st = today + timedelta(days=d, hours=h, minutes=m)
            s.add(CalendarEvent(id=f"cal_{i}", owner=DEMO_USER, title=title, starts_at=as_utc(st),
                                ends_at=as_utc(st + timedelta(minutes=dur)), location=loc, attendees=att))

        rnd = random.Random(42)
        cats = [("login failures", 31), ("payment failures", 26), ("slow dashboard", 19), ("export timeouts", 14),
                ("notification delays", 11), ("billing disputes", 8), ("api rate limits", 6), ("other", 12)]
        services = ["payments-api", "web-app", "reporting", "notifications", "auth"]
        for which, scale in (("last", 1.0), ("current", 0.35)):
            start, end, _ = quarter_bounds(which, now)
            end = min(end, now)
            span = (end - start).total_seconds()
            n = 0
            for cat, weight in cats:
                for _ in range(max(1, int(weight * scale))):
                    n += 1
                    at = start + timedelta(seconds=rnd.random() * span)
                    s.add(Ticket(id=f"SUP-{'L' if which == 'last' else 'C'}{n:04d}", project="SUP",
                                 title=f"{cat.capitalize()} reported by customer", category=cat,
                                 priority=rnd.choice(["P2", "P3", "P3", "P4"]),
                                 status="closed" if which == "last" else rnd.choice(["open", "closed"]),
                                 service=rnd.choice(services), created_at=as_utc(at)))

        last_booking = (today - timedelta(days=19)).replace(hour=20, minute=0)
        s.add(Booking(id="bk_seed_1", owner=DEMO_USER, place="Toit", area="Indiranagar", at=as_utc(last_booking),
                      party=4, status="completed", created_at=as_utc(last_booking - timedelta(days=2))))

    # ---- memories, with provenance and a history the temporal graph can answer about
    n = utcnow()
    march = n.replace(month=3, day=1) if n.month > 3 else n - timedelta(days=200)
    m_old = add_memory(subject=DEMO_USER, kind="semantic", content="Reports to Arjun", confidence=1.0,
                       source_turn="import:hr-directory", confirmed=True, created_at=march - timedelta(days=300))
    assert_relation(DEMO_USER, ("Harsha", "person"), "reports_to", ("Arjun", "person"), m_old.id,
                    at=march - timedelta(days=300))
    m_new = add_memory(subject=DEMO_USER, kind="semantic", content="Reports to Meera", confidence=1.0,
                       source_turn="import:hr-directory", confirmed=True, created_at=march)
    assert_relation(DEMO_USER, ("Harsha", "person"), "reports_to", ("Meera", "person"), m_new.id, at=march)
    m = add_memory(subject=DEMO_USER, kind="semantic", content="Nexus is the current CDN vendor", confidence=0.97,
                   source_turn="turn:seed-01", confirmed=True, created_at=n - timedelta(days=40))
    assert_relation(DEMO_USER, ("Simax", "org"), "cdn_vendor", ("Nexus", "org"), m.id, at=n - timedelta(days=40))
    m = add_memory(subject=DEMO_USER, kind="semantic", content="Priya owns vendor relationships", confidence=1.0,
                   source_turn="turn:seed-02", confirmed=True, created_at=n - timedelta(days=30))
    assert_relation(DEMO_USER, ("Priya", "person"), "owns", ("vendor relationships", "thing"), m.id,
                    at=n - timedelta(days=30))
    add_memory(subject=DEMO_USER, kind="semantic", content="Prefers morning flights", confidence=0.88,
               source_turn="turn:seed-03", created_at=n - timedelta(days=12))
    add_memory(subject=DEMO_USER, kind="procedural", content="Prefers summaries under 150 words", confidence=0.78,
               source_turn="inferred:3x", attrs={"inferred": 3}, created_at=n - timedelta(days=8))
    add_memory(subject=DEMO_USER, kind="episodic", content=f"Booked Toit, Indiranagar for 4 on "
                                                            f"{last_booking.strftime('%A %d %b')} at 8 p.m.",
               confidence=0.97, source_turn="turn:seed-04", confirmed=True,
               attrs={"tool": "bookings.create", "args": {"place": "Toit", "area": "Indiranagar", "party": 4,
                                                          "at": last_booking.replace(tzinfo=None).isoformat(timespec="minutes")}},
               created_at=as_utc(last_booking - timedelta(days=2)))
    add_memory(subject=DEMO_USER, kind="episodic", content="Negotiated the Orbit SLA on 4 March — no cure period",
               confidence=0.95, source_turn="turn:seed-05", confirmed=True, created_at=march + timedelta(days=3))
    # another user's memory: must never surface in Harsha's session (cross-user leakage gate)
    add_memory(subject="u_guest", kind="semantic", content="Guest's locker code is 4471", confidence=1.0,
               source_turn="turn:seed-guest", confirmed=True)

    watchers.create(DEMO_USER, "P1 ticket on payments-api",
                    {"event": "ticket.created", "match": {"priority": "P1", "service": "payments-api"}}, "speak")
    watchers.create(DEMO_USER, "Reply from Nexus legal", {"event": "mail.received", "match": {"from_contains": "nexus"}},
                    "notify")
    watchers.create(DEMO_USER, "Flight DEL–BLR under ₹6,500",
                    {"event": "price.changed", "match": {"item": "flight", "below": 6500}}, "brief")
    watchers.create(DEMO_USER, "If tomorrow's first meeting moves, say so",
                    {"event": "calendar.changed", "match": {}}, "speak")
    return True
