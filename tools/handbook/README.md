# User handbook generator

Builds the review handbook PDF. It contains every user and every workflow, with
screenshots, the assignment rules, the colours (C numbers) and every label users
see (N numbers).

```bash
tools/handbook/make_handbook.sh            # writes build/handbook/ERP_CRM_User_Handbook.pdf
```

What it does:

1. **Data.** Seeds a fresh demo database in `build/handbook/`, so your own
   `db.sqlite3` is not touched.
2. **Servers.** Starts ERP System on port 8100 and CRM System on port 8101.
   Both use the same settings as the Windows launchers.
3. **Screenshots.** Logs in as each demo user and takes every screenshot in
   `shots.py`.
4. **PDF.** Builds `handbook.html` and prints it to PDF with Chromium.

It needs Linux or macOS, Python with the project's requirements, Node.js
with Playwright's Chromium, and `curl`. A run takes about five minutes.

| File | Role |
|---|---|
| `shots.py` | Chapters and screenshots: who is logged in, which app, which address, and the text under each figure. |
| `run.js` | Takes the screenshots. It also records the buttons on each screen and any errors. |
| `data.py` | Exports, from the database: each user's pages, the names (N numbers), and the teams, assignment rules and representatives. |
| `build.py` | Writes `handbook.html`. It holds the fixed text: the assignments chapter, the approvals table, the design chapter and "Things I noticed". |
| `pdf.js` | Prints the HTML to A4 PDF with page numbers. |

Keep it up to date:

- **Record addresses.** Screenshots of records use the IDs the demo seed
  creates (for example `/sales/orders/5/` is the order waiting for approval).
  If the seed changes, check `build/handbook/shots.log` and update the
  addresses in `shots.py`.
- **Fixed text.** The approvals table, the assignment explanation, the
  questions and "Things I noticed" in `build.py` describe the system as it was
  in December 2026. Update them when that behaviour changes.
- **Screen problems.** Any screen that fails to load or raises a JavaScript
  error is listed at the end of the run.
