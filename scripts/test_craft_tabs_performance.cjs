/** Measure Craft tabs and their controls on the disposable authenticated Django fixture. */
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
    const output = process.env.INDY_HUB_BROWSER_OUTPUT || '/tmp/indyhub-craft-tabs-performance';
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
    page.setDefaultTimeout(30000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('dialog', dialog => dialog.accept());
    page.on('request', request => { if (new URL(request.url()).origin === origin.origin) requests.push(request.url()); });
    const results = [];
    try {
        await verifySandbox(page, output);
        const project = manifest.projects.find(entry => entry.blueprint_id === 34318);
        await page.goto(`${manifest.base_url}/indy_hub/craft/project/${project.ref}/`, { waitUntil: 'networkidle' });
        await page.waitForFunction(() => window.SimulationAPI?.__crafted && !window.craftBPFlags?.hasPendingWorkspaceRefresh);
        await page.locator('#bpTabs-loading').waitFor({ state: 'hidden' });
        await page.evaluate(() => {
            window.craftPerf = { calls: {}, active: 0, armed: false };
            const start = () => {
                if (!craftPerf.armed) return;
                craftPerf.started = performance.now();
                craftPerf.armed = false;
            };
            for (const event of ['click', 'input', 'change']) document.addEventListener(event, start, true);
            document.addEventListener('shown.bs.tab', event => { craftPerf.lastTab = event.target.id; });
            for (const name of ['runCraftTabRefresh', 'refreshTabsAfterStateChange', 'getCraftStockPlanningRows',
                'updateMaterialsTabFromState', 'updateFinancialTabFromState', 'updateBuildTabFromState',
                'updateCraftTimingTabFromState', 'updateCraftStepsTabFromState', 'renderStructurePlanner',
                'renderDecisionStrategyPanel', 'computeCraftDecisionAnalysis', 'recalcFinancials']) {
                const original = window[name];
                if (typeof original !== 'function') continue;
                window[name] = function (...args) {
                    const start = performance.now();
                    let result;
                    try { result = original.apply(this, args); }
                    finally {
                        const row = craftPerf.calls[name] ||= { count: 0, milliseconds: 0 };
                        row.count++;
                        row.milliseconds += performance.now() - start;
                    }
                    if (result?.then) {
                        craftPerf.active++;
                        return result.finally(() => { craftPerf.active--; });
                    }
                    return result;
                };
            }
        });
        const measure = async (dataset, action, callback, tabId = null) => {
            await page.evaluate(() => { craftPerf.calls = {}; craftPerf.started = null; craftPerf.armed = true; craftPerf.lastTab = null; });
            await callback();
            if (tabId) await page.waitForFunction(id => craftPerf.lastTab === id, tabId);
            await page.waitForFunction(allowPending => !craftPerf.active && !CRAFT_BP.stockAllocationRefreshScheduled
                && !CRAFT_BP.stockAllocationCommitScheduled && (allowPending || !window.craftBPFlags?.hasPendingWorkspaceRefresh)
                && !document.querySelector('#craftMainTabs .is-loading'), !tabId);
            const result = await page.evaluate(async () => {
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                if (craftPerf.started === null) throw new Error('No DOM event started this measurement');
                return { milliseconds: performance.now() - craftPerf.started, calls: craftPerf.calls };
            });
            assert(Number.isFinite(result.milliseconds));
            results.push({ dataset, action, ...result });
            console.log(JSON.stringify({ dataset, action, milliseconds: result.milliseconds,
                planningCalls: result.calls.getCraftStockPlanningRows?.count || 0 }));
            if (['all_buy', 'all_produce', 'recommend'].includes(action)) {
                assert.equal(result.calls.refreshTabsAfterStateChange?.count, 1, 'One click must refresh the plan only once');
            }
            if (process.env.INDY_HUB_PERF_ASSERT === '1') {
                assert(result.milliseconds < Number(process.env.INDY_HUB_PERF_TAB_BUDGET_MS || 1500), `${dataset} ${action} exceeded the local time budget`);
            }
        };
        const tabs = ['buy', 'stock', 'build', 'timing', 'steps', 'structure', 'configure', 'run-optimized', 'plan'];
        async function navigation(dataset) {
            for (const tab of tabs) await measure(dataset, `open_${tab}`, () => page.locator(`#${tab}-tab-btn`).click(), `${tab}-tab-btn`);
        }
        await navigation('real_confessor');
        await measure('real_confessor', 'expand_tree', () => page.locator('#expand-tree').click());
        await measure('real_confessor', 'collapse_tree', () => page.locator('#collapse-tree').click());
        await measure('real_confessor', 'open_buy_again', () => page.locator('#buy-tab-btn').click(), 'buy-tab-btn');
        await measure('real_confessor', 'manual_buy_price', () => page.locator('#financialItemsBody .real-price').first().fill('2'));
        await measure('real_confessor', 'reset_prices', () => page.locator('#resetManualPricesBtn').click());
        await measure('real_confessor', 'load_prices_mocked', () => page.locator('#loadFuzzworkBtn').click());
        await measure('real_confessor', 'open_decisions_again', () => page.locator('#run-optimized-tab-btn').click(), 'run-optimized-tab-btn');
        await measure('real_confessor', 'all_buy', () => page.locator('#set-tree-buy').click());
        await measure('real_confessor', 'all_produce', () => page.locator('#set-tree-prod').click());
        await measure('real_confessor', 'recommend', () => page.locator('#optimize-profit').click());
        await measure('real_confessor', 'open_structure_again', () => page.locator('#structure-tab-btn').click(), 'structure-tab-btn');
        await measure('real_confessor', 'structure_assignment', () => page.locator('.structure-assignment-select[data-type-id="34317"]').selectOption('2'));
        await measure('real_confessor', 'open_configuration_again', () => page.locator('#configure-tab-btn').click(), 'configure-tab-btn');
        await measure('real_confessor', 'blueprint_me_input', () => page.locator('input[name="me_34318"]').fill('5'));
        await measure('real_confessor', 'apply_me_on_plan', () => page.locator('#plan-tab-btn').click(), 'plan-tab-btn');

        for (const count of (process.env.INDY_HUB_PERF_RECIPES || '100').split(',').map(Number)) {
            const dataset = `${count}_recipes_${count * 3}_nodes`;
            await page.evaluate(count => {
                const roots = Array.from({ length: count }, (_, i) => ({ type_id: 900000 + i, type_name: `Product ${i}`, quantity: 100,
                    produced_per_cycle: 5, cycles: 20, sub_materials: [2, 3].map((base, j) => ({ type_id: 910000 + 2 * i + j,
                        type_name: `Input ${i}.${j}`, quantity: base * 20, base_quantity_per_run: base, job_runs: 20 })) }));
                const flat = roots.flatMap(row => [row, ...row.sub_materials]);
                const totals = Object.fromEntries(flat.map(row => [row.type_id, 1000]));
                const options = [1, 2].map(structure_id => ({ structure_id, name: `Fixture ${structure_id}`, material_bonus_percent: structure_id - 1,
                    time_bonus_percent: 0, system_id: 30000142, system_name: 'Fixture system', installation_tax_percent: 0 }));
                const next = { product_type_id: 0, materials_tree: roots, final_outputs: roots.map(row => ({ type_id: row.type_id,
                    type_name: row.type_name, quantity: 100, produced_per_cycle: 5 })),
                    direct_materials: roots.flatMap(row => row.sub_materials),
                    production_time_map: Object.fromEntries(roots.map(row => [row.type_id, { type_id: row.type_id,
                        blueprint_type_id: row.type_id + 100000, base_time_seconds: 600, activity: 'manufacturing' }])),
                    structure_planner: { items: roots.map(row => ({ type_id: row.type_id, type_name: row.type_name, selected_structure_id: 1, options })) },
                    character_stock_snapshot: { totals_by_type: totals, characters: [], locations: [], synced_at: new Date().toISOString() } };
                window.BLUEPRINT_DATA = next;
                craftBPFlags.stockAllocations = {};
                craftBPFlags.stockLocationFilters = [];
                SimulationAPI.replacePayload(next, { preservePrices: false, preserveStructures: false, preserveSwitches: false });
                flat.forEach(row => SimulationAPI.setPrice(row.type_id, 'real', row.produced_per_cycle ? 100 : 1));
                refreshPlanTreeAfterStructureAssignment();
            }, count);
            await navigation(dataset);
            await measure(dataset, 'open_buy_again', () => page.locator('#buy-tab-btn').click(), 'buy-tab-btn');
            assert.equal(await page.locator('#financialItemsBody tr[data-type-id]:not([data-final-output="true"])').count(), count * 2);
            await measure(dataset, 'manual_buy_price', () => page.locator('#financialItemsBody .real-price').first().fill('3'));
            await measure(dataset, 'open_decisions_again', () => page.locator('#run-optimized-tab-btn').click(), 'run-optimized-tab-btn');
            await measure(dataset, 'all_buy', () => page.locator('#set-tree-buy').click());
            assert.equal(await page.evaluate(() => SimulationAPI.getFinancialItems().length), count);
            await measure(dataset, 'plan_after_all_buy', () => page.locator('#plan-tab-btn').click(), 'plan-tab-btn');
            assert.equal(await page.locator('#financialItemsBody tr[data-type-id]:not([data-final-output="true"])').count(), count);
            await measure(dataset, 'decisions_after_buy_plan', () => page.locator('#run-optimized-tab-btn').click(), 'run-optimized-tab-btn');
            await measure(dataset, 'all_produce', () => page.locator('#set-tree-prod').click());
            assert.equal(await page.evaluate(() => SimulationAPI.getProductionCycles().length), count);
            assert.equal(await page.evaluate(() => SimulationAPI.getFinancialItems().length), count * 2);
            await measure(dataset, 'plan_after_all_produce', () => page.locator('#plan-tab-btn').click(), 'plan-tab-btn');
            assert.equal(await page.locator('#financialItemsBody tr[data-type-id]:not([data-final-output="true"])').count(), count * 2);
            await measure(dataset, 'decisions_after_produce_plan', () => page.locator('#run-optimized-tab-btn').click(), 'run-optimized-tab-btn');
            await measure(dataset, 'recommend', () => page.locator('#optimize-profit').click());
        }
        assert.deepEqual(errors, []);
        fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify({ outcome: 'PASS', browser: browser.version(), sandboxEnabled: true,
            results, errors, limitations: ['Private authenticated fixture and synthetic scaled recipes. External services blocked; price responses mocked. Timings include tab fade and paint.'] }, null, 2));
    } catch (error) {
        await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true }).catch(() => {});
        const state = await page.evaluate(() => ({ profile: window.craftPerf, flags: window.craftBPFlags,
            activeTab: document.querySelector('#craftMainTabs .active')?.id })).catch(() => null);
        fs.writeFileSync(path.join(output, 'failure.json'), JSON.stringify({ error: error.stack, results, errors, state }, null, 2));
        throw error;
    } finally { await context.close(); await browser.close(); }
}
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
