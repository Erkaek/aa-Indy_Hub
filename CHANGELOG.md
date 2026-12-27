# Change Log

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](http://keepachangelog.com/)
and this project adheres to [Semantic Versioning](http://semver.org/).

Entries should stay short and grouped by meaningful outcomes. Each release should summarize both the user-facing impact and the important technical changes, while avoiding file-by-file or low-level implementation detail unless it affects upgrade steps, operations, or integrations.

## [Unreleased]

### Fixed

- The ESI page only warns about missing corporation roles after you add a player corporation, and only for the character you selected.
- Material Exchange checks the current Alliance Auth owner, corporation and amount before accepting contracts. Characters on the same account can trade for each other. A contract already linked to an order cannot settle a second one.
- Material Exchange keeps the last known stock and its timestamp when a corporation inventory refresh fails or returns incomplete data. The buy page shows the failure and any ESI retry delay.

### Changed

- Indy Hub now reads the paths of all 18 ESI operations from django-esi's OpenAPI specification. Existing rate-limit cooldowns remain valid for unchanged paths.

## [1.19.1] - 2026-12-23

Indy Hub 1.19.1 improves readability in Darkly and Flatly and makes local usage tracking optional on both new and existing installations.

### Highlights

- Indy Hub no longer sends custom page, API or task events through Alliance Auth analytics, even when local tracking is enabled. Alliance Auth manages its own reporting independently ([#203](https://github.com/Erkaek/aa-Indy_Hub/issues/203)).
- Project imports now show a multiline EFT example.

### Fixes and reliability

- Restored text contrast in the Craft Planner, Material Exchange, blueprint lists, copy negotiations and settings. Status badges and selected materials are easier to read ([#200](https://github.com/Erkaek/aa-Indy_Hub/issues/200)).
- Fixed an overlay that blocked the choice between personal and corporation blueprints when accepting a copy request.
- The structure registry and closed orders now fit narrow screens without horizontal scrolling.

### Upgrade notes

**Local tracking and Settings → User admin are off by default.** To keep both, set `INDY_HUB_ANALYTICS = True` in `local.py`. Existing history is preserved.

Upgrading from 1.19.0 requires no new database migration. Refresh static files and restart the web service, Celery workers and Beat. See the [upgrade guide](https://github.com/Erkaek/aa-Indy_Hub/blob/1.19.1/docs/UPGRADE_NOTES.md#upgrading-from-1190-to-1191).

[**Full Changelog**](https://github.com/Erkaek/aa-Indy_Hub/compare/1.19.0...1.19.1)

## [1.19.0] - 2026-12-15

### Changed

- The [upgrade guide](https://github.com/Erkaek/aa-Indy_Hub/blob/main/docs/UPGRADE_NOTES.md#upgrading-from-1183-to-1190) now covers the move from 1.18.3, the upstream SDE 2 setup and when an existing shared prefork worker is sufficient.

- Craft groups stock controls and structure assignments by task. Build groups items by category and retains production quantities and final-product markers. The planner and structure registry explain how saved facility tax rates are used and how to set personal rates.

- Releases: publish final versions from a maintainer-pushed Git tag, verify synchronized source/archive versions and dated release notes before uploading, and create the matching GitHub release after PyPI succeeds.

- Packaging: build with Hatchling to omit tests and fixtures from installed wheels while retaining them in source archives. Include upgrade, recovery and worker deployment guides in source archives; keep local prompts and audit reports out of distributions.

- ESI client: use explicit django-esi OpenAPI operations and Token objects, remove compatibility replays, and preserve authorization checks before cached responses. Keep distinct universe-name request bodies isolated from the native response cache.

- User administration: add asynchronous account diagnostics, alternate-character search, focused filters, bounded maintenance actions, CSV export, and browser history with recoverable AJAX reads.

- Blueprint and job lists: show local snapshots immediately and update filtered results in the background. Explicit manual refreshes also work for users outside the automatic activity window while retaining scope and corporation checks.

- Material Exchange: defer inventory, prices and corporation/hangar options until after the initial page render, retaining entered quantities and displayed data when refreshes fail.

- Dependencies: require `django-esi>=10.2,<11` and `django-eveonline-sde>=2,<3` for the current ESI compatibility date and REST SDE loader. Resolve public static location names entirely from a local SDE snapshot, including unique orbit names, and qualify industrial rules against the exact installed REST release.

- Platform and CI: require Python 3.12+, test CPython 3.12–3.14 with CharLink enabled, and validate the package dependency contract. All supported Python versions require Django 5.2.20 or newer in the 5.2 series. Test migrations/application behavior on disposable MySQL 8.4 and MariaDB 10.11, plus real prefork limits/routing and distribution contents.

- Alliance Auth administration: leave native user/group screens and permission labels under AA ownership.

- Industry rules: resolve structure and rig bonuses from bundled, validated CCP numeric rules without runtime rule downloads. Version derived caches while preserving saved recipes and user choices.

- Operations: document a dedicated prefork worker for Indy Hub, preserving existing service routes. Serve pinned Chart.js locally and resolve the `aadiscordbot` extra to `allianceauth-discordbot`.

### Added

- Stock now offers **Max** for one item and **Max all** for the whole plan. Both respect available stock, selected locations and production demand.

- Browser performance checks cover Stock, all nine Craft tabs, bulk actions and deferred updates. See the [verification guide](https://github.com/Erkaek/aa-Indy_Hub/blob/main/docs/deployment/CRAFT_VERIFICATION.md).

- Maintenance: add weekly dependency compatibility checks with persistent passing environments, repeated regression confirmation and a single deduplicated issue. Submit resolved Python inventories for security alerts; restrict Dependabot to security update PRs.

- Industry compatibility: automatically compare the installed SDE's official industrial content with the reference, persist shared evidence and invalidate derived caches. Equivalent CCP builds no longer require a module release. Adds migration `0118`, a ten-minute Celery task and `check_industry_rules` diagnostics/offline command.

- Crafting Projects / Financial tab: added a **For sale** switch, a selling-character selector with cached-skill Sales Tax, a reusable per-character Broker Fee override, manual Safety Tax, and net revenue/profit after market fees without additional ESI requests. Sell fees stay hidden and are not applied when the switch is off.

### Fixed

- Craft project cards and tracking now use the saved fit quantities, purchases and applied stock. Buying an output or covering it from stock hides its production target without losing linked jobs. Job counts update when progress changes.

- The blueprint catalogue retains filters and page size. Copy requests distinguish active work from delivered requests and identify who made or accepted an offer.

- Project selection controls and table headers now align on desktop and mobile. Craft tables fit narrow screens without horizontal overflow.

- Material Exchange keeps fractional prices through purchases, manual sales and paste imports in every language. Order totals round up once, after all lines are added. Migration `0120` preserves up to six decimals in order and transaction records.

- Craft saves isolated changes to stock, location filters, per-fit and total revenue, manual price resets, blueprint presets and production decisions. Switching back to production also restores intermediate recipes hidden by a previous bulk purchase decision.

- Material Exchange checks the exact contract reference, both sides of the exchange and the combined quantity of each item across stacks. Contract previews retain fractional prices, and financial reports sum the amounts charged per order.

- Material Exchange preserves decimal margins when saving a translated configuration. Translated prompts no longer interrupt the loading of corporations and hangars.

- Corporation role checks require a fresh snapshot for the current character owner and corporation. An unchanged response cannot renew an expired role.

- Industrial qualification records its result independently of station name downloads. ZIP installations can resolve names from local SDE records without a REST release.

- The planner and favorites now respect the registry’s visibility rules for personal structures. Saved projects refresh their facility options without replacing their recipes.

- Manual Material Exchange sales now deduct open reservations from the selected character's stock, including when two orders arrive together. Fully reserved items show zero available. Changing the number of rows no longer creates a draft sell order.

- Paste imports retain accepted items from other pages and keep manually entered quantities separate.

- Craft reuses calculations within each render, refreshes hidden views when opened and avoids duplicate click handlers. Plan uses current profit quantities even after delayed price responses.

- Applying a structure category assignment now marks the table as edited so **Save table** retains category-only changes.

- Fixed a missing Chart.js source map warning during `collectstatic` and updated the frontend lockfile to cross-spawn 7.1.2.

- Maintenance: preserve native build isolation for third-party source packages in dependency checks while keeping Indy Hub's own build backend pinned.

- Industry bonuses: correct actual rig effects and numeric target eligibility for ships, subsystems, equipment, drones/fighters, structures and components; handle Thukker source attributes/security multipliers and prevent double-counting XL rig effects (issue #182).

- Reactions: classify Molecular-Forged Materials as biochemical for rigs, services and tax selection. This supersedes the Hybrid classification recorded in 1.18.3.

- Crafting Projects: recompute descendant integer jobs and materials after parent efficiency, stock or decision changes; align purchases, production cycles and build/buy analysis, and retain zero purchases when stock covers demand. Preserve editable EFT output quantities when saving (issue #182).

- Corporation roles: bypass cached/conditional 304 responses when renewing expired roles, honor forced refreshes, and requeue recent snapshots that belong to a previous owner or corporation. Former owners' retained grants no longer enqueue role refreshes. Passive pages remain network-free (PRs #185–#186).

- Material Exchange: correct the sell-markup example so −5% of a 100 ISK base is 95 ISK (issue #181).

- SDE names: use English ORM type-name lookups with backend-aware batching and keep unresolved IDs eligible for later resolution.

- Public market prices: use the shared ESI provider while preserving decimal values, price-cache semantics and rate/outage protections.

- Legacy simulations: share navigation redirects while retaining saved projects and public references.

- Test compatibility: handle django-esi 10.2 generated stubs and django-solo 2.8 versioned/serialized caches; keep the existing Material Exchange singleton implementation.

- ESI snapshots: reuse the native final page during consistency validation, verify probed content and page metadata even for forced/uncached refreshes, and preserve user asset caches when any character refresh fails. Complete empty inventories now clear only the fetched character scopes.

- ESI limits: preserve native bucket/global guards, round retry delays up, handle incomplete rate-limit headers conservatively, and enforce outage pauses before list reads. Deferred asset refreshes retain cached data and entered quantities; contract and structure refreshes report interrupted work and publish one appropriate retry.

- ESI roles: refresh role eligibility after reauthorization even when Corptools considers the owner inactive, and describe stale role snapshots as unverified. Structure-name candidate discovery no longer renews shared tokens before an authenticated lookup is needed.

- Blueprint lists: restore the missing icon fallback so unavailable EVE images do not raise JavaScript errors during background updates.

- Shared ESI tokens: preserve authorizations when Indy Hub corporation roles are insufficient, leave equivalence/reuse to django-esi, and dispatch ready scope capabilities after commit. Token and CharLink status screens remain passive and no longer refresh OAuth while listing coverage.

- Material Exchange: configuration saves now queue one stock refresh after commit, with prices refreshed by the worker afterward. Rolled-back changes publish no refresh, and broker failures no longer trigger synchronous work during the save.

- Maintenance: restore `cache_esi_data` and `esi_status` command loading, batch pilot-name resolution from local data, and report current ESI cooldowns. Cache cleanup is limited to Indy Hub ETags and market prices; the obsolete circuit-breaker reset option now explains why it is unsupported.

- Material Exchange: include corporation divisions in the shared ESI client's operation filter so hangar names can be retrieved.

- Alliance Auth navigation: the Indy Hub badge is now refreshed once in the background and cached for five minutes, preventing duplicate scope queries from slowing page loads.

- Material Exchange sell paste: large asset catalogs now fetch Fuzzwork prices in bounded batches and keep incomplete-price items separate from items the hub does not buy (issue #164).

- Upgrades: location-name population now queues cleanly during migration instead of logging a `QueueOnce` error and unexpectedly running synchronously (issue #163).

## [1.18.3] - 2026-08-27

### Added

- Localization: added compiled gettext catalogs for every non-English language exposed by Alliance Auth (`de`, `es`, `fr-fr`, `it-it`, `ja`, `ko-kr`, `nl-nl`, `pl-pl`, `ru`, `uk`, and `zh-hans`), with complete French coverage and initial translations for the primary Material Exchange labels; English remains the source language.
- Structure Registry / Crafting Projects: users can star (★) production structures; favorites are prioritized in structure assignment controls and used as defaults when no explicit structure is selected.
- Crafting Projects / Structure tab: added Category Assignments, grouped by craft group, to apply one structure to every matching item in a single action.
- Crafting Projects / Structure tab: added a per-item button to instantly reset the selected structure back to the recommended one.
- Crafting Projects / Blueprint tab: added an administrator-controlled Corp BP option for personal projects; when enabled per project, authorized corporation blueprints are used only as a fallback when no personal blueprint exists, including in temporary projects, and are identified with a `CORP BP` badge (issue #125).
- Industry Structures: manual NPC Station forms now explain that activity selection controls Craft Structure Planner eligibility and prompt users to review capital manufacturing for lowsec stations, without changing saved activities automatically (issue #158).
- Material Exchange: administrators can configure an exact fixed member-sale price for sparse-market items whose Jita buy or sell reference is missing, without borrowing another ore grade's price (issue #159).
- Settings / User admin: added a private superuser dashboard for efficiently searching, filtering, sorting, paginating, and inspecting large user directories by username, main character, corporation, activity, scopes, account health, and usage, with per-user detail and resilient global 30-day analytics.
- Usage analytics: added rolling daily and per-page tracking, preaggregated global statistics, and progressive consolidation of retained historical usage.
- Administration: added `rebuild_admin_user_statuses` and `rebuild_indy_hub_usage_rollups` management commands for operational reconciliation and backfills.
- Management command: `populate_location_names --repair-stations` repairs placeholder location names by re-resolving NPC station IDs and relabelling non-deployed asset-item IDs as `<type name> [asset]` (supports `--dry-run`).

### Changed

- Location-name background refresh now avoids duplicate bursts, resulting in more stable updates under load.

### Fixed

- Background refreshes: blueprint and industry-job updates no longer fill the queue with hours of delayed tasks, preventing workers from appearing active while work is stalled.
- Material Exchange: French translations now cover the hub, buy/sell forms, orders, contract checks, history, statistics, and configuration instead of falling back to English for app-specific labels such as `Buy Orders`.
- Material Exchange sell paste: compressed and enriched ore variants are now resolved as their exact EVE types instead of being merged into a shorter base-item name contained in the pasted line.
- Material Exchange sell paste: recognized items with incomplete market prices are now shown separately from unknown or excluded items, and become sellable when an administrator has configured an exact fixed price (issue #159).
- Locations: NPC station placeholders (`Structure <id>`) are now repaired more reliably, including when upstream responses are cached or delayed.
- Locations: very large non-deployed asset-item IDs are no longer looked up as structures, preventing wrong labels and noisy retries.
- CharLink / scope-health display: users are no longer incorrectly shown as fully `OK` when required scopes are split across multiple tokens; scope completeness is now evaluated per token before user-level aggregation.
- Industry Jobs pages: invalid `page` / `per_page` values are now handled safely, preventing crashes and oversized result pages.
- Crafting Projects / Financial tab: additional cost/revenue rows are no longer discarded when saving a project; they now persist and reload correctly.
- Crafting Projects / material calculations: one-unit-per-run inputs now retain that minimum after material efficiency is applied, preventing 1:1 reaction inputs from being reduced below the number of job runs.
- Crafting Projects: blueprint and item names used in generated project names and reaction formulas now remain canonical instead of changing with an unrelated active Django locale.
- Industry Structures: `Molecular-Forged Materials` (and `Hybrid Polymers`) items now correctly match the Hybrid Reactor rig's material/time efficiency bonus; they were previously assigned to an unused reaction-type family that no live rig effect triggers, so those items showed no applicable ME/TE bonus. Cached per-structure bonus data now includes a version marker and automatically recomputes when this kind of bonus-matching fix ships, instead of silently keeping stale results.

### Internal

- Background scheduling now repairs missing Indy Hub schedules automatically during upgrades and service restarts.
- Service-layer refactor: consolidated industry-related logic into dedicated helper modules (eligibility, chat/offer actions, estimated values, task helpers, temporary workspace helpers) to reduce coupling in large view/task paths.
- Settings / User admin now uses prepared account and usage summaries so large user lists remain responsive without refreshing OAuth/ESI tokens during page views.
- Database upgrades prepare favorite structures and usage analytics without making large existing installations wait for a synchronous history rebuild.
- Tests: added/extended focused coverage for favorites toggles, user-admin visibility, global search/filter/sort/pagination behavior, passive token handling, precomputed-state reconstruction, usage rollups and query shape, craft payload API behavior, and industry chat services.

## [1.18.2] - 2026-08-01

### Added.

- Industry Structures: admins can now set and edit taxes on auto-synced structures.
- Material Exchange: added a Material Hub navbar badge showing active buy/sell order activity.
- Industry Jobs: added a clear `Force Refresh` action and a visible “last update” timestamp.
- Crafting Projects: final output quantity can now be edited directly in the workspace.
- Crafting Projects: added a bulk-delete mode on `/indy_hub/projects/` with row checkboxes, select-all, confirmation dialog, and responsive toolbar controls.
- Documentation: added `docs/PROCESS_RESOLUTION_INSTALL.md` and linked it from upgrade guidance for legacy merge-based install recovery.

### Changed

- Platform baseline: Indy Hub now targets Alliance Auth 5 (Django 5.2 / django-esi 9).
- Performance: Indy Hub navigation and badge counters were optimized, with noticeably faster page/header rendering on accounts with many linked characters.
- Industry Structures sync now runs daily instead of hourly to reduce background load.
- Crafting Projects and Material Exchange pages were cleaned up for better readability and behavior on smaller screens.
- Material Exchange stock/reservation displays were simplified to make current ownership context clearer.
- Internal SDE handling was simplified around the base `eve_sde` flow.
- Crafting Projects entry flow: `/indy_hub/craft/<type_id>/` now starts in a temporary cached workspace and redirects to the temp project route, so opening craft no longer creates a persisted project before explicit save.
- Crafting Projects frontend: removed tab-switch auto-save in the workspace JS so project persistence remains an explicit `Save table` action.
- Blueprint catalog (`/indy_hub/all-bp/`): reworked SQL pagination to use distinct count + paged data queries, and rebuilt market-group options from the full filtered result set instead of only the current page.
- Blueprint sharing request filters: search, ME, and TE filtering now execute at query level with deduplicated result rows (`distinct`) instead of post-query Python filtering.
- Material Exchange buy flow: stock queries now use `select_related("config")` across reservation and display paths to reduce repeated related-object lookups.
- Material Exchange orders list: refactored listing to union lightweight sell/buy rows for pagination and hydrate only visible page IDs, improving large account order history responsiveness.
- Material Exchange sell page: refreshed the paste-import workflow with a more compact result layout, dynamic category tabs, clearer refresh-button states, and manual-only asset refresh UX.
- Craft stock planning: the Stock tab now separates buy-required and produce-mode items more clearly while keeping stock allocations manual and feeding those allocations back into planning demand.
- User dashboard fulfill metrics: copy-request eligibility counting now intersects deduplicated blueprint key sets before expensive request filtering.
- Test/dev workflow: `tox` now defaults to quieter output and accepts targeted test selectors; `make tox_tests` supports `TOX_ENV` and `TESTS` overrides.

### Fixed

- ESI reliability: improved pagination consistency checks and cleaner native rate-limit handling.
- Industry sync stability: better handling of lock/race conditions in heavy task workloads.
- Industry sync scheduling: duplicate blueprint and industry job enqueues are now collapsed earlier, with manual refreshes kept separate from automatic fan-out so ESI bucket pressure stays lower.
- Industry Structures sync: better handling of partial/forbidden ESI responses and less noisy retries.
- Task scheduling reliability: improved task dedup/scheduling behavior to avoid intermittent update stalls.
- Notifications: fixed duplicate Discord DM edge cases.
- Blueprint Sharing and Material Exchange: fixed several contract/order validation and matching edge cases.
- Material Exchange sell refresh flow: fixed stuck asset-loading states, removed sell-page auto-refresh, reduced refresh log noise, and blocked duplicate manual refresh launches during the ESI cooldown window.
- Craft stock/decision coherence: items hidden by `Parent Buy` no longer leak into stock requirements, buy-mode items show in Stock when cached assets exist, and manual stock allocated to produce-mode items now reduces upstream production/material demand consistently.
- Craft workspace plan quantities: final-output quantity inputs no longer trigger runaway native spinner increments on a single press.
- Large-account responsiveness: reduced expensive repeated checks in dashboard/header paths.
- Crafting Projects persistence semantics: opening and navigating craft tabs no longer writes project workspace updates implicitly.
- Projects bulk deletion safety: bulk delete POST handling now normalizes refs, enforces ownership scope, and executes deletions inside an atomic transaction.

### Internal

- Database indexing: added migration `0109_optimize_query_indexes` with new composite indexes for blueprint copy request state filters and Material Exchange buy/sell order state timelines.
- Tests: extended project view coverage for bulk-delete UI/backend behavior and updated craft entrypoint tests to assert temporary-workspace redirect behavior.

## [1.17.2] - 2026-06-01

### Fixed

- ESI client: a 403 response on a single endpoint (typically a per-structure lookup) no longer deletes the underlying Alliance Auth `Token`. The token is shared with the rest of AA, so this regression caused other modules to lose character ownership until users re-authenticated. Per-endpoint forbidden responses are now only logged; token invalidation is left to Alliance Auth's own refresh flow, and the existing per-structure forbidden cooldown still prevents retry storms. (GH-107)

## [1.17.1] - 2026-05-24

### Changed

- Crafting Projects dashboard: replaced the old production ratio display on project cards with explicit plan counters (`Plan: X prod · Y buy`) and matching registry summary chips, so sourcing intent is visible at a glance before opening a project.
- Crafting Projects / Decisions: selected `Prod` rows now appear before selected `Buy` rows in the decision analysis table, matching the production-first review flow.
- Crafting Projects / Workspace: unsaved edits now auto-save when switching between workspace tabs, so tab changes no longer leave the workspace stuck on the manual `Save table` warning.
- Crafting Projects / Buy: the financial summary now highlights `Cash needed / Revenue = Profit / Margin` first, with cost details grouped below for faster scanning.
- Crafting Projects / Structure planner: structure assignment dropdowns are now ordered alphabetically by structure name for easier manual selection.

### Fixed

- Crafting Projects / Decisions: fixed missing intermediate rows in some project trees (notably fuel blocks and related reaction inputs) by evaluating parent buy/useless visibility across all ancestor paths and building the displayed demand from the current decision state instead of the optimizer-pruned recommendation tree.
- Crafting Projects / Structure planner: advanced component rig matching now also recognizes the `Construction Component(s)` commodity aliases used by live SDE labels, so selected structures with Advanced Component rigs correctly apply their material/time bonuses on affected items.
- Crafting Projects / Structure planner: "Advanced" ship manufacturing rigs (`Standup L-Set Advanced Small/Medium/Large Ship Manufacturing Efficiency`) now correctly apply their material and time bonuses to T2 and T3 ships (Assault Frigates, HACs, Strategic Cruisers such as Tengu, Marauders, …). The corresponding dogma effects (`rigadv*shipmanufacture*bonus`) were absent from the effect-family mapping and silently produced zero bonus for every item.
- Crafting Projects / Structure planner: material quantities now combine blueprint ME and selected structure/rig material bonuses before the final EVE rounding step. This removes the remaining over-counts on T2/T3 jobs such as Tengu builds where the UI previously rounded blueprint ME first and then rounded the structure bonus again.
- Crafting Projects / Structure planner: ME, TE, and Job values in the assignment table now expose hover details. ME details show BP ME first, then installed rig bonuses, then the structure role bonus; Job details mirror the Installation Cost Details modal and include facility tax and SCC surcharge instead of showing tax as a separate column.
- Crafting Projects / Structure planner: changing per-item structure assignments no longer silently reverts back to `Recommended` after tab changes or project reloads when the workspace reloads a compact planner payload; manually selected assignments are now preserved in both client state and saved project payloads.
- Crafting Projects / Build tab: final product cycle rows now use the saved project target quantity as the source of truth, preventing transient SimulationAPI or DOM quantities from displaying one fewer final run than requested after reloads or structure recalculations.
- Crafting Projects / Buy: clarified the cost summary labels so facility tax is shown as part of the installation total instead of reading like an extra cost added on top.
- Crafting Projects / Buy: margin now shows `-100%` instead of `0%` when a workspace has costs but zero configured revenue, matching the fully unprofitable state.
- Crafting Projects / Workspace persistence: saved buy/produce decisions and final product prices now restore from the workspace state even when tabs are hidden or lazily hydrated. Reloading a project no longer lets default zero DOM inputs or partial price refresh responses wipe the user's saved decisions, sale prices, or final output price lookups.
- Crafting Projects / Build + Outputs: project renaming no longer leaks into final product item labels in production-cycle and output rows. The craft workspace now canonicalizes final product names from SDE type data, invalidates older cached project payloads, and never falls back to the project title for item names, preventing wrong labels and downstream price lookup issues when the project name differs from the actual produced item.
- SDE compatibility sync: when the temporary SDE archive extraction fails with a transient `EOFError` (truncated ZIP stream), the Celery sync task now retries the download+extract step before failing, reducing one-off sync crashes.

## [1.17.0] - 2026-05-23

### Added

- Compatibility: official support for Alliance Auth 5 (Django 5.2 / django-esi 9) alongside Alliance Auth 4 (Django 4.2 / django-esi 8). The same Indy Hub release now installs and runs unchanged on both stacks.
- ESI client: introduced a small compatibility shim around bravado/aiopenapi3 so blueprint, jobs, assets, structures, location, and corporation roles operations resolve transparently on django-esi 8 and 9, with a unified `HTTPError` tuple replacing the old bravado-only error handling.
- CharLink hook: added the `esi-location.read_online.v1` scope to the personal authorization set so freshly-linked characters keep online-status access without an extra ESI re-authorization round trip.
- Forms: Indy Hub now raises Django's `DATA_UPLOAD_MAX_NUMBER_FIELDS` to 50 000 at startup (configurable via `INDY_HUB_MAX_FORM_FIELDS`) so Material Exchange and craft project configuration pages no longer raise `TooManyFieldsSent` when thousands of EVE market groups or type ids are submitted at once.
- Forms: Indy Hub now also raises Django's `DATA_UPLOAD_MAX_MEMORY_SIZE` to 50 MB at startup (configurable via `INDY_HUB_MAX_REQUEST_BODY_BYTES`) so saving a craft project workspace no longer fails with a generic "Failed to save table" notification when the JSON payload (cached project snapshot, decisions, structures, …) exceeds Django's 2.5 MB default body limit.
- Blueprint Sharing: added a copy-installation cost breakdown modal to the fulfill queue, including EIV-derived install cost, structure and rig bonuses, SCI, facility/SCC taxes, and Alpha clone tax rows.
- Industry Structures: added a structure scan importer to the Add / Edit Structure form. Pasting an EVE structure scan now applies supported Service Slots to the activity toggles and fills matching Rig Slots while ignoring combat fitting sections (issue #77).
- Navigation: the Indy Hub menu badge now also surfaces characters that are linked to Indy Hub but missing at least one required personal ESI scope (blueprints, jobs, structures, skills, assets, online). The badge increments by one per affected character, so a pilot with 4 linked characters and 3 incomplete scope sets sees `3` next to *Indy Hub* in the Alliance Auth navbar — pointing the user to Token Management to re-link the affected characters (e.g. for the new `esi-location.read_online.v1` scope introduced in this release). The same count is mirrored as a warning-coloured badge on the *ESI* tab inside Indy Hub for users already inside the module.
- Material Exchange: included the *Harvestable Cloud* market group (711) in the allowed item groups so gas clouds can be traded through Material Exchange (PR #98, thanks @frewsxcv).

### Changed

- Packaging: removed Alliance Auth, AppUtils, django-esi, and django-eveonline-sde from Indy Hub's dependency set so installing or reinstalling Indy Hub cannot upgrade an existing Alliance Auth v4 instance to v5 through transitive dependency resolution. The previously documented `aa4` / `aa5` extras have been removed for the same reason — install Alliance Auth with its own command, then install Indy Hub on top.
- Internals: replaced removed Django 5 timezone helpers (`django.utils.timezone.utc`) with `datetime.timezone.utc` across industry tasks, job notifications, and Material Exchange flows so the same code path runs on Django 4.2 and Django 5.2.
- Migrations: added schema-alignment migrations (`0098`, `0099`) that normalize corporation sharing scope choices and rename a few indexes, eliminating Django `makemigrations` drift on both Django 4.2 and Django 5.2.
- Crafting Projects: the project *Blueprints* tab now organises blueprint cards into one accordion section per product category (Battlecruiser, Battleship, Combat Drone, Module, Charge, …), sorted alphabetically. Cards whose product has no resolved category land in a single "Other" group rendered last. Mixed projects are much easier to scan than the single flat "Project blueprints" list.
- Admin: the Blueprint changelist now displays the blueprint type, ownership scope, real owner entity, and corporation id, with matching filters and search fields, so corporation blueprints are no longer easy to confuse with personal character blueprints.
- Blueprint Sharing: copy-request price estimates are now fetched lazily when the request modal opens and displayed as an indicative amount, avoiding page-load work for estimates the user never views (issue #84).

### Fixed

- Navigation: Indy Hub pages now measure the rendered Alliance Auth top bar and offset content by its actual height, preventing Bootstrap 5 themes such as Slate/Darkly from letting wrapped module navigation overlap the page header (issue #67).

- Blueprints: ESI rows with `runs=-1` are now classified as originals even when ESI also reports `quantity=-2`, character and corporation blueprint syncs persist a freshly computed `bp_type`, and a data migration repairs stale rows left behind by older releases where BPOs could remain labelled as copies after upgrade (issue #86).

- Navigation: Indy Hub dropdown labels remain visible in the mobile Alliance Auth menu instead of collapsing to icon-only entries (issue #78).

- Blueprint Sharing: copy-installation estimates on fulfill requests now use manufacturing material EIV, scale totals by the selected copy count, round ISK rows consistently, use two-decimal SCI percentages, and keep the grand-total label aligned with the requested number of copies.

- Material Exchange: clicking a stale Discord link to a sell or buy order that has been completed, cancelled, or deleted now lands on a friendly "order no longer available" page (HTTP 404) with a button back to the Material Exchange index, instead of Django's raw 404 debug message. Honors the `next=` query parameter when present and safe (issue #68).

- Material Exchange: saving the hub configuration on `/indy_hub/material-exchange/config/` no longer crashes with `TooManyFieldsSent` when many market groups are toggled at once.

- Material Exchange: sell-page paste import now renders its catalog as a JSON array, guards the browser parser against malformed catalog payloads, and falls back to normalized visible row names when matching pasted lines, so valid lines such as `Core Probe Launcher I\t7` or `tritanium 2500` are matched instead of being reported as unknown (issue #82).

- Material Exchange: sell-page paste import now resolves names missing from the local page catalog against the SDE database before classifying them, so an item is only shown as unknown when the name cannot be found in the DB; found items are instead sorted into accepted, not bought, or other-character states as appropriate (issue #82).

- Tests: fresh tox runs against Alliance Auth latest no longer fail during Django setup when the legacy `bootstrapform` package is absent from the AA5 dependency set.

- Indy Hub: the unavailable page shown while SDE data is missing now distinguishes an empty base `eve_sde` load from missing Indy Hub compatibility data, and recommends the matching operator action instead of a generic administrator notice (issue #90).

- Crafting Projects: saved craft project snapshots now track the SDE rows used by that project, so unrelated global SDE refreshes no longer show a stale-data warning. When a relevant blueprint/material/product/activity row changes, the warning now offers a “Refresh from current SDE” action before saving the refreshed snapshot (issue #87).

- Material Exchange: the sell page no longer keeps reloading its dynamic content after the character asset refresh completes. The browser now marks the refresh as completed before swapping in the refreshed fragment, and the server skips restarting a recently finished asset refresh, preventing repeated `?refreshed=1` reload loops when the cached asset timestamp remains stale or empty.

- Crafting Projects: reaction blueprints (e.g. `Carbon Fiber Reaction Formula`) are no longer surfaced as copy candidates in the per-blueprint configuration cards. The copy request UI is hidden for reactions and the server-side `bp_copy_request_create` endpoint now rejects reaction `type_id`s, since reactions cannot be copied in EVE (issue #69).

- Crafting Projects: reaction formulas are kept in the project *Blueprints* tab inside a dedicated *Reactions* section rendered last, so players can still see which formulas the project consumes. The cards show ownership only (*Original owned* / *Copy owned* / *Not available* — never the orange *Available* state) and hide the ME/TE inputs and copy-request controls, since reaction blueprints have fixed ME/TE and cannot be copied (issue #69 follow-up).

- Crafting Projects: fixed the underlying bug that made the previous reaction-blueprint guards a no-op in production. `indy_hub.utils.eve.is_reaction_blueprint()` resolved its SDE model at module-import time, before the `indy_hub` app was registered, which silently bound `EveIndustryActivityProduct` to `None` and made the helper return `False` for every blueprint. The lookup now happens lazily through `apps.get_model("indy_hub", "SDEBlueprintActivityProduct")`, so reaction formulas (`Carbon Fiber`, `Caesarium Cadmide`, `Fermionic Condensates`, …) are correctly identified at runtime and filtered everywhere the helper is consumed (issue #69 follow-up).

- Crafting Projects: EFT fittings whose fit name contains square brackets (for example `[Retribution,   [PRIME] SD 01]`) are now parsed correctly. Previously the header regex bailed out on the inner `]`, the hull was treated as an unknown item and the rest of the fit was discarded.

- Crafting Projects: when importing an EFT fitting and leaving the project name blank, the modal now pre-fills it as `Hull // Fit Name` (for example `Hurricane // s.2012 T2`) instead of just the fit name, making project lists easier to scan.

- Industry Structures: registering an NPC Station with the *Manufacturing (Capitals)* or *Manufacturing (Super-Capitals)* tax flag enabled now succeeds. The synthetic NPC Station catalog entry has no rig sockets, but the form previously coerced its `rig_size` to `0` and rejected those flags silently. The check now only runs for player structures whose rig size is known. The Add / Edit Structure views also surface form validation errors as flash messages so a rejected POST no longer looks like a no-op page reload. Finally, NPC Stations are no longer flagged as `Setup needed` on the registry list because of missing rigs — they have no rig sockets so the rig-completeness check is skipped for them (issue #70).

- Crafting Projects / Financial planner: fixed the *Total Material Cost*, *Cash Needed for Materials*, *Cash Investment Needed*, *Total Cost* and top-of-page summary cards reading 0 ISK when every project item was switched to *Buy*. The financial-row aggregator silently dropped any item whose `type_id` matched a project final-output, so the buy cost of items the project intends to resell was never counted. The filter now respects the user's per-item Buy/Prod choice: items toggled to *Buy* are listed both as a buy line (cost) and as a revenue line (sell price), so per-line totals and the summary row now agree, and the summary cards no longer disagree with the table (issue #71).

- Crafting Projects / Decisions: clicking *Set everything to Buy* / *Set everything to Prod* on the **Tree** tab now works even when the **Decisions** tab has not been opened yet. Previously the helper looked exclusively at `#decisionStrategyRows`, which is rendered lazily, and bailed out early when that container was empty so no switches were updated. The lookup now falls back to the materials tree when the Decisions container has not been hydrated (issue #71).

- Crafting Projects / Financial planner: fixed *Total Revenue* being inflated by phantom "surplus revenue" when every project item is in *Buy* mode. With no items in *Prod*, `SimulationAPI.getProductionCycles()` correctly returned an empty array, but the `recalcFinancials` fallback then re-read the static `craft_cycles_summary` payload (computed server-side as if everything was being produced) and credited those rounding surpluses to revenue. The fallback now only triggers for legacy payloads that do not expose `getProductionCycles`; when the live API is available, an empty cycles array means zero surplus revenue, so cost and revenue agree line-for-line in all-buy mode (issue #71).

- Crafting Projects / Decisions: fixed saved Buy/Prod decisions silently reverting to the default "everything in *Prod*" view after reloading the project page. The frontend persisted the user's choices in `workspace_state.buyTypeIds` and on the cached `materials_tree` (`project_inclusion_mode='buy'`), but the SimulationAPI hard-coded every craftable's initial switch state to `'prod'` on ingest, ignoring the inclusion mode carried by the tree nodes. Worse, the DOM restoration step ran before the Decisions tab was lazily rendered, so it had no `.mat-switch` element to flip. The SimulationAPI now seeds switch states from the saved `project_inclusion_mode`, so opening the Decisions tab after a reload shows the previously saved Buy/Prod choices instead of resetting to defaults (issue #71).

- Crafting Projects / Stock allocations: prevented saved stock allocations from being silently destroyed on the next save. `collectCraftPageSessionState` was persisting the *current-plan-clamped* view of allocations (clamped to `MIN(requiredQty, availableQty, requestedQty)`), so any allocation whose underlying intermediate was momentarily not required by the current plan — e.g. a stale character stock snapshot reporting `availableQty=0`, or a buy/prod toggle that switched the intermediate to produce, or a runs reduction — was zeroed out and dropped from the DB on save. The persistence path now stores the raw user intent (only normalized to non-negative integers); display-time clamping still happens via `getCraftStockAllocationSummary`. Additionally, `getCraftNormalizedStockAllocationsForCurrentPlan` no longer clobbers `craftBPFlags.stockAllocations` with its clamped view as a side effect, so simply opening the Stock or Financial Planner tab can no longer wipe out saved allocations that are not currently required (issue #71).

- Crafting Projects / Stock allocations: the Stock tab's *Use* inputs now accept large quantities reliably. Numeric input attributes use raw integers instead of display-formatted values with thousands separators, and allocation changes are batched into a deferred commit after editing; dependent Stock, Needed, Financial and session-state refreshes are then split into separate tasks instead of running inside each keystroke, Enter key event, or animation frame (issue #83).

- Crafting Projects / Blueprint planning: project workspaces now default to the best owned blueprint ME/TE when no saved override exists, so Plan, material requirements, timing and financial calculations no longer fall back to 0/0 for researched blueprints. Legacy single-blueprint projects whose selected item only stores a `blueprint_type_id` also register that final blueprint in the *Blueprints* tab, ensuring final products such as Chimera show their blueprint card alongside every intermediate blueprint used by the project. ME/TE edits made in the *Blueprints* tab now refresh the Plan view immediately when switching tabs, without requiring Save Table plus a full reload (issue #85).

- Crafting Projects / Financial planner: the Margin quick-stat now warns when Buy tab rows have no effective price, while ignoring zero per-output sale inputs when *Total sale price* revenue mode is active because those row prices are intentionally bypassed.

- Crafting Projects: reduced browser console performance warnings on project pages by deferring heavier startup tab initialisation out of the immediate `DOMContentLoaded` handlers and removing the forced-layout read used to restart the missing-price alert animation.

- Crafting Projects / Stock: the Stock tab now lists only required items that have cached character stock available, with a notice explaining that zero-stock lines are hidden.

- Crafting Projects / Stock: opening a saved project now schedules the same Celery character-asset refresh used by Material Hub sell pages when cached data is older than one hour; projects opened within that window reuse the cached snapshot without another ESI assets call.

- Crafting Projects / Stock: when the background character-asset refresh finishes after the project page has already loaded, the Stock tab now shows a reload prompt so users know the cached stock snapshot changed.

- Crafting Projects / Financial planner: the *Buy* tab now supports two revenue modes for projects with one or several final outputs (typical of fits or multi-item production projects). The default *Per-unit sale prices (× qty)* keeps the existing behaviour, summing each row's unit price × quantity. The new *Total sale price (whole project)* mode lets the user enter a single lump-sum revenue for the whole project; per-unit price inputs are visually disabled and the surplus credit is suppressed (the user-declared total is authoritative). Per-row revenue cells distribute the lump sum proportionally to quantity for readability. The selected mode and the override amount are persisted in `workspace_state` and survive reload (issue #71).

## [1.16.2] - 2026-04-26

### Fixed

- Crafting Projects: fixed project run scaling, Apply refreshes, save/reopen behavior, and stale cached payload reuse so multi-item craft workspaces stay consistent after changing the final run count.
- Crafting Projects: fixed false `Changes pending` and `Unable to refresh workspace` states when switching craft tabs without real edits by treating pending refresh markers as transient client state.
- Blueprint Sharing: fixed the fulfill workspace on `/indy_hub/bp-copy/fulfill/` so switching between multiple requests in `Awaiting response` works again. A malformed actions block could break the workbench DOM, leaving only the first request panel selectable.
- Industry Structures: removed MySQL-incompatible conditional unique constraints from `IndustryStructure`, replaced them with model validation, and added a migration to silence `models.W036` while preserving duplicate protection for public names and personal tags.

## [1.16.1] - 2026-04-26

### Fixed

- Blueprint Sharing: fixed a fulfill-page crash in copy duration metadata when lazy translated labels were joined with plain strings, which could raise `TypeError: sequence item 1: expected str instance, __proxy__ found` on `/indy_hub/bp-copy/fulfill/`.
- Industry Structures: added `NPC Station` as a selectable structure type on `/indy_hub/industry/structures/add/` and `/indy_hub/industry/structures/<id>/edit/`, and automatically hides the Rig Loadout section for NPC stations because rigs do not apply there.

## [1.16.0] - 2026-04-07

### Added

- Crafting Projects: added a unified craft-table workflow backed by dedicated project models and APIs, with EFT or manual-list imports, aggregated multi-item outputs, saved workspaces, explicit save actions, and per-item production progress tracking.
- Crafting Projects: added a stock-management tab backed by cached character asset snapshots so tables can allocate owned items by character, reduce cash investment, and surface stock coverage directly in planning views.
- Crafting Projects: added a dedicated decision center that centralizes Buy vs Produce recommendations, tolerance-based strategy review, and grouped sourcing analysis in one workspace.
- Industry Structures: added a full structure registry with create, edit, duplicate, delete, bulk update, bulk import, rig guidance, and persisted structure plus solar-system industry datasets for craft calculations.
- Material Exchange: added in-page contract paste-check helpers, sell-order paste import, accepted multi-location support, and explicit item allowlists that extend hub configuration beyond market-group filtering.
- Blueprint Sharing: added structured proposal and counter-proposal handling directly in copy-request negotiations, with tracked confirmation states inside the request workflow.
- Access and integration: added CharLink hook support, per-corporation visibility controls for corporation blueprints and jobs pages, and a dedicated SDE-not-ready page for missing compatibility data.

### Changed

- Crafting workflow: removed the legacy single-blueprint simulation path in favor of project workspaces, redirected old craft entry points into craft tables, renamed simulations into Crafting Projects, and replaced the list view with a project dashboard split between draft and saved tables.
- Crafting workflow: finished the legacy simulation retirement by migrating stored single-blueprint data through the reversible `0096` project migration, removing the old simulation tables and returning explicit `410` responses from deprecated simulation endpoints.
- Craft page UX: reworked the craft frontend around payload-driven workspaces, manual save with unsaved-change warnings, lazy pane hydration, staged loading feedback, persisted session restoration, richer financial planning tools, and a more usable structure planner.
- Craft page UX: replaced the old run-optimized view with the decision center, added a dedicated stock tab, and limited the blueprint configuration tab to blueprints actually used by the current project state.
- Crafting Projects: saved workspaces now keep a cached craft payload snapshot and restore table context, manual prices, stock allocations, and sourcing choices more faithfully across reloads and SDE refreshes.
- Production tracking: redesigned project progress around item-level coverage, linked industry jobs, manual override states, and a clearer modal focused on what is finished, active, or still missing.
- Blueprint Sharing: turned request, history, and fulfill pages into richer negotiation workspaces with better copy-time estimates, stricter production-limit checks, clearer handoff states, and improved chat action visibility.
- Blueprint Sharing: refreshed the copy-request history page to match the newer fulfill workspace styling and tightened fulfill actions so scope-specific decisions stay aligned with the source actually selected.
- Material Exchange: improved contract validation, buy and sell flows, multi-location behavior, bulk actions, transaction history summaries, sell-page character switching, and configuration usability on top of the new hub rules.
- Performance and navigation: reduced repeated location and skill lookups, reused skill and slot snapshots more broadly, improved corporation read-only navigation, and restored native Alliance Auth badge rendering with richer Indy Hub counts.

### Fixed

- Crafting Projects: fixed mono-blueprint project loading by normalizing blueprint and product identities, preserving blueprint context on workspace saves, and keeping project payloads consistent when legacy data is migrated into craft tables.
- Crafting Projects: fixed decision-state drift between the tree, decision table, and blueprint tab so parent-locked items, apply-recommendations flows, and descendant cost comparisons now stay coherent.
- Crafting Projects: fixed stock-aware finance calculations so allocated inventory reduces cash investment without lowering production cost, and surfaced the remaining buy requirement consistently across finance and stock views.
- Industry data: hardened craft payload, structure, timing, import, and EVE helper queries so only `published = 1` SDE rows are used when resolving blueprints, products, materials, rigs, and type names.
- Material Exchange: fixed large form payload and `TooManyFieldsSent` issues, contract structure or item-name resolution edge cases, duplicate transaction processing, and several sell-page submission or rendering regressions.
- Corporation and industry UX: fixed corporation jobs visibility, stale blueprint `bp_type` states, structure-name cache write-through and retry behavior, settings refresh feedback, and several stale location-label inconsistencies.
- Blueprint Sharing: fixed dual-source fulfill queue behavior so rejecting a corporation source no longer hides a request that is still fulfillable with a personal source, and kept request finalization aligned with remaining eligible scopes.
- Navigation and badges: fixed stale Indy Hub badge invalidation, improved cold-cache badge rendering, and ensured new blueprint-sharing or Material Exchange activity is reflected more reliably in the menu.
- Frontend polish: fixed duplicate input bindings, noisy debug exports, lazy-loaded tree rendering, structure edit feedback, and dark-theme readability issues across the refreshed craft and hub views.

### Internal

- Added broad regression coverage for the project workflow, structure registry, system cost index sync, Material Exchange contract handling, badge computation, access-control changes, and the new project progress behaviors shipped in this release.
- Added focused regression coverage for published-only SDE resolution, cached project payload handling, reversible legacy simulation migration, and scope-aware blueprint fulfill rejections.
- Added the supporting migrations, scheduled tasks, and service layers required for structure datasets, system cost indices, craft timing or skill helpers, and the new production-project models.
- Updated release metadata, frontend package versions, and compatibility redirects to complete the `1.16.0` transition away from legacy single-blueprint simulations.

### Ticket closures

- Closes `#50`: `sync_sde_compat` now handles missing local SDE data more safely and the release guidance around SDE bootstrap and sync commands has been clarified.
- Closes `#52`: corporation blueprint and related industry views now resolve structure names more reliably instead of falling back to raw structure IDs in normal cases.
- Closes `#53`: Material Exchange buy flows no longer depend on oversized zero-quantity payloads, avoiding `TooManyFieldsSent` failures on large inventories.
- Closes `#55`: tax visibility is now included in the new Crafting Projects financial workflow that replaces the legacy simulation screen.
- Closes `#56`: Material Exchange configuration now supports multiple accepted locations plus finer buy or sell filtering through market-group rules and explicit item allowlists.
- Closes `#57`: Indy Hub now exposes an optional CharLink hook integration for shared token and scope onboarding flows.
- Closes `#62`: corporation jobs are now accounted for in slot-usage and overview reporting instead of only personal character jobs.
- Closes `#63`: corporation blueprint and jobs pages now support broader per-corporation visibility controls beyond managers only.
- Closes `#64`: Material Exchange sell orders now support a dedicated paste-import mode alongside the ESI asset workflow.
- Closes `#65`: Material Exchange mismatch and anomaly messages now resolve SDE item names in notifications, notes, and detail views instead of showing raw type IDs when names are available.

### Update from 1.15.1

To update an existing `1.15.1` installation to `1.16.0`, use the sequence matching your deployment type.

#### Bare Metal

1. Update Indy Hub:

- `pip install --upgrade indy-hub`

2. Apply database migrations:

- `python manage.py migrate`

3. Refresh static assets:

- `python manage.py collectstatic --noinput`

4. Populate or refresh Indy Hub SDE compatibility data:

- `python manage.py sync_sde_compat`

5. Restart the Alliance Auth server/services.

#### Docker

1. Update the pinned package version in `conf/requirements.txt` to `indy-hub==1.16.0`.

1. Install/upgrade the package in the application container:

- `docker compose exec allianceauth_gunicorn bash -c "pip install --upgrade indy-hub"`

3. Apply database migrations:

- `docker compose exec allianceauth_gunicorn auth migrate`

4. Refresh static assets:

- `docker compose exec allianceauth_gunicorn auth collectstatic --noinput`

5. Populate or refresh Indy Hub SDE compatibility data:

- `docker compose exec allianceauth_gunicorn auth sync_sde_compat`

6. Restart Alliance Auth containers/services as required by your deployment.

## [1.15.1] - 2026-03-03

### Fixed

- SDE compatibility sync is now safer when local data is missing and records sync timestamps more reliably in persisted sync state.
- Material Exchange corporation structure loading is now more robust across user scoping, stale roles, cache misses, and empty asset states.

### Changed

- Simplified SDE compatibility scheduling and state tracking around the local sync metadata table.
- Isolated corporation structure caches per user and reduced unnecessary startup bootstrap work.

### Internal

- Release metadata bump to `1.15.1`.
- Frontend package metadata aligned to `1.15.1` in `package.json` and `package-lock.json`.

## [1.15.0] - 2026-03-02

### Added

- Added Indy Hub SDE compatibility models, sync commands, and related background tasks for the new SDE-backed industry layer.
- Added analytics helpers plus live badge and token-refresh support for the UI and lightweight navigation updates.

### Changed

- Replaced `django-eveuniverse` with `django-eveonline-sde` across the active industry and Material Exchange stack.
- Improved Material Exchange contract handling, configuration UX, sell page UX, and menu or token performance on top of the new data layer.
- Simplified admin and permission formatting while reducing live role-fetch pressure in corporation-aware views.

### Fixed

- Fixed early token-management rendering issues, stale badge rendering, and several Material Exchange naming, image, and submission regressions.
- Hardened SDE compatibility imports and large Material Exchange form handling.

### Internal

- Added supporting analytics instrumentation and related regression coverage.
- Release metadata bump to `1.15.0`.

### Update

To apply this release safely, use the sequence matching your deployment type.

#### Bare Metal

1. Install SDE backend dependency:

- `pip install git+https://github.com/Solar-Helix-Independent-Transport/django-eveonline-sde.git`

2. Update Indy Hub:

- `pip install --upgrade indy-hub`

3. Apply database migrations:

- `python manage.py migrate`

4. Refresh static assets:

- `python manage.py collectstatic --noinput`

5. Restart the Alliance Auth server/services.
1. Populate new Indy Hub compatibility tables:

- `python manage.py sync_sde_compat`

#### Docker

1. Install/upgrade dependencies in the application container:

- `docker compose exec allianceauth_gunicorn bash -c "pip install git+https://github.com/Solar-Helix-Independent-Transport/django-eveonline-sde.git && pip install --upgrade indy-hub"`

2. Apply database migrations:

- `docker compose exec allianceauth_gunicorn auth migrate`

3. Refresh static assets:

- `docker compose exec allianceauth_gunicorn auth collectstatic --noinput`

4. Restart Alliance Auth containers:

- `docker compose build && docker compose down && docker compose up -d`

5. Populate new Indy Hub compatibility tables:

- `docker compose exec allianceauth_gunicorn auth sync_sde_compat`

## [1.14.5] - 2026-02-22

### Added

- Material Exchange (Sell): new status `anomaly_rejected` (`Anomaly - Contract Refused In-Game (Redo Required)`) to keep orders open when an anomalous in-game contract is refused.
- Tests: added regression coverage for anomaly contracts accepted/refused in-game and for recovery after user submits a new compliant contract.
- Material Exchange (Sell): near-match detection for contracts that match expected structure/items/price but use a wrong order reference now raises explicit anomaly notes and notifications.

### Changed

- Material Exchange (Sell): anomaly validation now supports in-game override behavior; if an anomalous contract with the correct order reference is accepted in-game (`finished*`), the order is automatically moved to `validated`.
- Material Exchange (Sell): if an anomalous contract is refused/cancelled/expired/deleted in-game, the order now transitions to `anomaly_rejected` instead of `cancelled`, allowing the user to resubmit a compliant contract.
- Material Exchange (Sell): validation queue now processes `anomaly_rejected` orders the same as other active in-flight statuses so re-submitted contracts are picked up automatically.
- Material Exchange (UI): timelines, badges, progress breadcrumbs, and sell order detail instructions now include and render `anomaly_rejected` consistently.
- Material Exchange (UI): anomaly visibility was reinforced on index and order details (clear anomaly badges/highlighted rows, stronger notes panels, and auto-open anomaly modal on sell detail when notes exist).

### Fixed

- Material Exchange (Notifications): prevented repeated 5-minute notification spam for unchanged sell-order anomaly states.
- Material Exchange (Notifications): throttled buy-order `awaiting_validation` reminder notifications to avoid duplicate sends every cycle.

### Internal

- Migrations: added `0086_materialexchangesellorder_anomaly_rejected_status`.
- Release metadata bump to `1.14.5`.

## [1.14.4] - 2026-02-21

### Added

- Material Exchange (Sell): new order status `anomaly` (`Anomaly - Waiting User/Admin Action`) for contract mismatches requiring user/admin intervention.
- Material Exchange (Config): new Notifications setting to choose whether Material Hub admins are automatically alerted on sell-contract anomalies.
- Material Exchange (Index): superuser warning banner when a superuser is detected without explicit `can_manage_material_hub` assignment.
- Tests: added targeted coverage for Material Exchange configuration checkbox persistence in `test_material_exchange_config_save.py`.

### Changed

- Material Exchange (Sell): contract mismatch cases (wrong structure, wrong price, items mismatch, missing linked character) no longer auto-transition to `rejected`; they now transition to `anomaly`.
- Material Exchange (Sell): anomaly notifications now adapt to configuration; user messages no longer claim admins were alerted when admin-alerting is disabled.
- Material Exchange (Config): added a new "Notifications" step at the bottom of the configuration flow.
- Material Exchange (Sell): removed the contract confirmation modal on submit; sell order creation is now direct from the summary panel.
- Material Exchange (Sell Order Details): "How This Works" instructions remain visible while an order is in `anomaly` status.
- Blueprint Sharing (My Requests): request rows now use the same horizontal card visual style as the Fulfill queue for Active and History tabs.
- Permissions (Admin): custom Indy Hub permission display labels now render as `indy_hub | <permission name>` without the `blueprint` segment in admin permission pickers.

### Fixed

- Material Exchange (Config): saving with `Alert Material Hub admins on sell contract anomalies` unchecked now correctly persists `notify_admins_on_sell_anomaly=False` instead of silently keeping the previous value.
- Material Exchange (Config): checkbox parsing for `enforce_jita_price_bounds` now follows standard HTML form behavior consistently (`on` => true, missing key => false).
- Material Exchange (Darkly): improved readability of quantity shortcut buttons (`Zero`/`Max`) on buy/sell pages using Bootstrap classes only.
- Material Exchange (Darkly): improved readability of market-group dual-list controls and list rendering on the config page (`SELL - Market Groups` / `BUY - Market Groups`) without custom CSS overrides.
- Material Exchange (Order Details/Index): added lightweight attention animations to improve visibility of `How This Works` and superuser warning sections.

### Internal

- Migrations: added `0084_materialexchangesellorder_anomaly_status` (sell anomaly status + config toggle) and `0085_rename_permission_labels` (permission label rename data migration).
- Release metadata bump to `1.14.4`.

## [1.14.2] - 2026-02-19

### Fixed

- ESI sync: blueprint, industry job, and material exchange contract fetches now support forced refresh to recover correctly when local data is empty but ESI responds `304 Not Modified`.
- Blueprint sync: character and corporation refresh paths now force ESI refresh on first-load/empty local datasets to avoid stale-empty states.
- Industry job sync: character and corporation refresh paths now mirror blueprint protections against `304` + empty local cache.
- Material Exchange contracts: corporation contract and contract-item sync now force refresh when local cache is empty, including completion-check flows.

### Internal

- Release metadata bump to `1.14.2`.

## [1.14.1] - 2026-02-17

### Changed

- Blueprint Sharing: fulfill queue cards were redesigned for a cleaner, more readable layout with clearer status labels and compact actions.
- Blueprint Sharing: fulfill cards now show explicit `runs / copy` wording and keep requester copy-name action available.
- Material Exchange (Sell): added character tabs so user assets are split by character instead of mixed together.
- Material Exchange (Buy): removed manual sync buttons from empty state because stock/price sync is already triggered automatically on page load.

### Fixed

- Blueprint Sharing: fixed mismatch where requests could appear in fulfill queue but fail action with "not allowed to fulfill".
- Blueprint Sharing: fulfill queue now aligns with provider authorization rules so non-actionable requests are not shown as actionable.
- Material Exchange (Sell/Buy): market-group filtering now applies strictly; if no categories are configured, no items are shown.
- Material Exchange (Sell): only characters with non-empty sellable assets are shown in tabs; no "All characters" tab fallback.

## [1.14.0] - 2026-02-15

### Added

- Material Exchange: global enable/disable settings with task gating (`MaterialExchangeSettings`).
- Material Exchange: transaction stats history view with monthly charts and top-user aggregates.
- Material Exchange: quick-copy helpers for order reference, assign-to, and contract totals in order detail pages.
- Material Exchange: compact active-order timelines and admin panel improvements (collapsible panel, active-order counters, compact row actions).
- Industry: slot availability overview using skill snapshots, with dedicated UI and refresh tasks.
- ESI: persisted character snapshots for skills, corporation roles, and online status.
- ESI/Services: Fuzzwork pricing helper and shared django-esi OpenAPI provider layer.
- Scheduling: hourly stale-snapshot refresh task and periodic task bootstrap migration.
- Notifications: in-app warnings when required ESI tokens/scopes are missing.
- Token management: explicit missing-scope display for character and corporation coverage.

### Changed

- Dependencies: added `allianceauth-app-utils>=1`, `django-esi>=7,<9`, and `requests>=2.31`.
- ESI integration: moved to shared django-esi OpenAPI provider with compatibility-date driven behavior.
- Token management: simplified coverage tables and stronger missing-scope visibility for characters and corporations.
- Authorization flows: improved return URL handling (`next`) and force reauthorization support.
- Task orchestration: adaptive staggering for large ESI sync batches with per-minute target settings.
- Material Exchange UI: refreshed hub actions, order rows, progress bars, and transaction history presentation.
- Access control: Material Exchange transaction history now requires `can_manage_material_hub`.
- Periodic tasks: setup is now post-migrate aware with safer update/remove behavior on migration plans.
- Material Exchange: hub navigation entry now hides when globally disabled.
- Material Exchange: sync/validation tasks now skip when module is disabled or unconfigured.
- Material Exchange: sell/buy pages now show clearer pricing/update context and refresh timing feedback.
- Scopes: required Material Exchange corp scopes now include divisions/contracts, and unused corp wallet scope was removed.
- Celery: Indy Hub schedules can apply Alliance Auth cron offsets when available.

### Fixed

- Material Exchange: refresh loops now recover from stale running states and time out safely.
- Material Exchange: ESI outage cooldown handling improved with clearer retry behavior.
- Material Exchange: structure/hangar and scope handling reliability improved during stock/assets sync.
- ESI: rate-limit retry-after handling improved across task flows.
- ESI: corporation role/scope validation and token handling hardening across industry/material features.
- UI/Localization: cleaner wording and consistency updates across hub, buy/sell, and transactions screens.
- ESI: 304/not-modified and force-refresh handling improved for roles/assets cache workflows.
- Material Exchange: `refreshed=1` URL cleanup and browser-local time rendering improvements on buy/sell pages.
- Material Exchange: sell/buy loading overlays and refresh state transitions now behave more reliably.

### Internal

- Added migrations:
  - `0079_material_exchange_settings`
  - `0080_industry_skill_snapshot`
  - `0081_character_roles`
  - `0082_character_online_status`
  - `0083_setup_periodic_tasks`
- Refactored task registration/loading and removed obsolete helper/task modules (`esi_helpers.py`, `services/esi_contracts.py`, `tasks/optimization.py`).
- Added scheduled stale snapshot housekeeping task and related setup wiring.

## [1.13.13] - 2026-02-01

### Fixed

- Material Exchange: totals are now consistent between buy/sell form pages and order detail pages (whole-ISK rounding).
- Material Exchange: prevent partial order creation when submitted quantities don't match current assets/stock.
- Material Exchange: enforce Jita price bounds consistently for sell/buy pricing and order totals (display + order creation).

## [1.13.12] - 2026-02-01

### Changed

- Dependencies: moved Discord DM providers to optional extras (`aadiscordbot` preferred, `aa-discordnotify` fallback).
- Documentation: linked the official Alliance Auth app pages for Discord bot and Discord notify.
- Material Exchange: Discord webhook embeds now follow notification level colors (aligned with MP).

### Removed

- Dependencies: removed unused `pytz` from requirements.

### Fixed

- Material Exchange: sell order pending reminders now wait 24 hours before notifying.
- Material Exchange: sell order contract matching now uses full `order_reference` (fallback `INDY-{id}`).

## [1.13.11] - 2026-01-31

### Added

- Logging: added operational logs for management commands, hub views, simulations, Discord action tokens, and material exchange order views.
- Logging: added error-focused logging around cache preloads, location population, permission cleanup, ESI status checks, and simulation aggregation.
- Notifications: added Discord webhook message edit support.
- Blueprint Sharing: added a manager-only history page for copy requests (with filters, metrics, and acceptor display).

### Changed

- Logging: aligned app logging to Alliance Auth extension logger conventions.
- Notifications: blueprint copy request webhooks are now edited (strikethrough) when accepted by a non-corporate owner.
- Notifications: edited blueprint copy request webhooks now show a gray embed with a "request closed" footer line.
- Blueprint Sharing: fulfill queue now shows personal ownership alongside corporation sources and prompts for personal vs corporation actions when both apply.
- Blueprint Sharing: history access is restricted to users with the manage BP permission.
- Blueprint Sharing: history button moved out of the fulfill header and styled as a primary action.

### Fixed

- URLs: removed duplicate `esi_hub` route registration.
- Navigation: set an explicit menu order for the Indy Hub menu hook.
- Notifications: personal owners now still receive notifications when a corporation webhook is configured for a blueprint they own.
- Blueprint Sharing: webhook edits now run for accept actions from the fulfill queue and no longer skip corporate members.
- Migrations: merged blueprint copy request acceptor tracking into the existing source-scope migration and removed the redundant migration file.

## [1.13.10] - 2026-01-29

### Changed

- Material Exchange: manual refresh cooldowns now respect scope (personal vs corporation) to avoid cross-scope throttling.
- Material Exchange: when configured but disabled, the hub page now shows a disabled state and hides the configuration CTA.
- Documentation: expanded Docker installation and update steps in README.

### Fixed

- Migrations: hardened blueprint copy request dedupe and unique constraint handling (including SQLite-compatible drops).
- Migrations: corporation asset fields now add safely on fresh databases when historical model state lacks the fields.
- Material Exchange: config save now tolerates empty/locale decimal inputs for markup percentages.
- Industry jobs: coerce lazy translation values in digest payloads so JSON serialization does not fail.
- Industry jobs: retry writes on MySQL deadlocks during job sync to reduce task failures.

## [1.13.9] - 2026-01-24

### Added

- Notifications: Discord webhook messages are now tracked so they can be deleted when buy orders or blueprint copy requests are cancelled.
- Notifications: webhook configuration can optionally ping @here per webhook.

### Changed

- Notifications: Discord webhook embeds now use type-specific styling (title and color).
- Notifications: MP and webhook embeds now show a short "clic here" CTA instead of full URLs.
- Material Exchange: pending buy order reminders now trigger after 24 hours instead of immediately.

### Fixed

- Notifications: Discord webhook payload content now matches the in-app message content.
- Material Exchange: webhook/admin links now route to my-orders detail pages with admin panel return.

## [1.13.8] - 2026-01-24

### Internal

- Notifications: add missing database indexes for Notification Webhooks.

## [1.13.7] - 2026-01-24

### Changed

- Notifications: Discord webhook delivery now retries up to 3 times before falling back to in-app messages.

### Fixed

- Notifications: webhook payloads now handle lazy translation titles without raising `TypeError`.
- Blueprint Sharing: webhook failures now fall back to MP notifications after retries.

## [1.13.6] - 2026-01-23

### Changed

- Material Exchange: buy/sell order totals are now rounded up to whole ISK for contract matching and display.
- Material Exchange: admin lists, order details, and contract instructions now show integer totals.

### Fixed

- Material Exchange: ESI contract validation now matches the rounded totals consistently for both buy and sell orders.
- Material Exchange: buy orders are now validated even when the contract is already finished before the next sync.
- Material Exchange: buy orders now refresh status on rejected/cancelled contracts even when no sell orders are pending.

### Internal

- Added migrations to backfill rounded totals on existing buy/sell orders.

## [1.13.5] - 2026-01-23

### Internal

- Version metadata bump to 1.13.5 (post-release fix after 1.13.4).

## [1.13.4] - 2026-01-23

### Added

- Notifications: Discord webhook support via Notification Webhooks (Django admin configurable).
- Blueprint Sharing: optional corporation-scoped Discord webhooks for copy request notifications.

### Changed

- Material Exchange: redesigned buy/sell order detail headers with a compact summary card (reference / buyer or corporation / total) and quick-copy actions.
- Material Exchange: order detail pages now hide raw IDs in contract instructions and item tables, and show notes under the timeline for a cleaner layout.
- Notifications: Material Exchange admin notifications can now be routed to a Discord webhook when configured.
- Notifications: admin recipient selection for Material Exchange and corp blueprint copy requests is now based on explicit permissions (instead of including staff/superusers).

### Fixed

- Material Exchange: copying the total amount now uses an EVE-friendly numeric format (e.g. `34002000.00`) while keeping localized display formatting on screen.

## [1.13.3] - 2026-01-22

### Changed

- Documentation updates (README structure, permissions, and install commands).

## [1.13.2] - 2026-01-22

### Fixed

- Material Exchange: ensure sell/buy markup percent falls back to defaults when unset.

## [1.13.1] - 2026-01-21

### Added

- Industry job notifications: support custom hourly digests.

### Changed

- Industry job notification frequency options were expanded and migrations consolidated.

## [1.13.0] - 2026-01-19

### Added

- Industry job notifications: preview endpoints plus digest scheduling options.
- Blueprint copy fulfilment UX improvements (dashboards, chats, counters, and sharing workflows).
- Material Exchange: buy/sell orders with order references, contract assignment/validation, and admin history.
- Material Exchange: improved asset refresh tooling and structure/station name resolution for clearer UI.

### Changed

- Blueprint copy pages and notifications were refined for clarity, with improved counters and richer corporation context.
- Job notification settings and Discord payload formatting were improved.
- Material Exchange contract matching now requires the contract title to include the order reference (e.g. `INDY-123`).
- Material Exchange templates were refreshed for clarity and filtering.

### Fixed

- Navigation badges no longer double count blueprint copy chats, and fulfilment counters ignore rejected offers.
- Restricting blueprint sharing scopes now cleans up impacted offers/requests to avoid stale dashboards.
- Indy Hub task registration now loads Celery tasks more reliably during app initialization.
- Material Exchange contract completion detection now prefers the stored ESI contract id (with more robust fallback parsing of validation notes).

## [1.12.2] - 2025-11-01

### Added

- Rich job completion notifications now include activity-aware thumbnails, detailed result summaries, and location context for both in-app and Discord delivery.
- Added `/indy_hub/personnal-jobs/notification_test/` so admins can preview the Discord embed formatting and verify notification routing without waiting for live jobs to finish.

### Changed

- Discord embeds use the new payload structure and automatically pick the correct image suffix (bp, bpc, icon) based on the underlying industry activity.
- Job notification blueprint resolution now prefers the latest blueprint records by using the existing `last_updated` field when finding a match.

### Fixed

- Resolved a `FieldError` that could appear while building job completion notifications when the resolver attempted to order by a non-existent `updated_at` column.

## [1.12.1] - 2025-11-01

### Added

- Signed Discord quick-action links for blueprint copy requests let builders accept, decline, or send conditions directly from notifications, with token validation before redirecting into Alliance Auth.
- Added an "Everyone" sharing scope for blueprint copy sharing so corporations and characters can expose their blueprint libraries without maintaining manual allow-lists.

### Changed

- Conditional offer responses now launch the copy-request chat automatically and drop the inline textarea so negotiations stay inside the dedicated conversation thread.
- Refreshed copy-sharing dashboards and helper text to surface the new sharing scope and clarify how visibility works across characters and corporations.

### Fixed

- Normalised lingering French error strings and inline comments to English for consistent end-user messaging and debugging output.

## [1.11.0] - 2025-10-20

### Added

- Manual corporation token allow-lists that limit blueprint and job syncing to explicitly approved directors per corporation. Token management now surfaces whitelisted pilots and warns when no authorised characters are selected.
- Corporation ownership support for blueprints and industry jobs, including the `CorporationSharingSetting` model, director dashboards, and the `can_manage_corporate_assets` permission.
- Conditional offer chat for blueprint copy negotiations with persistent history, modal UI, and buyer/seller decision tracking.
- Shared UI components (`base.html`, chat modal/preview partials, `components.css`, `chat.css`, `bp_copy_chat.js`) for consistent styling across pages.

### Changed

- Blueprint copy fulfilment and my-requests views now render three cards per row, collapse conditional offers into accordions, and surface quick chat launchers.
- Token management and corporation dashboards highlight director scope coverage and allow per-corporation copy sharing toggles.
- Background sync reuses director tokens, validates required corporation roles, and records blueprint/job ownership metadata for corporate filters.
- Corporation token storage now validates director roles up front and rejects tokens that lack the corporation roles scope before they can be used.
- Alliance Auth administrators must assign the new Indy Hub permissions in Django admin to grant member, copy-manager, and corporate-director access levels.

### Fixed

- Director-only ESI tokens are revoked scope-by-scope when mandatory corporation permissions are missing, preventing unrelated tokens from being deleted.
- Corporation sharing settings without explicit allow-lists once again authorise all characters by default, matching legacy behaviour.
- Backfilled `owner_kind` on existing blueprints and jobs to keep new filters accurate, and normalised legacy accepted offers for the new decision workflow.
- Template indentation adjustments keep EditorConfig and pre-commit hooks passing.

## [1.10.2] - 2025-10-15

### Added

- Discord DM notifications now favor `aadiscordbot` and fall back to `discordnotify`, configurable via `INDY_HUB_DISCORD_DM_ENABLED`.
- Manual blueprint and job refresh actions honor a configurable one-hour cooldown and surface feedback to the triggering user.

### Changed

- Bulk blueprint updates now run daily at 03:00 UTC and stagger user syncs across a configurable window; industry job sweeps occur every two hours with their own spread to ease ESI pressure.
- Existing Celery periodic tasks are updated in place during installation so deployments automatically pick up the new timers and staggering behaviour.

## [1.9.11] - 2025-10-15

### Added

- Onboarding progress tracking with `UserOnboardingProgress` model, admin, and dashboard checklist.
- Guided “journey” cards across blueprint request, fulfilment, and simulation pages to explain the flow.
- Gradient job progress visual styles and action cards for the industry jobs view.
- Manual onboarding controls with new endpoints to mark checklist items complete or hide the widget.

### Changed

- Industry job sync now normalizes timestamps, caches location lookups with a configurable budget, and falls back to placeholders when exhausted.
- Periodic job updates now run every 30 minutes with aligned Celery priorities.
- Blueprint copy cancellation reuses the caller’s `next` URL when it is safe, improving navigation.
- Dashboard copy-sharing cards and onboarding panels highlight remaining actions for new pilots.

### Fixed

- Completed job notifications gracefully parse string `end_date` values before comparing them to the current time.
- Copy request cancellation redirects back to the “My Requests” page when invoked there.
- Added regression coverage for onboarding flows and legacy request notes to keep the suite green.
