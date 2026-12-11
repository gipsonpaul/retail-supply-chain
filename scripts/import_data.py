"""Import customers, orders and stock from CSV files.

Examples (run from the project folder):
  python scripts/import_data.py --dir data/demo                       load users.csv, orders.csv, inventory.csv from a folder
  python scripts/import_data.py --orders my_orders.csv --dry-run      only check the file, write nothing
  python scripts/import_data.py --users u.csv --orders o.csv          import both (users first)
  python scripts/import_data.py --orders o.csv --partial              import the good rows, report the bad ones
  python scripts/import_data.py --accounts logins.csv                 create login accounts (passwords are hashed, never stored)
  python scripts/import_data.py --template orders                     print a CSV template to start from

Safe by default: if any row is bad, NOTHING is written. Use fake / sample data only while this is a demo.
"""
import argparse
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))
except Exception:
    pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", help="folder containing users.csv / orders.csv / inventory.csv (any that exist)")
    ap.add_argument("--users"), ap.add_argument("--accounts"), ap.add_argument("--orders"), ap.add_argument("--inventory")
    ap.add_argument("--dry-run", action="store_true", help="check only, write nothing")
    ap.add_argument("--partial", action="store_true", help="import good rows even if some rows are bad")
    ap.add_argument("--no-create-users", action="store_true", help="fail if an order names a customer that does not exist")
    ap.add_argument("--template", choices=["users", "accounts", "orders", "inventory"], help="print a template CSV and exit")
    a = ap.parse_args()

    from app.data_import import TEMPLATES, import_csv
    from app.db import init_db
    if a.template:
        print(TEMPLATES[a.template], end="")
        return 0
    jobs = []
    for kind in ("users", "accounts", "orders", "inventory"):   # customers first: accounts and orders refer to them
        path = getattr(a, kind) or (os.path.join(a.dir, f"{kind}.csv") if a.dir else None)
        if path and os.path.exists(path):
            jobs.append((kind, path))
        elif getattr(a, kind):
            print(f"File not found: {path}")
            return 2
    if not jobs:
        ap.print_help()
        return 2
    os.environ.setdefault("SEED_DEMO_DATA", "0")                 # an import must never also load the demo data
    init_db()
    code = 0
    for kind, path in jobs:
        rep = import_csv(kind, open(path, encoding="utf-8-sig").read(), dry_run=a.dry_run, partial=a.partial,
                         create_missing_users=not a.no_create_users, actor="cli")
        state = "DRY RUN (nothing written)" if a.dry_run else ("SAVED" if rep["committed"] else "REJECTED (nothing written)")
        print(f"\n== {kind}  <- {path}\n   {state}: {rep['rows']} rows, {rep['added']} new, {rep['updated']} updated, {len(rep['errors'])} errors")
        for w in rep["warnings"]:
            print(f"   warning: {w}")
        for e in rep["errors"][:50]:
            print(f"   line {e['line']}: {e['error']}")
        if len(rep["errors"]) > 50:
            print(f"   ... and {len(rep['errors']) - 50} more")
        if rep["errors"] and not a.partial:
            code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
