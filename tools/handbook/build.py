"""Builds handbook.html from shots.json, img/meta.json and data.json in the output folder.

Usage: python build.py OUT_DIR"""
import json, html, os, re, sys, datetime

H = os.path.abspath(sys.argv[1])
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SH = json.load(open(f"{H}/shots.json"))
META = json.load(open(f"{H}/img/meta.json"))
D = json.load(open(f"{H}/data.json"))
CSS_FILE = os.path.join(REPO, "core", "static", "core", "app.css")
e = html.escape
APP = {"erp": "ERP System", "crm": "CRM System"}
NAMES = {a["email"].split("@")[0]: (a["name"], ", ".join(a["roles"]) or "All roles") for a in D["access"]}
RULES = {r["key"]: r for r in D["rules"]}

parts = []
toc = []
add = parts.append


def rule_txt(key):
    r = RULES.get(key)
    return f"{r['name']} = <b>{r['default'].rstrip('0').rstrip('.') if '.' in r['default'] else r['default']} {e(r['unit'])}</b>" if r else key


def table(head, rows, cls=""):
    out = [f'<table class="t {cls}"><thead><tr>' + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>"]
    for r in rows:
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def chapter(n, title, intro):
    toc.append((n, title))
    add(f'<section class="chapter"><h1 id="ch{n}"><span class="chn">{n}</span>{e(title)}</h1>')
    if intro:
        add(f'<p class="intro">{intro}</p>')


# ---------------------------------------------------------------------------
today = datetime.date.today().strftime("%d %B %Y")
add(f"""<section class="cover">
<div class="mark">ERP&nbsp;&amp;&nbsp;CRM</div>
<h1>User handbook</h1>
<h2>ERP System and CRM System for animal-health companies</h2>
<p class="sub">Review edition: every user, every workflow and every screen as it is today, before
Phase&nbsp;2. Mark what to fix or change using the figure, colour (C) and name (N) numbers.</p>
<table class="kv">
<tr><td>Date</td><td>{today}</td></tr>
<tr><td>Version</td><td>main branch after the design Phase&nbsp;1 merge</td></tr>
<tr><td>Data</td><td>Demo company "Nile Delta Animal Health (Demo)". All names, companies and figures are fictional.</td></tr>
<tr><td>Log-in</td><td>any user below with password <b>Demo2026pass</b>; the 6-digit code is shown on screen</td></tr>
</table></section>""")

add("""<section class="chapter howto"><h1>How to use this handbook for feedback</h1>
<p>Every screenshot has a figure number (for example <b>Fig. 6.3</b>). Every colour has a number
(<b>C1</b>–<b>C25</b>, chapter 13) and every name the users see has a number (<b>N001</b>…,
chapter 14). Write your changes as short lines that start with the number:</p>
<div class="ex"><p><b>Fig. 6.3</b>: the Approve button should be green and on the left.</p>
<p><b>C9</b>: change the left menu colour to our brand green #0B6E4F.</p>
<p><b>N017</b>: rename "Opportunities" to "Deals".</p>
<p><b>Ch. 12, rule A3</b>: a lead with no product line should go to the Sales Manager, not stay unassigned.</p></div>
<p>Chapter 12 explains every way the system gives work to people today (assignments, approvals and
notifications), with the questions I think need your decision. Chapter 15 lists problems I noticed while
taking the screenshots. Chapter 16 is a blank sheet for your notes.</p>
<p>Under each screenshot: <b>who</b> is logged in, <b>which app</b> and <b>address</b>, what the screen is
for, and the <b>buttons</b> on it, so you can name a button exactly.</p>
</section>""")

TOC_AT = len(parts)
add("")  # placeholder for the contents

# ---------------------------------------------------------------------------
chap_no = {}
for n, c in enumerate(SH["chapters"], start=1):
    chap_no[c["key"]] = n
    chapter(n, c["title"], c["intro"])
    if c["key"] == "users":
        rows = []
        for a in D["access"]:
            u = a["email"].split("@")[0]
            mods = "; ".join(f"<b>{e(m['title'])}</b> ({len(m['pages'])})" for m in a["modules"] if m["title"] != "Home")
            rows.append([f"<b>{e(a['name'])}</b><br><span class='mono'>{e(a['email'])}</span>",
                         e(", ".join(a["roles"])) + (" <i>(superuser)</i>" if a["superuser"] else ""), mods])
        add("<h2>Who has which modules</h2><p class='small'>Number of pages in brackets. The full page list for each user follows.</p>")
        add(table(["User", "Roles", "Modules (pages)"], rows, "users"))
        add("<h2>Pages each user can open</h2><div class='cols2'>")
        for a in D["access"]:
            add(f"<div class='acc'><h3>{e(a['name'])} <span class='small'>· {e(', '.join(a['roles']))}</span></h3>")
            for m in a["modules"]:
                add(f"<p><b>{e(m['title'])}:</b> {e(', '.join(m['pages']))}</p>")
            add("</div>")
        add("</div><h2>Home pages</h2>")
    fig = 0
    for i, s in enumerate(SH["shots"]):
        if s["ch"] != c["key"]:
            continue
        m = META[i]
        fig += 1
        s["fig"] = f"{n}.{fig}"
        who = "Not logged in" if not s["user"] else f"{NAMES[s['user']][0]} ({s['user']}@demo.example · {NAMES[s['user']][1]})"
        where = f"{APP[s['app']]}{' on a phone' if s['phone'] else ''} · <span class='mono'>{e(s['url'])}</span>"
        btns = m.get("buttons") or []
        btn_html = (" · ".join(f"<span class='btn'>{e(b)}</span>" for b in btns)) if btns else "<i>none</i>"
        cls = "phone" if s["phone"] else ("tall" if s["full"] else "")
        add(f"""<figure class="{cls}"><figcaption><span class="fno">Fig. {n}.{fig}</span> {e(s['title'])}</figcaption>
<img src="img/{m['file']}">
<div class="cap"><p class="meta"><b>Logged in:</b> {e(who)} &nbsp;·&nbsp; <b>Where:</b> {where}</p>
{f"<p>{s['desc']}</p>" if s['desc'] else ""}
<p class="btns"><b>Buttons on this screen:</b> {btn_html}</p></div></figure>""")
    if c["key"] == "assign":
        A = chap_no["assign"]
        add(f"<h2>{A}.A Leads: how a new lead finds its owner</h2>")
        add("""<ol class="steps">
<li>A lead is created by hand, by CSV import, from a campaign or from the pipeline's quick-add.</li>
<li>If the person creating it chose an owner, that person owns it. Otherwise the <b>assignment rules</b> run.</li>
<li>Rules are tried in <b>sequence</b> order. A rule matches when the lead's <b>region</b>, <b>product line</b>,
<b>business type</b> and <b>score</b> fit the rule (an empty criterion matches everything). The first match wins.</li>
<li>The lead gets the rule's <b>team</b>. If the rule names a <b>user</b>, that user gets it. Otherwise the system
picks a team member who: is active, has <i>Receives automatic assignments</i> ticked, covers the lead's region
(no regions = whole team territory) and is below their <i>Maximum open leads</i>. Among them, the one with the
<b>fewest open leads</b> wins; on a tie, the one who received a lead longest ago.</li>
<li>The chosen representative gets an in-app notification (no email). The change is written to the audit trail.</li>
<li>If no rule matches, the lead stays <b>unassigned</b> and appears in <i>Unassigned leads</i> on the dashboard of
sales managers. <b>Assign all</b> runs the rules again; a manager can also set the owner by hand.</li>
<li>Only an <b>open</b> lead with no owner is assigned automatically. Changing a lead later does not re-run the rules.</li></ol>""")
        add("<h3>Assignment rules today (demo data)</h3>")
        add(table(["Rule", "Seq.", "Regions", "Product line", "Business types", "Min. score", "Team", "Fixed user"],
                  [[f"A{k}: {e(r['name'])}", r["seq"], e(", ".join(r["regions"]) or "any"), e(r["line"]),
                    e(", ".join(r["types"]) or "any"), r["score"], e(r["team"]), e(r["user"] or "— (least busy member)")]
                   for k, r in enumerate(D["arules"], 1)]))
        add("<h3>Sales teams and members</h3>")
        for t in D["teams"]:
            add(f"<p><b>{e(t['name'])}</b>: leader {e(t['leader'])}, product line {e(t['line'])}, territory {e(', '.join(t['regions']) or 'all regions')}.</p>")
            add(table(["Member", "Own territory", "Gets automatic assignments", "Max. open leads"],
                      [[e(m["user"]), e(", ".join(m["regions"])), "yes" if m["auto"] else "<b>no</b>", m["max"] or "no limit"] for m in t["members"]]))
        add("<h3>Open leads today and who owns them</h3>")
        add(table(["Lead", "Owner", "Team", "Region", "Product line"],
                  [[f"{e(l['num'])} {e(l['name'])}", e(l["owner"]), e(l["team"]), e(l["region"]), e(l["line"])] for l in D["leads"]]))
        add("""<h3>Who can see and change which leads</h3>""")
        add(table(["Role", "Sees", "Can change"], [
            ["Sales Representative", "Leads they own, all leads of the teams they belong to, and leads with no owner and no team",
             "Leads they own, leads of their teams, unowned leads"],
            ["Sales Manager, Marketing, System Administrator", "All leads", "All leads"],
            ["General Manager, Executive Management", "All leads", "Read only"]]))
        add(f"<h2>{A}.B Accounts: two different \"salesperson\" fields</h2>")
        add("""<p>Today an account can have a responsible person in two places, and different parts of the system read different ones:</p>""")
        add(table(["Field", "Where it is set", "Used by"], [
            ["<b>Salesperson</b> on the contact (one person)", "Contacts › contact form; filled automatically when a lead is converted and the contact had none",
             "Sales: default salesperson on new quotations (if empty: the person creating the quotation). CRM: activity plans launched on an account, campaign targets without a named user"],
            ["<b>Representative per product line</b> (CRM)", "CRM › account › Edit", "CRM: who sees the account as \"mine\", segments filtered by representative, account lists"]]))
        add(table(["Account", "Product line", "CRM representative", "Contact salesperson"],
                  [[e(r["account"]), e(r["line"]), e(r["rep"]), e(r["contact_sp"])] for r in D["reps"]]))
        add(f"<h2>{A}.C Activities and activity plans</h2>")
        add("""<p>Every activity (call, visit, task, offer) has one <b>assignee</b>. By default it is the person who creates it.
Only the assignee or a sales manager can edit it or mark it done. Overdue activities produce a reminder for the sales manager.
An <b>activity plan</b> creates several activities at once; each step goes to one of: the record's salesperson
(the lead's owner, or the contact's salesperson for an account), the team leader, or a named user. If the target
is empty, the step goes to the person launching the plan.</p>""")
        for p in D["aplans"]:
            add(f"<p><b>{e(p['name'])}</b></p>")
            add(table(["Step", "Due after (days)", "Assigned to"],
                      [[e(s["summary"]), s["days"], e(s["to"] + (f": {s['user']}" if s["user"] else ""))] for s in p["steps"]] or [["<i>no steps</i>", "", ""]]))
        add(f"<h2>{A}.D Approvals: assigned to roles, not to people</h2>")
        add("""<p>Approvals are not given to a named person. Everyone who holds the approving role is notified and
any one of them can approve. There is no deputy, no escalation when nobody acts, and no approval limit per person.</p>""")
        add(table(["What", "When approval is needed", "Who can approve", "Who is notified"], [
            ["Sales order: discount", rule_txt("sales_discount_approval_pct") + " (a line's discount below the price list above this)", "Sales Manager or General Manager", "Sales Manager, General Manager"],
            ["Sales order: credit", "The customer's open balance + this order exceeds the credit limit in Customer terms", "Finance Officer or General Manager", "Finance, General Manager"],
            ["Sales order with both reasons", "Both of the above", "One person who holds roles for <b>both</b> reasons (in the demo: only the General Manager)", ""],
            ["Purchase order", rule_txt("po_approval_value"), "General Manager or Executive Management", "General Manager, Executive Management"],
            ["Purchase plan", "Every plan, when Procurement submits it", "General Manager only", "General Manager"],
            ["Stock count difference", rule_txt("count_approval_value") + " (difference value above this)", "General Manager", "General Manager"],
            ["Write-off", "Every write-off", "General Manager <b>and</b> QA Officer (both, any order)", "General Manager, QA"],
            ["Customer licence", "Every new or renewed licence", "Regulatory Affairs or System Administrator", "Regulatory Affairs (reminder)"],
            ["Received lots (quarantine)", "Every receipt", "QA Officer", "QA"]]))
        add(f"<h2>{A}.E Other work given to people</h2>")
        add(table(["Event", "Goes to"], [
            ["Sales order confirmed", "Warehouse Officer (notification)"],
            ["Customer return received", "Finance Officer and Accountant"],
            ["Purchase order confirmed", "Warehouse Officer and Inventory Controller"],
            ["Stock count", "The person named in <i>Assigned to</i> on the count; a recount request notifies that person"],
            ["Near-expiry lots", "Inventory and Sales roles; escalated after " + rule_txt("near_expiry_escalation_days")],
            ["Quotation about to expire", "Its salesperson and the Sales Manager (reminder)"],
            ["Follow up a near-expiry offer", "The representative who made the offer and the Sales Manager (reminder)"],
            ["Overdue CRM activities", "Sales Manager (reminder, per representative)"],
            ["Reminders in general", "Everyone with the reminder's roles, plus any named users"]]))
        add(f"<h2>{A}.F Questions for you about assignments</h2><ol class='q'>")
        for q in [
            "<b>Unassigned leads.</b> Two vaccine enquiries (Hatchery wants a Marek's and ND programme; Nile Breeders – vaccine prices) stay unassigned because they have no product line, and every rule requires one or a feed-mill type. Should leads with no product line go to a default person (for example the Sales Manager), or should the product line be required when a lead is entered?",
            "<b>Two salesperson fields.</b> Keep both the contact's single salesperson and the CRM's representative per product line, or use only the per-product-line representative everywhere (quotations, plans, campaigns)?",
            "<b>Team visibility.</b> Representatives see all leads of their team, including colleagues' leads. Should they see only their own?",
            "<b>Approvals.</b> Should approvals go to named people with deputies and an escalation after N days, and should approvers have amount limits (for example the Sales Manager up to 10 % discount, the General Manager above)?",
            "<b>Orders with two approval reasons.</b> Today one person must hold both roles. Should each reason be approved separately by its own approver?",
            "<b>Load balancing.</b> Should automatic assignment count only open leads (today) or also open opportunities and activities? Should the Sales Manager receive automatic assignments?",
            "<b>Re-assignment.</b> When a representative leaves or is away, should their open leads, activities and accounts move automatically to another member?",
            "<b>Notifications.</b> New-lead notifications are in-app only. Should they also be emailed (or sent another way)?"]:
            add(f"<li>{q}</li>")
        add("</ol>")
    add("</section>")


def F(title):
    for x in SH["shots"]:
        if x["title"] == title and "fig" in x:
            return "Fig. " + x["fig"]
    raise SystemExit("no figure " + title)

# ---------------------------------------------------------------------------
n = len(SH["chapters"]) + 1
chapter(n, "Design: colours, type and building blocks",
        "The colours and type used on every screen, numbered so you can name the ones to change. "
        "Each swatch shows the colour, its code and where it is used.")
css = open(CSS_FILE).read()
tok = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{3,8})", css))
USE = {"ink": "Main text", "ink-2": "Secondary text", "ink-3": "Muted text (hints, dates)", "line": "Borders and table lines",
       "bg": "Page background", "card": "Cards and tables", "brand": "Primary buttons, links, active items",
       "brand-soft": "Light highlight behind active items", "side": "Left menu background", "side-2": "Left menu: active item",
       "side-ink": "Left menu text", "ok": "Success text", "ok-soft": "Success background", "warn": "Warning text",
       "warn-soft": "Warning background", "bad": "Error / danger text", "bad-soft": "Error background", "info": "Information text",
       "info-soft": "Information background", "st-draft": "Status: draft (text)", "st-waiting": "Status: waiting (text)",
       "st-progress": "Status: in progress (text)", "st-done": "Status: done (text)", "st-stopped": "Status: cancelled/blocked (text)",
       "row-hover": "Table row under the mouse"}
