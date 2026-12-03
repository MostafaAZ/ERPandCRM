@echo off
rem Double-click to start the ERP System: inventory, purchasing, sales,
rem accounting and reports. Opens in your browser at http://localhost:8000
set "PRODUCT_NAME=ERP System"
set "PRODUCT_TAGLINE=Inventory, purchasing, sales and accounting for animal health"
set "NAV_HIDE=crm"
set "SESSION_COOKIE_NAME=erp_session"
set "CSRF_COOKIE_NAME=erp_csrftoken"
call "%~dp0launcher\start.bat" "ERP System" 8000 "/"
