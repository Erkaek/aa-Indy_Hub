# Craft workspace controls and verification

## User-facing changes

- Stock groups purchase totals, location filters and allocation controls. **Max**
  fills one line; **Max all** uses stock from the selected locations, bounded by
  production demand. **Reset all** clears allocations while keeping the location
  filter. Stock reduces cash investment; its value remains in production cost.
- Structure category assignments align category labels, counts and selectors.
  **Apply** uses a structure compatible with every item in that category and
  changes only those items. Category-only edits are retained by **Save table**.
- Build groups produced items under category headings, retaining final-product
  stars, quantities, cycles, output and surplus.
- Stock and decision edits refresh the visible pane. Other views refresh when
  opened; Plan also refreshes financial quantities for its profit cards.

The controls use Bootstrap 5 and inherit Alliance Auth themes. Existing recipes,
choices and saved allocations are preserved. No additional ESI scopes, migration,
worker configuration or periodic task is required for these frontend changes.
Deploy with the usual static-file collection and process restart procedure.

## Browser checks

Use the disposable server rather than an active Alliance Auth database:

```shell
python scripts/serve_craft_industry_fixture.py
```

It prints a manifest under `/tmp/indyhub-craft-browser-.../`. In another terminal,
configure the external sandboxed Chromium/Playwright installation and local
copies of the pinned browser assets, as required by the workflow script:

```shell
export INDY_HUB_BROWSER_CONFIG=/path/to/browser-config.json
export INDY_HUB_CRAFT_MANIFEST=/tmp/indyhub-craft-browser-.../manifest.json
export INDY_HUB_BROWSER_ASSETS=/path/to/local-browser-assets
node scripts/test_craft_industry_workflow.cjs
INDY_HUB_DARK_THEME=1 node scripts/test_craft_industry_workflow.cjs
INDY_HUB_PERF_ASSERT=1 node scripts/test_craft_stock_performance.cjs
INDY_HUB_PERF_ASSERT=1 node scripts/test_craft_tabs_performance.cjs
```

The workflow covers calculations, grouped Build rows, category-only Apply/save/
reload, location-scoped stock, deferred views and delayed financial responses.
Performance checks exercise 30/100/300 Stock rows and 100 production recipes
(300 nodes) across all nine tabs. They detect repeated calculations and duplicate
bulk-control handlers. Optional local action budgets are 500 ms for Stock and
1,500 ms for the other tab scenarios; these are not production latency guarantees.

`INDY_HUB_BROWSER_OUTPUT` selects the report/screenshot directory.
`INDY_HUB_PERF_SIZES` selects Stock row counts;
`INDY_HUB_PERF_RECIPES` selects recipe counts for the tab benchmark.
Stop the server with Ctrl-C to remove its private SQLite/Redis state.

The account, stock and scaled recipes are synthetic. Public browser assets are
replayed locally and market-price responses are mocked. These checks do not
exercise live ESI, OAuth, prices or worker delivery. Run `npm test`, pre-commit
and the configured tox matrix separately before submitting a change.
