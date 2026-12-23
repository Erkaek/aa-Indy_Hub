/** Exercise real Django Craft Planner views on serve_craft_industry_fixture.py.
 * Only the disposable fixture manifest is accepted. CDN assets are served from
 * local copies, and every remaining external page request is blocked.
 * INDY_HUB_DARK_THEME=1 uses bootstrap-darkly.min.css from the same asset folder.
 */
'use strict';
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { launchBrowser, verifySandbox } = require('./test_craft_industry_browser.cjs');

async function main() {
    const manifestPath = process.env.INDY_HUB_CRAFT_MANIFEST;
    assert(manifestPath, 'Set INDY_HUB_CRAFT_MANIFEST to the disposable fixture manifest');
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    assert(manifest.database.startsWith('/tmp/indyhub-craft-browser-'), 'Use the disposable fixture database');
    const origin = new URL(manifest.base_url);
    assert.equal(origin.hostname, '127.0.0.1');
    const output = process.env.INDY_HUB_BROWSER_OUTPUT || '/tmp/indyhub-issue182/browser-workflow';
    const assets = process.env.INDY_HUB_BROWSER_ASSETS || '/tmp/indyhub-issue182/browser-assets';
    const theme = process.env.INDY_HUB_DARK_THEME === '1' ? 'darkly' : 'flatly';
    const darklyUrl = 'https://cdnjs.cloudflare.com/ajax/libs/bootswatch/5.3.8/darkly/bootstrap.min.css';
    const darklyIntegrity = theme === 'darkly' ? `sha512-${crypto.createHash('sha512').update(fs.readFileSync(path.join(assets, 'bootstrap-darkly.min.css'))).digest('base64')}` : null;
    fs.mkdirSync(output, { recursive: true });
    const browser = await launchBrowser();
    const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    const errors = [];
    const workspaceSaves = [];
    const failedResponses = [];
    const externalBlocked = [];
    const passed = [];
    const files = new Map([
        ['https://cdnjs.cloudflare.com/ajax/libs/jquery/3.7.1/jquery.min.js', process.env.INDY_HUB_BROWSER_JQUERY || manifest.jquery_path || path.join(assets, 'jquery.min.js')],
        ['https://cdnjs.cloudflare.com/ajax/libs/bootstrap/5.3.8/js/bootstrap.bundle.min.js', path.join(assets, 'bootstrap.bundle.min.js')],
        ['https://cdnjs.cloudflare.com/ajax/libs/bootswatch/5.3.8/flatly/bootstrap.min.css', path.join(assets, 'bootstrap.min.css')],
        [darklyUrl, path.join(assets, 'bootstrap-darkly.min.css')],
        ['https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.6.0/css/all.min.css', path.join(assets, 'fontawesome.min.css')],
        ...['fa-solid-900.woff2', 'fa-regular-400.woff2', 'fa-brands-400.woff2'].map(name => [`https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.6.0/webfonts/${name}`, path.join(assets, name)]),
    ]);
    await context.route('**/*', route => {
        const url = route.request().url();
        // A blocked @import makes a dynamically inserted theme link emit error,
        // even when its own CSS and SRI are valid. Keep this font import offline.
        if (url === 'https://fonts.googleapis.com/css2?family=Lato:ital,wght@0,400;0,700;1,400&display=swap') {
            return route.fulfill({ contentType: 'text/css', body: '/* Offline fixture: use system fonts. */' });
        }
        if (new URL(url).origin === origin.origin) {
            if (new URL(url).pathname.includes('/fuzzwork-price/')) return route.fulfill({ contentType: 'application/json', body: '{}' });
            return route.continue();
        }
        const file = files.get(url);
        if (file) return route.fulfill({ contentType: url.endsWith('.css') ? 'text/css' : url.endsWith('.woff2') ? 'font/woff2' : 'application/javascript', body: fs.readFileSync(file), headers: { 'access-control-allow-origin': '*' } });
        externalBlocked.push(url); return route.abort('blockedbyclient');
    });
    await context.addCookies([manifest.cookie]);
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
        if (request.method() !== 'POST') return;
        try {
            const body = request.postDataJSON();
            if (body && Object.hasOwn(body, 'refresh_sde')) workspaceSaves.push(body);
        } catch (_) { /* Other form POSTs are outside this assertion. */ }
    });
    page.on('response', response => { if (response.status() >= 400) failedResponses.push({ url: response.url(), status: response.status() }); });
    const read = () => page.evaluate(() => ({
        items: Object.fromEntries(SimulationAPI.getFinancialItems().map(item => [item.typeId, item.quantity])),
        cycles: Object.fromEntries(SimulationAPI.getProductionCycles().map(item => [item.typeId, item.cycles])),
        choices: Object.fromEntries(Array.from(SimulationAPI.getState().switches, ([id, data]) => [id, data.state])),
        assignments: Object.fromEntries(SimulationAPI.getState().structureAssignments),
    }));
    const waitReady = async () => {
        await page.waitForFunction(() => window.SimulationAPI?.__crafted && window.BLUEPRINT_DATA?.materials_tree?.length && !window.craftBPFlags?.hasPendingWorkspaceRefresh);
        await page.locator('#bpTabs-loading').waitFor({ state: 'hidden' });
        await page.locator('#craftMainTabs').waitFor({ state: 'visible' });
        await page.waitForFunction(() => {
            const workspace = document.getElementById('craft-bp-workspace');
            const pane = document.querySelector('#craftMainTabsContent > .tab-pane.active.show');
            return workspace && pane && getComputedStyle(workspace).opacity === '1' && getComputedStyle(pane).opacity === '1';
        });
        if (theme === 'darkly') {
            // Replace the theme in place, retaining stylesheet order and SRI.
            // This changes only the disposable browser, never the user's profile.
            await page.evaluate(({ url, integrity }) => new Promise((resolve, reject) => {
                if (document.documentElement.dataset.theme === 'darkly') return resolve();
                const original = document.querySelector('link[href*="/bootswatch/"][href*="/flatly/"]');
                if (!original) return reject(new Error('Expected the fixture Flatly stylesheet'));
                const darkly = original.cloneNode();
                darkly.crossOrigin = 'anonymous';
                darkly.href = url;
                darkly.integrity = integrity;
                darkly.onload = () => {
                    original.remove();
                    document.documentElement.dataset.theme = 'darkly';
                    resolve();
                };
                darkly.onerror = () => reject(new Error('The local Darkly stylesheet did not load'));
                original.before(darkly);
            }), { url: darklyUrl, integrity: darklyIntegrity });
        }
    };
    async function verifyStockOrganization() {
        for (const id of ['stockSummaryRequiredQty', 'stockSummaryAllocatedQty', 'stockSummaryRemainingQty', 'stockSummaryValue']) {
            assert.equal(await page.locator(`.craft-stock-overview #${id}`).count(), 1, `${id} belongs with the purchase summary`);
        }
        for (const id of ['stockLocationFilterSelect', 'stockLocationFilterClearBtn', 'stockSummaryUpdated']) {
            assert.equal(await page.locator(`.craft-stock-scope #${id}`).count(), 1, `${id} belongs with the stock scope`);
        }
        for (const id of ['stockSummaryLineCount', 'stockMaxAllocationsBtn', 'stockResetAllocationsBtn']) {
            assert.equal(await page.locator(`.craft-stock-allocation-toolbar #${id}`).count(), 1, `${id} belongs with the allocation table`);
        }
        assert.equal(Number((await page.locator('#stockSummaryLineCount').innerText()).replace(/\D/g, '')),
            await page.locator('.craft-stock-allocation-input').count(), 'Lines shown includes both Buy and Produce rows');
        assert.equal(await page.locator('.craft-stock-allocation-toolbar').evaluate(toolbar =>
            Boolean(toolbar.compareDocumentPosition(document.querySelector('.craft-stock-table')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
    }
    async function chooseStructure(typeId, structureId) {
        await page.locator('#structure-tab-btn').click();
        const select = page.locator(`.structure-assignment-select[data-type-id="${typeId}"]`);
        await select.waitFor();
        await page.waitForFunction(({ typeId, structureId }) => Array.from(document.querySelector(`.structure-assignment-select[data-type-id="${typeId}"]`)?.options || []).some(option => Number(option.value) === structureId), { typeId, structureId });
        await select.selectOption(String(structureId));
        await page.waitForFunction(({ typeId, structureId }) => SimulationAPI.getStructureAssignment(typeId) === structureId, { typeId, structureId });
    }
    async function save() {
        await page.locator('#saveSimulationBtn').click();
        await page.waitForFunction(() => !document.getElementById('saveSimulationBtn').disabled);
    }
    function assertSavedDemand(result) {
        const saved = workspaceSaves.at(-1);
        assert.equal(saved.total_prod_items, Object.keys(result.cycles).length, 'Saved production lines must match the active cycles');
        assert.equal(saved.total_buy_items, Object.keys(result.items).length, 'Saved purchase lines must exclude inactive branches');
        assert.equal(saved.total_items, saved.total_prod_items + saved.total_buy_items);
    }
    async function enterMobileLayout() {
        await page.setViewportSize({ width: 390, height: 844 });
        if (await page.locator('#sidebar.show').count()) {
            await page.locator('.navbar-brand[data-bs-target="#sidebar"]').click();
            await page.locator('#sidebar').waitFor({ state: 'hidden' });
        }
    }
    async function verifyDarklyContrast(scope, selectors) {
        const ratios = await page.locator(scope).evaluate((root, targets) => {
            // Let the browser resolve color-mix() and composite translucent
            // labels over their actual table cell, group and panel backgrounds.
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 1;
            const ctx = canvas.getContext('2d', { willReadFrequently: true });
            function luminance() {
                const [r, g, b] = Array.from(ctx.getImageData(0, 0, 1, 1).data, value => {
                    const c = value / 255;
                    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
            }
            function paint(color) {
                ctx.fillStyle = color;
                ctx.fillRect(0, 0, 1, 1);
            }
            return targets.map(selector => {
                const [target, pseudo] = selector.split('::');
                const element = root.querySelector(target);
                if (!element?.getClientRects().length) throw new Error('Missing contrast target ' + selector);
                const layers = [];
                for (let node = element; node; node = node.parentElement) {
                    layers.unshift(getComputedStyle(node).backgroundColor);
                }
                paint('white');
                layers.forEach(paint);
                const background = luminance();
                const style = getComputedStyle(element, pseudo ? '::' + pseudo : null);
                if (pseudo === 'placeholder') {
                    if (!element.matches(':placeholder-shown')) throw new Error('Missing placeholder ' + selector);
                } else if (pseudo && style.content === 'none') {
                    throw new Error('Missing generated content ' + selector);
                }
                ctx.globalAlpha = Number(style.opacity);
                paint(style.color);
                ctx.globalAlpha = 1;
                const text = luminance();
                return [selector, (Math.max(text, background) + 0.05) / (Math.min(text, background) + 0.05)];
            });
        }, selectors);
        for (const [selector, ratio] of ratios) {
            assert.ok(ratio >= 4.5, `${selector} has ${ratio.toFixed(2)}:1 contrast in Darkly`);
        }
    }
    async function verifyPurchaseContrast() {
        const stacked = await page.locator('#buy-pane .craft-financial-table').evaluate(table => table.clientWidth <= 820);
        await verifyDarklyContrast('#buy-pane', [
            '.craft-financial-label', '#financialSummaryMargin', '.craft-financial-stat',
            '#financialPurchaseSectionRow .badge', '.financial-row-kind', '.financial-source-badge',
            '.fuzzwork-price', '.real-price', '#finalProductRow .craft-planner-item-name',
            '.grand-total-material-cost',
            stacked ? '#financialItemsBody tr[data-type-id] td:nth-child(2)::before' : '.craft-financial-table thead th',
        ]);
    }
    async function verifyBlueprintSearchContrast() {
        await page.locator('#configure-tab-btn').click();
        await waitReady();
        const search = page.locator('#blueprintSearchInput');
        await verifyDarklyContrast('#configure-pane', ['#blueprintSearchInput::placeholder']);
        await search.fill('Confessor');
        await verifyDarklyContrast('#configure-pane', ['#blueprintSearchInput']);
        await page.locator('#clearSearch').click();
        assert.equal(await search.inputValue(), '');
        await page.locator('#buy-tab-btn').click();
        await waitReady();
    }
    async function verifyLoadingContrast() {
        // Replay the real steps after the theme loads. Freeze the second step so
        // all three states are present even on very fast fixture databases.
        await page.evaluate(() => {
            CraftBPLoading.startBootstrap({ steps: buildWorkspaceBootstrapSteps() });
            stopLoadingOverlayTicker();
            setLoadingReplayStepActive(1);
            renderLoadingOverlayBootstrap();
        });
        try {
            const panel = page.locator('#bpTabs-loading');
            assert.equal(await panel.evaluate(el => getComputedStyle(el).backgroundImage), 'none',
                'The Darkly panel must not paint the light gradient over the measured background');
            assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Loading panel overflow');
            await verifyDarklyContrast('#bpTabs-loading', [
                '#craft-bp-loading-title', '#craft-bp-loading-message', '#craft-bp-loading-progress-label',
                ...['pending', 'current', 'done'].flatMap(state => ['index', 'title', 'detail'].map(part =>
                    `.is-${state} .craft-bp-loading-step__${part}`)),
                '.craft-bp-loading-step.is-done::after',
            ]);
        } finally {
            await page.evaluate(() => hideLoadingIndicatorNow());
            await waitReady();
        }
    }
    async function verifyWorkspaceEdits(project) {
        const url = `${manifest.base_url}/indy_hub/craft/project/${project.ref}/`;
        const stockRow = '.craft-stock-allocation-input[data-type-id="29992"]';
        async function reopen(tab = 'stock') {
            const before = workspaceSaves.length;
            await page.goto(url, { waitUntil: 'networkidle' });
            await waitReady();
            await page.locator(`#${tab}-tab-btn`).click();
            await waitReady();
            assert.equal(workspaceSaves.length, before, 'Opening a saved project must not write it');
            assert.equal(await page.evaluate(() => CraftBPProjectWorkspace.hasUnsavedChanges()), false);
        }
        async function saveAndReopen(tab, label = 'The edit') {
            const before = workspaceSaves.length;
            await page.waitForFunction(() => CraftBPProjectWorkspace.hasUnsavedChanges(), null, { timeout: 5000 });
            await save();
            assert.equal(workspaceSaves.length, before + 1, `${label} alone must send one workspace save`);
            // Neither the transient workspace nor local ME/TE preferences
            // should be able to mask a missing server-side save.
            await page.evaluate(() => { sessionStorage.clear(); localStorage.clear(); });
            await page.goto('about:blank');
            await reopen(tab);
        }
        async function enterNumber(input, value) {
            await input.click();
            await input.press('Control+a');
            await input.pressSequentially(String(value));
            await input.press('Tab');
        }
        await reopen('buy');
        if (theme === 'darkly') {
            await verifyBlueprintSearchContrast();
            await verifyPurchaseContrast();
            await verifyLoadingContrast();
            const desktop = page.viewportSize();
            await enterMobileLayout();
            await verifyBlueprintSearchContrast();
            await verifyPurchaseContrast();
            await verifyLoadingContrast();
            await page.setViewportSize(desktop);
            passed.push('Darkly blueprint search placeholder and entered text are legible at desktop and mobile widths');
            passed.push('Darkly loading panel and pending, current and completed steps have readable contrast at desktop and mobile widths');
            passed.push('Darkly purchase summary, prices, badges and totals have readable contrast at desktop and mobile widths');
        }
        const price = page.locator('.real-price[data-type-id="30024"]');
        await enterNumber(price, 876.54);
        await saveAndReopen('buy', 'Manual price');
        assert.equal(Number(await price.inputValue()), 876.54);
        await page.locator('#resetManualPricesBtn').click();
        await saveAndReopen('buy', 'Reset overrides');
        assert.deepEqual(await page.evaluate(() => CraftBP.collectSessionState().manualPrices), []);
        assert.equal(Number(await price.inputValue()), 0);
        passed.push('a manual price and Reset overrides each persist independently');

        const mode = page.locator('#financialRevenueMode');
        const total = page.locator('#financialRevenueTotalOverride');
        await mode.press('End');
        await enterNumber(total, 76543210);
        await saveAndReopen('buy', 'Fixed total revenue');
        assert.equal(await mode.inputValue(), 'total');
        assert.equal(Number(await total.inputValue()), 76543210);
        assert.equal(await page.locator('#financialSummaryRevenue').textContent(), await page.evaluate(() => formatPrice(76543210)));
        await mode.press('Home');
        await saveAndReopen('configure', 'Per-unit revenue');
        assert.equal(await page.evaluate(() => getRevenueMode()), 'per_unit');
        passed.push('fixed revenue and switching back to per-unit survive independent saves');

        for (const [button, me, te] of [['#presetMaxEfficiency', 10, 20], ['#presetResetEfficiency', 0, 0]]) {
            await page.locator(button).click();
            await saveAndReopen('configure', button);
            assert.deepEqual(await page.evaluate(() => CraftBP.collectSessionState().meTeConfig.blueprintConfigs[11890]), { me, te });
        }
        passed.push('maximum ME/TE and reset each persist without a manual field edit');

        await reopen('run-optimized');
        const original = await read();
        assert.equal(original.cycles[34317], 100);
        assert(original.cycles[29992] > 0);
        await page.locator('#set-tree-buy').click();
        await saveAndReopen('run-optimized', 'All buy');
        const purchased = await read();
        assert.deepEqual(purchased.items, { 34317: 100 });
        assert.deepEqual(purchased.cycles, {});
        assertSavedDemand(purchased);
        await page.locator('#set-tree-prod').click();
        await saveAndReopen('run-optimized', 'All produce');
        const produced = await read();
        assert.deepEqual(produced.cycles, original.cycles);
        assert.deepEqual(produced.items, original.items);
        passed.push('All buy and All produce persist independently and change actual purchases and cycles');

        await reopen();
        for (const [button, expected] of [
            ['#stockMaxAllocationsBtn', { 34317: 100 }],
            ['#stockResetAllocationsBtn', {}],
            ['.craft-stock-max-btn[data-type-id="29992"]', { 29992: 50 }],
            ['#stockResetAllocationsBtn', {}],
        ]) {
            await page.locator(button).click();
            await page.waitForFunction(() => !CRAFT_BP.stockAllocationCommitScheduled && !CRAFT_BP.stockAllocationRefreshScheduled);
            await saveAndReopen();
            assert.deepEqual(await page.evaluate(() => getCraftStockAllocations()), expected, button);
        }
        passed.push('Max all, per-item Max and Reset all each persist as the only edit');

        const location = await page.evaluate(() => getCraftStockLocationEntries()
            .find(entry => entry.items_by_type?.['29992'] === 20).location_key);
        // Native keyboard input exercises the trusted change event used for dirty tracking.
        const locations = page.locator('#stockLocationFilterSelect');
        const index = await locations.evaluate((select, key) =>
            Array.from(select.options).findIndex(option => option.value === key), location);
        assert(index >= 0);
        await locations.press('Home');
        for (let i = 0; i < index; i++) await locations.press('ArrowDown');
        assert.deepEqual(await page.evaluate(() => getCraftSelectedStockLocationKeys()), [location]);
        await saveAndReopen();
        assert.deepEqual(await page.evaluate(() => getCraftSelectedStockLocationKeys()), [location]);
        assert.equal(await page.locator(stockRow).getAttribute('max'), '20');
        await page.locator('#buy-tab-btn').click(); await waitReady();
        const override = page.locator('.financial-output-group-override').first();
        await enterNumber(override, 87654321);
        await saveAndReopen();
        assert.deepEqual(await page.evaluate(() => getOutputGroupRevenueOverrides()), { 'output-group-1': 87654321 });
        await page.locator('#stockLocationFilterClearBtn').click();
        await saveAndReopen();
        assert.deepEqual(await page.evaluate(() => getCraftSelectedStockLocationKeys()), []);
        assert.equal(await page.locator(stockRow).getAttribute('max'), '50');
        await page.locator('#buy-tab-btn').click(); await waitReady();
        await page.locator('.financial-output-group-override-reset').first().click();
        await saveAndReopen();
        assert.deepEqual(await page.evaluate(() => getOutputGroupRevenueOverrides()), {});
        passed.push('stock locations and fit totals survive independent saves, reopen and explicit reset');
    }
    async function verifyProjectRegistry(project) {
        await page.goto(`${manifest.base_url}/indy_hub/projects/`, { waitUntil: 'networkidle' });
        const row = page.locator('.registry-row').filter({
            has: page.locator(`[data-project-progress-button][data-project-ref="${project.ref}"]`),
        });
        await row.waitFor();
        const selection = row.locator('.project-delete-checkbox');
        const toggle = page.locator('#projectsDeleteModeToggle');
        const cancel = page.locator('#projectsBulkDeleteCancel');
        const aligned = () => row.evaluate(tr => {
            const table = tr.closest('table');
            return Array.from(tr.cells).every(cell => {
                const heading = table.querySelector(`thead th.${cell.classList[0]}`);
                return heading && heading.offsetLeft === cell.offsetLeft && heading.offsetWidth === cell.offsetWidth;
            });
        });
        const normal = await aligned();
        await toggle.click();
        const selecting = await aligned();
        await cancel.click();
        await enterMobileLayout();
        const mobile = [await selection.isVisible()];
        await toggle.click();
        mobile.push(await selection.isVisible());
        await cancel.click();
        mobile.push(await selection.isVisible());
        await page.setViewportSize({ width: 1440, height: 1100 });

        const modal = page.locator('#productionProjectProgressModal');
        const counts = async () => Promise.all([
            row.locator('.plan-tag--running strong:visible'),
            page.locator('.registry-summary__chip--running strong:visible'),
        ].map(async locator => (await locator.count()) ? Number(await locator.innerText()) : 0));
        const savedCounts = [];
        for (const state of ['in_progress', 'completed']) {
            await row.locator('[data-project-progress-button]').click();
            await modal.locator(`[data-progress-state="${state}"]`).first().check();
            await page.locator('#productionProjectProgressSaveBtn').click();
            await page.locator('#productionProjectProgressStatus.alert-success').waitFor();
            await modal.locator('.btn-close').click();
            await modal.waitFor({ state: 'hidden' });
            const immediate = await counts();
            await page.reload({ waitUntil: 'networkidle' });
            savedCounts.push({ immediate, reopened: await counts() });
        }
        assert.deepEqual({ normal, selecting, mobile, savedCounts }, {
            normal: true, selecting: true, mobile: [false, true, false],
            savedCounts: [
                { immediate: [1, 1], reopened: [1, 1] },
                { immediate: [0, 0], reopened: [0, 0] },
            ],
        });
        passed.push('project headers align, mobile selection is opt-in and saved tracking updates row and summary before reload');
    }
    async function verifyCategoryAssignments(project) {
        // Start before any tracked field has been edited: Apply alone must make
        // the project saveable, without relying on another input's dirty flag.
        await page.goto(`${manifest.base_url}/indy_hub/craft/project/${project.ref}/`, { waitUntil: 'networkidle' });
        await waitReady();
        await page.locator('#structure-tab-btn').click(); await waitReady();
        const fixture = await page.evaluate(() => {
            const items = SimulationAPI.getStructureItems();
            const targets = [34317, 29992].map(id => items.find(item => Number(item.typeId || item.type_id) === id));
            const ids = item => item.options.map(option => Number(option.structure_id || option.structureId));
            const common = ids(targets[0]).filter(id => ids(targets[1]).includes(id));
            const before = Object.fromEntries(SimulationAPI.getState().structureAssignments);
            const target = common.find(id => targets.some(item => before[item.typeId || item.type_id] !== id));
            const other = items.find(item => ![34317, 29992].includes(Number(item.typeId || item.type_id)));
            renderStructureCategoryAssignments([...targets.map(item => ({ ...item, group_name: 'Fixture category' })),
                { ...other, group_name: 'Unrelated category' }]);
            return { common, before, target };
        });
        assert(fixture.target, 'Need a shared structure that changes the saved assignment');
        const row = page.locator('#structureCategoryRows [data-category="Fixture category"]');
        const offered = await row.locator('option').evaluateAll(options => options.map(option => Number(option.value)).filter(Boolean));
        assert.deepEqual(offered.sort((a,b) => a-b), fixture.common.sort((a,b) => a-b));
        await row.locator('select').selectOption(String(fixture.target));
        await row.locator('.category-apply-btn').click();
        const assignments = await page.evaluate(() => Object.fromEntries(SimulationAPI.getState().structureAssignments));
        assert.equal(assignments[34317], fixture.target);
        assert.equal(assignments[29992], fixture.target);
        for (const [id, value] of Object.entries(fixture.before)) {
            if (!['34317', '29992'].includes(id)) assert.equal(assignments[id], value);
        }
        await page.locator('#plan-tab-btn').click(); await waitReady();
        const saveIndex = workspaceSaves.length;
        await save();
        assert(workspaceSaves.length > saveIndex, 'Category Apply alone must trigger a real save');
        await page.reload({ waitUntil: 'networkidle' }); await waitReady();
        assert.equal(await page.evaluate(() => SimulationAPI.getStructureAssignment(34317)), fixture.target);
        assert.equal(await page.evaluate(() => SimulationAPI.getStructureAssignment(29992)), fixture.target);
        passed.push('category Apply offers only shared structures, changes only its products, and persists without another field edit');
    }
    try {
        await verifySandbox(page, output);
        if (!process.env.INDY_HUB_CRAFT_FUEL_ONLY) {
        const confessor = manifest.projects.find(project => project.blueprint_id === 34318);
        await verifyWorkspaceEdits(confessor);
        await verifyProjectRegistry(confessor);
        await verifyCategoryAssignments(confessor);
        const response = await page.goto(`${manifest.base_url}/indy_hub/craft/project/${confessor.ref}/?refresh_sde=yes`, { waitUntil: 'networkidle' });
        assert.equal(response.status(), 200);
        await waitReady();
        passed.push('authenticated Craft Planner opens real Confessor project after loading overlay closes');
        const firstSaveIndex = workspaceSaves.length;
        await save();
        await page.waitForFunction(() => !new URL(location.href).searchParams.has('refresh_sde'));
        assert.equal(workspaceSaves.slice(firstSaveIndex).filter(body => body.refresh_sde === true).length, 1);
        await page.locator('#stock-tab-btn').click(); await waitReady();
        await page.locator('#stockResetAllocationsBtn').click();
        await page.waitForFunction(() => Object.keys(getCraftStockAllocations()).length === 0);
        await page.locator('#run-optimized-tab-btn').click(); await waitReady();
        await page.locator('#set-tree-prod').click();
        const rootDecision = page.locator('#decisionStrategyRows input.mat-switch[data-type-id="34317"]');
        await rootDecision.setChecked(false);
        await page.waitForFunction(() => SimulationAPI.getSwitchState(34317) === 'buy');
        await page.locator('#stock-tab-btn').click(); await waitReady();
        const buyStock = page.locator('.craft-stock-allocation-input[data-type-id="34317"]');
        await buyStock.waitFor();
        assert.equal(await buyStock.getAttribute('max'), '100');
        await page.locator('.craft-stock-max-btn[data-type-id="34317"]').click();
        await page.waitForFunction(() => getCraftStockAllocations()['34317'] === 100);
        assert.equal(await page.evaluate(() => getCraftAvailableStockQty(34317)), 150);
        passed.push('Buy Max uses only the required100 from available150');
        await page.locator('#stockResetAllocationsBtn').click();
        await page.waitForFunction(() => Object.keys(getCraftStockAllocations()).length === 0);
        const ordinarySaveIndex = workspaceSaves.length;
        await save();
        assert(workspaceSaves.length > ordinarySaveIndex);
        assert.equal(workspaceSaves[workspaceSaves.length - 1].refresh_sde, false);
        passed.push('refresh_sde=yes is sent once on save; subsequent decision save uses refresh_sde=false');
        await page.locator('#run-optimized-tab-btn').click(); await waitReady();
        await rootDecision.setChecked(true);
        await page.locator('#set-tree-prod').click();
        await chooseStructure(34317, 2);
        const rigBonus = await page.evaluate(() => SimulationAPI.getStructureOption(34317));
        assert(Math.abs(rigBonus.material_bonus_percent - 5.9896) < 1e-8);
        assert(Math.abs(rigBonus.time_bonus_percent - 50.7) < 1e-8);
        passed.push('real Dogma/SDE Raitaru + 43854/43856 gives ME5.9896% / TE50.70%');
        await chooseStructure(34317, 1);
        const neutral = manifest.structures.find(structure => /neutral|no bonus|Astrahus/i.test(structure.name));
        assert(neutral, 'Fixture needs a manufacturing facility without material bonuses for the exact 198/792 scenario');
        await chooseStructure(29992, neutral.id);
        const engineBonus = await page.evaluate(() => SimulationAPI.getStructureOption(29992).material_bonus_percent);
        await page.locator('#run-optimized-tab-btn').click();
        await waitReady();
        await page.waitForFunction(() => document.querySelectorAll('#decisionStrategyRows input.mat-switch').length > 0);
        const topChildren = await page.evaluate(() => {
            const tree = BLUEPRINT_DATA.materials_tree;
            const root = tree.find(node => node.type_id === 34317);
            return (root?.sub_materials || tree).map(node => node.type_id).filter(id => id !== 29992);
        });
        for (const typeId of topChildren) {
            const input = page.locator(`#decisionStrategyRows input.mat-switch[data-type-id="${typeId}"]`);
            if (await input.count()) {
                await input.setChecked(false);
                await page.waitForFunction(id => SimulationAPI.getSwitchState(id) === 'buy', typeId);
            }
        }
        assert.equal(engineBonus, 0);
        const expected = 792;
        let result = await read();
        assert.equal(result.cycles[29992], 198);
        assert.equal(result.items[30018], expected);
        passed.push(`Buy/Produce decisions: 198 Optimized Nano-Engines / ${expected} Fused Nanomechanical Engines (own structure ME ${engineBonus}%)`);
        await page.locator('#plan-tab-btn').click();
        await waitReady();
        const treeRaw = page.locator('#tab-tree summary[data-type-id="30018"]');
        assert.equal(Number(await treeRaw.first().getAttribute('data-qty')), expected);
        passed.push('rendered production tree matches financial purchases and cycles');
        await page.locator('#expand-tree').click();
        await page.locator('#tab-tree').scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(output, 'confessor-198-792.png'), fullPage: true });
        await page.locator('#build-tab-btn').click(); await waitReady();
        const buildGroups = page.locator('#build-pane tbody[data-build-category]');
        assert(await buildGroups.count() >= 2, 'Build should expose separate product categories');
        const buildIds = await page.locator('#build-pane tr[data-type-id]').evaluateAll(rows => rows.map(row => Number(row.dataset.typeId)).sort((a,b) => a-b));
        const cycleIds = await page.evaluate(() => SimulationAPI.getProductionCycles().map(item => item.typeId).sort((a,b) => a-b));
        assert.deepEqual(buildIds, cycleIds, 'Grouping must retain each produced item exactly once');
        assert.equal(await buildGroups.evaluateAll(groups => groups.every(group => group.querySelector('th[scope="rowgroup"]') && group.querySelector('tr[data-type-id]'))), true);
        await page.locator('#build-pane').screenshot({ path: path.join(output, 'build-categories.png') });
        passed.push('Build groups produced items under category headings without removing or duplicating items');
        await page.locator('#stock-tab-btn').click();
        await waitReady();
        const engineStock = page.locator('.craft-stock-allocation-input[data-type-id="29992"]');
        await engineStock.waitFor();
        await verifyStockOrganization();
        const filteredLocation = await page.evaluate(() => getCraftStockLocationEntries().find(entry => entry.items_by_type?.['29992'] === 20)?.location_key);
        assert(filteredLocation, 'Fixture needs a second location with20 engines');
        await page.locator('#stockLocationFilterSelect').selectOption(filteredLocation);
        await page.waitForFunction(() => document.querySelector('.craft-stock-allocation-input[data-type-id="29992"]')?.max === '20');
        await page.locator('.craft-stock-breakdown-trigger[data-type-id="29992"]').click();
        const stockDetails = page.locator('#stockCharacterLocationBreakdownModal');
        await stockDetails.waitFor({ state: 'visible' });
        assert.equal(await page.locator('#stockCharacterLocationBreakdownTotal').innerText(), '20');
        assert.equal(await page.locator('#stockCharacterLocationBreakdownRows tr').count(), 1);
        await stockDetails.locator('.btn-close').click();
        await stockDetails.waitFor({ state: 'hidden' });
        const engineMax = page.locator('.craft-stock-max-btn[data-type-id="29992"]');
        await engineMax.focus();
        await engineMax.press('Enter');
        await page.waitForFunction(() => getCraftStockAllocations()['29992'] === 20);
        assert.equal((await read()).cycles[29992], 178);
        passed.push('stock details and keyboard Max respect selected-location stock20 and recompute production178');
        await page.locator('#stockLocationFilterClearBtn').click();
        await page.waitForFunction(() => document.querySelector('.craft-stock-allocation-input[data-type-id="29992"]')?.max === '50');
        await engineMax.click();
        await page.waitForFunction(() => SimulationAPI.getProductionCycles().find(item => item.typeId === 29992)?.cycles === 148);
        assert.equal(await engineStock.evaluate(input => input.closest('tr').cells[1].textContent.trim()), '198');
        assert.equal(await engineStock.evaluate(input => input.closest('tr').cells[4].textContent.replace(/\D/g, '')), '148');
        const alignment = await page.evaluate(() => {
            const header = document.querySelector('.craft-stock-table thead th:nth-child(4)').getBoundingClientRect();
            return Array.from(document.querySelectorAll('.craft-stock-allocation-control'), group => {
                const box = group.getBoundingClientRect();
                const input = group.querySelector('input').getBoundingClientRect();
                const button = group.querySelector('button').getBoundingClientRect();
                return { centered: Math.abs((box.left + box.right - header.left - header.right) / 2) < 2,
                    aligned: Math.abs(input.top - button.top) < 1 && Math.abs(input.bottom - button.bottom) < 1 };
            });
        });
        assert(alignment.length > 0 && alignment.every(row => row.centered && row.aligned), JSON.stringify(alignment));
        await page.locator('#stock-pane').screenshot({ path: path.join(output, 'stock-desktop.png') });
        if (await page.locator('#sidebar').evaluate(sidebar => sidebar.classList.contains('show'))) {
            await page.locator('.navbar-brand[data-bs-target="#sidebar"]').click();
            await page.waitForFunction(() => !document.getElementById('sidebar').classList.contains('show'));
        }
        await page.setViewportSize({ width: 390, height: 844 });
        await page.locator('#stock-pane').scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(output, 'stock-mobile.png') });
        const toolbar = page.locator('.craft-stock-allocation-toolbar');
        await toolbar.scrollIntoViewIfNeeded();
        const actionBoxes = await Promise.all(['stockMaxAllocationsBtn', 'stockResetAllocationsBtn'].map(id => page.locator(`#${id}`).boundingBox()));
        assert(actionBoxes.every(box => box && box.x >= 0 && box.x + box.width <= 390), 'Global allocation actions remain inside the mobile viewport');
        assert(Math.abs(actionBoxes[0].y - actionBoxes[1].y) < 2, 'Max all and Reset stay together on mobile');
        await toolbar.screenshot({ path: path.join(output, 'stock-mobile-toolbar.png') });
        assert.equal(await page.locator('#stock-pane').evaluate(pane => pane.scrollWidth > pane.clientWidth), false);
        assert.equal(await page.locator('.craft-stock-section-row').first().locator('td').evaluate(cell => getComputedStyle(cell, '::before').display), 'none');
        await engineStock.fill('0'); await engineStock.press('Enter');
        await page.waitForFunction(() => !getCraftStockAllocations()['29992']);
        await engineMax.click();
        await page.waitForFunction(() => getCraftStockAllocations()['29992'] === 50);
        await engineStock.scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(output, 'stock-mobile-controls.png') });
        await page.setViewportSize({ width: 1440, height: 1100 });
        passed.push('Stock summary, scope and table actions are grouped; desktop columns align and mobile controls remain usable');
        await page.locator('#stockMaxAllocationsBtn').click();
        await page.waitForFunction(() => getCraftStockAllocations()['34317'] === 100 && SimulationAPI.getProductionCycles().length === 0);
        assert.equal(await page.evaluate(() => getCraftStockAllocations()['29992'] || 0), 0);
        assert.equal(await page.locator('#stockMaxAllocationsBtn').isDisabled(), true);
        await page.locator('#stockResetAllocationsBtn').click();
        await page.waitForFunction(() => Object.keys(getCraftStockAllocations()).length === 0);
        await page.locator('#stockLocationFilterSelect').selectOption(filteredLocation);
        await page.locator('#stockMaxAllocationsBtn').click();
        await page.waitForFunction(() => getCraftStockAllocations()['29992'] === 20);
        assert.equal(await page.evaluate(() => getCraftStockAllocations()['34317'] || 0), 0);
        await page.locator('#stockResetAllocationsBtn').click();
        await page.waitForFunction(() => Object.keys(getCraftStockAllocations()).length === 0);
        assert.deepEqual(await page.locator('#stockLocationFilterSelect').evaluate(select => Array.from(select.selectedOptions, option => option.value)), [filteredLocation]);
        await page.locator('#stockMaxAllocationsBtn').click();
        await page.waitForFunction(() => getCraftStockAllocations()['29992'] === 20);
        await page.locator('#stockLocationFilterClearBtn').click();
        await page.waitForFunction(() => document.querySelector('.craft-stock-allocation-input[data-type-id="29992"]')?.max === '50');
        await engineMax.click();
        await page.waitForFunction(() => getCraftStockAllocations()['29992'] === 50);
        passed.push('Max all respects parent stock and location filters; Reset clears allocations and restores the plan');
        result = await read();
        assert.equal(result.items[30018], Math.ceil(148 * 4 * (1 - engineBonus / 100)));
        passed.push('real cached stock allocation50 recomputes intermediate148runs and its recipe');
        // A price request for the old stock state can finish while Stock is
        // visible. It must not mark the hidden, now stale Buy table as clean.
        await page.waitForFunction(() => !CRAFT_BP.stockAllocationRefreshScheduled);
        await page.evaluate(() => {
            const original = window.fetchAllPrices;
            window.fetchAllPrices = () => new Promise(resolve => { window.releaseOldFinancialPrices = resolve; });
            SimulationAPI.markTabsDirty(['financial']);
            try { window.oldFinancialRefresh = updateFinancialTabFromState(); }
            finally { window.fetchAllPrices = original; }
        });
        await page.locator('#stockResetAllocationsBtn').click();
        await page.waitForFunction(() => Object.keys(getCraftStockAllocations()).length === 0);
        await page.evaluate(async () => { window.releaseOldFinancialPrices({}); await window.oldFinancialRefresh; });
        assert.equal(await page.evaluate(() => SimulationAPI.isTabDirty('financial')), true);
        await page.locator('#buy-tab-btn').click(); await waitReady();
        await page.waitForFunction(() => !SimulationAPI.isTabDirty('financial'));
        const buyRaw = page.locator('#financialItemsBody tr[data-type-id="30018"] [data-qty]');
        assert.equal(Number(await buyRaw.getAttribute('data-qty')), 792);
        await page.locator('#stock-tab-btn').click(); await waitReady();
        await page.locator('.craft-stock-max-btn[data-type-id="29992"]').click();
        await page.waitForFunction(() => getCraftStockAllocations()['29992'] === 50 && !CRAFT_BP.stockAllocationRefreshScheduled);
        await page.locator('#plan-tab-btn').click(); await waitReady();
        assert.equal(Number(await page.locator('#tab-tree summary[data-type-id="30018"]').first().getAttribute('data-qty')), 592);
        assert.equal(Number(await buyRaw.getAttribute('data-qty')), 592, 'Plan profit cards must use current financial quantities before Buy is opened');
        await page.locator('#buy-tab-btn').click(); await waitReady();
        await page.waitForFunction(() => !SimulationAPI.isTabDirty('financial'));
        assert.equal(Number(await buyRaw.getAttribute('data-qty')), 592);
        passed.push('deferred Plan and Buy views show updated demand; an older price response cannot clear Stock changes');
        await save();
        await page.reload({ waitUntil: 'networkidle' });
        await waitReady();
        result = await read();
        assert.equal(result.choices[29992], 'prod');
        topChildren.forEach(id => { if (result.choices[id]) assert.equal(result.choices[id], 'buy'); });
        assert.equal(result.assignments[34317], 1);
        assert.equal(result.cycles[29992], 148);
        assertSavedDemand(result);
        passed.push('server save + reload preserves decisions, structure assignments and stock');
        await page.locator('#stock-tab-btn').click();
        const finalStock = page.locator('.craft-stock-allocation-input[data-type-id="34317"]');
        await finalStock.waitFor();
        await page.locator('.craft-stock-max-btn[data-type-id="34317"]').click();
        await page.waitForFunction(() => SimulationAPI.getProductionCycles().length === 0);
        result = await read(); assert.deepEqual(result.items, {}); assert.deepEqual(result.cycles, {});
        assert.equal(await page.evaluate(() => getCraftStockAllocations()['29992']), 50, 'A hidden child allocation is retained');
        passed.push('full final-product stock produces zero cycles and zero purchases on real payload');
        await save();
        await page.reload({ waitUntil: 'networkidle' }); await waitReady();
        result = await read(); assert.deepEqual(result.items, {}); assert.deepEqual(result.cycles, {});
        assert.equal(await page.evaluate(() => getCraftStockAllocations()['29992']), 50);
        assertSavedDemand(result);
        assert.equal(workspaceSaves.at(-1).items.find(item => item.type_id === 34317).stock_applied, 100);
        passed.push('saved zero-demand workspace reloads without phantom direct-material purchases');
        await page.locator('#buy-tab-btn').click(); await waitReady();
        await page.locator('#financialItemsBody').waitFor({ state: 'visible' });
        await page.locator('#financialItemsBody').scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(output, 'zero-demand.png'), fullPage: true });
        }
        const fuel = manifest.projects.find(project => project.blueprint_id === 4316);
        await page.goto(`${manifest.base_url}/indy_hub/craft/project/${fuel.ref}/`, { waitUntil: 'networkidle' }); await waitReady();
        const fuelType = await page.evaluate(() => BLUEPRINT_DATA.product_type_id);
        await page.locator('#configure-tab-btn').click();
        const fuelME = page.locator('input[name="me_4316"]');
        await fuelME.waitFor();
        if (await fuelME.inputValue() !== '0') {
            await fuelME.fill('0'); await fuelME.dispatchEvent('change');
            await page.locator('#plan-tab-btn').click(); await waitReady();
        }
        await chooseStructure(fuelType, 3);
        let fuelResult = await read(); assert.equal(fuelResult.items[17889], 4231); assert.equal(fuelResult.items[9848], 10);
        passed.push('real Hydrogen Fuel Block recipe: ME0 + applicable rig =4231isotopes /10Robotics');
        await page.locator('#bpTabs-loading').waitFor({ state: 'hidden' });
        await page.locator('#structurePlannerRows').scrollIntoViewIfNeeded();
        await page.waitForFunction(() => getComputedStyle(document.getElementById('structure-pane')).opacity === '1');
        await page.screenshot({ path: path.join(output, 'fuel-structure.png'), fullPage: true });
        const neutralFuel = manifest.structures.find(structure => /neutral|no bonus|Astrahus/i.test(structure.name));
        await chooseStructure(fuelType, neutralFuel.id);
        fuelResult = await read(); assert.equal(fuelResult.items[17889], 4500);
        passed.push('real Hydrogen Fuel Block ME0 without structure bonus =4500isotopes');
        await page.locator('#configure-tab-btn').click();
        const meInput = page.locator('input[name="me_4316"]');
        await meInput.waitFor(); await meInput.fill('10'); await meInput.dispatchEvent('change');
        await page.locator('#plan-tab-btn').click(); await waitReady();
        await page.waitForFunction(() => SimulationAPI.getFinancialItems().find(item => item.typeId === 17889)?.quantity === 4050);
        passed.push('real blueprint ME10 recalculation without structure bonus =4050isotopes');
        await chooseStructure(fuelType, 3);
        fuelResult = await read(); assert.equal(fuelResult.items[17889], 3808); assert.equal(fuelResult.items[9848], 10);
        passed.push('real blueprint ME10 plus Raitaru applicable rig =3808isotopes /10Robotics');
        await page.evaluate(() => ensureFullStructurePlannerLoaded());
        await page.evaluate((typeId) => {
            const original = SimulationAPI.getStructurePlanner();
            window.fixtureSupportedPlanner = original;
            const unsupported = JSON.parse(JSON.stringify(original));
            unsupported.summary = { ...unsupported.summary, has_full_options: true, hasFullOptions: true };
            unsupported.invalid_structures = [{ structure_id: 3, name: 'Fixture unsupported rig', error: 'Fixture unknown industrial effect', selected_type_ids: [typeId] }];
            unsupported.items.forEach(item => { item.options = item.options.filter(option => Number(option.structure_id || option.structureId) !== 3); });
            SimulationAPI.replaceStructurePlanner(unsupported);
            renderStructurePlanner({ force: true });
        }, fuelType);
        await page.locator('#craftSelectedStructureCalculationWarning').waitFor({ state: 'visible' });
        assert.equal(await page.evaluate(id => SimulationAPI.getStructureAssignment(id), fuelType), 3);
        assert.equal(await page.evaluate(id => SimulationAPI.getStructureOption(id), fuelType), null);
        await page.evaluate(() => {
            const invalidOnly = { ...SimulationAPI.getStructurePlanner(), items: [] };
            SimulationAPI.replaceStructurePlanner(invalidOnly);
            renderStructurePlanner({ force: true });
        });
        await page.locator('#craftSelectedStructureCalculationWarning').waitFor({ state: 'visible' });
        assert.equal(await page.evaluate(id => SimulationAPI.getStructureAssignment(id), fuelType), 3);
        await page.locator('#craftSelectedStructureCalculationWarning').scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(output, 'selected-unsupported-structure.png'), fullPage: true });
        await page.evaluate(() => { SimulationAPI.replaceStructurePlanner(window.fixtureSupportedPlanner); renderStructurePlanner({ force: true }); });
        await page.locator('#craftSelectedStructureCalculationWarning').waitFor({ state: 'detached' });
        passed.push('synthetic unsupported-effect metadata, including an invalid-only replacement, displays a global warning and preserves the selected ID without stale bonus');
        const parameters = await page.evaluate(() => ({
            launchWindow: window.getCraftJobLaunchWindowSeconds(),
            sccPercent: BLUEPRINT_DATA.calculation_parameters.scc_surcharge_percent,
            defaultSalesTax: BLUEPRINT_DATA.market_fee_profiles.default_sales_tax_percent,
        }));
        assert.deepEqual(parameters, { launchWindow: 2592000, sccPercent: 4, defaultSalesTax: 7.5 });
        passed.push('server calculation parameters reach the authenticated browser without extra requests');
        await page.evaluate(() => {
            SimulationAPI.replaceStructurePlanner({
                items: [],
                invalid_items: [{ type_id: 42, type_name: '<Future reaction>', error: 'Unsupported reaction family <99999>' }],
            });
            renderStructurePlanner({ force: true });
        });
        const unknownFamilyNotice = page.locator('#craftSelectedStructureCalculationWarning');
        await unknownFamilyNotice.waitFor({ state: 'visible' });
        assert((await unknownFamilyNotice.innerText()).includes('Unsupported reaction family <99999>'));
        assert.equal(await unknownFamilyNotice.locator('script,img').count(), 0);
        await page.evaluate(() => { SimulationAPI.replaceStructurePlanner(window.fixtureSupportedPlanner); renderStructurePlanner({ force: true }); });
        await unknownFamilyNotice.waitFor({ state: 'detached' });
        passed.push('synthetic unknown-reaction diagnostics stay visible with no facility choice and are safely rendered');

        const future = manifest.future_reaction;
        assert(future, 'The disposable database needs the synthetic future reaction case');
        const futureProject = manifest.projects.find(project => project.blueprint_id === future.blueprint_type_id);
        const futureResponse = await page.goto(`${manifest.base_url}/indy_hub/craft/project/${futureProject.ref}/`, { waitUntil: 'networkidle' });
        assert.equal(futureResponse.status(), 200);
        await waitReady();
        const futurePlanner = await page.evaluate(() => BLUEPRINT_DATA.structure_planner);
        const futureDiagnostic = futurePlanner.invalid_items.find(item => item.type_id === future.product_type_id);
        assert(futureDiagnostic, 'The real planner must diagnose the unknown ORM reaction family');
        assert.equal(futureDiagnostic.group_id, future.group_id);
        assert.equal(futureDiagnostic.activity_id, 9);
        assert.match(futureDiagnostic.error, /reaction family/i);
        const futureItem = futurePlanner.items.find(item => item.type_id === future.product_type_id);
        assert(futureItem, 'The unknown product remains represented with its diagnostic');
        assert.deepEqual(futureItem.options, []);
        assert.equal(futureItem.service_category, null);
        assert.equal(futureItem.recommended_structure_id, null);
        assert(futurePlanner.structures.some(structure => /polyvalent refinery/i.test(structure.name)));
        assert(futurePlanner.structures.some(structure => /biochemical refinery/i.test(structure.name)));
        const actualFamilyNotice = page.locator('#craftSelectedStructureCalculationWarning');
        await actualFamilyNotice.waitFor({ state: 'visible' });
        assert((await actualFamilyNotice.innerText()).includes(futureDiagnostic.error));
        assert((await actualFamilyNotice.innerText()).includes('Synthetic future reaction <fixture>'));
        assert.equal(await actualFamilyNotice.locator('fixture,script,img').count(), 0);
        assert.equal(await page.evaluate(id => SimulationAPI.getStructureOption(id), future.product_type_id), null);
        passed.push('real synthetic ORM reaction -> backend invalid_items -> rendered payload -> escaped Chrome warning, with no invented service, facility or tax');
        await actualFamilyNotice.scrollIntoViewIfNeeded();
        await page.screenshot({ path: path.join(output, 'future-reaction-orm-warning.png'), fullPage: true });

        await page.locator('#stock-tab-btn').click(); await waitReady();
        const futureStock = page.locator(`.craft-stock-allocation-input[data-type-id="${future.product_type_id}"]`);
        await futureStock.waitFor(); await futureStock.fill('3'); await futureStock.press('Enter');
        await page.waitForFunction(id => Number(getCraftStockAllocations()[id]) === 3, future.product_type_id);
        await page.locator('#run-optimized-tab-btn').click(); await waitReady();
        const futureDecision = page.locator(`#decisionStrategyRows input.mat-switch[data-type-id="${future.product_type_id}"]`);
        await futureDecision.waitFor(); await futureDecision.setChecked(false);
        await page.waitForFunction(id => SimulationAPI.getSwitchState(id) === 'buy', future.product_type_id);
        await save();
        await page.reload({ waitUntil: 'networkidle' }); await waitReady();
        const futureReloaded = await page.evaluate(id => ({
            choice: SimulationAPI.getSwitchState(id),
            stock: Number(getCraftStockAllocations()[id]),
            option: SimulationAPI.getStructureOption(id),
            diagnostics: BLUEPRINT_DATA.structure_planner.invalid_items,
            requirements: SimulationAPI.getFinancialItems().map(item => ({ typeId: item.typeId, quantity: item.quantity })),
            allocation: getCraftStockAllocationSummary(id, 10),
        }), future.product_type_id);
        assert.equal(futureReloaded.choice, 'buy');
        assert.equal(futureReloaded.stock, 3);
        assert.equal(futureReloaded.option, null);
        assert(futureReloaded.diagnostics.some(item => item.type_id === future.product_type_id));
        assert.deepEqual(futureReloaded.requirements, [{ typeId: future.product_type_id, quantity: 10 }]);
        assert.equal(futureReloaded.allocation.allocatedQty, 3);
        assert.equal(futureReloaded.allocation.remainingQty, 7);
        await page.locator('#buy-tab-btn').click(); await waitReady();
        const futureFinancialRow = page.locator(`#financialItemsBody tr[data-type-id="${future.product_type_id}"][data-row-kind="buy"]`);
        await futureFinancialRow.waitFor({ state: 'visible' });
        assert.equal(await futureFinancialRow.getAttribute('data-buy-remaining-qty'), '7');
        await page.locator('#craftSelectedStructureCalculationWarning').waitFor({ state: 'visible' });
        await page.screenshot({ path: path.join(output, 'future-reaction-stock-buy.png'), fullPage: true });
        passed.push('unknown reaction does not block independent stock allocation and Buy decision save/reload; seven remaining products are purchased without a facility fallback');
        const ruleVersions = await page.evaluate(() => ({ rules: window.BLUEPRINT_DATA.industry_rules_version, calculation: window.BLUEPRINT_DATA.industry_calculation_version }));
        const expectedRules = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'indy_hub', 'data', 'industry', 'ccp_rules.json'), 'utf8')).rules_version;
        assert.equal(ruleVersions.rules, expectedRules, 'The fixture must run the current packaged rules');
        // Exercise the bulk controls on several buy rows, including quantities
        // larger than both the stock and a typical input's visible width.
        await page.locator('#stock-tab-btn').click(); await waitReady();
        await page.evaluate(() => {
            const snapshot = BLUEPRINT_DATA.character_stock_snapshot;
            const materials = [[34, 'Tritanium', 100000000], [35, 'Pyerite', 193],
                [36, 'Mexallon', 266], [37, 'Isogen', 37], [38, 'Nocxium', 2], [39, 'Zydrine', 2]]
                .map(([type_id, type_name, quantity]) => ({ type_id, type_name, quantity }));
            window.BLUEPRINT_DATA = { product_type_id: 0, materials_tree: materials,
                direct_materials: materials, character_stock_snapshot: snapshot };
            window.craftBPFlags.stockAllocations = {};
            SimulationAPI.replacePayload(BLUEPRINT_DATA, { preservePrices: false, preserveStructures: false, preserveSwitches: false });
            renderCraftStockManagement();
        });
        assert.equal(await page.locator('.craft-stock-allocation-input').count(), 6);
        await page.locator('#stockMaxAllocationsBtn').click();
        const maximums = { 34: 55500556, 35: 193, 36: 266, 37: 37, 38: 2, 39: 2 };
        await page.waitForFunction(expected => Object.entries(expected).every(([id, quantity]) => getCraftStockAllocations()[id] === quantity), maximums);
        for (const [typeId, quantity] of Object.entries(maximums)) {
            assert.equal(await page.locator(`.craft-stock-allocation-input[data-type-id="${typeId}"]`).inputValue(), String(quantity));
        }
        await page.locator('#stock-pane').screenshot({ path: path.join(output, 'stock-six-materials.png') });
        await page.locator('#stockResetAllocationsBtn').click();
        await page.waitForFunction(() => Object.keys(getCraftStockAllocations()).length === 0);
        assert.deepEqual(await page.locator('.craft-stock-allocation-input').evaluateAll(inputs => inputs.map(input => input.value)), Array(6).fill('0'));
        passed.push('six synthetic Buy rows: Max all clamps to stock55500556 or lower demand; Reset clears every field');
        assert.deepEqual(errors, []);
        assert.deepEqual(failedResponses, []);
        const report = { outcome: 'PASS', checkedAt: new Date().toISOString(), browserVersion: browser.version(), sandboxEnabled: true, theme, manifest: manifestPath, ruleVersions, passed, count: passed.length, pageErrors: errors, failedResponses, workspaceSaveRefreshFlags: workspaceSaves.map(body => body.refresh_sde), externalBlocked: Array.from(new Set(externalBlocked)), limitations: ['Synthetic authenticated user, disposable SQLite/Redis, pinned offline SDE records; future reaction IDs are synthetic and are not CCP references.', 'Fuzzwork responses mocked to empty; no live prices, ESI, OAuth or worker execution.', 'Bootstrap/Bootswatch/FontAwesome served locally with SRI; Lato import uses empty fixture CSS, with no remote font or EVE image downloaded.'] };
        fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify(report, null, 2) + '\n');
        console.log(JSON.stringify({ outcome: 'PASS', scenarios: passed.length, report: path.join(output, 'report.json') }));
    } catch (error) {
        await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true }).catch(() => {});
        fs.writeFileSync(path.join(output, 'failure.json'), JSON.stringify({ error: error.stack, passed, errors, failedResponses, state: await read().catch(() => null) }, null, 2));
        throw error;
    } finally { await context.close(); await browser.close(); }
}
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1; });