sw = []
k = 0
for name, use in USE.items():
    if name in tok:
        k += 1
        bg = f"--{name}-bg"
        sw.append(f"<div class='sw'><div class='chip' style='background:{tok[name]}'></div><b>C{k}</b> {e(use)}<br><span class='mono'>{tok[name]}</span></div>")
add("<div class='swatches'>" + "".join(sw) + "</div>")
add("<h2>Status colours</h2><p>One colour scale for every status in both apps:</p>")
for t, label, ex in [("draft", "Draft / not started", "Draft, Quotation, RFQ, New"), ("waiting", "Waiting for someone", "To approve, Pending, Quarantine, Near expiry, Partial"),
                     ("progress", "In progress", "Sent, Ready, Sales order, Purchase, Submitted, Qualified"), ("done", "Done / good", "Posted, Done, Approved, Passed, Paid, Won"),
                     ("stopped", "Cancelled or blocked", "Cancelled, Rejected, Expired, Recalled, Lost")]:
    add(f"<p><span class='pill' style='color:{tok.get('st-'+t)};background:{tok.get('st-'+t+'-bg')}'>{label}</span> &nbsp;e.g. {e(ex)}</p>")
add("""<h2>Type and shapes</h2>""")
add(table(["Item", "Today"], [
    ["Font", "Inter if installed, otherwise Segoe UI (Windows) or the system font"],
    ["Text sizes", "0.78 / 0.86 / 1 / 1.2 / 1.55 rem (12.5 / 13.8 / 16 / 19 / 25 px)"],
    ["Corner radius", "12 px on cards, smaller on buttons and inputs"],
    ["Icons", "Bootstrap Icons (outline style)"],
    ["Left menu", "Dark navy (C9), white text; modules with a red count badge"],
    ["Product mark", "Blue square with a capsule icon, top left, with the app name and the company"]]))
