import os

import httpx
import pandas as pd
import streamlit as st

API = os.getenv("API_URL", "http://localhost:8000")
st.set_page_config(page_title="Retail CX Assistant", page_icon="🛍️", layout="wide")
ss = st.session_state

# What each role may open. This only decides what is SHOWN: the server checks the role again on every request.
PAGES = {
    "user": ["Customer chat"],
    "approver": ["Customer chat", "Supervisor approvals"],
    "admin": ["Customer chat", "Supervisor approvals", "Admin: manage data", "Admin: login accounts"],
}


class ApiError(Exception):
    pass


def logout(message: str = ""):
    ss.clear()
    if message:
        ss["flash"] = message


def api(method, path, **kw):
    """Call the server with the signed-in user's token."""
    headers = {"Authorization": f"Bearer {ss['auth']['token']}"} if ss.get("auth") else {}
    try:
        r = httpx.request(method, f"{API}{path}", headers=headers, timeout=60, **kw)
    except httpx.HTTPError as e:
        raise ApiError(f"Cannot reach the server at {API}. Is it running? ({type(e).__name__})")
    if r.status_code == 401 and ss.get("auth"):
        logout("Your session ended. Please sign in again.")
        st.rerun()
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except Exception:
            detail = r.text
        raise ApiError(f"{detail}" if isinstance(detail, str) else str(detail))
    return r.json()


def show_report(rep):
    if rep["committed"]:
        st.success(f"Saved: {rep['added']} new, {rep['updated']} updated.")
    elif rep["dry_run"] and not rep["errors"]:
        st.info(f"Check passed (nothing saved): {rep['rows']} rows would add {rep['added']} and update {rep['updated']}.")
    else:
        st.error("Nothing was saved." if not rep["errors"] or not rep["added"] else "Partly saved.")
    for w in rep["warnings"]:
        st.warning(w)
    if rep["errors"]:
        st.dataframe(pd.DataFrame(rep["errors"]).rename(columns={"line": "CSV line", "error": "Problem"}), hide_index=True, width="stretch")


