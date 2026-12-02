/** Measure actual Stock handlers on the disposable authenticated Django fixture. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launchBrowser, verifySandbox } = require('./test_craft_industry_browser.cjs');

async function main() {
    const manifest = JSON.parse(fs.readFileSync(process.env.INDY_HUB_CRAFT_MANIFEST, 'utf8'));
    assert(manifest.database.startsWith('/tmp/indyhub-craft-browser-'));
    const origin = new URL(manifest.base_url);
    assert.equal(origin.hostname, '127.0.0.1');
    const assets = process.env.INDY_HUB_BROWSER_ASSETS;
    assert(assets, 'Supply local browser assets; external requests are blocked');
    const output = process.env.INDY_HUB_BROWSER_OUTPUT || '/tmp/indyhub-stock-performance';
    fs.mkdirSync(output, { recursive: true });
    const files = new Map([
        ['https://cdnjs.cloudflare.com/ajax/libs/jquery/3.7.1/jquery.min.js', manifest.jquery_path],
        ['https://cdnjs.cloudflare.com/ajax/libs/bootstrap/5.3.8/js/bootstrap.bundle.min.js', path.join(assets, 'bootstrap.bundle.min.js')],
        ['https://cdnjs.cloudflare.com/ajax/libs/bootswatch/5.3.8/flatly/bootstrap.min.css', path.join(assets, 'bootstrap.min.css')],
        ['https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.6.0/css/all.min.css', path.join(assets, 'fontawesome.min.css')],
        ...['fa-solid-900.woff2', 'fa-regular-400.woff2', 'fa-brands-400.woff2'].map(name => [`https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.6.0/webfonts/${name}`, path.join(assets, name)]),
    ]);
    const browser = await launchBrowser();
    const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    const errors = [];
    const requests = [];
    await context.route('**/*', route => {
        const url = route.request().url();
        if (new URL(url).origin === origin.origin) {
            const name = path.basename(new URL(url).pathname);
            const baseline = process.env.INDY_HUB_PERF_BASELINE_DIR;
            if (baseline && new URL(url).pathname.startsWith('/static/indy_hub/js/') && fs.existsSync(path.join(baseline, name))) {
                return route.fulfill({ contentType: 'application/javascript', body: fs.readFileSync(path.join(baseline, name)) });
            }
            if (new URL(url).pathname.includes('/fuzzwork-price/')) return route.fulfill({ contentType: 'application/json', body: '{}' });
            return route.continue();
        }
        if (url.startsWith('https://fonts.googleapis.com/')) return route.fulfill({ contentType: 'text/css', body: '' });
        const file = files.get(url);
        if (file) return route.fulfill({ contentType: url.endsWith('.css') ? 'text/css' : url.endsWith('.woff2') ? 'font/woff2' : 'application/javascript', body: fs.readFileSync(file), headers: { 'access-control-allow-origin': '*' } });
        return route.abort('blockedbyclient');
    });
    await context.addCookies([manifest.cookie]);
    const page = await context.newPage();
    page.setDefaultTimeout(120000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => { if (new URL(request.url()).origin === origin.origin) requests.push(request.url()); });
    const results = [];
    try {
        await verifySandbox(page, output);
        const project = manifest.projects.find(entry => entry.blueprint_id === 34318);
        await page.goto(`${manifest.base_url}/indy_hub/craft/project/${project.ref}/`, { waitUntil: 'networkidle' });
        await page.waitForFunction(() => window.SimulationAPI?.__crafted && !window.craftBPFlags?.hasPendingWorkspaceRefresh);
        await page.locator('#bpTabs-loading').waitFor({ state: 'hidden' });
        await page.locator('#stock-tab-btn').click();
        await page.waitForFunction(() => document.getElementById('stock-pane').classList.contains('show'));
        await page.evaluate(() => {
            window.stockPerf = { calls: {}, longTasks: [] };
            const names = ['getCraftStockPlanningRows', 'getCraftNormalizedStockAllocationsForCurrentPlan',
                'renderCraftStockManagement', 'refreshTabsAfterStateChange', 'refreshPlanTreeAfterStructureAssignment',
                'updateMaterialsTabFromState', 'updateFinancialTabFromState', 'renderStructurePlanner',
                'renderDecisionStrategyPanel', 'recalcFinancials', 'persistCraftPageSessionState'];
            for (const name of names) {
                const original = window[name];
                if (typeof original !== 'function') continue;
                window[name] = function (...args) {
                    const start = performance.now();
                    try { return original.apply(this, args); }
                    finally {
                        const record = window.stockPerf.calls[name] ||= { count: 0, milliseconds: 0 };
                        record.count++;
                        record.milliseconds += performance.now() - start;
                    }
                };
            }
            new PerformanceObserver(list => {
                window.stockPerf.longTasks.push(...list.getEntries().map(entry => ({ start: entry.startTime, duration: entry.duration })));
            }).observe({ type: 'longtask', buffered: false });
            const start = () => {
                if (!window.stockPerf.armed) return;
                window.stockPerf.started = performance.now();
                window.stockPerf.armed = false;
            };
            document.getElementById('stock-pane').addEventListener('click', start, true);
            document.getElementById('stock-pane').addEventListener('change', start, true);
        });
        const sizes = (process.env.INDY_HUB_PERF_SIZES || '30,100,300').split(',').map(Number);
        for (const size of sizes) {
            await page.evaluate(size => {
                const rows = Array.from({ length: size }, (_, i) => ({ type_id: 900000 + i, type_name: `Material ${i}`, quantity: 100 }));
                const totals = Object.fromEntries(rows.map(row => [row.type_id, 1000]));
                const half = Object.fromEntries(rows.map(row => [row.type_id, 500]));
                const snapshot = { totals_by_type: totals, characters: [{ character_id: 99000001, character_name: 'Fixture', items_by_type: totals }],
                    locations: ['a', 'b'].map(location_key => ({ location_key, location_name: location_key, items_by_type: half,
                        characters: [{ character_id: 99000001, character_name: 'Fixture', items_by_type: half }] })), synced_at: new Date().toISOString() };
                window.BLUEPRINT_DATA = { product_type_id: 0, materials_tree: rows, direct_materials: rows, character_stock_snapshot: snapshot };
                window.craftBPFlags.stockAllocations = {};
                window.craftBPFlags.stockLocationFilters = [];
                SimulationAPI.replacePayload(BLUEPRINT_DATA, { preservePrices: false, preserveStructures: false, preserveSwitches: false });
                renderCraftStockManagement();
            }, size);
            const measure = async (name, action) => {
                const requestCount = requests.length;
                await page.evaluate(() => {
                    window.stockPerf.calls = {};
                    window.stockPerf.longTasks = [];
                    window.stockPerf.started = null;
                    window.stockPerf.armed = true;
                });
                await action();
                const result = await page.evaluate(async () => {
                    while (CRAFT_BP.stockAllocationCommitScheduled || CRAFT_BP.stockAllocationRefreshScheduled) {
                        await new Promise(resolve => setTimeout(resolve, 0));
                    }
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    return { milliseconds: performance.now() - window.stockPerf.started, calls: window.stockPerf.calls,
                        longTasks: window.stockPerf.longTasks.filter(entry => entry.start + entry.duration > window.stockPerf.started).map(entry => entry.duration) };
                });
                assert(Number.isFinite(result.milliseconds), 'The actual DOM event must start the measurement');
                const allocated = await page.locator('.craft-stock-allocation-input').evaluateAll(inputs => inputs.reduce((sum, input) => sum + Number(input.value), 0));
                assert.equal(allocated, name === 'row_max' ? 100 : name === 'max_all' ? size * 100 : 0,
                    'Faster clicks must still update every allocated quantity');
                results.push({ size, action: name, ...result, requests: requests.length - requestCount });
                console.log(JSON.stringify({ size, action: name, milliseconds: result.milliseconds,
                    planningCalls: result.calls.getCraftStockPlanningRows?.count, longTasks: result.longTasks }));
                if (process.env.INDY_HUB_PERF_ASSERT === '1') {
                    assert(result.milliseconds < 500, `${size} rows ${name}: ${result.milliseconds}ms exceeds 500ms`);
                    assert((result.calls.getCraftStockPlanningRows?.count || 0) <= 4, 'Stock planning work must remain bounded as rows grow');
                }
            };
            await measure('row_max', () => page.locator('.craft-stock-max-btn').first().click());
            await measure('max_all', () => page.locator('#stockMaxAllocationsBtn').click());
            await measure('reset_all', () => page.locator('#stockResetAllocationsBtn').click());
            await measure('locations', () => page.locator('#stockLocationFilterSelect').selectOption('a'));
            assert.equal(await page.locator('.craft-stock-allocation-input').count(), size);
            assert.equal(await page.locator('.craft-stock-allocation-input').first().inputValue(), '0');
        }
        assert.deepEqual(errors, []);
        fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify({ browser: browser.version(), sandboxEnabled: true,
            cpuThrottle: 1, results, errors, limitations: ['Synthetic cached stocks and material counts; no live ESI, OAuth, prices or worker delivery. Timing includes paint; nested function times overlap.'] }, null, 2));
    } finally { await context.close(); await browser.close(); }
}
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
