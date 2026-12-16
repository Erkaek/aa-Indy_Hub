/**
 * Craft Blueprint inline controller
 * Bridges page-specific UI (modals, summaries) with SimulationAPI/stateful helpers.
 */
(function () {
    const blueprintData = window.BLUEPRINT_DATA || {};
    const isTemporaryProjectWorkspace = Boolean(blueprintData.is_temporary_project || blueprintData.temp_project_ref);
    const isProjectWorkspace = Boolean(blueprintData.project_ref || blueprintData.project_id || isTemporaryProjectWorkspace);
    const __ = (typeof window !== 'undefined' && typeof window.gettext === 'function') ? window.gettext.bind(window) : (msg => msg);
    const n__ = (typeof window !== 'undefined' && typeof window.ngettext === 'function')
        ? window.ngettext.bind(window)
        : ((singular, plural, count) => (Number(count) === 1 ? singular : plural));
    let cachedSimulations = null;
    let isFetchingSimulations = false;
    let projectWorkspaceDirty = false;
    let projectWorkspaceStateInitialized = !isProjectWorkspace;
    let projectWorkspaceUserInteracted = false;
    let projectWorkspaceAutoSavePromise = null;
    let pendingRecipeRefresh = ['1', 'true', 'yes'].includes(new URLSearchParams(window.location?.search || '').get('refresh_sde')?.toLowerCase());

    function buildWorkspaceSignature(state) {
        const source = state && typeof state === 'object' ? { ...state } : {};
        delete source.updatedAt;
        // Runtime/session-only fields should not mark the workspace as dirty.
        delete source.fuzzworkPrices;
        delete source.pendingWorkspaceRefresh;
        delete source.pendingWorkspaceSourceTab;
        delete source.activeBlueprintTab;
        return JSON.stringify(source);
    }

    function buildMeTeConfigFromLegacyEfficiencies(efficiencies) {
        const blueprintConfigs = {};
        const pageBlueprintConfigs = Array.isArray(blueprintData.page?.blueprint_configs)
            ? blueprintData.page.blueprint_configs
            : [];

        pageBlueprintConfigs.forEach((entry) => {
            const blueprintTypeId = Number(entry?.type_id || 0) || 0;
            if (!(blueprintTypeId > 0)) {
                return;
            }
            blueprintConfigs[String(blueprintTypeId)] = {
                me: Math.max(0, Math.min(Number(entry?.material_efficiency || 0) || 0, 10)),
                te: Math.max(0, Math.min(Number(entry?.time_efficiency || 0) || 0, 20)),
            };
        });

        (Array.isArray(efficiencies) ? efficiencies : []).forEach((entry) => {
            const blueprintTypeId = Number(entry?.blueprint_type_id || entry?.blueprintTypeId || 0) || 0;
            if (!(blueprintTypeId > 0)) {
                return;
            }
            const me = Math.max(0, Math.min(Number(entry?.material_efficiency || entry?.materialEfficiency || 0) || 0, 10));
            const te = Math.max(0, Math.min(Number(entry?.time_efficiency || entry?.timeEfficiency || 0) || 0, 20));
            if (me || te || !blueprintConfigs[String(blueprintTypeId)]) {
                blueprintConfigs[String(blueprintTypeId)] = { me, te };
            }
        });

        const mainBlueprintTypeId = Number((blueprintData.bp_type_id || blueprintData.type_id || 0)) || 0;
        const mainConfig = blueprintConfigs[String(mainBlueprintTypeId)] || { me: 0, te: 0 };
        return {
            mainME: mainConfig.me,
            mainTE: mainConfig.te,
            blueprintConfigs,
        };
    }

    function buildManualPricesFromLegacyPrices(customPrices) {
        return (Array.isArray(customPrices) ? customPrices : []).map((entry) => ({
            typeId: Number(entry?.item_type_id || entry?.itemTypeId || 0) || 0,
            priceType: Boolean(entry?.is_sale_price || entry?.isSalePrice) ? 'sale' : 'real',
            value: Number(entry?.unit_price || entry?.unitPrice || 0) || 0,
        })).filter((entry) => entry.typeId > 0 && entry.value > 0);
    }

    function normalizeWorkspaceStateForSession(rawState) {
        const state = rawState && typeof rawState === 'object' ? rawState : {};
        const buyTypeIdsFromItems = Array.isArray(state.items)
            ? state.items.filter((item) => String(item?.mode || '') === 'buy').map((item) => Number(item?.type_id || item?.typeId || 0)).filter((typeId) => typeId > 0)
            : [];
        const buyTypeIds = Array.isArray(state.buyTypeIds) && state.buyTypeIds.length > 0
            ? state.buyTypeIds
            : buyTypeIdsFromItems;
        const rawFuzzworkPrices = state.fuzzworkPrices || state.fuzzwork_prices;
        const fuzzworkPrices = rawFuzzworkPrices && typeof rawFuzzworkPrices === 'object' && !Array.isArray(rawFuzzworkPrices)
            ? Object.fromEntries(
                Object.entries(rawFuzzworkPrices)
                    .map(([typeId, value]) => [String(Number(typeId) || 0), Number(value) || 0])
                    .filter(([typeId]) => typeId !== '0')
            )
            : {};

        return {
            buyTypeIds,
            stockAllocations: state.stockAllocations && typeof state.stockAllocations === 'object' && !Array.isArray(state.stockAllocations)
                ? Object.fromEntries(
                    Object.entries(state.stockAllocations)
                        .map(([typeId, quantity]) => [String(Number(typeId) || 0), Math.max(0, Math.floor(Number(quantity) || 0))])
                        .filter(([typeId, quantity]) => typeId !== '0' && quantity > 0)
                )
                : {},
            stockLocationFilters: Array.isArray(state.stockLocationFilters)
                ? state.stockLocationFilters.map((value) => String(value || '').trim()).filter((value) => value)
                : [],
            runs: Math.max(1, parseInt(state.runs, 10) || 1),
            activeBlueprintTab: String(state.activeBlueprintTab || state.active_tab || 'materials'),
            manualPrices: Array.isArray(state.manualPrices) && state.manualPrices.length > 0
                ? state.manualPrices
                : buildManualPricesFromLegacyPrices(state.custom_prices),
            simulationName: String(state.simulationName || state.simulation_name || state.project_name || ''),
            decisionBuyTolerance: String(state.decisionBuyTolerance || ''),
            extraCostRows: Array.isArray(state.extraCostRows)
                ? state.extraCostRows
                    .map((entry) => ({
                        name: String(entry?.name || '').trim(),
                        type: (String(entry?.type || '').trim().toLowerCase() === 'revenue') ? 'revenue' : 'expense',
                        quantity: Math.max(0, Number(entry?.quantity) || 0),
                        unitPrice: Math.max(0, Number(entry?.unitPrice) || 0),
                    }))
                    .filter((entry) => entry.name || entry.quantity > 0 || entry.unitPrice > 0)
                : [],
            marketFees: (() => {
                if (!state.marketFees || typeof state.marketFees !== 'object') {
                    return null;
                }
                const raw = state.marketFees;
                const clampPercent = (value) => {
                    const numeric = Number.parseFloat(value);
                    return Number.isFinite(numeric) ? Math.min(100, Math.max(0, numeric)) : 0;
                };
                const sellerCharacterId = Number(raw.sellerCharacterId || 0) || null;
                const rawPurpose = String(raw.purpose || '').trim().toLowerCase();
                return {
                    purpose: ['market_sale', 'personal_use'].includes(rawPurpose) ? rawPurpose : '',
                    sellerCharacterId,
                    brokerFeePercent: clampPercent(raw.brokerFeePercent),
                    safetyTaxPercent: clampPercent(raw.safetyTaxPercent),
                };
            })(),
            revenueMode: (String(state.revenueMode || '').trim().toLowerCase() === 'total') ? 'total' : 'per_unit',
            revenueTotalOverride: (() => {
                const v = Number.parseFloat(state.revenueTotalOverride);
                return Number.isFinite(v) && v > 0 ? v : 0;
            })(),
            outputGroupRevenueOverrides: state.outputGroupRevenueOverrides && typeof state.outputGroupRevenueOverrides === 'object' && !Array.isArray(state.outputGroupRevenueOverrides)
                ? Object.fromEntries(
                    Object.entries(state.outputGroupRevenueOverrides)
                        .map(([groupKey, value]) => [String(groupKey || '').trim(), Number(value) || 0])
                        .filter(([groupKey, value]) => groupKey && value > 0)
                )
                : {},
            meTeConfig: state.meTeConfig && typeof state.meTeConfig === 'object'
                ? state.meTeConfig
                : buildMeTeConfigFromLegacyEfficiencies(state.blueprint_efficiencies),
            copyRequests: Array.isArray(state.copyRequests) ? state.copyRequests : [],
            structure: state.structure && typeof state.structure === 'object'
                ? state.structure
                : {
                    motherSystemInput: '',
                    selectedSolarSystemId: null,
                    selectedSolarSystemName: '',
                    assignments: [],
                },
            fuzzworkPrices,
            finalOutputQuantities: Array.isArray(state.finalOutputQuantities)
                ? state.finalOutputQuantities
                : [],
            pendingWorkspaceRefresh: Boolean(state.pendingWorkspaceRefresh),
            pendingWorkspaceSourceTab: String(state.pendingWorkspaceSourceTab || ''),
        };
    }

    function cloneSerializable(value) {
        try {
            return JSON.parse(JSON.stringify(value));
        } catch (error) {
            return null;
        }
    }

    function applyInclusionModesToTreeSnapshot(nodes, buyTypeIds) {
        return (Array.isArray(nodes) ? nodes : []).map((node) => {
            const clonedNode = node && typeof node === 'object' ? { ...node } : {};
            const typeId = Number(clonedNode.type_id || clonedNode.typeId || 0) || 0;
            const children = Array.isArray(clonedNode.sub_materials)
                ? clonedNode.sub_materials
                : (Array.isArray(clonedNode.subMaterials) ? clonedNode.subMaterials : []);
            const hasChildren = children.length > 0;
            const inclusionMode = (typeId > 0 && buyTypeIds.has(typeId)) || !hasChildren ? 'buy' : 'prod';
            clonedNode.project_inclusion_mode = inclusionMode;
            const nextChildren = applyInclusionModesToTreeSnapshot(children, buyTypeIds);
            if (Array.isArray(clonedNode.sub_materials)) {
                clonedNode.sub_materials = nextChildren;
            }
            if (Array.isArray(clonedNode.subMaterials)) {
                clonedNode.subMaterials = nextChildren;
            }
            return clonedNode;
        });
    }

    function collectCachedProjectPayloadSnapshot(normalizedState) {
        const snapshot = cloneSerializable(window.BLUEPRINT_DATA || {});
        if (!snapshot || typeof snapshot !== 'object') {
            return null;
        }

        const buyTypeIds = new Set(
            (Array.isArray(normalizedState.buyTypeIds) ? normalizedState.buyTypeIds : [])
                .map((typeId) => Number(typeId) || 0)
                .filter((typeId) => typeId > 0)
        );

        snapshot.active_tab = normalizedState.activeBlueprintTab;
        snapshot.workspace_state = {
            ...(snapshot.workspace_state && typeof snapshot.workspace_state === 'object' ? snapshot.workspace_state : {}),
            buyTypeIds: normalizedState.buyTypeIds,
            stockAllocations: normalizedState.stockAllocations,
            stockLocationFilters: normalizedState.stockLocationFilters,
            outputGroupRevenueOverrides: normalizedState.outputGroupRevenueOverrides,
            manualPrices: normalizedState.manualPrices,
            fuzzworkPrices: normalizedState.fuzzworkPrices,
            finalOutputQuantities: normalizedState.finalOutputQuantities,
            simulation_name: normalizedState.simulationName,
            simulationName: normalizedState.simulationName,
            runs: normalizedState.runs,
            active_tab: normalizedState.activeBlueprintTab,
            activeBlueprintTab: normalizedState.activeBlueprintTab,
            meTeConfig: normalizedState.meTeConfig,
            copyRequests: normalizedState.copyRequests,
            structure: normalizedState.structure,
            extraCostRows: normalizedState.extraCostRows,
            marketFees: normalizedState.marketFees,
            revenueMode: normalizedState.revenueMode,
            revenueTotalOverride: normalizedState.revenueTotalOverride,
            pendingWorkspaceRefresh: normalizedState.pendingWorkspaceRefresh,
            pendingWorkspaceSourceTab: normalizedState.pendingWorkspaceSourceTab,
        };

        if (Array.isArray(snapshot.materials_tree)) {
            snapshot.materials_tree = applyInclusionModesToTreeSnapshot(
                snapshot.materials_tree,
                buyTypeIds
            );
        }

        return snapshot;
    }

    function collectProjectWorkspacePayload() {
        const sessionState = window.CraftBP && typeof window.CraftBP.collectSessionState === 'function'
            ? window.CraftBP.collectSessionState()
            : normalizeWorkspaceStateForSession(blueprintData.workspace_state);
        const simulationNameInput = document.getElementById('simulationName');
        const normalizedState = normalizeWorkspaceStateForSession({
            ...sessionState,
            simulationName: simulationNameInput ? simulationNameInput.value.trim() : sessionState.simulationName,
            activeBlueprintTab: sessionState.activeBlueprintTab || getActiveTabId(),
        });

        const payload = {
            ...normalizedState,
            blueprint_type_id: blueprintData.bp_type_id || blueprintData.type_id,
            blueprint_name: blueprintData.name || document.querySelector('.blueprint-hero .hero-title')?.textContent?.trim() || document.querySelector('.blueprint-header h1')?.textContent?.trim() || __('Blueprint'),
            runs: normalizedState.runs,
            simulation_name: normalizedState.simulationName,
            active_tab: normalizedState.activeBlueprintTab,
            stockLocationFilters: normalizedState.stockLocationFilters,
            decisionBuyTolerance: normalizedState.decisionBuyTolerance,
            cachedPayload: collectCachedProjectPayloadSnapshot(normalizedState),
            refresh_sde: pendingRecipeRefresh,
            finalOutputQuantities: normalizedState.finalOutputQuantities,
            items: gatherProductionItems(),
            blueprint_efficiencies: gatherBlueprintEfficiencies(),
            custom_prices: gatherCustomPrices(),
            estimated_cost: parseISK(document.getElementById('financialSummaryCost')?.textContent),
            estimated_revenue: parseISK(document.getElementById('financialSummaryRevenue')?.textContent),
            estimated_profit: parseISK(document.getElementById('financialSummaryProfit')?.textContent),
        };
        // Save all switches for reopening, but count only the live branches.
        const demand = window.SimulationAPI?.computeDemand?.();
        if (demand?.usableTree) {
            payload.total_buy_items = demand.leafNeeds.size + demand.buyCraftables.size;
            payload.total_prod_items = demand.prodCraftables.size;
            payload.total_items = payload.total_buy_items + payload.total_prod_items;
            for (const item of payload.items) {
                if (item.mode === 'prod' && normalizedState.stockAllocations?.[item.type_id]) {
                    // A location change or a parent bought outright can leave a
                    // saved allocation that was only partly used, or not at all.
                    const required = demand.requirements.get(item.type_id) || 0;
                    const remaining = demand.prodCraftables.get(item.type_id) || 0;
                    item.stock_applied = Math.max(0, required - remaining);
                }
            }
        } else {
            payload.total_items = payload.items.length;
            payload.total_buy_items = payload.items.filter((item) => item.mode === 'buy').length;
            payload.total_prod_items = payload.items.filter((item) => item.mode === 'prod').length;
        }

        return {
            payload,
            normalizedState,
            signature: buildWorkspaceSignature(normalizedState),
        };
    }

    let lastSavedProjectStateSignature = buildWorkspaceSignature(
        normalizeWorkspaceStateForSession(blueprintData.workspace_state)
    );

    function getCsrfToken() {
        const match = document.cookie.match(/csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : null;
    }

    function parseISK(value) {
        if (typeof value === 'number') {
            return value;
        }
        if (!value) {
            return 0;
        }
        let cleaned = String(value).replace(/[^\d.,-]/g, '');
        if (cleaned.includes(',') && cleaned.includes('.')) {
            cleaned = cleaned.replace(/,/g, '');
        } else if (cleaned.includes(',') && !cleaned.includes('.')) {
            cleaned = cleaned.replace(/,/g, '.');
        }
        const number = parseFloat(cleaned);
        return Number.isFinite(number) ? number : 0;
    }

    function hideSimulationStatus() {
        const badge = document.getElementById('simulationStatus');
        if (!badge) {
            return;
        }

        if (badge.dataset.timeoutId) {
            window.clearTimeout(Number(badge.dataset.timeoutId));
            delete badge.dataset.timeoutId;
        }

        delete badge.dataset.persistent;
        badge.classList.add('d-none');
    }

    function showSimulationStatus(message, variant = 'info', options = {}) {
        const persistent = !!options.persistent;
        const badge = document.getElementById('simulationStatus');
        if (!badge) {
            return;
        }

        badge.textContent = message;
        badge.classList.remove('d-none', 'bg-secondary', 'bg-success', 'bg-danger', 'bg-warning', 'bg-info', 'text-dark');

        switch (variant) {
            case 'success':
                badge.classList.add('bg-success');
                break;
            case 'danger':
                badge.classList.add('bg-danger');
                break;
            case 'warning':
                badge.classList.add('bg-warning', 'text-dark');
                break;
            case 'info':
            default:
                badge.classList.add('bg-info');
                break;
        }

        // Restart the flash animation on every update, even if the variant/text
        // are unchanged, so the badge keeps drawing the eye each time it fires.
        badge.classList.remove('page-header-status--flash');
        void badge.offsetWidth;
        badge.classList.add('page-header-status--flash');

        if (badge.dataset.timeoutId) {
            window.clearTimeout(Number(badge.dataset.timeoutId));
            delete badge.dataset.timeoutId;
        }

        if (persistent) {
            badge.dataset.persistent = 'true';
            return;
        }

        delete badge.dataset.persistent;
        const timeoutId = window.setTimeout(() => {
            hideSimulationStatus();
        }, 5000);
        badge.dataset.timeoutId = timeoutId;
    }

    function setProjectWorkspaceDirty(isDirty) {
        if (!isProjectWorkspace) {
            return;
        }

        projectWorkspaceDirty = !!isDirty;
        if (projectWorkspaceDirty) {
            showSimulationStatus(__('Unsaved changes. Click Save table to persist them.'), 'warning', { persistent: true });
            return;
        }

        const badge = document.getElementById('simulationStatus');
        if (badge && badge.dataset.persistent === 'true') {
            hideSimulationStatus();
        }
    }

    window.CraftBPProjectWorkspace = Object.assign(window.CraftBPProjectWorkspace || {}, {
        hasUnsavedChanges: function () {
            return Boolean(isProjectWorkspace && projectWorkspaceDirty);
        },
    });

    function getActiveTabId() {
        const activeTab = document.querySelector('#bpTabs .nav-link.active');
        if (!activeTab) {
            return 'materials';
        }
        const target = activeTab.getAttribute('data-bs-target');
        return target ? target.replace('#tab-', '') : 'materials';
    }

    function mapLikeToMap(source) {
        if (!source) {
            return new Map();
        }
        if (source instanceof Map) {
            return source;
        }
        return new Map(source.entries ? source.entries() : Object.entries(source));
    }

    function gatherProductionItems() {
        if (!window.SimulationAPI || typeof window.SimulationAPI.getState !== 'function') {
            return [];
        }

        if (typeof window.SimulationAPI.refreshFromDom === 'function') {
            window.SimulationAPI.refreshFromDom();
        }

        const state = window.SimulationAPI.getState();
        if (!state) {
            return [];
        }

        const materials = mapLikeToMap(state.materials);
        const switches = mapLikeToMap(state.switches);
        const tree = mapLikeToMap(state.tree);
        const items = [];

        materials.forEach((material, typeId) => {
            const numericId = Number(typeId);
            if (!Number.isFinite(numericId)) {
                return;
            }
            const switchData = switches.get(numericId);
            const treeEntry = tree.get(numericId);
            const defaultMode = treeEntry && treeEntry.craftable ? 'prod' : 'buy';
            const mode = switchData ? switchData.state : defaultMode;
            const quantity = material ? Math.ceil(material.quantity || 0) : 0;

            items.push({
                type_id: numericId,
                mode: mode || 'prod',
                quantity: quantity,
            });
        });

        return items;
    }

    function gatherBlueprintEfficiencies() {
        const efficiencies = [];
        document.querySelectorAll('#tab-config tr[data-blueprint-type-id]').forEach((row) => {
            const typeId = Number(row.getAttribute('data-blueprint-type-id'));
            if (!Number.isFinite(typeId)) {
                return;
            }
            const meInput = row.querySelector('input[name^="me_"]');
            const teInput = row.querySelector('input[name^="te_"]');
            efficiencies.push({
                blueprint_type_id: typeId,
                material_efficiency: meInput ? Number(meInput.value) || 0 : 0,
                time_efficiency: teInput ? Number(teInput.value) || 0 : 0,
            });
        });
        return efficiencies;
    }

    function gatherCustomPrices() {
        const pricesByKey = new Map();

        const addPrice = (typeId, value, isSale) => {
            const numericTypeId = Number(typeId) || 0;
            const numericValue = Number(value) || 0;
            if (!(numericTypeId > 0) || !(numericValue > 0)) {
                return;
            }
            pricesByKey.set(`${numericTypeId}:${isSale ? 'sale' : 'real'}`, {
                item_type_id: numericTypeId,
                unit_price: numericValue,
                is_sale_price: !!isSale,
            });
        };

        if (window.SimulationAPI && typeof window.SimulationAPI.getState === 'function') {
            const state = window.SimulationAPI.getState() || {};
            const priceMap = mapLikeToMap(state.prices);
            priceMap.forEach((record, typeId) => {
                if (!record || typeof record !== 'object') {
                    return;
                }
                addPrice(typeId, record.real, false);
                addPrice(typeId, record.sale, true);
            });
        }

        const handleInput = (input, isSale) => {
            const typeId = Number(input.getAttribute('data-type-id'));
            if (!Number.isFinite(typeId)) {
                return;
            }
            const value = Number(input.value);
            const userModified = input.dataset.userModified === 'true';
            if (!userModified && !isSale) {
                return;
            }
            if (!Number.isFinite(value) || value <= 0) {
                return;
            }
            addPrice(typeId, value, isSale);
        };

        document.querySelectorAll('input.real-price[data-type-id]').forEach((input) => handleInput(input, false));
        document.querySelectorAll('input.sale-price-unit[data-type-id]').forEach((input) => handleInput(input, true));

        return Array.from(pricesByKey.values());
    }

    function refreshSaveSummary() {
        const runsInput = document.getElementById('runsInput');
        const runsValue = runsInput ? Number(runsInput.value) || 1 : 1;
        const runsSummary = document.getElementById('summaryRuns');
        if (runsSummary) {
            runsSummary.textContent = runsValue.toLocaleString(window.getIndyHubLocale());
        }

        const items = gatherProductionItems();
        const prodItems = items.filter((item) => item.mode === 'prod').length;
        const buyItems = items.filter((item) => item.mode === 'buy').length;
        const prodSummary = document.getElementById('summaryProdItems');
        const buySummary = document.getElementById('summaryBuyItems');
        if (prodSummary) {
            prodSummary.textContent = prodItems.toLocaleString(window.getIndyHubLocale());
        }
        if (buySummary) {
            buySummary.textContent = buyItems.toLocaleString(window.getIndyHubLocale());
        }

        const profitSummary = document.getElementById('summaryProfit');
        const profitSource = document.getElementById('financialSummaryProfit');
        if (profitSummary && profitSource) {
            profitSummary.textContent = profitSource.textContent || '0';
        }
    }

    async function persistProjectWorkspace(options = {}) {
        const { closeModal = false, showSuccessStatus = false, showErrorStatus = true } = options;

        if (!blueprintData.save_url) {
            if (showErrorStatus) {
                showSimulationStatus(__('Saving is not configured for this blueprint.'), 'warning');
            }
            return false;
        }

        const { payload, normalizedState, signature } = collectProjectWorkspacePayload();
        if (isProjectWorkspace && !isTemporaryProjectWorkspace && signature === lastSavedProjectStateSignature && !pendingRecipeRefresh) {
            setProjectWorkspaceDirty(false);
            return true;
        }

        const response = await fetch(blueprintData.save_url, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCsrfToken() || '',
                'X-Requested-With': 'XMLHttpRequest',
            },
            body: JSON.stringify(payload),
        });

        if (!response.ok) {
            throw new Error(`Request failed with status ${response.status}`);
        }

        const data = await response.json();
        if (!data || !data.success) {
            throw new Error(data?.error || (isProjectWorkspace ? __('Unable to save table.') : __('Unable to save simulation.')));
        }
        if (pendingRecipeRefresh) {
            pendingRecipeRefresh = false;
            const savedUrl = new URL(window.location.href);
            savedUrl.searchParams.delete('refresh_sde');
            window.history.replaceState(window.history.state, '', savedUrl);
        }

        if (closeModal) {
            const saveModal = document.getElementById('saveSimulationModal');
            if (saveModal && typeof bootstrap !== 'undefined' && bootstrap?.Modal) {
                const modalInstance = bootstrap.Modal.getInstance(saveModal) || (bootstrap.Modal.getOrCreateInstance ? bootstrap.Modal.getOrCreateInstance(saveModal) : null);
                if (modalInstance) {
                    modalInstance.hide();
                }
            }
        }

        blueprintData.workspace_state = normalizedState;
        lastSavedProjectStateSignature = signature;
        setProjectWorkspaceDirty(false);
        if (data.project_name) {
            blueprintData.name = data.project_name;
        }

        if (showSuccessStatus) {
            showSimulationStatus(isProjectWorkspace ? __('Table saved successfully.') : __('Simulation saved successfully.'), 'success');
        }

        if (isTemporaryProjectWorkspace && data.redirect_url) {
            window.location.href = data.redirect_url;
            return true;
        }

        cachedSimulations = null;
        return true;
    }

    async function saveSimulation(event) {
        if (event) {
            event.preventDefault();
        }

        const saveButton = document.getElementById('confirmSaveSimulation');
        if (saveButton) {
            saveButton.disabled = true;
        }

        try {
            await persistProjectWorkspace({ closeModal: true, showSuccessStatus: true });
        } catch (error) {
            console.error('[CraftBP] Failed to save simulation', error);
            showSimulationStatus(isProjectWorkspace ? __('Failed to save table.') : __('Failed to save simulation.'), 'danger');
        } finally {
            if (saveButton) {
                saveButton.disabled = false;
            }
        }
    }

    async function saveProjectWorkspaceFromHeader(event) {
        if (event) {
            event.preventDefault();
        }

        const saveButton = document.getElementById('saveSimulationBtn');
        if (saveButton) {
            saveButton.disabled = true;
        }

        try {
            await persistProjectWorkspace({ showSuccessStatus: true });
        } catch (error) {
            console.error('[CraftBP] Failed to save project workspace', error);
            showSimulationStatus(__('Failed to save table.'), 'danger');
        } finally {
            if (saveButton) {
                saveButton.disabled = false;
            }
        }
    }

    async function fetchSimulationsList() {
        if (cachedSimulations) {
            return cachedSimulations;
        }
        if (isFetchingSimulations) {
            return [];
        }
        if (!blueprintData.load_url) {
            return [];
        }

        try {
            isFetchingSimulations = true;
            const url = new URL(blueprintData.load_url, window.location.origin);
            url.searchParams.set('api', '1');

            const response = await fetch(url.toString(), {
                headers: {
                    'X-Requested-With': 'XMLHttpRequest',
                },
            });
            if (!response.ok) {
                throw new Error(`Request failed with status ${response.status}`);
            }
            const data = await response.json();
            if (!data || !data.success) {
                throw new Error('Invalid simulations payload');
            }
            const currentBlueprintId = Number(blueprintData.bp_type_id || blueprintData.type_id);
            cachedSimulations = data.simulations.filter((sim) => Number(sim.blueprint_type_id) === currentBlueprintId);
            return cachedSimulations;
        } catch (error) {
            console.error('[CraftBP] Failed to load simulation list', error);
            showSimulationStatus(__('Unable to load saved simulations.'), 'danger');
            return [];
        } finally {
            isFetchingSimulations = false;
        }
    }

    function renderSimulationsList(simulations) {
        const container = document.getElementById('simulationsList');
        if (!container) {
            return;
        }

        if (!simulations.length) {
            container.innerHTML = '<div class="text-muted text-center py-4">' + __('No saved simulations for this blueprint yet.') + '</div>';
            return;
        }

        const list = document.createElement('div');
        list.className = 'list-group';

        const formatRunsLabel = (count) => {
            const safeCount = Number(count) || 0;
            const suffix = n__('run', 'runs', safeCount);
            return `${safeCount} ${suffix}`;
        };

        simulations.forEach((simulation) => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'list-group-item list-group-item-action d-flex justify-content-between align-items-start';

            const title = simulation.simulation_name || simulation.display_name || `${__('Runs')} x${simulation.runs}`;
            const runsLabel = formatRunsLabel(simulation.runs);
            const subtitle = simulation.blueprint_name ? `${simulation.blueprint_name} · ${runsLabel}` : runsLabel;
            const profit = Number(simulation.estimated_profit || 0).toLocaleString(window.getIndyHubLocale());
            const updated = simulation.updated_at ? simulation.updated_at : '—';

            button.innerHTML = `
                <div class="me-3">
                    <div class="fw-semibold">${title}</div>
                    <div class="text-muted small">${subtitle}</div>
                </div>
                <div class="text-end">
                    <div class="badge bg-success-subtle text-success">+${profit} ISK</div>
                    <div class="text-muted small">${__('Updated')} ${updated}</div>
                </div>
            `;

            button.addEventListener('click', async () => {
                button.disabled = true;
                await loadSimulation(simulation);
                button.disabled = false;
            });

            list.appendChild(button);
        });

        container.innerHTML = '';
        container.appendChild(list);
    }

    function applySwitchState(typeId, mode) {
        const switchInput = document.querySelector(`input.mat-switch[data-type-id="${typeId}"]`);
        if (!switchInput) {
            return;
        }

        if (mode === 'useless') {
            switchInput.dataset.userState = 'useless';
            switchInput.dataset.fixedMode = 'useless';
            switchInput.checked = false;
            switchInput.disabled = true;
        } else {
            switchInput.dataset.userState = mode;
            switchInput.dataset.fixedMode = '';
            switchInput.disabled = false;
            switchInput.checked = mode !== 'buy';
        }
    }

    function applyBlueprintEfficiencies(efficiencies) {
        efficiencies.forEach((eff) => {
            const row = document.querySelector(`#tab-config tr[data-blueprint-type-id="${eff.blueprint_type_id}"]`);
            if (!row) {
                return;
            }
            const meInput = row.querySelector(`input[name="me_${eff.blueprint_type_id}"]`);
            const teInput = row.querySelector(`input[name="te_${eff.blueprint_type_id}"]`);
            if (meInput) {
                meInput.value = Number(eff.material_efficiency) || 0;
            }
            if (teInput) {
                teInput.value = Number(eff.time_efficiency) || 0;
            }
        });
    }

    function applyCustomPrices(customPrices) {
        customPrices.forEach((price) => {
            const selector = price.is_sale_price ? '.sale-price-unit' : '.real-price';
            const input = document.querySelector(`${selector}[data-type-id="${price.item_type_id}"]`);
            if (!input) {
                return;
            }
            input.value = Number(price.unit_price) || 0;
            if (window.CraftBP && typeof window.CraftBP.markPriceOverride === 'function') {
                window.CraftBP.markPriceOverride(input, true);
            } else {
                input.dataset.userModified = 'true';
                input.classList.add('is-manual');
            }

            if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
                const priceType = price.is_sale_price ? 'sale' : 'real';
                window.SimulationAPI.setPrice(price.item_type_id, priceType, Number(price.unit_price) || 0);
            }
        });
    }

    function applySimulationConfig(config, simulationMeta) {
        const runsInput = document.getElementById('runsInput');
        if (runsInput && Number.isFinite(Number(config.runs))) {
            runsInput.value = Number(config.runs);
        }

        if (Array.isArray(config.items)) {
            config.items.forEach((item) => applySwitchState(item.type_id, item.mode));
        }

        if (typeof window.refreshTreeSwitchHierarchy === 'function') {
            window.refreshTreeSwitchHierarchy();
        }

        if (Array.isArray(config.blueprint_efficiencies)) {
            applyBlueprintEfficiencies(config.blueprint_efficiencies);
            if (!window.craftBPFlags) {
                window.craftBPFlags = {};
            }
            window.craftBPFlags.hasPendingMETEChanges = false;
        }

        if (Array.isArray(config.custom_prices)) {
            applyCustomPrices(config.custom_prices);
        }

        const simulationNameInput = document.getElementById('simulationName');
        if (simulationNameInput) {
            simulationNameInput.value = config.simulation_name || simulationMeta.simulation_name || '';
        }

        if (window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
            window.SimulationAPI.refreshFromDom();
        }

        if (window.CraftBP && typeof window.CraftBP.refreshTabs === 'function') {
            window.CraftBP.refreshTabs({ forceNeeded: true });
        }

        if (typeof window.CraftBPTabs?.updateAllTabs === 'function') {
            window.CraftBPTabs.updateAllTabs();
        }

        if (typeof recalcFinancials === 'function') {
            recalcFinancials();
        }

        refreshSaveSummary();

        const statusLabel = simulationMeta.simulation_name || simulationMeta.display_name || 'Simulation';
        showSimulationStatus(`${__('Loaded')} ${statusLabel}`, 'info');
    }

    async function loadSimulation(simulation) {
        if (!simulation || !blueprintData.load_config_url) {
            return;
        }

        try {
            const url = new URL(blueprintData.load_config_url, window.location.origin);
            url.searchParams.set('blueprint_type_id', simulation.blueprint_type_id);
            url.searchParams.set('runs', simulation.runs);

            const response = await fetch(url.toString(), {
                headers: {
                    'X-Requested-With': 'XMLHttpRequest',
                },
            });

            if (!response.ok) {
                throw new Error(`Request failed with status ${response.status}`);
            }

            const config = await response.json();
            if (config && !config.error) {
                const loadModal = document.getElementById('loadSimulationModal');
                if (loadModal && typeof bootstrap !== 'undefined' && bootstrap?.Modal) {
                    const modalInstance = bootstrap.Modal.getInstance(loadModal) || (bootstrap.Modal.getOrCreateInstance ? bootstrap.Modal.getOrCreateInstance(loadModal) : null);
                    if (modalInstance) {
                        modalInstance.hide();
                    }
                }
                applySimulationConfig(config, simulation);
            } else {
                throw new Error(config?.error || 'Invalid simulation config');
            }
        } catch (error) {
            console.error('[CraftBP] Failed to load simulation config', error);
            showSimulationStatus(__('Failed to load simulation.'), 'danger');
        }
    }

    function attachEventHandlers() {
        const saveModal = document.getElementById('saveSimulationModal');
        if (saveModal) {
            saveModal.addEventListener('show.bs.modal', refreshSaveSummary);
        }

        const saveToolbarButton = document.getElementById('saveSimulationBtn');
        if (saveToolbarButton && isProjectWorkspace) {
            saveToolbarButton.addEventListener('click', saveProjectWorkspaceFromHeader);
        }

        const saveButton = document.getElementById('confirmSaveSimulation');
        if (saveButton) {
            saveButton.addEventListener('click', saveSimulation);
        }

        const tabRoots = [
            document.getElementById('craftMainTabs'),
            document.getElementById('bpTabs'),
        ].filter(Boolean);
        tabRoots.forEach((tabRoot) => {
            if (tabRoot.dataset.workspaceAutoSaveBound === 'true') {
                return;
            }
            // Keep craft workspaces in simulation/cache mode until the user
            // explicitly clicks Save table.
            tabRoot.dataset.workspaceAutoSaveBound = 'true';
        });

        const loadModal = document.getElementById('loadSimulationModal');
        if (loadModal && !isProjectWorkspace) {
            loadModal.addEventListener('show.bs.modal', async () => {
                const container = document.getElementById('simulationsList');
                if (container) {
                    container.innerHTML = '<div class="text-center py-4 text-muted"><i class="fas fa-spinner fa-spin fa-2x mb-3"></i><p class="mb-0">' + __('Loading saved simulations…') + '</p></div>';
                }
                const simulations = await fetchSimulationsList();
                renderSimulationsList(simulations);
            });
        }
    }

    document.addEventListener('CraftBP:status', (event) => {
        const detail = event.detail || {};
        if (detail.message) {
            showSimulationStatus(detail.message, detail.variant || 'info');
        }
    });

    document.addEventListener('CraftBP:sessionStateChanged', (event) => {
        if (!isProjectWorkspace || !projectWorkspaceStateInitialized) {
            return;
        }
        const sessionState = normalizeWorkspaceStateForSession(event.detail?.state || {});
        const signature = buildWorkspaceSignature(sessionState);
        blueprintData.workspace_state = sessionState;

        // Suppress startup/system-driven diffs until the user actually edits.
        if (!projectWorkspaceUserInteracted) {
            lastSavedProjectStateSignature = signature;
            setProjectWorkspaceDirty(false);
            return;
        }

        setProjectWorkspaceDirty(signature !== lastSavedProjectStateSignature);
    });

    document.addEventListener('DOMContentLoaded', () => {
        if (window.CraftBPTabs && typeof window.CraftBPTabs.init === 'function') {
            window.CraftBPTabs.init();
        }
        const simulationNameInput = document.getElementById('simulationName');
        if (simulationNameInput) {
            simulationNameInput.value = (blueprintData.workspace_state && (blueprintData.workspace_state.simulationName || blueprintData.workspace_state.simulation_name))
                || blueprintData.name
                || '';
        }
        attachEventHandlers();

        const markUserInteraction = (event) => {
            if (!isProjectWorkspace || !event?.isTrusted) {
                return;
            }
            const target = event.target;
            if (!(target instanceof Element)) {
                return;
            }

            const withinWorkspace = target.closest('#craft-bp-workspace');
            if (!withinWorkspace) {
                return;
            }

            // Capture the original click on bulk controls before their handlers
            // dispatch synthetic changes or update the session state directly.
            const editableTarget = target.closest(
                '#runsInput, .mat-switch, .real-price, .sale-price-unit, .craft-final-output-quantity, '
                + '.bp-me-input, .bp-te-input, #presetMaxEfficiency, #presetOwnedEfficiency, #presetResetEfficiency, '
                + '#decisionBuyToleranceInput, #set-tree-buy, #set-tree-prod, #optimize-profit, '
                + '#financialRevenueMode, #financialRevenueTotalOverride, #resetManualPricesBtn, '
                + '.financial-extra-name, .financial-extra-type, .financial-extra-qty, .financial-extra-price, '
                + '#addFinancialExtraCostRowBtn, .financial-extra-remove, '
                + '#marketFeeSellerCharacter, #marketFeeBrokerPercent, #marketFeeSafetyTaxPercent, '
                + '#structureMotherSystemInput, #structureMotherSystemValidate, '
                + '.category-apply-btn, .financial-row-reset, '
                + '.craft-stock-max-btn, #stockMaxAllocationsBtn, #stockResetAllocationsBtn, '
                + '#stockLocationFilterSelect, #stockLocationFilterClearBtn, '
                + '.financial-output-group-override, .financial-output-group-override-reset, '
                + 'input[data-type-id], select[data-type-id], textarea[data-type-id]'
            );
            if (!editableTarget) {
                return;
            }

            projectWorkspaceUserInteracted = true;
        };

        document.addEventListener('input', markUserInteraction, true);
        document.addEventListener('change', markUserInteraction, true);
        document.addEventListener('click', markUserInteraction, true);

        if (isProjectWorkspace && blueprintData.workspace_state) {
            const normalizedState = normalizeWorkspaceStateForSession(blueprintData.workspace_state);
            // On a fresh project open (link navigation), always land on the
            // Plan tab regardless of the persisted active tab. Reloads and
            // back/forward traversals keep the saved tab so an in-progress
            // review is not interrupted.
            try {
                const navEntry = (typeof performance !== 'undefined'
                    && typeof performance.getEntriesByType === 'function')
                    ? performance.getEntriesByType('navigation')[0]
                    : null;
                const navType = navEntry ? String(navEntry.type || '') : '';
                if (navType !== 'reload' && navType !== 'back_forward') {
                    normalizedState.activeBlueprintTab = 'plan';
                }
            } catch (_e) {
                // Best-effort: leave the persisted tab untouched if the
                // navigation timing API is unavailable.
            }
            blueprintData.workspace_state = normalizedState;
            if (window.CraftBP && typeof window.CraftBP.applySessionState === 'function') {
                window.CraftBP.applySessionState(normalizedState);
            } else {
                applySimulationConfig(blueprintData.workspace_state, {
                    simulation_name: normalizedState.simulationName || blueprintData.name || __('Table'),
                    display_name: blueprintData.name || __('Table'),
                });
            }
            lastSavedProjectStateSignature = buildWorkspaceSignature(normalizedState);
            projectWorkspaceUserInteracted = false;
            setProjectWorkspaceDirty(false);
        }
        projectWorkspaceStateInitialized = true;
    });
})();
