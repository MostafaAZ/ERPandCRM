@echo off
rem Double-click to start the CRM System: leads, pipeline, visits, teams and
rem campaigns. Opens in your browser at http://localhost:8001
set "PRODUCT_NAME=CRM System"
set "PRODUCT_TAGLINE=Customers, pipeline and field sales for animal health"
set "NAV_SECTIONS=home,crm,contacts,products,settings"
set "SESSION_COOKIE_NAME=crm_session"
set "CSRF_COOKIE_NAME=crm_csrftoken"
call "%~dp0launcher\start.bat" "CRM System" 8001 "/crm/"