add("""<h2>Building blocks you will see on every screen</h2>""")
add(table(["Block", "What it is", "Seen in"], [
    ["Module tiles", "The grid of modules on the home page, with items waiting", F("Home page (ERP System)")],
    ["Grouped menu", "Daily work, Reports, Configuration inside a module", F("Inside a module: the grouped menu")],
    ["Breadcrumbs", "Module › Page › Record above every title", "all pages"],
    ["Quick search", "Ctrl+K box for pages and records", F("Quick search (Ctrl+K)")],
    ["Status steps", "The progress line on records (quotation → order → delivered → invoiced)", f"chapter {chap_no['sales']}"],
    ["Status badge", "Small coloured pill with the status", "all lists"],
    ["Primary button", "One solid blue button per page; other actions in More", "all record pages"],
    ["Counters", "Buttons such as \"1 Delivery\" that open related records", "record pages"],
    ["List toolbar", "Search, filters as chips, count, Excel/PDF", "all lists"],
    ["Reminder card", "Coloured left edge by priority; What the data shows / Impact / Recommendation / Why", F("Reminders")]]))
add("</section>")

# ---------------------------------------------------------------------------
n += 1
chapter(n, "Names: every label users see",
        "Each name has a number. Write the number and the new name in the empty column, or in your message. "
        "Changing a name changes it on every screen, in the menus, in notifications and in documents.")
