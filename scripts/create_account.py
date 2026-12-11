"""Create or update ONE login account, typing the password at a hidden prompt (nothing goes in a file or shell history).

Use this to make the first admin in production (where demo accounts are off):
  python scripts/create_account.py boss --role admin
  python scripts/create_account.py dana --role user --customer-id user-dana
  python scripts/create_account.py lee  --role approver
"""
import argparse
import getpass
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
    ap.add_argument("username")
    ap.add_argument("--role", required=True, choices=["user", "approver", "admin"])
    ap.add_argument("--customer-id", default="", help="required for role 'user': the existing customer this login belongs to")
    ap.add_argument("--display-name", default="")
    a = ap.parse_args()

    os.environ["SEED_DEMO_DATA"] = "0"                  # never also create demo data
    from app.data_import import import_rows
    from app.db import init_db
    init_db()
    pw = getpass.getpass("Password (hidden): ")
    if pw != getpass.getpass("Repeat password: "):
        print("The two passwords do not match. Nothing was saved.")
        return 1
    rep = import_rows("accounts", [{"username": a.username, "password": pw, "role": a.role,
                                    "customer_id": a.customer_id, "display_name": a.display_name}], actor="cli")
    for e in rep["errors"]:
        print("Problem:", e["error"])
    if rep["committed"]:
        print(f"Saved account '{a.username.lower()}' with role '{a.role}'.")
        return 0
    print("Nothing was saved.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
