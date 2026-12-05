const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage();
  // Usage: node pdf.js OUT_DIR OUTPUT.pdf
  const path = require('path');
  await p.goto('file://' + path.resolve(process.argv[2], 'handbook.html'), { waitUntil: 'load' });
  await p.pdf({ path: process.argv[3], format: 'A4', printBackground: true, displayHeaderFooter: true,
    headerTemplate: '<span></span>',
    footerTemplate: '<div style="font-size:8px;color:#5c6878;width:100%;padding:0 13mm;display:flex;justify-content:space-between;font-family:Segoe UI,Arial"><span>ERP System and CRM System · User handbook (review edition)</span><span>Page <span class="pageNumber"></span> of <span class="totalPages"></span></span></div>',
    margin: { top: '14mm', bottom: '16mm', left: '13mm', right: '13mm' } });
  await b.close();
})();