rows = []
c = 0


def nm(kind, name, extra=""):
    global c
    c += 1
    rows.append([f"N{c:03d}", e(kind), f"<b>{e(name)}</b>" + (f" <span class='small'>{e(extra)}</span>" if extra else ""), ""])


nm("Product", "ERP System"); nm("Product", "CRM System")
for s in D["nav"]:
    nm("Module", s["title"])
    for i in s["items"]:
        nm(f"Page in {s['title']}", i["label"], {"reports": "(Reports group)", "config": "(Configuration group)"}.get(i["group"], ""))
for r in D["roles"]:
    nm("Role", r["name"], r["description"])
for st in D["statuses"]:
    for v in st["values"]:
        nm(f"Status: {st['what']}", v)
seen = set()
for s in D["stages"]:
    if s["name"] in seen:
        continue
    seen.add(s["name"])
    nm("CRM pipeline stage", s["name"], f"{s['prob']}%")
for a in D["activity_types"]:
    nm("CRM activity type", a)
for r in D["rules"]:
    nm(f"Business rule ({r['module']})", r["name"], f"default {r['default']} {r['unit']}")
add(table(["No.", "Kind", "Name today", "New name"], rows, "names"))
add("</section>")

# ---------------------------------------------------------------------------
n += 1
chapter(n, "Things I noticed while making this handbook",
        "Problems seen on the screens above. Some are already planned for Phase 2.")
