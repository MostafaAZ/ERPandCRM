#!/usr/bin/env bash
# Rebuilds the user handbook PDF from a fresh copy of the demo data.
#
#   tools/handbook/make_handbook.sh [OUT_DIR] [PDF_PATH]
#
# OUT_DIR (default build/handbook) holds the throwaway database, the
# screenshots and handbook.html. Your own db.sqlite3 is not touched.
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT="${1:-build/handbook}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
PDF="${2:-$OUT/ERP_CRM_User_Handbook.pdf}"
HB=tools/handbook

export DATABASE_NAME="$OUT/handbook.sqlite3"
rm -f "$DATABASE_NAME"
echo "Seeding a fresh demo database in $OUT..."
python manage.py migrate -v0
python manage.py seed_demo > "$OUT/seed.log"
python manage.py run_daily_jobs > /dev/null
HANDBOOK_OUT="$OUT" python manage.py shell < "$HB/data.py" > /dev/null

echo "Starting ERP System (8100) and CRM System (8101)..."
PRODUCT_NAME="ERP System" PRODUCT_TAGLINE="Inventory, purchasing, sales and accounting for animal health" \
  NAV_HIDE=crm SESSION_COOKIE_NAME=erp_session CSRF_COOKIE_NAME=erp_csrftoken \
  python manage.py runserver 8100 --noreload > "$OUT/erp.log" 2>&1 &
ERP_PID=$!
PRODUCT_NAME="CRM System" PRODUCT_TAGLINE="Customers, pipeline and field sales for animal health" \
  NAV_SECTIONS=home,crm,contacts,products,settings SESSION_COOKIE_NAME=crm_session CSRF_COOKIE_NAME=crm_csrftoken \
  python manage.py runserver 8101 --noreload > "$OUT/crm.log" 2>&1 &
CRM_PID=$!
trap 'kill $ERP_PID $CRM_PID 2>/dev/null || true' EXIT
for port in 8100 8101; do
  for _ in $(seq 60); do
    curl -s -o /dev/null "http://localhost:$port/login/" && break
    sleep 1
  done
done

echo "Taking screenshots..."
python "$HB/shots.py" "$OUT/shots.json"
rm -rf "$OUT/img"
node "$HB/run.js" "$OUT/shots.json" "$OUT/img" > "$OUT/shots.log"
if grep -q "ERR" "$OUT/shots.log"; then
  echo "Some screens failed; see $OUT/shots.log:"
  grep "ERR" "$OUT/shots.log"
fi

echo "Building the PDF..."
python "$HB/build.py" "$OUT"
node "$HB/pdf.js" "$OUT" "$PDF"
echo "Done: $PDF"
