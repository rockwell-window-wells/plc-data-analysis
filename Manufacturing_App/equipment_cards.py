"""
equipment_cards.py

Number management for equipment ID cards (currently bags only).

Unlike operators, bags are never explicitly retired. Bag numbers 1-99
(card IDs 31001-31099) are recycled in a rolling cycle, and whether a number
is free is derived automatically from two things:

  1. cycles.bag_number / cycle_timestamp -- when the PLC last saw that number
  2. equipment_issued                    -- when this app last printed a card
                                            for that number

A number is AVAILABLE once nothing has touched it for BAG_REUSE_AFTER_DAYS.
A bag out for repair simply goes quiet for a while (status "Offline"); it
only frees its number if it stays gone longer than the reuse window, which
is deliberately longer than BAG_ROLLOVER_MONTHS in clean_mold_data.py so
the two systems never disagree about what counts as a "new physical bag".

New numbers are handed out in rolling order: starting after the most
recently issued number, wrapping 99 -> 1, skipping any that are not
available.
"""

import datetime as dt

BAG_PREFIX = 31
BAG_NUMBERS = range(1, 100)

# Quiet this long (no cycles, no card printed) -> number is free again.
# Bags last 3-12 months and clean_mold_data treats a 12-month gap as a new
# physical bag, so 18 months leaves margin for long repairs.
BAG_REUSE_AFTER_DAYS = 548

# Seen in the data within this many days -> "In service".
BAG_ACTIVE_WITHIN_DAYS = 30

# Repairs take at most about a month, so a bag idle longer than this is
# treated as retired rather than out for repair. Its number stays reserved
# until BAG_REUSE_AFTER_DAYS (see above) -- that wait protects the bag
# tracking, it doesn't mean the bag might come back.
BAG_OFFLINE_MAX_DAYS = 60

ST_AVAILABLE = "Available"
ST_ACTIVE    = "In service"
ST_OFFLINE   = "Offline (repair?)"
ST_RETIRED   = "Retired (number reserved)"
ST_PENDING   = "Issued, awaiting first cycle"


def ensure_table(conn):
    """Create equipment_issued if it doesn't exist (needs a write connection)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS equipment_issued (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            equipment_prefix INTEGER NOT NULL,
            equipment_number INTEGER NOT NULL,
            issued_at        TEXT    NOT NULL,
            note             TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_equipment_issued
        ON equipment_issued (equipment_prefix, equipment_number, issued_at)
    """)
    conn.commit()


def _parse(ts):
    if not ts:
        return None
    return dt.datetime.fromisoformat(str(ts)).replace(tzinfo=None)


def _query(conn, sql, params=()):
    """Run a read query; return [] if the table doesn't exist yet."""
    try:
        return conn.execute(sql, params).fetchall()
    except Exception as e:
        if "no such table" in str(e).lower():
            return []
        raise


def get_bag_status(conn, now=None) -> list[dict]:
    """
    Status of every bag number 1-99, as a list of dicts:
    number, id_string, status, last_seen, issued_at, idle_days,
    available_on (date the number frees up, blank if already available).
    """
    now = now or dt.datetime.now()

    seen = {
        r[0]: _parse(r[1])
        for r in _query(conn, """
            SELECT bag_number, MAX(cycle_timestamp)
            FROM cycles
            WHERE bag_number BETWEEN 1 AND 99
            GROUP BY bag_number
        """)
    }
    issued = {
        r[0]: _parse(r[1])
        for r in _query(conn, """
            SELECT equipment_number, MAX(issued_at)
            FROM equipment_issued
            WHERE equipment_prefix = ?
            GROUP BY equipment_number
        """, (BAG_PREFIX,))
    }

    rows = []
    for n in BAG_NUMBERS:
        last_seen = seen.get(n)
        issued_at = issued.get(n)
        last_touch = max([t for t in (last_seen, issued_at) if t], default=None)
        idle_days = (now - last_touch).days if last_touch else None

        if last_touch is None or idle_days > BAG_REUSE_AFTER_DAYS:
            status = ST_AVAILABLE
        elif issued_at and (last_seen is None or issued_at > last_seen):
            status = ST_PENDING
        elif idle_days <= BAG_ACTIVE_WITHIN_DAYS:
            status = ST_ACTIVE
        elif idle_days <= BAG_OFFLINE_MAX_DAYS:
            status = ST_OFFLINE
        else:
            status = ST_RETIRED

        available_on = ""
        if status != ST_AVAILABLE and last_touch is not None:
            available_on = (last_touch + dt.timedelta(
                days=BAG_REUSE_AFTER_DAYS + 1)).strftime("%Y-%m-%d")

        rows.append({
            "number":    n,
            "id_string": f"{BAG_PREFIX}{n:03d}",
            "status":    status,
            "last_seen": last_seen.strftime("%Y-%m-%d") if last_seen else "",
            "issued_at": issued_at.strftime("%Y-%m-%d") if issued_at else "",
            "idle_days": idle_days if idle_days is not None else "",
            "available_on": available_on,
        })
    return rows


def _default_start_after(conn) -> int:
    """
    Where the rolling sequence continues from: the last number this app
    issued; else the bag number that most recently began a fresh life in
    bag_usage; else 0 (start at 1).
    """
    r = _query(conn, """
        SELECT equipment_number FROM equipment_issued
        WHERE equipment_prefix = ? ORDER BY id DESC LIMIT 1
    """, (BAG_PREFIX,))
    if r:
        return int(r[0][0])
    r = _query(conn, """
        SELECT bag_number FROM bag_usage
        WHERE is_reset = 0 ORDER BY period_start DESC LIMIT 1
    """)
    return int(r[0][0]) if r else 0


def next_bag_numbers(conn, count: int, start_after: int | None = None):
    """
    Pick `count` available bag numbers in rolling order.

    Returns (numbers, start_after_used). The list may be shorter than
    `count` if not enough numbers are available.
    """
    if start_after is None:
        start_after = _default_start_after(conn)

    available = {r["number"] for r in get_bag_status(conn)
                 if r["status"] == ST_AVAILABLE}

    picked = []
    for step in range(1, len(BAG_NUMBERS) + 1):
        n = (start_after + step - 1) % len(BAG_NUMBERS) + 1
        if n in available:
            picked.append(n)
            if len(picked) == count:
                break
    return picked, start_after


def record_issuance(conn, numbers: list[int], note: str | None = None):
    """Log that cards were printed for these bag numbers (write connection)."""
    ensure_table(conn)
    now = dt.datetime.now().replace(microsecond=0).isoformat()
    conn.executemany(
        "INSERT INTO equipment_issued "
        "(equipment_prefix, equipment_number, issued_at, note) "
        "VALUES (?, ?, ?, ?)",
        [(BAG_PREFIX, n, now, note) for n in numbers],
    )
    conn.commit()