add("<ol class='q'>")
for t in [
    "<b>Phase 2 not done yet.</b> Several ERP lists still have the old Filter button and old headers (for example " + F("Contact list") + ", Contacts). The ERP chat converts every ERP screen in Phase 2.",
    "<b>Two breadcrumb lines on CRM pages.</b> CRM pages show the shell's breadcrumb and their own (" + F("A visit route") + "). The CRM chat's step 2 removes its own.",
    "<b>CRM screens are English only.</b> The CRM menu and screens have no Arabic yet (14 menu labels and the screens).",
    "<b>Sales figures on accounts don't agree.</b> An account can show \"Sales 0\" or \"Last order: none yet\" next to a 12-month revenue (" + F("An account: everything on one page") + "): revenue is counted from invoices, orders from sales orders, and the demo has invoices without orders.",
    "<b>CRM tasks appear in ERP System.</b> The ERP home shows \"Leads to qualify\" and \"Unassigned leads\" although the CRM menu is hidden there (" + F("Home page (ERP System)") + ").",
    "<b>Unassigned leads that can never be assigned.</b> See chapter 12, question 1.",
    "<b>An order with two approval reasons</b> can only be approved by someone who holds both roles (chapter 12.D).",
    "<b>WhatsApp links</b> use a small country-code list inside the CRM until the country list gets dialling codes."]:
    add(f"<li>{t}</li>")
