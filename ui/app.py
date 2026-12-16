import html
import os

import httpx
import pandas as pd
import streamlit as st

API = os.getenv("API_URL", "http://localhost:8000")
BRAND = "Strativity CX"
st.set_page_config(page_title=f"{BRAND} Support", page_icon="🛍️", layout="wide", initial_sidebar_state="expanded")
ss = st.session_state

# What each role may open. This only decides what is SHOWN: the server checks the role again on every request.
PAGES = {
    "user": ["💬 Support chat"],
    "approver": ["💬 Support chat", "✅ Refund approvals"],
    "admin": ["💬 Support chat", "✅ Refund approvals", "🗂️ Manage data", "🔐 Login accounts"],
}
ROLE_LABEL = {"user": "Customer", "approver": "Approver", "admin": "Administrator"}
STATUS_STYLE = {   # status -> (text colour, background)
    "DELIVERED": ("#0F7B55", "#E3F6EE"), "IN_TRANSIT": ("#0B5FFF", "#E6EEFF"),
    "PROCESSING": ("#A15C00", "#FFF1D6"), "CANCELLED": ("#B42318", "#FDE8E6"),
}

CSS = """
<style>
#MainMenu, footer, [data-testid="stToolbar"], [data-testid="stDecoration"] {visibility: hidden; height: 0;}
.block-container {padding-top: 2rem; padding-bottom: 5rem; max-width: 1240px;}
h1, h2, h3 {letter-spacing: -0.01em; color: #14213D;}
[data-testid="stSidebar"] {background: linear-gradient(180deg, #0B1F4B 0%, #14306B 100%);}
[data-testid="stSidebar"] * {color: #E8EEFB;}
[data-testid="stSidebar"] hr {border-color: rgba(255,255,255,.15);}
[data-testid="stSidebar"] .stButton button {background: rgba(255,255,255,.10); border: 1px solid rgba(255,255,255,.25); color: #fff;}
[data-testid="stSidebar"] .stButton button:hover {background: rgba(255,255,255,.2); border-color: #fff;}
[data-testid="stSidebar"] [data-testid="stExpander"] {background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.15); border-radius: 10px;}
[data-testid="stSidebar"] input {color: #14213D;}
.brand {display:flex; align-items:center; gap:.6rem; font-weight:700; font-size:1.15rem; margin-bottom:1rem;}
.brand .logo {background:#0B5FFF; border-radius:10px; padding:.25rem .5rem; font-size:1.2rem;}
.usercard {background: rgba(255,255,255,.08); border:1px solid rgba(255,255,255,.18); border-radius:12px; padding:.7rem .8rem; display:flex; gap:.7rem; align-items:center; margin-bottom:1rem;}
.usercard .av {width:38px; height:38px; border-radius:50%; background:#0B5FFF; display:flex; align-items:center; justify-content:center; font-weight:700; color:#fff;}
.usercard .nm {font-weight:600; line-height:1.2;} .usercard .rl {font-size:.78rem; opacity:.8;}
.hero {background: linear-gradient(135deg, #0B1F4B 0%, #0B5FFF 100%); color:#fff; border-radius:18px; padding:2.4rem 2rem; min-height:430px;}
.hero h1 {color:#fff; font-size:2.1rem; margin:.4rem 0 .6rem 0;} .hero p {opacity:.9; font-size:1.02rem;}
.hero li {margin:.55rem 0; opacity:.95;}
.pill {display:inline-block; padding:.12rem .6rem; border-radius:999px; font-size:.74rem; font-weight:600; letter-spacing:.02em;}
.ocard {background:#fff; border:1px solid #E3E8F2; border-radius:14px; padding:.8rem .95rem; margin-bottom:.6rem; box-shadow:0 1px 2px rgba(20,33,61,.04);}
.ocard .top {display:flex; justify-content:space-between; align-items:center; gap:.5rem;}
.ocard .item {font-weight:600; color:#14213D;} .ocard .meta {color:#5B6784; font-size:.82rem; margin-top:.25rem;}
.pagehead {display:flex; justify-content:space-between; align-items:flex-end; margin-bottom:1rem;}
.pagehead .sub {color:#5B6784; margin-top:-.4rem;}
.chip-note {color:#5B6784; font-size:.8rem;}
.meta-line {color:#7A869F; font-size:.74rem; margin-top:.35rem;}
.outcome {display:inline-block; margin-top:.4rem; padding:.2rem .65rem; border-radius:8px; font-size:.8rem; font-weight:600;}
[data-testid="stMetric"] {background:#fff; border:1px solid #E3E8F2; border-radius:14px; padding:.8rem 1rem; box-shadow:0 1px 2px rgba(20,33,61,.04);}
[data-testid="stChatMessage"] {background:#fff; border:1px solid #E3E8F2; border-radius:14px; padding:.8rem 1rem; margin-bottom:.5rem;}
[data-testid="stForm"] {background:#fff; border:1px solid #E3E8F2; border-radius:14px;}
.stButton button[kind="primary"] {background:#0B5FFF; border:none; font-weight:600;}
.stButton button {border-radius:10px;}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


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
        r = httpx.request(method, f"{API}{path}", headers=headers, timeout=120, **kw)
    except httpx.HTTPError as e:
        raise ApiError(f"We can't reach the service right now. Please try again in a moment. ({type(e).__name__})")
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


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""))


def status_pill(status: str) -> str:
    fg, bg = STATUS_STYLE.get(status, ("#5B6784", "#EEF1F7"))
    return f'<span class="pill" style="color:{fg};background:{bg}">{esc(status.replace("_", " "))}</span>'


def page_header(title: str, subtitle: str = ""):
    st.markdown(f'<div class="pagehead"><div><h2 style="margin:0">{esc(title)}</h2>'
                f'<div class="sub">{esc(subtitle)}</div></div></div>', unsafe_allow_html=True)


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
def _fill(u, p):
    ss["login_user"], ss["login_pw"] = u, p


def login_page():
    st.write("")
    left, right = st.columns([1.15, 1], gap="large")
    with left:
        st.markdown(f"""<div class="hero"><div style="font-weight:700;font-size:1.05rem">🛍️ {BRAND}</div>
            <h1>Help with your orders, in seconds.</h1>
            <p>Track a delivery, check stock, start a return or get a refund, and find answers about shipping and products.</p>
            <ul>
              <li><b>Instant answers</b> about your orders and our policies</li>
              <li><b>Refunds up to $50</b> approved automatically; larger ones reviewed by a person</li>
              <li><b>Private by design</b>: you only ever see your own orders</li>
            </ul></div>""", unsafe_allow_html=True)
    with right:
        st.markdown("## Welcome back")
        st.caption("Sign in to continue to your support assistant.")
        if ss.get("flash"):
            st.warning(ss.pop("flash"))
        with st.form("login"):
            username = st.text_input("Username", key="login_user", placeholder="your username")
            password = st.text_input("Password", type="password", key="login_pw", placeholder="your password")
            if st.form_submit_button("Sign in", type="primary", width="stretch"):
                try:
                    ss["auth"] = api("POST", "/api/v1/auth/login", json={"username": username.strip(), "password": password})
                    for k in ("login_user", "login_pw"):
                        ss.pop(k, None)
                    st.rerun()
                except ApiError as e:
                    st.error(str(e))
        try:
            demo = api("GET", "/api/v1/auth/demo-logins")
        except ApiError:
            demo = []
        if demo:
            with st.expander("Demo accounts (click to fill the form)"):
                cols = st.columns(min(3, len(demo)))
                for i, d in enumerate(demo[:6]):
                    cols[i % len(cols)].button(f"{d['username']}\n{ROLE_LABEL.get(d['role'], d['role'])}", key=f"demo_{d['username']}",
                                               on_click=_fill, args=(d["username"], d["password"]), width="stretch")
        st.markdown('<div class="chip-note">Replies are AI-generated. For anything urgent, contact our support team.</div>', unsafe_allow_html=True)


if not ss.get("auth"):
    login_page()
    st.stop()

# =================================================================== signed in
auth = ss["auth"]
role = auth["role"]
initial = (auth["display_name"] or "?")[0].upper()
with st.sidebar:
    st.markdown(f'<div class="brand"><span class="logo">🛍️</span>{BRAND}</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="usercard"><div class="av">{esc(initial)}</div><div><div class="nm">{esc(auth["display_name"])}</div>'
                f'<div class="rl">{esc(ROLE_LABEL.get(role, role))}</div></div></div>', unsafe_allow_html=True)
    page = st.radio("Menu", PAGES.get(role, PAGES["user"]), label_visibility="collapsed")
    act_box = st.container()          # staff pick the customer here (filled in by the chat page)
    st.divider()
    with st.expander("🔑 Change my password"):
        with st.form("chpw", clear_on_submit=True):
            old = st.text_input("Current password", type="password")
            new = st.text_input("New password", type="password", help="8+ characters with a letter and a digit")
            if st.form_submit_button("Update password", width="stretch"):
                try:
                    api("POST", "/api/v1/auth/change-password", json={"old_password": old, "new_password": new})
                    st.success("Password changed.")
                except ApiError as e:
                    st.error(str(e))
    if st.button("Sign out", width="stretch"):
        logout()
        st.rerun()


def chat_page():
    if role == "user":
        target = auth["customer_id"]
    else:
        customers = api("GET", "/api/v1/customers")
        target = act_box.selectbox("Chat as customer", [c["user_id"] for c in customers],
                                   help="Approvers and admins can chat as any customer to help or test.")
    if ss.get("chat_target") != target:
        ss["chat_target"], ss["msgs"] = target, []
    first = (auth["display_name"] or "there").split()[0] if role == "user" else "there"
    page_header("Support chat", f"Signed in as {target}" if role != "user" else "Ask about orders, returns, shipping or products")

    chat_col, side_col = st.columns([2.3, 1], gap="large")
    orders = []
    try:
        orders = api("GET", "/api/v1/orders/mine", params={"act_as": "" if role == "user" else target})
    except ApiError:
        pass

    with side_col:
        st.markdown("##### Your orders" if role == "user" else f"##### Orders for {esc(target)}")
        if not orders:
            st.caption("No orders yet.")
        for o in orders[:6]:
            when = f"Delivered {o['delivered_on']}" if o["delivered_on"] else (f"Arrives {o['eta']}" if o["eta"] else "")
            st.markdown(f"""<div class="ocard"><div class="top"><span class="item">{esc(o['item'])}</span>{status_pill(o['status'])}</div>
                <div class="meta">{esc(o['order_id'])} · ${o['price']:.2f}{(' · ' + esc(when)) if when else ''}</div></div>""", unsafe_allow_html=True)
            if st.button("Ask about this order", key=f"ask_{o['order_id']}", width="stretch"):
                ss["pending_prompt"] = f"Where is {o['order_id']}?"
        st.markdown('<div class="chip-note">Replies are AI-generated and checked against your real order data.</div>', unsafe_allow_html=True)

    with chat_col:
        if not ss["msgs"]:
            with st.chat_message("assistant", avatar="🛍️"):
                st.write(f"Hi {first}! I'm the {BRAND} assistant. I can track an order, check stock, start a return or refund, "
                         "and answer questions about shipping and products. What can I help you with?")
        for m in ss["msgs"]:
            with st.chat_message(m["role"], avatar="🛍️" if m["role"] == "assistant" else None):
                st.write(m["text"])
                if m.get("outcome"):
                    fg, bg = m["outcome"][1], m["outcome"][2]
                    st.markdown(f'<span class="outcome" style="color:{fg};background:{bg}">{esc(m["outcome"][0])}</span>', unsafe_allow_html=True)
                if m.get("sources"):
                    with st.expander(f"📚 Sources ({len(m['sources'])})"):
                        for x in m["sources"]:
                            st.markdown(f"- {x}")
                if m["role"] == "assistant" and m.get("meta"):
                    st.markdown(f'<div class="meta-line">🤖 {esc(m["meta"])}</div>', unsafe_allow_html=True)
        if not ss["msgs"]:
            st.markdown('<div class="chip-note">Quick questions</div>', unsafe_allow_html=True)
            quick = [("📦 Track my order", "Where is my order?"), ("↩️ Request a refund", "I want a refund"),
                     ("🚚 Shipping times", "How long does shipping take?"), ("🎧 Pair my headphones", "How do I pair my headphones?")]
            for row in (quick[:2], quick[2:]):
                for col, (label, q) in zip(st.columns(2), row):
                    if col.button(label, key=f"qa_{label}", width="stretch"):
                        ss["pending_prompt"] = q

    prompt = st.chat_input("Type your question here...") or ss.pop("pending_prompt", None)
    if prompt:
        ss["msgs"].append({"role": "user", "text": prompt})
        try:
            with st.spinner("Looking into that for you..."):
                r = api("POST", "/api/v1/chat", json={"message": prompt, "act_as": "" if role == "user" else target})
            src = sorted({f"{x['title']} › {x['section']}" for x in (r.get("sources") or [])})
            a = (r.get("action") or {}).get("status")
            outcome = {"AUTO_APPROVED": ("✓ Refund approved", "#0F7B55", "#E3F6EE"),
                       "PENDING_SUPERVISOR": ("⏳ Sent to a supervisor for review", "#A15C00", "#FFF1D6"),
                       "ALREADY_REQUESTED": ("ℹ️ Refund already on file", "#0B5FFF", "#E6EEFF"),
                       "DENIED": ("✕ Not eligible for a refund", "#B42318", "#FDE8E6")}.get(a)
            ss["msgs"].append({"role": "assistant", "text": r.get("reply", ""), "sources": src, "outcome": outcome,
                               "meta": f"{r.get('disclosure', 'AI-generated response')} · {r.get('provider', '')}"})
        except ApiError as e:
            ss["msgs"].append({"role": "assistant", "text": f"I'm sorry, something went wrong: {e}"})
        st.rerun()


def approvals_page():
    page_header("Refund approvals", "Refunds above $50 wait here for a person to approve or decline them")
    rows = api("GET", "/api/v1/refunds/pending")
    total = sum(r["amount"] for r in rows)
    m1, m2, m3 = st.columns(3)
    m1.metric("Waiting for review", len(rows))
    m2.metric("Total value", f"${total:,.2f}")
    m3.metric("Auto-approve limit", "$50.00")
    st.write("")
    if not rows:
        st.success("You're all caught up. No refunds are waiting.")
    for r in rows:
        with st.container(border=True):
            a, b, c = st.columns([3, 1.3, 1.6])
            a.markdown(f"**Refund #{r['id']}** · order `{r['order_id']}`  \nCustomer: {esc(r['user_id'])} · requested {esc(r.get('created', ''))}")
            a.caption(esc(r.get("reason", "")))
            b.markdown(f"<div style='font-size:1.6rem;font-weight:700;color:#14213D'>${r['amount']:,.2f}</div>", unsafe_allow_html=True)
            with c:
                x, y = st.columns(2)
                if x.button("Approve", key=f"ap{r['id']}", type="primary", width="stretch"):
                    api("POST", f"/api/v1/refunds/{r['id']}/decision", json={"approve": True})
                    st.rerun()
                if y.button("Decline", key=f"de{r['id']}", width="stretch"):
                    api("POST", f"/api/v1/refunds/{r['id']}/decision", json={"approve": False})
                    st.rerun()


def data_page():
    page_header("Manage data", "Add customers, orders and stock. Use sample data only while this is a demo.")
    st.caption("Never type real card, ID or passport numbers: the server refuses them.")
    users, orders_all, stock = (api("GET", f"/api/v1/admin/{k}") for k in ("users", "orders", "inventory"))
    m1, m2, m3 = st.columns(3)
    m1.metric("Customers", len(users))
    m2.metric("Orders", len(orders_all))
    m3.metric("Stock lines", len(stock))
    st.write("")
    tab_csv, tab_user, tab_order, tab_stock, tab_view = st.tabs(
        ["📄 Import CSV", "👤 Add customer", "📦 Add order", "🏬 Add stock", "👀 Current data"])
    customer_ids = [u["user_id"] for u in users]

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
        st.dataframe(pd.DataFrame(users), hide_index=True, width="stretch")
        st.subheader("Orders")
        st.dataframe(pd.DataFrame(orders_all), hide_index=True, width="stretch")
        st.subheader("Stock")
        st.dataframe(pd.DataFrame(stock), hide_index=True, width="stretch")


def accounts_page():
    page_header("Login accounts", "Who can sign in, and what they can open. Passwords are stored as one-way hashes.")
    accts = api("GET", "/api/v1/admin/accounts")
    m1, m2, m3 = st.columns(3)
    m1.metric("Accounts", len(accts))
    m2.metric("Active", sum(1 for a in accts if a["active"]))
    m3.metric("Locked", sum(1 for a in accts if a["locked"]))
    st.caption("**Roles:** `user` = their own chat only · `approver` = approvals + chat as any customer · `admin` = everything")
    tab_list, tab_add, tab_csv = st.tabs(["👥 Accounts", "➕ Add account", "📄 Import accounts CSV"])

    with tab_list:
        view = pd.DataFrame(accts)
        if not view.empty:
            view["status"] = view.apply(lambda a: "🔒 Locked" if a["locked"] else ("🟢 Active" if a["active"] else "⚪ Disabled"), axis=1)
            st.dataframe(view[["username", "display_name", "role", "customer_id", "status", "last_login"]], hide_index=True, width="stretch")
        names = [a["username"] for a in accts]
        who = st.selectbox("Pick an account to change", names)
        cur = next((a for a in accts if a["username"] == who), None)
        if cur:
            c1, c2, c3 = st.columns(3)
            if c1.button("Unlock", disabled=not cur["locked"], help="Clear a lock after too many wrong passwords", width="stretch"):
                api("POST", f"/api/v1/admin/accounts/{who}/unlock")
                st.success(f"{who} unlocked.")
                st.rerun()
            if c2.button("Disable" if cur["active"] else "Enable", width="stretch"):
                try:
                    api("POST", f"/api/v1/admin/accounts/{who}/active", json={"active": not cur["active"]})
                    st.rerun()
                except ApiError as e:
                    st.error(str(e))
            with c3.popover("Reset password", width="stretch"):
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


try:
    if page.endswith("Support chat"):
        chat_page()
    elif page.endswith("Refund approvals"):
        approvals_page()
    elif page.endswith("Manage data"):
        data_page()
    elif page.endswith("Login accounts"):
        accounts_page()
except ApiError as e:
    st.error(str(e))
