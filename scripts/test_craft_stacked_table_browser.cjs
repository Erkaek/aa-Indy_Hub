/** Run with INDY_HUB_BROWSER_CONFIG as in test_craft_industry_browser.cjs.
 * The production Craft stylesheet is the only asset this fixture needs.
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launchBrowser, verifySandbox } = require('./test_craft_industry_browser.cjs');

async function main() {
    const output = fs.mkdtempSync(path.join(os.tmpdir(), 'indyhub-stacked-table-'));
    const browser = await launchBrowser();
    try {
        const page = await browser.newPage();
        await page.route('**/*', route => route.abort('blockedbyclient'));
        await verifySandbox(page, output);
        await page.goto('about:blank');
        // Model the planner's gutters. An absolutely positioned header that
        // spans the viewport will extend beyond its right edge by this inset.
        await page.setContent(`<!doctype html>
            <style>* { box-sizing: border-box; } body { margin: 0; } main { padding-inline: 38px; }</style>
            <main><div class="table-responsive craft-stack-container">
                <table class="table craft-stackable-table">
                    <thead><tr><th>Item</th><th>Quantity</th></tr></thead>
                    <tbody><tr><td>Tritanium</td><td>1000</td></tr></tbody>
                </table>
            </div></main>`);
        await page.addStyleTag({ path: path.join(__dirname, '../indy_hub/static/indy_hub/css/craft_bp.css') });
        for (const width of [390, 320, 768, 896, 897, 1280]) {
            await page.setViewportSize({ width, height: 844 });
            const layout = await page.evaluate(() => ({
                overflow: document.documentElement.scrollWidth - window.innerWidth,
                containerWidth: document.querySelector('.craft-stack-container').clientWidth,
                headerWidth: document.querySelector('thead').getBoundingClientRect().width,
                rowDisplay: getComputedStyle(document.querySelector('tbody tr')).display,
            }));
            assert.equal(layout.overflow, 0, `Unexpected page overflow at ${width}px`);
            if (layout.containerWidth <= 820) {
                assert.equal(layout.headerWidth, 1, 'Visually hidden header must not take up a full row');
                assert.equal(layout.rowDisplay, 'block');
            } else {
                assert(layout.headerWidth > 1, 'Desktop headings must remain visible');
                assert.equal(layout.rowDisplay, 'table-row');
            }
            assert.equal(await page.getByRole('columnheader').count(), 2);
            console.log(width, layout);
        }
    } finally {
        await browser.close();
    }
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