add("</ol></section>")

n += 1
chapter(n, "Your notes", "Write a figure (Fig.), colour (C), name (N) or chapter number, then what to fix or change.")
add("<table class='t notes'><thead><tr><th style='width:22%'>Number</th><th>Fix or change</th></tr></thead><tbody>" + "<tr><td></td><td></td></tr>" * 22 + "</tbody></table></section>")

# contents
toc_html = ["<section class='chapter toc'><h1>Contents</h1><ol>"]
for num, title in toc:
    figs = sum(1 for s in SH["shots"] if s.get("fig", "").startswith(f"{num}."))
    toc_html.append(f"<li><a href='#ch{num}'><span>{num}.</span> {e(title)}</a>{f' <span class=small>({figs} screens)</span>' if figs else ''}</li>")
toc_html.append("</ol></section>")
parts[TOC_AT] = "".join(toc_html)

STYLE = """
@page { size: A4; margin: 14mm 13mm 16mm 13mm; }
* { box-sizing: border-box; }
body { font-family: "Inter","Segoe UI",system-ui,Arial,sans-serif; color:#16202c; font-size:10pt; line-height:1.45; margin:0; }
h1 { font-size:20pt; margin:0 0 6mm; color:#0f1b2d; }
h2 { font-size:13pt; margin:7mm 0 2.5mm; color:#0f1b2d; break-after:avoid; }
h3 { font-size:11pt; margin:5mm 0 2mm; break-after:avoid; }
.chapter { break-before: page; }
.chn { display:inline-block; background:#1d4ed8; color:#fff; border-radius:8px; padding:1px 10px; margin-right:10px; }
.intro { font-size:11pt; color:#3a4656; margin-bottom:6mm; }
.cover { height: 255mm; display:flex; flex-direction:column; justify-content:center; padding: 0 8mm; background:linear-gradient(160deg,#0f1b2d 0%,#16263d 60%,#1d4ed8 100%); color:#fff; border-radius:6mm; }
.cover h1 { color:#fff; font-size:40pt; margin:4mm 0; } .cover h2 { color:#b7c3d3; font-weight:500; margin:0 0 8mm; font-size:15pt; }
.cover .mark { font-weight:700; letter-spacing:3px; color:#9db7ff; } .cover .sub { font-size:12pt; max-width:150mm; }
.cover .kv td { color:#dce5f0; padding:2px 10px 2px 0; vertical-align:top; } .cover .kv td:first-child { color:#9db7ff; }
.howto { break-before: page; } .ex { background:#f3f5f8; border-left:4px solid #1d4ed8; padding:3mm 5mm; margin:4mm 0; border-radius:2mm; } .ex p { margin:1mm 0; }
.toc ol { list-style:none; padding:0; font-size:12pt; } .toc li { padding:2.2mm 0; border-bottom:1px solid #e4e8ee; } .toc a { color:#16202c; text-decoration:none; } .toc span { color:#1d4ed8; font-weight:700; }
figure { margin:0 0 7mm; break-inside:avoid; border:1px solid #e4e8ee; border-radius:3mm; overflow:hidden; }
figcaption { background:#f3f5f8; padding:2mm 4mm; font-weight:600; font-size:11pt; border-bottom:1px solid #e4e8ee; }
.fno { color:#1d4ed8; margin-right:2mm; }
figure img { display:block; width:100%; }
figure.tall img { width:auto; max-width:100%; max-height:200mm; margin:0 auto; }
figure.phone img { width:auto; max-height:170mm; margin:2mm auto; border:1px solid #e4e8ee; border-radius:3mm; }
.cap { padding:2mm 4mm 3mm; border-top:1px solid #e4e8ee; } .cap p { margin:1mm 0; }
.meta { color:#4a5666; font-size:8.5pt; } .btns { font-size:8.5pt; color:#4a5666; }
.btn { display:inline-block; border:1px solid #c9d2de; border-radius:4px; padding:0 4px; margin:1px 0; color:#16202c; background:#fff; white-space:nowrap; }
.mono { font-family: Consolas, "Courier New", monospace; font-size:8.5pt; }
.small { font-size:8.5pt; color:#5c6878; }
table.t { width:100%; border-collapse:collapse; margin:2mm 0 5mm; font-size:8.8pt; }
table.t th { background:#0f1b2d; color:#fff; text-align:left; padding:1.6mm 2mm; font-weight:600; }
table.t td { border-bottom:1px solid #e4e8ee; padding:1.5mm 2mm; vertical-align:top; }
table.t tr { break-inside:avoid; } table.t tr:nth-child(even) td { background:#f8f9fb; }
table.names td:last-child, table.names th:last-child { width:28%; } table.names td:last-child { border-bottom:1px solid #b9c3d0; }
table.notes td { height:11mm; border-bottom:1px solid #b9c3d0; }
.cols2 { column-count:2; column-gap:7mm; font-size:8.5pt; } .acc { break-inside:avoid; margin-bottom:3mm; } .acc h3 { margin:0 0 1mm; font-size:9.5pt; } .acc p { margin:0.5mm 0; }
.swatches { display:grid; grid-template-columns:repeat(3,1fr); gap:3mm; }
.sw { border:1px solid #e4e8ee; border-radius:2mm; padding:2mm; font-size:8.8pt; break-inside:avoid; }
.chip { height:12mm; border-radius:1.5mm; border:1px solid rgba(0,0,0,.08); margin-bottom:1.5mm; }
.pill { display:inline-block; padding:1px 10px; border-radius:999px; font-weight:600; font-size:9pt; }
ol.steps li, ol.q li { margin-bottom:2mm; }
"""
doc = f"<!doctype html><html><head><meta charset='utf-8'><title>ERP and CRM user handbook</title><style>{STYLE}</style></head><body>{''.join(parts)}</body></html>"
open(f"{H}/handbook.html", "w").write(doc)
print("figures:", sum(1 for s in SH["shots"] if "fig" in s), "names:", c)
