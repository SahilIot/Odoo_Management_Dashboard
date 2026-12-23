
from __future__ import annotations

import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.dirname(_HERE), _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sqlalchemy import select  # noqa: E402
from app.db.session import make_engine, make_session_factory  # noqa: E402
from app.models.sync import OdooRecord  # noqa: E402
from sync_purchase_orders_test import load_config  # noqa: E402


def parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)   # Odoo stores UTC
    except ValueError:
        return None


def main() -> int:
    settings = load_config(os.environ)
    engine = make_engine(settings.require_database_url())
    sf = make_session_factory(engine)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=72)
    groups: dict = defaultdict(list)
    with sf() as session:
        for rec in session.scalars(select(OdooRecord).where(OdooRecord.model == "stock.picking", OdooRecord.removed_at.is_(None)).execution_options(yield_per=2000)):
            d = rec.data or {}
            pt = d.get("picking_type_id")
            name = pt[1] if isinstance(pt, (list, tuple)) and len(pt) > 1 else "(none)"
            groups[(name, d.get("picking_type_code"), d.get("state"))].append(parse(d.get("create_date")))
    print(f"{'Operation type':58} {'code':9} {'state':10} {'count':>6} {'>=72h':>6}  oldest created / newest created")
    for (name, code, state), dates in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][2]))):
        known = [x for x in dates if x]
        old = min(known).strftime("%Y-%m-%d") if known else "-"
        new = max(known).strftime("%Y-%m-%d") if known else "-"
        print(f"{name[:58]:58} {str(code):9} {str(state):10} {len(dates):6} {sum(1 for x in known if x <= cutoff):6}  {old} / {new}")
    print(f"\nTotal cached receipts: {sum(len(v) for v in groups.values())}")
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
