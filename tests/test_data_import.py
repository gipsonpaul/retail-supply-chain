"""CSV import: strict validation, safe defaults, admin-only API, and new customers work end to end."""
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app import data_import as di
from app.agents.pipeline import handle_chat
from app.db import conn
from app.guardrails import gateway

ROOT = os.path.join(os.path.dirname(__file__), "..")
HDR = "order_id,user_id,sku,item,price,status,carrier,tracking,eta,delivered_on,final_sale\n"


def count(table):
    c = conn(); n = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]; c.close(); return n


def test_demo_csvs_are_loaded_on_first_start():
    assert count("users") == 4 and count("orders") == 6 and count("inventory") == 5
    c = conn()
    r = c.execute("SELECT delivered_on FROM orders WHERE order_id='ORD-5512'").fetchone()[0]
    c.close()
    assert len(r) == 10 and r[4] == "-"                 # relative '-5d' became a real date


def test_new_customer_and_order_work_end_to_end():
    assert di.import_csv("users", "user_id,display_name\nuser-erin,Erin (Demo)\n")["committed"]
    rep = di.import_csv("orders", HDR + "ORD-9001,user-erin,SKU-HEAD,Wireless Headphones,39.99,DELIVERED,DHL,TRK900,,-3d,0\n")
    assert rep["committed"] and rep["added"] == 1 and not rep["errors"]
    r = handle_chat("user-erin", "customer", "I want a refund for ORD-9001")           # no code edit needed
    assert r["action"]["status"] == "AUTO_APPROVED"
    assert handle_chat("user-alice", "customer", "Where is ORD-9001?")["blocked"] == "obo"   # other customers can't see it
    assert handle_chat("user-erin", "customer", "Where is ORD-5512?")["blocked"] == "obo"    # and she can't see theirs