# =================================================================== login page
def login_page():
    st.title("🛍️ Retail CX Assistant")
    if ss.get("flash"):
        st.warning(ss.pop("flash"))
    left, right = st.columns([1, 1])
    with left:
        st.subheader("Sign in")
        with st.form("login"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary"):
                try:
                    ss["auth"] = api("POST", "/api/v1/auth/login", json={"username": username.strip(), "password": password})
                    st.rerun()
                except ApiError as e:
                    st.error(str(e))
    with right:
        try:
            demo = api("GET", "/api/v1/auth/demo-logins")
        except ApiError:
            demo = []
        if demo:
            st.subheader("Demo accounts")
            st.caption("Shown only while demo data is on. Turned off in production.")
            st.dataframe(pd.DataFrame(demo), hide_index=True, width="stretch")


if not ss.get("auth"):
    login_page()
    st.stop()

# =================================================================== signed in
auth = ss["auth"]
role = auth["role"]
st.sidebar.markdown(f"**👤 {auth['display_name']}**  \nRole: `{role}`")
page = st.sidebar.radio("Menu", PAGES.get(role, ["Customer chat"]))
if st.sidebar.button("Sign out"):
    logout()
    st.rerun()
with st.sidebar.expander("Change my password"):
    with st.form("chpw", clear_on_submit=True):
        old = st.text_input("Current password", type="password")
        new = st.text_input("New password", type="password", help="8+ characters with a letter and a digit")
        if st.form_submit_button("Change password"):
            try:
                api("POST", "/api/v1/auth/change-password", json={"old_password": old, "new_password": new})
                st.success("Password changed.")
            except ApiError as e:
                st.error(str(e))

try:
    # ------------------------------------------------------------- customer chat
    if page == "Customer chat":
        if role == "user":
            target = auth["customer_id"]
            st.caption(f"You are chatting as customer **{target}**. You can only see your own orders.")
        else:
            customers = api("GET", "/api/v1/customers")
            target = st.sidebar.selectbox("Chat as customer", [c["user_id"] for c in customers],
                                          help="Approvers and admins can chat as any customer to help or test.")
            st.caption(f"Chatting as customer **{target}**.")
        if ss.get("chat_target") != target:
            ss["chat_target"], ss["msgs"] = target, []
        st.title("🛍️ Where is my order?")
        st.caption("Try: 'Where is my order?', 'I want a refund for ORD-6001', 'How long does shipping take?', "
                   "'How do I pair my headphones?' or 'Can I wash my running shoes?'")
        for r, text in ss["msgs"]:
            st.chat_message(r).write(text)
        if prompt := st.chat_input("Type your question"):
            ss["msgs"].append(("user", prompt))
            st.chat_message("user").write(prompt)
            try:
                r = api("POST", "/api/v1/chat", json={"message": prompt, "act_as": "" if role == "user" else target})
                src = r.get("sources") or []
                cite = ("\n\n📚 Sources: " + "; ".join(sorted({f"{x['title']} › {x['section']}" for x in src}))) if src else ""
                text = f"{r.get('reply', r)}{cite}\n\n_🤖 {r.get('disclosure', '')} · {r.get('provider', '')}_"
            except ApiError as e:
                text = f"⚠️ {e}"
            ss["msgs"].append(("assistant", text))
            st.chat_message("assistant").write(text)

    # ------------------------------------------------------------- approvals
    elif page == "Supervisor approvals":
        st.title("👩‍💼 Refund approvals")
        rows = api("GET", "/api/v1/refunds/pending")
        if not rows:
            st.info("No refunds waiting.")
        for r in rows:
            st.write(f"**#{r['id']}** · order {r['order_id']} · {r['user_id']} · **${r['amount']:.2f}**")
            c1, c2 = st.columns(2)
            for col, label, ok in ((c1, "Approve", True), (c2, "Deny", False)):
                if col.button(label, key=f"{label}{r['id']}"):
                    api("POST", f"/api/v1/refunds/{r['id']}/decision", json={"approve": ok})
                    st.rerun()

    # ------------------------------------------------------------- admin: data
    elif page == "Admin: manage data":
        st.title("🗂️ Manage data")
        st.caption("Add customers, orders and stock. Use fake / sample data only while this is a demo. "
                   "Never type real card, ID or passport numbers: the server refuses them.")
        tab_csv, tab_user, tab_order, tab_stock, tab_view = st.tabs(
            ["📄 Import CSV", "👤 Add customer", "📦 Add order", "🏬 Add stock", "👀 See current data"])
        customer_ids = [u["user_id"] for u in api("GET", "/api/v1/admin/users")]

        with tab_csv:
            kind = st.selectbox("What are you importing?", ["users", "orders", "inventory"],
                                format_func=lambda k: {"users": "Customers", "orders": "Orders", "inventory": "Stock"}[k])
            tpl = api("GET", f"/api/v1/admin/templates/{kind}")
            st.download_button("⬇️ Download a template CSV", tpl["csv"], file_name=f"{kind}_template.csv", mime="text/csv")
            with st.expander("What goes in each column?"):
                st.write(tpl["help"])
                st.code(tpl["csv"])
            up = st.file_uploader("Choose your CSV file", type=["csv"], key=f"up_{kind}")
            c1, c2 = st.columns(2)
            dry = c1.checkbox("Only check the file (don't save)", value=True, help="Tick this first to see problems without changing anything")
            partial = c2.checkbox("Save the good rows even if some rows are bad", value=False)
            if up is not None:
                text = up.getvalue().decode("utf-8-sig", errors="replace")
                st.dataframe(pd.read_csv(pd.io.common.StringIO(text), dtype=str).head(20), hide_index=True, width="stretch")
                if st.button("Check file" if dry else "Import now", type="primary"):
                    show_report(api("POST", "/api/v1/admin/import", json={"kind": kind, "csv_text": text, "dry_run": dry, "partial": partial}))
                if dry:
                    st.caption("Happy with the check? Untick 'Only check' and press Import now.")

        with tab_user:
            with st.form("f_user", clear_on_submit=True):
                uid = st.text_input("Customer id", placeholder="user-erin", help="lowercase letters, digits, - or _ ")
                name = st.text_input("Display name", placeholder="Erin (Demo)")
                if st.form_submit_button("Add customer", type="primary"):
                    show_report(api("POST", "/api/v1/admin/users", json={"user_id": uid.strip(), "display_name": name.strip()}))

        with tab_order:
            with st.form("f_order", clear_on_submit=False):
                a, b = st.columns(2)
                oid = a.text_input("Order id", placeholder="ORD-9001")
                owner = b.selectbox("Belongs to customer", customer_ids)
                sku = a.text_input("SKU", placeholder="SKU-HEAD")
                item = b.text_input("Item name", placeholder="Wireless Headphones")
                price = a.number_input("Price ($)", min_value=0.0, step=1.0, format="%.2f")
                status = b.selectbox("Status", ["PROCESSING", "IN_TRANSIT", "DELIVERED", "CANCELLED"])
                carrier = a.text_input("Carrier (optional)", placeholder="DHL")
                tracking = b.text_input("Tracking number (optional)", placeholder="TRK900")
                eta = a.text_input("Expected delivery (optional)", placeholder="2026-12-24 or +3d", help="A date, or +3d / -5d for days from today")
                delivered = b.text_input("Delivered on (needed if DELIVERED)", placeholder="2026-12-05 or -3d")
                final_sale = st.checkbox("Final sale (cannot be returned)")
                if st.form_submit_button("Add order", type="primary"):
                    show_report(api("POST", "/api/v1/admin/orders", json={
                        "order_id": oid.strip(), "user_id": owner, "sku": sku.strip(), "item": item.strip(), "price": price,
                        "status": status, "carrier": carrier.strip(), "tracking": tracking.strip(), "eta": eta.strip(),
                        "delivered_on": delivered.strip(), "final_sale": "1" if final_sale else "0"}))

        with tab_stock:
            with st.form("f_stock", clear_on_submit=True):
                a, b = st.columns(2)
                sku = a.text_input("SKU", placeholder="SKU-HEAD")
                wh = b.text_input("Warehouse", placeholder="WH-South")
                qty = a.number_input("Quantity in stock", min_value=0, step=1)
                km = b.number_input("Distance to customer (km)", min_value=0, step=10)
                nm = st.text_input("Product name", placeholder="Wireless Headphones")
                if st.form_submit_button("Add / update stock", type="primary"):
                    show_report(api("POST", "/api/v1/admin/inventory", json={"sku": sku.strip(), "warehouse": wh.strip(), "qty": int(qty),
                                                                              "distance_km": int(km), "name": nm.strip()}))

        with tab_view:
            st.subheader("Customers")
            st.dataframe(pd.DataFrame(api("GET", "/api/v1/admin/users")), hide_index=True, width="stretch")
            st.subheader("Orders")
            st.dataframe(pd.DataFrame(api("GET", "/api/v1/admin/orders")), hide_index=True, width="stretch")
            st.subheader("Stock")
            st.dataframe(pd.DataFrame(api("GET", "/api/v1/admin/inventory")), hide_index=True, width="stretch")

    # ------------------------------------------------------------- admin: logins
    elif page == "Admin: login accounts":
        st.title("🔐 Login accounts")
        st.caption("Who can sign in, and what they can open. Passwords are stored as one-way hashes; nobody can read them back.")
        st.markdown("**Roles:** `user` = their own chat only · `approver` = approvals + chat as any customer · `admin` = everything")
        tab_list, tab_add, tab_csv = st.tabs(["👥 Accounts", "➕ Add account", "📄 Import accounts CSV"])
        accts = api("GET", "/api/v1/admin/accounts")

        with tab_list:
            st.dataframe(pd.DataFrame(accts), hide_index=True, width="stretch")
            names = [a["username"] for a in accts]
            who = st.selectbox("Pick an account to change", names)
            cur = next((a for a in accts if a["username"] == who), None)
            if cur:
                c1, c2, c3 = st.columns(3)
                if c1.button("Unlock", disabled=not cur["locked"], help="Clear a lock after too many wrong passwords"):
                    api("POST", f"/api/v1/admin/accounts/{who}/unlock")
                    st.success(f"{who} unlocked.")
                    st.rerun()
                if c2.button("Disable" if cur["active"] else "Enable"):
                    try:
                        api("POST", f"/api/v1/admin/accounts/{who}/active", json={"active": not cur["active"]})
                        st.rerun()
                    except ApiError as e:
                        st.error(str(e))
                with c3.popover("Reset password"):
                    npw = st.text_input("New password", type="password", key="rp")
                    if st.button("Set password"):
                        try:
                            api("POST", f"/api/v1/admin/accounts/{who}/password", json={"password": npw})
                            st.success("Password changed.")
                        except ApiError as e:
                            st.error(str(e))

        with tab_add:
            custs = [u["user_id"] for u in api("GET", "/api/v1/admin/users")]
            with st.form("f_acct", clear_on_submit=True):
                a, b = st.columns(2)
                uname = a.text_input("Username", placeholder="erin")
                role_new = b.selectbox("Role", ["user", "approver", "admin"])
                pw = a.text_input("Password", type="password", help="8+ characters with a letter and a digit")
                cust = b.selectbox("Customer this login belongs to (role 'user' only)", [""] + custs)
                disp = st.text_input("Display name (optional)")
                if st.form_submit_button("Create account", type="primary"):
                    show_report(api("POST", "/api/v1/admin/accounts", json={"username": uname.strip(), "password": pw, "role": role_new,
                                                                            "customer_id": cust if role_new == "user" else "", "display_name": disp.strip()}))

        with tab_csv:
            tpl = api("GET", "/api/v1/admin/templates/accounts")
            st.download_button("⬇️ Download a template CSV", tpl["csv"], file_name="accounts_template.csv", mime="text/csv")
            st.warning("A CSV with plain-text passwords is sensitive. Delete the file after importing. "
                       "The server hashes the passwords and never stores or logs them. For no plain text at all, use a `password_hash` column.")
            with st.expander("What goes in each column?"):
                st.write({k: v for k, v in tpl["help"].items() if k in ("username", "role", "password", "customer_id")})
                st.code(tpl["csv"])
            up = st.file_uploader("Choose your accounts CSV", type=["csv"], key="up_accounts")
            c1, c2 = st.columns(2)
            dry = c1.checkbox("Only check the file (don't save)", value=True, key="dry_acct")
            partial = c2.checkbox("Save the good rows even if some rows are bad", value=False, key="part_acct")
            if up is not None:
                text = up.getvalue().decode("utf-8-sig", errors="replace")
                preview = pd.read_csv(pd.io.common.StringIO(text), dtype=str).head(20)
                for secret in ("password", "password_hash"):               # never show passwords on screen
                    if secret in preview.columns:
                        preview[secret] = "••••••••"
                st.dataframe(preview, hide_index=True, width="stretch")
                if st.button("Check file" if dry else "Import now", type="primary", key="go_acct"):
                    show_report(api("POST", "/api/v1/admin/import", json={"kind": "accounts", "csv_text": text, "dry_run": dry, "partial": partial}))
except ApiError as e:
    st.error(str(e))