@pytest.mark.parametrize("row,fragment", [
    ("BAD-1,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0", "order_id"),
    ("ORD-9001,User Erin,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0", "user_id"),
    ("ORD-9001,user-erin,head,Item,10,DELIVERED,,,,-1d,0", "sku"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,-5,DELIVERED,,,,-1d,0", "price"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,abc,DELIVERED,,,,-1d,0", "price"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,10,SHIPPED,,,,-1d,0", "status"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,,0", "delivered_on"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,10,PROCESSING,,,,-1d,0", "delivered_on"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,tomorrow,0", "delivered_on"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,-1d,maybe", "final_sale"),
    ("ORD-9001,user-erin,SKU-HEAD,Item,0,DELIVERED,,,,-1d,0", "price"),
])
def test_bad_orders_are_rejected_with_line_numbers(row, fragment):
    rep = di.import_csv("orders", HDR + row + "\n")
    assert not rep["committed"] and rep["errors"][0]["line"] == 2 and fragment in rep["errors"][0]["error"]
    assert count("orders") == 6                                                         # nothing written


def test_real_looking_personal_data_is_refused():
    rep = di.import_csv("orders", HDR + "ORD-9001,user-erin,SKU-HEAD,card 4111 1111 1111 1111,10,DELIVERED,,,,-1d,0\n")
    assert "personal or secret data" in rep["errors"][0]["error"] and count("orders") == 6
    rep = di.import_csv("users", "user_id,display_name\nuser-erin,123-45-6789\n")
    assert "personal or secret data" in rep["errors"][0]["error"]


def test_all_or_nothing_by_default_and_partial_option():
    csv_text = HDR + ("ORD-9001,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0\n"
                      "ORD-9002,user-erin,SKU-HEAD,Item,-1,DELIVERED,,,,-1d,0\n")
    rep = di.import_csv("orders", csv_text)
    assert not rep["committed"] and count("orders") == 6                                # one bad row blocks all
    rep = di.import_csv("orders", csv_text, partial=True)
    assert rep["committed"] and rep["added"] == 1 and len(rep["errors"]) == 1 and count("orders") == 7


def test_dry_run_writes_nothing():
    rep = di.import_csv("orders", HDR + "ORD-9001,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0\n", dry_run=True)
    assert not rep["committed"] and rep["added"] == 1 and not rep["errors"]
    assert count("orders") == 6 and count("users") == 4


def test_missing_user_is_created_and_reported_or_refused():
    row = HDR + "ORD-9001,user-zed,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0\n"
    rep = di.import_csv("orders", row, dry_run=True)
    assert rep["created_users"] == ["user-zed"] and any("did not exist" in w for w in rep["warnings"])
    rep = di.import_csv("orders", row, create_missing_users=False)
    assert not rep["committed"] and "unknown user_id" in rep["errors"][0]["error"]


def test_existing_order_is_updated_but_never_moved_to_another_customer():
    rep = di.import_csv("orders", HDR + "ORD-5512,user-alice,SKU-HEAD,Wireless Headphones,44.50,DELIVERED,DHL,TRK100,,-5d,0\n")
    assert rep["updated"] == 1 and rep["committed"]
    c = conn(); assert c.execute("SELECT price FROM orders WHERE order_id='ORD-5512'").fetchone()[0] == 44.5; c.close()
    rep = di.import_csv("orders", HDR + "ORD-5512,user-bob,SKU-HEAD,Wireless Headphones,44.50,DELIVERED,DHL,TRK100,,-5d,0\n")
    assert not rep["committed"] and "already belongs to user-alice" in rep["errors"][0]["error"]


def test_duplicates_inside_file_and_header_problems():
    rep = di.import_csv("orders", HDR + "ORD-9001,user-erin,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0\n" * 2)
    assert "duplicate" in rep["errors"][0]["error"]
    rep = di.import_csv("orders", "order_id,user_id\nORD-9001,user-erin\n")
    assert "missing column" in rep["errors"][0]["error"]
    assert di.import_csv("nope", "a\n1\n")["errors"]


def test_a_role_column_is_ignored_never_trusted():
    rep = di.import_csv("users", "user_id,display_name,role\nuser-erin,Erin,supervisor\n")
    assert rep["committed"] and any("roles can only come from login" in w for w in rep["warnings"])
    c = conn(); cols = [r[1] for r in c.execute("PRAGMA table_info(users)")]; c.close()
    assert "role" not in cols


def test_inventory_upsert():
    assert di.import_csv("inventory", "sku,warehouse,qty,distance_km,name\nSKU-HEAD,WH-South,10,200,Wireless Headphones\n")["added"] == 1
    rep = di.import_csv("inventory", "sku,warehouse,qty,distance_km,name\nSKU-HEAD,WH-South,3,200,Wireless Headphones\n")
    assert rep["updated"] == 1 and count("inventory") == 6
    assert di.import_csv("inventory", "sku,warehouse,qty,distance_km,name\nSKU-HEAD,WH-X,-2,5,X\n")["errors"]


def test_cli_dry_run_and_template(tmp_path):
    f = tmp_path / "o.csv"
    f.write_text(HDR + "ORD-9001,user-alice,SKU-HEAD,Item,10,DELIVERED,,,,-1d,0\n")
    env = {**os.environ}
    out = subprocess.run([sys.executable, "scripts/import_data.py", "--orders", str(f), "--dry-run"], cwd=ROOT,
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "DRY RUN" in out.stdout and "1 new" in out.stdout, out.stdout + out.stderr
    t = subprocess.run([sys.executable, "scripts/import_data.py", "--template", "users"], cwd=ROOT, capture_output=True, text=True)
    assert t.stdout.startswith("user_id,display_name")


# ---------------------------------------------------------------- API (admin only)
@pytest.fixture
def client():
    from app import main
    return TestClient(main.app)


def H(user, role): return {"Authorization": "Bearer " + gateway.issue_token(user, role)}


def test_only_admin_can_use_data_endpoints(client):
    for role in ("customer", "supervisor"):
        assert client.get("/api/v1/admin/users", headers=H("x", role)).status_code == 403
        assert client.post("/api/v1/admin/import", json={"kind": "users", "csv_text": "user_id,display_name\n"},
                           headers=H("x", role)).status_code == 403
    assert client.get("/api/v1/admin/users").status_code == 401
    assert client.get("/api/v1/admin/users", headers=H("admin-1", "admin")).status_code == 200


def test_api_import_and_single_adds(client):
    h = H("admin-1", "admin")
    r = client.post("/api/v1/admin/import", headers=h, json={"kind": "users", "csv_text": "user_id,display_name\nuser-erin,Erin\n"}).json()
    assert r["committed"]
    r = client.post("/api/v1/admin/orders", headers=h, json={"order_id": "ORD-9001", "user_id": "user-erin", "sku": "SKU-HEAD", "item": "Headphones",
                                                              "price": 39.99, "status": "DELIVERED", "delivered_on": "-2d"}).json()
    assert r["committed"] and r["added"] == 1
    r = client.post("/api/v1/admin/inventory", headers=h, json={"sku": "SKU-HEAD", "warehouse": "WH-S", "qty": 5, "distance_km": 10, "name": "Headphones"}).json()
    assert r["committed"]
    bad = client.post("/api/v1/admin/users", headers=h, json={"user_id": "X", "display_name": "bad id"}).json()
    assert bad["errors"] and not bad["committed"]
    users = {u["user_id"]: u["orders"] for u in client.get("/api/v1/admin/users", headers=h).json()}
    assert users["user-erin"] == 1
    assert client.get("/api/v1/admin/templates/orders", headers=h).json()["csv"].startswith("order_id")


def test_import_is_audited_and_policy_blocks_non_admin():
    from app.guardrails.tool_policy import opa_decide
    assert opa_decide("manage_data", role="admin")["allow"]
    assert not opa_decide("manage_data", role="supervisor")["allow"]
    assert "manage_data" in open(os.path.join(ROOT, "policies", "refund.rego")).read()
