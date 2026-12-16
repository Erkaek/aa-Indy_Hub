/**
 * Craft Blueprint JavaScript functionality
 * Handles financial calculations, price fetching, and UI interactions
 */

// Global configuration shared across the craft page helpers.
const CRAFT_BP = {
    fuzzworkUrl: null,
    productTypeId: null,
    adjustedPriceCache: new Map(),
    adjustedPriceRequests: new Map(),
    stockAllocationCommitQueue: new Map(),
    stockAllocationCommitScheduled: false,
    stockAllocationRefreshScheduled: false,
    stockAllocationRefreshPending: false,
    planTreeDirty: false,
};

const __ = (typeof window !== 'undefined' && typeof window.gettext === 'function')
    ? window.gettext.bind(window)
    : (message => message);

function craftBPIsDebugEnabled() {
    return (typeof window !== 'undefined' && window.INDY_HUB_DEBUG === true);
}

function craftBPDebugLog() {
    if (!craftBPIsDebugEnabled() || typeof console === 'undefined') {
        return;
    }

    if (typeof console.log === 'function') {
        console.log.apply(console, arguments);
        return;
    }

    if (typeof console.info === 'function') {
        console.info.apply(console, arguments);
    }
}

function updatePriceInputManualState(input, isManual) {
    if (!input) {
        return;
    }

    input.dataset.userModified = isManual ? 'true' : 'false';
    input.classList.toggle('is-manual', isManual);

    const cell = input.closest('td');
    if (cell) {
        cell.classList.toggle('has-manual', isManual);
    }

    const row = input.closest('tr');
    if (!row) {
        return;
    }

    const hasManualInput = Array.from(
        row.querySelectorAll('.real-price, .sale-price-unit')
    ).some((element) => element.dataset.userModified === 'true');

    row.classList.toggle('has-manual', hasManualInput);
    if (!hasManualInput) {
        row.querySelectorAll('td.has-manual').forEach((element) => {
            element.classList.remove('has-manual');
        });
    }
}

function escapeHtml(value) {
    if (value === null || value === undefined) {
        return '';
    }
    return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function cssCustomPropertyString(value) {
    // JSON.stringify escapes quotes/backslashes for CSS strings.
    // escapeHtml then keeps it safe inside a double-quoted HTML attribute.
    return escapeHtml(JSON.stringify(String(value ?? '')));
}

function setCraftTabLoading(tabName, isLoading, label = __('Loading')) {
    const normalizedTabName = String(tabName || '').trim();
    if (!normalizedTabName) {
        return;
    }

    const button = document.querySelector(`#craftMainTabs .nav-link[data-tab-name="${normalizedTabName}"]`);
    const pane = document.getElementById(`${normalizedTabName}-pane`);
    const normalizedLabel = String(label || __('Loading')).trim() || __('Loading');

    if (button) {
        button.classList.toggle('is-loading', Boolean(isLoading));
        button.setAttribute('aria-busy', Boolean(isLoading) ? 'true' : 'false');
        button.dataset.loadingLabel = normalizedLabel;

        let indicator = button.querySelector('.craft-main-tab-loading-indicator');
        if (!indicator) {
            indicator = document.createElement('span');
            indicator.className = 'craft-main-tab-loading-indicator';
            indicator.innerHTML = '<i class="fas fa-spinner fa-spin"></i><span>' + escapeHtml(normalizedLabel) + '</span>';
            button.appendChild(indicator);
        } else {
            const labelNode = indicator.querySelector('span');
            if (labelNode) {
                labelNode.textContent = normalizedLabel;
            }
        }
        indicator.hidden = !isLoading;
    }

    if (pane) {
        pane.classList.toggle('is-loading', Boolean(isLoading));
        pane.classList.toggle('craft-main-tab-pane', Boolean(isLoading));
        pane.setAttribute('aria-busy', Boolean(isLoading) ? 'true' : 'false');
        pane.dataset.loadingLabel = normalizedLabel;
    }
}

function runCraftTabRefresh(tabName, label, refreshFn) {
    setCraftTabLoading(tabName, true, label);
    return new Promise((resolve, reject) => {
        const execute = () => {
            try {
                Promise.resolve(refreshFn())
                    .then(resolve)
                    .catch(reject)
                    .finally(() => {
                        setCraftTabLoading(tabName, false, label);
                    });
            } catch (error) {
                setCraftTabLoading(tabName, false, label);
                reject(error);
            }
        };

        if (typeof window.requestAnimationFrame === 'function') {
            window.requestAnimationFrame(() => window.setTimeout(execute, 0));
            return;
        }

        window.setTimeout(execute, 0);
    });
}

function formatInteger(value) {
    const num = Number(value) || 0;
    return num.toLocaleString(window.getIndyHubLocale());
}

function mapLikeToMap(source) {
    if (!source) {
        return new Map();
    }
    if (source instanceof Map) {
        return source;
    }
    if (Array.isArray(source)) {
        return new Map(source);
    }
    if (typeof source.entries === 'function') {
        try {
            return new Map(source.entries());
        } catch (error) {
            // Fall back to Object.entries below
        }
    }
    return new Map(Object.entries(source));
}

function getBlueprintRecipeMap() {
    const recipeMap = window.BLUEPRINT_DATA?.recipe_map || window.BLUEPRINT_DATA?.recipeMap;
    if (!recipeMap || typeof recipeMap !== 'object') {
        return {};
    }
    return recipeMap;
}

function getRecipeEntryForType(typeId) {
    const numericTypeId = Number(typeId) || 0;
    if (!(numericTypeId > 0)) {
        return null;
    }

    const recipeMap = getBlueprintRecipeMap();
    const recipe = recipeMap[String(numericTypeId)] ?? recipeMap[numericTypeId] ?? null;
    return recipe && typeof recipe === 'object' ? recipe : null;
}

function getRecipeInputsPerCycle(recipe, preferMe0 = false) {
    if (!recipe || typeof recipe !== 'object') {
        return [];
    }

    const preferred = preferMe0
        ? (recipe.inputs_per_cycle_me0 ?? recipe.inputsPerCycleMe0)
        : (recipe.inputs_per_cycle ?? recipe.inputsPerCycle);
    const fallback = preferMe0
        ? (recipe.inputs_per_cycle ?? recipe.inputsPerCycle)
        : (recipe.inputs_per_cycle_me0 ?? recipe.inputsPerCycleMe0);
    const inputs = Array.isArray(preferred) ? preferred : (Array.isArray(fallback) ? fallback : []);
    return inputs;
}

function getCachedAdjustedPrice(typeId) {
    const numericTypeId = Number(typeId) || 0;
    if (!(numericTypeId > 0)) {
        return null;
    }
    return CRAFT_BP.adjustedPriceCache.get(numericTypeId) || null;
}

function getAdjustedPriceValue(typeId) {
    const priceRecord = getCachedAdjustedPrice(typeId);
    const adjustedPrice = Number(priceRecord?.adjusted_price ?? priceRecord?.adjustedPrice ?? 0);
    return adjustedPrice > 0 ? adjustedPrice : 0;
}

function computeRecipeEstimatedItemValue(typeId) {
    const recipe = getRecipeEntryForType(typeId);
    const inputs = getRecipeInputsPerCycle(recipe, true);
    if (!Array.isArray(inputs) || inputs.length === 0) {
        return { value: 0, hasAllAdjustedPrices: false, componentCount: 0, pricedComponentCount: 0 };
    }

    let totalValue = 0;
    let componentCount = 0;
    let pricedComponentCount = 0;
    inputs.forEach((input) => {
        const inputTypeId = Number(input?.type_id ?? input?.typeId ?? 0);
        const quantity = Number(input?.quantity ?? input?.qty ?? 0);
        if (!(inputTypeId > 0) || !(quantity > 0)) {
            return;
        }
        componentCount += 1;
        const adjustedPrice = getAdjustedPriceValue(inputTypeId);
        if (!(adjustedPrice > 0)) {
            return;
        }
        pricedComponentCount += 1;
        totalValue += adjustedPrice * quantity;
    });

    return {
        value: totalValue,
        hasAllAdjustedPrices: componentCount > 0 && pricedComponentCount === componentCount,
        componentCount,
        pricedComponentCount,
    };
}

function getStructureSummaryAdjustedPriceTypeIds() {
    if (!window.SimulationAPI || typeof window.SimulationAPI.getProductionCycles !== 'function') {
        return [];
    }

    const typeIds = new Set();
    const productionCycles = window.SimulationAPI.getProductionCycles() || [];
    productionCycles.forEach((entry) => {
        const typeId = Number(entry.typeId || entry.type_id || 0) || 0;
        if (!(typeId > 0)) {
            return;
        }
        const recipe = getRecipeEntryForType(typeId);
        getRecipeInputsPerCycle(recipe, true).forEach((input) => {
            const inputTypeId = Number(input?.type_id ?? input?.typeId ?? 0);
            if (inputTypeId > 0) {
                typeIds.add(inputTypeId);
            }
        });
    });
    return Array.from(typeIds.values());
}

function buildPriceRequestUrl(typeIds, options = {}) {
    const ids = Array.isArray(typeIds) ? typeIds : [];
    const numericIds = ids
        .map(id => String(id).trim())
        .filter(Boolean)
        .filter(id => /^\d+$/.test(id));
    const uniqueTypeIds = [...new Set(numericIds)];

    if (uniqueTypeIds.length === 0) {
        return null;
    }

    if (!CRAFT_BP.fuzzworkUrl) {
        const fallbackUrl = window.BLUEPRINT_DATA?.fuzzwork_price_url;
        if (fallbackUrl) {
            CRAFT_BP.fuzzworkUrl = fallbackUrl;
        }
    }

    const baseUrl = CRAFT_BP.fuzzworkUrl;
    if (!baseUrl) {
        return null;
    }

    const separator = baseUrl.includes('?') ? '&' : '?';
    const params = [`type_id=${uniqueTypeIds.join(',')}`];
    if (options.full === true) {
        params.push('full=1');
    }
    if (options.priceSource) {
        params.push(`price_source=${encodeURIComponent(String(options.priceSource))}`);
    }
    return `${baseUrl}${separator}${params.join('&')}`;
}

function ensureAdjustedPricesLoaded(typeIds) {
    const ids = Array.isArray(typeIds) ? typeIds : [];
    const missingIds = ids
        .map(id => Number(id) || 0)
        .filter(id => id > 0)
        .filter(id => !CRAFT_BP.adjustedPriceCache.has(id));

    if (missingIds.length === 0) {
        return Promise.resolve(false);
    }

    const requestKey = missingIds.slice().sort((a, b) => a - b).join(',');
    if (CRAFT_BP.adjustedPriceRequests.has(requestKey)) {
        return CRAFT_BP.adjustedPriceRequests.get(requestKey);
    }

    const requestUrl = buildPriceRequestUrl(missingIds, { full: true, priceSource: 'adjusted' });
    if (!requestUrl) {
        return Promise.resolve(false);
    }

    const requestPromise = fetch(requestUrl, { credentials: 'same-origin' })
        .then((resp) => {
            if (!resp.ok) {
                throw new Error(`Adjusted price request failed: ${resp.status}`);
            }
            return resp.json();
        })
        .then((data) => {
            let loadedAny = false;
            if (data && typeof data === 'object') {
                Object.entries(data).forEach(([typeIdStr, record]) => {
                    const typeId = Number(typeIdStr) || 0;
                    if (!(typeId > 0) || !record || typeof record !== 'object') {
                        return;
                    }
                    const adjustedPrice = Number(record.adjusted_price ?? record.adjustedPrice ?? 0);
                    const averagePrice = Number(record.average_price ?? record.averagePrice ?? 0);
                    CRAFT_BP.adjustedPriceCache.set(typeId, {
                        adjusted_price: adjustedPrice,
                        average_price: averagePrice,
                    });
                    loadedAny = loadedAny || adjustedPrice > 0 || averagePrice > 0;
                });
            }
            return loadedAny;
        })
        .catch((error) => {
            console.error('Error fetching adjusted prices', error);
            return false;
        })
        .finally(() => {
            CRAFT_BP.adjustedPriceRequests.delete(requestKey);
        });

    CRAFT_BP.adjustedPriceRequests.set(requestKey, requestPromise);
    return requestPromise;
}

function ensureStructureSummaryAdjustedPrices() {
    const typeIds = getStructureSummaryAdjustedPriceTypeIds();
    if (typeIds.length === 0) {
        return;
    }
    ensureAdjustedPricesLoaded(typeIds).then((loadedAny) => {
        if (loadedAny && typeof recalcFinancials === 'function') {
            recalcFinancials();
        }
    });
}

function getProductTypeIdValue() {
    const fromConfig = Number(CRAFT_BP.productTypeId);
    if (Number.isFinite(fromConfig) && fromConfig > 0) {
        return fromConfig;
    }
    const fromBlueprint = Number(window.BLUEPRINT_DATA?.product_type_id || window.BLUEPRINT_DATA?.productTypeId || 0);
    return Number.isFinite(fromBlueprint) ? fromBlueprint : 0;
}

function getFinalOutputEntries(payload = window.BLUEPRINT_DATA) {
    const source = payload || {};
    const sourceKind = String(source.source_kind || source.sourceKind || '').trim().toLowerCase();
    const rawOutputs = Array.isArray(source.final_outputs)
        ? source.final_outputs
        : (Array.isArray(source.finalOutputs) ? source.finalOutputs : []);
    const normalizedOutputs = rawOutputs
        .map((entry) => {
            const typeId = Number(entry?.type_id || entry?.typeId || 0) || 0;
            if (!(typeId > 0)) {
                return null;
            }
            return {
                type_id: typeId,
                type_name: entry?.type_name || entry?.typeName || '',
                quantity: Math.max(0, Math.ceil(Number(entry?.quantity || entry?.qty || 0))) || 0,
                produced_per_cycle: Math.max(0, Math.ceil(Number(entry?.produced_per_cycle || entry?.producedPerCycle || 0))) || 0,
                category_key: String(entry?.category_key || entry?.categoryKey || ''),
                category_label: String(entry?.category_label || entry?.categoryLabel || ''),
                detail_label: String(entry?.detail_label || entry?.detailLabel || ''),
                is_synthetic: Boolean(entry?.is_synthetic || entry?.isSynthetic),
            };
        })
        .filter(Boolean);

    const deriveEftFinalOutputsFromTree = () => {
        const rootTree = Array.isArray(source.materials_tree)
            ? source.materials_tree
            : (Array.isArray(source.materialsTree) ? source.materialsTree : []);
        if (rootTree.length === 0) {
            return [];
        }

        const derived = [];
        rootTree.forEach((fitNode) => {
            const fitLabel = String(fitNode?.type_name || fitNode?.typeName || '').trim();
            const children = Array.isArray(fitNode?.sub_materials)
                ? fitNode.sub_materials
                : (Array.isArray(fitNode?.subMaterials) ? fitNode.subMaterials : []);
            children.forEach((child) => {
                const typeId = Number(child?.type_id || child?.typeId || 0) || 0;
                if (!(typeId > 0)) {
                    return;
                }
                const quantity = Math.max(0, Math.ceil(Number(child?.quantity || child?.qty || 0))) || 0;
                if (!(quantity > 0)) {
                    return;
                }
                derived.push({
                    type_id: typeId,
                    type_name: String(child?.type_name || child?.typeName || ''),
                    quantity,
                    produced_per_cycle: Math.max(0, Math.ceil(Number(child?.produced_per_cycle || child?.producedPerCycle || 0))) || 0,
                    detail_label: fitLabel,
                    is_synthetic: false,
                });
            });
        });
        return derived;
    };

    if (sourceKind === 'eft') {
        const derivedFromTree = deriveEftFinalOutputsFromTree();
        if (derivedFromTree.length > 0) {
            return derivedFromTree;
        }
    }

    if (normalizedOutputs.length > 0) {
        return normalizedOutputs;
    }

    const productTypeId = Number(source.product_type_id || source.productTypeId || 0) || 0;
    if (!(productTypeId > 0)) {
        return [];
    }
    return [{
        type_id: productTypeId,
        type_name: source.name || '',
        quantity: Math.max(0, Math.ceil(Number(source.final_product_qty || source.finalProductQty || 0))) || 0,
        produced_per_cycle: Math.max(0, Math.ceil(Number(source.product_output_per_cycle || source.productOutputPerCycle || 0))) || 0,
    }];
}

function getFinalOutputTypeIds(payload = window.BLUEPRINT_DATA) {
    return new Set(
        getFinalOutputEntries(payload)
            .map((entry) => Number(entry?.type_id || entry?.typeId || 0) || 0)
            .filter((typeId) => typeId > 0)
    );
}

function getFinalOutputRows() {
    return Array.from(document.querySelectorAll('#financialItemsBody tr[data-final-output="true"]'));
}

function getSimulationPriceRecord(typeId) {
    const prices = getSimulationPricesMap();
    const numericTypeId = Number(typeId) || 0;
    return prices.get(numericTypeId) || prices.get(String(numericTypeId)) || {};
}

function getFuzzworkPriceFromResponse(prices, typeId) {
    const numericTypeId = Number(typeId) || 0;
    if (!prices || typeof prices !== 'object' || !(numericTypeId > 0)) {
        return { found: false, price: 0 };
    }
    const raw = prices[numericTypeId] ?? prices[String(numericTypeId)];
    if (raw === undefined || raw === null) {
        return { found: false, price: 0 };
    }
    const price = parseFloat(raw) || 0;
    return { found: true, price };
}

function applyFuzzworkPriceInputState(input, price) {
    if (!input) {
        return;
    }
    const numericPrice = Number(price) || 0;
    input.value = numericPrice.toFixed(2);
    if (numericPrice <= 0) {
        input.classList.add('bg-warning', 'border-warning');
        input.setAttribute('title', __('Price not available (Fuzzwork)'));
    } else {
        input.classList.remove('bg-warning', 'border-warning');
        input.removeAttribute('title');
    }
}

function applyFetchedPriceStateToRow(row, priceRecord = {}) {
    if (!row || row.getAttribute('data-final-output') !== 'true') {
        return;
    }
    const typeId = Number(row.getAttribute('data-type-id') || 0) || 0;
    if (!(typeId > 0)) {
        return;
    }

    const resolvedPriceRecord = priceRecord && typeof priceRecord === 'object' ? priceRecord : {};
    const fuzzworkInput = row.querySelector('.fuzzwork-price');
    const saleInput = row.querySelector('.sale-price-unit');
    const fuzzworkPrice = Number(resolvedPriceRecord.fuzzwork || 0);
    const salePrice = Number(resolvedPriceRecord.sale || 0);

    applyFuzzworkPriceInputState(fuzzworkInput, fuzzworkPrice);
    if (!saleInput) {
        return;
    }

    if (salePrice > 0) {
        saleInput.value = salePrice.toFixed(2);
        updatePriceInputManualState(saleInput, true);
        return;
    }

    if (saleInput.dataset.userModified !== 'true') {
        saleInput.value = '0.00';
        updatePriceInputManualState(saleInput, false);
    }
}

function ensureFinalOutputRowPrice(row, priceRecord = {}) {
    if (!row || row.getAttribute('data-final-output') !== 'true') {
        return Promise.resolve(false);
    }

    const typeId = Number(row.getAttribute('data-type-id') || 0) || 0;
    if (!(typeId > 0)) {
        return Promise.resolve(false);
    }

    const resolvedPriceRecord = priceRecord && typeof priceRecord === 'object' ? priceRecord : {};
    const currentFuzzworkPrice = Number(resolvedPriceRecord.fuzzwork || 0);
    if (currentFuzzworkPrice > 0) {
        applyFetchedPriceStateToRow(row, resolvedPriceRecord);
        return Promise.resolve(true);
    }

    return fetchAllPrices([typeId]).then((prices) => {
        const resolved = getFuzzworkPriceFromResponse(prices, typeId);
        if (resolved.found && resolved.price > 0) {
            if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
                window.SimulationAPI.setPrice(typeId, 'fuzzwork', resolved.price);
            }
            applyFetchedPriceStateToRow(row, {
                ...resolvedPriceRecord,
                fuzzwork: resolved.price,
                sale: Number(resolvedPriceRecord.sale || 0),
            });
            return true;
        }

        applyFetchedPriceStateToRow(row, resolvedPriceRecord);
        return false;
    }).catch(() => {
        applyFetchedPriceStateToRow(row, resolvedPriceRecord);
        return false;
    });
}

function syncFinalOutputRowPriceState(row) {
    if (!row || row.getAttribute('data-final-output') !== 'true') {
        return;
    }
    const typeId = Number(row.getAttribute('data-type-id') || 0) || 0;
    if (!(typeId > 0)) {
        return;
    }
    const priceRecord = getSimulationPriceRecord(typeId);
    applyFetchedPriceStateToRow(row, priceRecord);
}

window.syncFinalOutputRowPriceState = syncFinalOutputRowPriceState;

function buildFinalOutputRowMarkup(output, isFirstRow) {
    const typeId = Number(output?.type_id || output?.typeId || 0) || 0;
    const typeName = output?.type_name || output?.typeName || __('Final product');
    const quantity = Math.max(0, Math.ceil(Number(output?.quantity || output?.qty || 0))) || 0;
    const detailLabel = String(output?.detail_label || output?.detailLabel || output?.category_label || output?.categoryLabel || '').trim();
    const outputGroupId = String(output?._financialGroupId || '').trim();
    const isOutputParent = Boolean(output?._financialGroupParent);
    const isOutputChild = Boolean(output?._financialGroupChild);
    const revenueBadgeLabel = isOutputChild ? __('Fit item') : __('Revenue target');
    const rowClasses = [
        'table-success',
        'fw-semibold',
        isOutputParent ? 'financial-output-parent' : '',
        isOutputChild ? 'financial-output-child' : '',
    ].filter(Boolean).join(' ');

    return `
        <tr${isFirstRow ? ' id="finalProductRow"' : ''} class="${rowClasses}" data-type-id="${typeId}" data-final-output="true" data-row-kind="revenue" data-output-group="${escapeHtml(outputGroupId)}">
            <td data-manual-label="${escapeHtml(__('Manual'))}" data-fuzzwork-label="${escapeHtml(__('Fuzzwork'))}" data-missing-label="${escapeHtml(__('Missing'))}" data-buy-label="${escapeHtml(__('Buy input'))}" data-revenue-label="${escapeHtml(__('Revenue target'))}">
                <div class="d-flex align-items-center gap-2 craft-planner-item-flex">
                    <img src="https://images.evetech.net/types/${typeId}/icon?size=32" alt="${escapeHtml(typeName)}" loading="lazy" decoding="async" fetchpriority="low" class="rounded eve-type-icon eve-type-icon--28" onerror="this.style.display='none';">
                    <span class="craft-planner-item-name-wrap">
                        <span class="d-flex flex-wrap align-items-center gap-2">
                            <span class="text-xs fw-bold craft-planner-item-name">${escapeHtml(typeName)}</span>
                            <span class="badge bg-success-subtle text-success-emphasis financial-row-kind">${escapeHtml(revenueBadgeLabel)}</span>
                        </span>
                        ${detailLabel ? `<span class="d-block small text-muted">${escapeHtml(detailLabel)}</span>` : ''}
                    </span>
                    <button type="button" class="btn btn-link btn-sm text-body-tertiary financial-row-reset" data-type-id="${typeId}" title="${escapeHtml(__('Reset this override'))}">
                        <i class="fas fa-rotate-left"></i>
                    </button>
                </div>
            </td>
            <td class="text-end text-xs" data-qty="${quantity}">
                <span class="badge bg-success text-white">${formatInteger(quantity)}</span>
            </td>
            <td class="text-end">
                <input type="number" min="0" step="0.01" class="form-control form-control-sm fuzzwork-price text-end bg-light text-xs" data-type-id="${typeId}" value="0" readonly>
            </td>
            <td class="text-end">
                <input type="number" min="0" step="0.01" class="form-control form-control-sm sale-price-unit text-end text-xs" data-type-id="${typeId}" value="0">
            </td>
            <td class="text-end text-xs total-revenue fw-semibold">0</td>
            <td class="text-end text-xs item-margin"><span class="badge bg-secondary-subtle text-secondary-emphasis financial-source-badge source-missing">${escapeHtml(__('Missing'))}</span></td>
        </tr>
    `;
}

function prepareFinancialOutputDisplayEntries(outputs) {
    const normalizedOutputs = Array.isArray(outputs) ? outputs : [];
    const result = [];
    let currentGroupLabel = '';
    let currentGroupId = '';
    let groupIndex = 0;

    normalizedOutputs.forEach((entry, index) => {
        const detailLabel = String(entry?.detail_label || entry?.detailLabel || entry?.category_label || entry?.categoryLabel || '').trim();
        const hasGroup = detailLabel.length > 0;
        if (hasGroup && detailLabel !== currentGroupLabel) {
            groupIndex += 1;
            currentGroupLabel = detailLabel;
            currentGroupId = `output-group-${groupIndex}`;
        }
        if (!hasGroup) {
            currentGroupLabel = '';
            currentGroupId = `output-group-standalone-${index}`;
        }

        const isFirstInGroup = !hasGroup || index === 0 || detailLabel !== String(normalizedOutputs[index - 1]?.detail_label || normalizedOutputs[index - 1]?.detailLabel || normalizedOutputs[index - 1]?.category_label || normalizedOutputs[index - 1]?.categoryLabel || '').trim();
        result.push({
            ...entry,
            _financialGroupId: currentGroupId,
            _financialGroupLabel: hasGroup ? detailLabel : __('Workspace outputs'),
            _financialGroupParent: hasGroup && isFirstInGroup,
            _financialGroupChild: hasGroup && !isFirstInGroup,
        });
    });

    return result;
}

function buildFinancialOutputGroupRow(groupId, groupLabel) {
    const safeGroupId = String(groupId || '').trim();
    const safeLabel = String(groupLabel || '').trim() || __('Workspace outputs');
    const collapsed = typeof window.isFinancialGroupCollapsed === 'function'
        ? window.isFinancialGroupCollapsed('output', safeGroupId)
        : false;
    const groupOverride = getOutputGroupRevenueOverride(safeGroupId);
    return `
        <tr class="craft-financial-output-group-row" data-output-group-row="true" data-output-group-key="${escapeHtml(safeGroupId)}" data-group-kind="output" data-collapsed="${collapsed ? 'true' : 'false'}" data-export-skip="true">
            <td colspan="6">
                <div class="d-flex align-items-center justify-content-between gap-3">
                    <span class="d-inline-flex align-items-center gap-2">
                        <span class="financial-group-toggle" aria-hidden="true"><i class="fas fa-chevron-down"></i></span>
                        <span class="badge bg-success-subtle text-success-emphasis">${escapeHtml(safeLabel)}</span>
                    </span>
                    <span class="d-flex flex-wrap align-items-center justify-content-end gap-2 financial-output-group-override-wrap">
                        <span class="input-group input-group-sm w-auto">
                            <span class="input-group-text">${escapeHtml(__('Fit total'))}</span>
                            <input type="number" min="0" step="0.01" class="form-control form-control-sm text-end financial-output-group-override" data-output-group-key="${escapeHtml(safeGroupId)}" value="${groupOverride > 0 ? groupOverride.toFixed(2) : '0'}">
                            <span class="input-group-text">ISK</span>
                            <button type="button" class="btn btn-outline-secondary financial-output-group-override-reset" data-output-group-key="${escapeHtml(safeGroupId)}" title="${escapeHtml(__('Reset fit total override'))}">
                                <i class="fas fa-rotate-left"></i>
                            </button>
                        </span>
                        <span class="small text-muted financial-output-group-count">0 ${escapeHtml(__('lines'))}</span>
                    </span>
                </div>
            </td>
        </tr>
    `;
}

function syncFinancialOutputGroupRows() {
    const tableBody = document.getElementById('financialItemsBody');
    if (!tableBody) {
        return;
    }

    tableBody.querySelectorAll('tr[data-output-group-row="true"]').forEach((row) => row.remove());

    const outputRows = getFinalOutputRows();
    let previousGroupId = '';
    outputRows.forEach((row, index) => {
        const groupId = String(row.dataset.outputGroup || '').trim() || `output-group-default-${index}`;
        if (groupId === previousGroupId) {
            return;
        }
        const detailLabel = String(row.querySelector('.craft-planner-item-name-wrap .small')?.textContent || '').trim() || __('Workspace outputs');
        const template = document.createElement('template');
        template.innerHTML = buildFinancialOutputGroupRow(groupId, detailLabel).trim();
        const groupRow = template.content.firstElementChild;
        if (groupRow) {
            tableBody.insertBefore(groupRow, row);
            previousGroupId = groupId;
        }
    });

    updateFinancialOutputGroupRowsVisibility(tableBody);
    applyOutputGroupRevenueOverrideInputs();
    if (typeof window.applyFinancialGroupCollapseVisibility === 'function') {
        window.applyFinancialGroupCollapseVisibility(tableBody);
    }
}

function updateFinancialOutputGroupRowsVisibility(tableBody = document.getElementById('financialItemsBody')) {
    if (!tableBody) {
        return;
    }

    let currentGroupRow = null;
    let currentVisibleCount = 0;
    let currentTotalCount = 0;
    const flushGroup = () => {
        if (!currentGroupRow) {
            return;
        }
        const countLabel = currentGroupRow.querySelector('.financial-output-group-count');
        if (countLabel) {
            if (currentTotalCount <= 0) {
                countLabel.textContent = __('No visible lines');
            } else if (currentVisibleCount === currentTotalCount) {
                countLabel.textContent = `${formatInteger(currentVisibleCount)} ${currentVisibleCount === 1 ? __('line') : __('lines')}`;
            } else {
                countLabel.textContent = `${formatInteger(currentVisibleCount)}/${formatInteger(currentTotalCount)} ${currentTotalCount === 1 ? __('line') : __('lines')}`;
            }
        }
        currentGroupRow.hidden = currentTotalCount === 0;
        currentGroupRow = null;
        currentVisibleCount = 0;
        currentTotalCount = 0;
    };

    Array.from(tableBody.children).forEach((row) => {
        if (row.dataset.outputGroupRow === 'true') {
            flushGroup();
            currentGroupRow = row;
            return;
        }
        if (!currentGroupRow) {
            return;
        }
        if (
            row.matches('tr[data-type-id][data-final-output="true"]')
            && !row.hidden
        ) {
            currentTotalCount += 1;
            if (!row.classList.contains('financial-group-collapsed-hidden')) {
                currentVisibleCount += 1;
            }
            return;
        }
        if (row.matches('tr[data-type-id]') && row.getAttribute('data-final-output') !== 'true') {
            flushGroup();
        }
    });

    flushGroup();
    if (typeof window.updateFinancialGroupSectionSummaries === 'function') {
        window.updateFinancialGroupSectionSummaries(tableBody);
    }
}

window.syncFinancialOutputGroupRows = syncFinancialOutputGroupRows;
window.updateFinancialOutputGroupRowsVisibility = updateFinancialOutputGroupRowsVisibility;

function computeFinalOutputRevenue(api) {
    let revenueTotal = 0;
    getFinalOutputRows().forEach((row) => {
        const typeId = Number(row.getAttribute('data-type-id') || 0) || 0;
        const finalQtyEl = row.querySelector('[data-qty]');
        const rawFinalQty = finalQtyEl ? (finalQtyEl.getAttribute('data-qty') || finalQtyEl.dataset?.qty) : null;
        const finalQty = Math.max(0, Math.ceil(Number(rawFinalQty))) || 0;
        if (!(typeId > 0) || !(finalQty > 0)) {
            return;
        }
        const unit = api.getPrice(typeId, 'sale');
        const unitPrice = unit && typeof unit.value === 'number' ? unit.value : 0;
        if (unitPrice > 0) {
            revenueTotal += unitPrice * finalQty;
        }
    });
    return revenueTotal;
}

function getSimulationPricesMap() {
    if (!window.SimulationAPI || typeof window.SimulationAPI.getState !== 'function') {
        return new Map();
    }
    const state = window.SimulationAPI.getState();
    if (!state || !state.prices) {
        return new Map();
    }
    return mapLikeToMap(state.prices);
}

function attachPriceInputListener(input) {
    if (!input || input.dataset.priceListenerAttached === 'true') {
        return;
    }

    if (document.body && document.body.dataset.financialPriceDelegationAttached === 'true') {
        input.dataset.priceListenerAttached = 'true';
        return;
    }

    input.addEventListener('input', () => {
        handleFinancialPriceInputChange(input);
    });

    input.dataset.priceListenerAttached = 'true';
}

function handleFinancialPriceInputChange(input) {
    if (!input) {
        return;
    }

    updatePriceInputManualState(input, true);

    if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
        const typeId = input.getAttribute('data-type-id');
        if (typeId) {
            const priceType = input.classList.contains('sale-price-unit') ? 'sale' : 'real';
            window.SimulationAPI.setPrice(typeId, priceType, parseFloat(input.value) || 0);
        }
    }

    if (typeof recalcFinancials === 'function') {
        recalcFinancials();
    }

    persistCraftPageSessionState();
}

function initializeDelegatedFinancialPriceInputs() {
    if (!document.body || document.body.dataset.financialPriceDelegationAttached === 'true') {
        return;
    }

    document.addEventListener('input', (event) => {
        const target = event.target;
        if (!target || !(target.classList?.contains('real-price') || target.classList?.contains('sale-price-unit'))) {
            return;
        }
        handleFinancialPriceInputChange(target);
    }, true);

    document.body.dataset.financialPriceDelegationAttached = 'true';
}

function refreshTabsAfterStateChange(options = {}) {
    const tasks = [];
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.calculationRevision = (window.craftBPFlags.calculationRevision || 0) + 1;
    updateSelectedStructureCalculationWarning();

    if (getActiveCraftMainTabName() === 'run_optimized') {
        // Decision edits need current analysis, not every hidden table. Existing
        // tab handlers rebuild those views from SimulationAPI when opened.
        window.SimulationAPI?.markTabsDirty?.(['materials', 'tree', 'financial', 'needed', 'cycles']);
        CRAFT_BP.planTreeDirty = true;
        return Promise.resolve(renderDecisionStrategyPanel({ ensurePrices: false, force: true }))
            .finally(() => persistCraftPageSessionState());
    }

    if (isPlanPaneHydrated()) {
        refreshPlanTreeAfterStructureAssignment();
        CRAFT_BP.planTreeDirty = false;
    }

    if (typeof updateMaterialsTabFromState === 'function') {
        tasks.push(Promise.resolve(updateMaterialsTabFromState()));
    }
    if (typeof updateFinancialTabFromState === 'function') {
        tasks.push(Promise.resolve(updateFinancialTabFromState()));
    }
    if (typeof updateNeededTabFromState === 'function') {
        tasks.push(Promise.resolve(updateNeededTabFromState(Boolean(options.forceNeeded))));
    }
    if (typeof updateStockManagementTabFromState === 'function') {
        tasks.push(Promise.resolve(updateStockManagementTabFromState(Boolean(options.forceNeeded))));
    }
    if (typeof updateBuildTabFromState === 'function') {
        tasks.push(Promise.resolve(updateBuildTabFromState()));
    }
    if (typeof renderStructurePlanner === 'function') {
        tasks.push(Promise.resolve(renderStructurePlanner()));
    }
    if (typeof renderDecisionStrategyPanel === 'function') {
        tasks.push(Promise.resolve(renderDecisionStrategyPanel({ ensurePrices: false })));
    }
    if (typeof updateTreeModeBadges === 'function') {
        tasks.push(Promise.resolve(updateTreeModeBadges()));
    }
    if (typeof window.validateBlueprintRuns === 'function') {
        tasks.push(Promise.resolve(window.validateBlueprintRuns()));
    }

    return Promise.allSettled(tasks).finally(() => {
        persistCraftPageSessionState();
    });
}

function updatePendingWorkspaceRefreshNotice() {
    const notice = document.getElementById('craftPendingRefreshNotice');
    updateFinalOutputQuantityButtonState();
    if (!notice) {
        return;
    }

    const hasPendingRefresh = Boolean(
        window.craftBPFlags?.hasPendingWorkspaceRefresh || window.craftBPFlags?.hasPendingMETEChanges
    );
    const wasHidden = notice.classList.contains('d-none');
    notice.classList.toggle('d-none', !hasPendingRefresh);

    // Flash once when the banner transitions from hidden to visible so it
    // catches the eye without blinking continuously while it stays up.
    if (hasPendingRefresh && wasHidden) {
        notice.classList.remove('craft-pending-refresh-banner--flash');
        void notice.offsetWidth;
        notice.classList.add('craft-pending-refresh-banner--flash');
    }
}

function markPendingWorkspaceRefresh(options = {}) {
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.hasPendingWorkspaceRefresh = true;
    window.craftBPFlags.hasPendingMETEChanges = true;

    const sourceTabName = String(options.sourceTabName || '').trim();
    if (sourceTabName) {
        window.craftBPFlags.pendingWorkspaceSourceTab = sourceTabName;
    }

    updatePendingWorkspaceRefreshNotice();
}

function clearPendingWorkspaceRefresh(options = {}) {
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.hasPendingWorkspaceRefresh = false;
    window.craftBPFlags.hasPendingMETEChanges = false;
    delete window.craftBPFlags.pendingWorkspaceSourceTab;
    delete window.craftBPFlags.pendingWorkspaceTargetTab;
    delete window.craftBPFlags.switchingToTab;

    updatePendingWorkspaceRefreshNotice();

    if (options.persist !== false) {
        persistCraftPageSessionState();
    }
}

function clearPendingMETEChanges(options = {}) {
    clearPendingWorkspaceRefresh(options);
}

function normalizeBlueprintPayloadWindowData(data) {
    const payload = (data && typeof data === 'object') ? data : {};
    return Object.assign({}, payload, {
        save_url: payload.urls ? payload.urls.save : undefined,
        load_url: payload.urls ? payload.urls.load_list : undefined,
        load_config_url: payload.urls ? payload.urls.load_config : undefined,
        fuzzwork_price_url: payload.urls ? payload.urls.fuzzwork_price : undefined,
    });
}

function getCurrentBuyTypeIds() {
    return Array.from(getCurrentDecisionsFromSimulationOrDom().entries())
        .filter(([, mode]) => mode === 'buy')
        .map(([typeId]) => Number(typeId) || 0)
        .filter((typeId) => typeId > 0);
}

function buildCleanCraftBrowserUrl() {
    const cleanUrl = new URL(window.location.pathname, window.location.origin);
    cleanUrl.hash = window.location.hash || '';
    return cleanUrl;
}

function syncCraftBrowserUrl() {
    const cleanUrl = buildCleanCraftBrowserUrl();
    const currentUrl = new URL(window.location.href);
    if (currentUrl.pathname !== cleanUrl.pathname || currentUrl.search || currentUrl.hash !== cleanUrl.hash) {
        window.history.replaceState({}, '', cleanUrl.toString());
    }
}

function buildCraftRecalculationUrl(options = {}) {
    const config = getCurrentMETEConfig();
    const requestedRuns = options.runs ?? document.getElementById('runsInput')?.value ?? 1;
    const runsValue = Math.max(1, parseInt(requestedRuns, 10) || 1);
    const targetTab = options.activeTab
        || window.craftBPFlags?.pendingWorkspaceTargetTab
        || window.craftBPFlags?.switchingToTab
        || getCurrentActiveBlueprintTab()
        || 'materials';

    const cleanUrl = new URL(window.location.pathname, window.location.origin);
    const originalUrl = new URL(window.location.href);

    ['buy', 'next'].forEach((param) => {
        const value = originalUrl.searchParams.get(param);
        if (value) {
            cleanUrl.searchParams.set(param, value);
        }
    });

    if (window.INDY_HUB_DEBUG) {
        cleanUrl.searchParams.set('indy_debug', '1');
    }

    cleanUrl.searchParams.set('runs', String(runsValue));
    cleanUrl.searchParams.set('me', String(config.mainME || 0));
    cleanUrl.searchParams.set('te', String(config.mainTE || 0));
    collectFinalOutputQuantityState().forEach((entry) => {
        cleanUrl.searchParams.set(`final_qty_${entry.index}`, String(entry.quantity));
    });
    cleanUrl.searchParams.set('active_tab', targetTab);

    Object.entries(config.blueprintConfigs || {}).forEach(([typeId, bpConfig]) => {
        if (bpConfig.me !== undefined) {
            cleanUrl.searchParams.set(`me_${typeId}`, String(bpConfig.me));
        }
        if (bpConfig.te !== undefined) {
            cleanUrl.searchParams.set(`te_${typeId}`, String(bpConfig.te));
        }
    });

    return cleanUrl;
}

function resolveRecalculationTabForMainTab(mainTabName) {
    const normalizedTabName = String(mainTabName || '').trim();
    if (normalizedTabName === 'plan') {
        const hiddenActiveTab = document.querySelector('#bpTabs .nav-link.active');
        const hiddenTarget = hiddenActiveTab ? String(hiddenActiveTab.getAttribute('data-bs-target') || '').trim() : '';
        return hiddenTarget ? hiddenTarget.replace('#tab-', '') : 'materials';
    }
    if (normalizedTabName === 'buy') {
        return 'financial';
    }
    if (normalizedTabName === 'build') {
        return 'cycles';
    }
    if (normalizedTabName === 'structure' || normalizedTabName === 'configure') {
        return 'config';
    }
    if (normalizedTabName === 'stock') {
        return 'stock';
    }
    return normalizedTabName || getCurrentActiveBlueprintTab() || 'materials';
}

function getCurrentActiveBlueprintTab() {
    const activeMainTab = document.querySelector('#craftMainTabs .nav-link.active');
    const mainTabName = activeMainTab ? String(activeMainTab.getAttribute('data-tab-name') || '').trim() : '';
    const hiddenActiveTab = document.querySelector('#bpTabs .nav-link.active');
    const hiddenTarget = hiddenActiveTab ? String(hiddenActiveTab.getAttribute('data-bs-target') || '').trim() : '';

    if (mainTabName === 'build') {
        return 'cycles';
    }
    if (mainTabName === 'structure') {
        return 'config';
    }
    if (mainTabName === 'configure') {
        return 'config';
    }
    if (mainTabName === 'buy') {
        return 'financial';
    }
    if (mainTabName === 'stock') {
        return 'stock';
    }
    if (mainTabName === 'plan') {
        return hiddenTarget ? hiddenTarget.replace('#tab-', '') : 'materials';
    }
    return hiddenTarget ? hiddenTarget.replace('#tab-', '') : 'materials';
}

function showCraftMainTab(tabName) {
    const normalizedTabName = String(tabName || '').trim();
    if (!normalizedTabName) {
        return;
    }

    const tabButton = document.querySelector(`#craftMainTabs .nav-link[data-tab-name="${normalizedTabName}"]`);
    if (!tabButton) {
        return;
    }

    if (window.bootstrap?.Tab && typeof window.bootstrap.Tab.getOrCreateInstance === 'function') {
        window.bootstrap.Tab.getOrCreateInstance(tabButton).show();
        return;
    }

    tabButton.click();
}

function getActiveCraftMainTabName() {
    const activeMainTab = document.querySelector('#craftMainTabs .nav-link.active');
    return String(activeMainTab?.getAttribute('data-tab-name') || 'plan').trim() || 'plan';
}

function hydrateVisibleCraftStartupTab() {
    switch (getActiveCraftMainTabName()) {
        case 'buy':
            if (typeof updateFinancialTabFromState === 'function') {
                updateFinancialTabFromState();
            }
            break;
        case 'stock':
            if (typeof updateStockManagementTabFromState === 'function') {
                updateStockManagementTabFromState(true);
            }
            break;
        case 'build':
            if (typeof updateBuildTabFromState === 'function') {
                updateBuildTabFromState();
            } else {
                sortBuildCyclesTable();
            }
            break;
        case 'timing':
            if (typeof updateCraftTimingTabFromState === 'function') {
                updateCraftTimingTabFromState();
            }
            break;
        case 'steps':
            if (typeof updateCraftStepsTabFromState === 'function') {
                updateCraftStepsTabFromState();
            }
            break;
        case 'structure':
            if (typeof renderStructurePlanner === 'function') {
                renderStructurePlanner();
            }
            break;
        case 'configure':
            if (typeof window.updateConfigTabFromState === 'function') {
                window.updateConfigTabFromState();
            }
            if (typeof window.validateBlueprintRuns === 'function') {
                window.validateBlueprintRuns();
            }
            break;
        case 'plan':
        default:
            if (typeof updateMaterialsTabFromState === 'function') {
                updateMaterialsTabFromState();
            }
            break;
    }
}

async function fetchCraftPageSnapshot(url) {
    const response = await fetch(url.toString(), {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'same-origin',
    });
    if (!response.ok) {
        throw new Error(`craft page fetch failed: ${response.status}`);
    }

    const html = await response.text();
    const parser = new DOMParser();
    const doc = parser.parseFromString(html, 'text/html');
    const payloadNode = doc.getElementById('blueprint-payload');
    if (!payloadNode) {
        throw new Error('Missing blueprint-payload in refreshed page');
    }

    let payload;
    try {
        payload = JSON.parse(payloadNode.textContent || '{}');
    } catch (error) {
        throw new Error('Unable to parse refreshed blueprint payload');
    }

    return {
        doc,
        payload,
        treeNode: doc.getElementById('tab-tree'),
    };
}

function syncBlueprintPayloadNode(payload) {
    const payloadNode = document.getElementById('blueprint-payload');
    if (payloadNode) {
        payloadNode.textContent = JSON.stringify(payload);
    }
    window.BLUEPRINT_DATA = normalizeBlueprintPayloadWindowData(payload);
}

function readMaterialsTreeChildren(node) {
    if (!node || typeof node !== 'object') {
        return [];
    }
    const children = node.sub_materials || node.subMaterials;
    return Array.isArray(children) ? children : [];
}

function buildTreeModeBadgeClass(state) {
    if (state === 'buy') {
        return 'bg-secondary text-white';
    }
    if (state === 'useless') {
        return 'bg-warning text-dark';
    }
    return 'bg-success text-white';
}

function getDecisionSwitchRoot() {
    // Prefer the Decisions tab strategy rows if populated, but fall back to
    // the materials tree when that container is empty (e.g. user clicks the
    // "all to buy / all to prod" buttons on the Tree tab before the Decisions
    // tab has been opened, so its rows have not been lazily rendered yet).
    const decisionRoot = document.getElementById('decisionStrategyRows');
    if (decisionRoot && decisionRoot.querySelector('input.mat-switch[data-type-id]')) {
        return decisionRoot;
    }
    return document.getElementById('tab-tree') || decisionRoot;
}

function getDecisionSwitchElements() {
    const root = getDecisionSwitchRoot();
    if (!root) {
        return [];
    }
    return Array.from(root.querySelectorAll('input.mat-switch[data-type-id]'));
}

function updateTreeModeBadges() {
    const decisions = getCurrentDecisionsFromSimulationOrDom();
    document.querySelectorAll('#tab-tree .tree-mode-label[data-type-id]').forEach((badge) => {
        const typeId = Number(badge.getAttribute('data-type-id') || 0) || 0;
        const fallbackState = String(badge.dataset.switchState || 'prod').trim() || 'prod';
        const state = decisions.get(typeId) || fallbackState;
        const label = state === 'buy' ? __('Buy') : state === 'useless' ? __('Useless') : __('Prod');

        badge.className = `tree-mode-label mode-label badge px-2 py-1 fw-bold ${buildTreeModeBadgeClass(state)}`;
        badge.dataset.switchState = state;
        badge.textContent = label;
    });
}

function isProjectWorkspacePayload() {
    const payload = window.BLUEPRINT_DATA || {};
    const numericProjectId = Number(payload.project_id || payload.projectId || 0) || 0;
    return Boolean(
        numericProjectId
        || payload.project_ref
        || payload.projectRef
        || payload.temp_project_ref
        || payload.tempProjectRef
        || payload.is_temporary_project
        || payload.isTemporaryProject
    );
}

function isPlanPaneHydrated() {
    return document.getElementById('plan-pane')?.dataset.planHydrated === 'true';
}

function buildFinalOutputQuantityEntriesFromPayload(payload = window.BLUEPRINT_DATA) {
    const outputs = Array.isArray(payload?.editable_final_outputs)
        ? payload.editable_final_outputs
        : (Array.isArray(payload?.editableFinalOutputs)
            ? payload.editableFinalOutputs
            : (Array.isArray(payload?.final_outputs)
                ? payload.final_outputs
                : (Array.isArray(payload?.finalOutputs) ? payload.finalOutputs : [])));
    return outputs.map((entry, index) => ({
        index,
        typeId: Number(entry?.type_id || entry?.typeId || 0) || 0,
        quantity: Math.max(1, Math.ceil(Number(entry?.quantity ?? entry?.qty ?? 0) || 0)) || 1,
    })).filter((entry) => entry.quantity > 0);
}

function normalizeFinalOutputQuantityEntries(entries) {
    return (Array.isArray(entries) ? entries : []).map((entry) => ({
        index: Math.max(0, Number(entry?.index ?? 0) || 0),
        typeId: Number(entry?.typeId || entry?.type_id || 0) || 0,
        quantity: Math.max(1, Math.ceil(Number(entry?.quantity ?? 0) || 0)) || 1,
    })).filter((entry) => entry.quantity > 0);
}

function collectFinalOutputQuantityState() {
    if (!isPlanPaneHydrated()) {
        const pending = window.craftBPFlags?.pendingFinalOutputQuantities;
        return normalizeFinalOutputQuantityEntries(
            Array.isArray(pending) && pending.length > 0
                ? pending
                : buildFinalOutputQuantityEntriesFromPayload()
        );
    }

    return Array.from(document.querySelectorAll('#tab-tree input.craft-final-output-quantity[data-final-output-index]'))
        .map((input) => ({
            index: Math.max(0, Number(input.getAttribute('data-final-output-index') || 0) || 0),
            typeId: Number(input.getAttribute('data-type-id') || 0) || 0,
            quantity: Math.max(1, Math.ceil(Number(input.value) || 0)) || 1,
        }))
        .filter((entry) => entry.quantity > 0);
}

function hasModifiedFinalOutputQuantities() {
    const currentEntries = normalizeFinalOutputQuantityEntries(
        collectFinalOutputQuantityState()
    );
    const payloadEntries = normalizeFinalOutputQuantityEntries(
        buildFinalOutputQuantityEntriesFromPayload()
    );
    if (currentEntries.length !== payloadEntries.length) {
        return true;
    }

    return currentEntries.some((entry, index) => {
        const payloadEntry = payloadEntries[index] || {};
        return (
            entry.index !== payloadEntry.index
            || entry.typeId !== payloadEntry.typeId
            || entry.quantity !== payloadEntry.quantity
        );
    });
}

function updateFinalOutputQuantityButtonState() {
    const button = document.getElementById('updateFinalOutputQuantitiesBtn');
    if (!button) {
        return;
    }
    const shouldShow = isProjectWorkspacePayload() && hasModifiedFinalOutputQuantities();
    button.classList.toggle('d-none', !shouldShow);
}

function bindFinalOutputQuantityControls() {
    const updateFinalOutputsBtn = document.getElementById('updateFinalOutputQuantitiesBtn');
    if (updateFinalOutputsBtn && updateFinalOutputsBtn.dataset.bound !== 'true') {
        updateFinalOutputsBtn.dataset.bound = 'true';
        updateFinalOutputsBtn.addEventListener('click', () => {
            updateFinalOutputsBtn.classList.add('pulse');
            const recalculate = window.CraftBP && typeof window.CraftBP.recalculate === 'function'
                ? window.CraftBP.recalculate.bind(window.CraftBP)
                : recalculateBlueprintWorkspace;
            recalculate({
                activeTab: getCurrentActiveBlueprintTab() || 'materials',
            }).catch((error) => {
                console.error('Error refreshing craft workspace from final output quantities:', error);
                if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
                    window.CraftBP.pushStatus(__('Unable to refresh workspace'), 'warning');
                }
            }).finally(() => {
                window.setTimeout(() => updateFinalOutputsBtn.classList.remove('pulse'), 600);
            });
        });
    }

    const treeTab = document.getElementById('tab-tree');
    if (treeTab && treeTab.dataset.finalOutputQuantityBindingAttached !== 'true') {
        treeTab.dataset.finalOutputQuantityBindingAttached = 'true';
        treeTab.addEventListener('focusin', (event) => {
            const input = event.target;
            if (!(input instanceof HTMLInputElement) || !input.classList.contains('craft-final-output-quantity')) {
                return;
            }
            window.requestAnimationFrame(() => {
                input.select();
            });
        });
        treeTab.addEventListener('mouseup', (event) => {
            const input = event.target;
            if (!(input instanceof HTMLInputElement) || !input.classList.contains('craft-final-output-quantity')) {
                return;
            }
            event.preventDefault();
        });
        treeTab.addEventListener('input', (event) => {
            const input = event.target;
            if (!(input instanceof HTMLInputElement) || !input.classList.contains('craft-final-output-quantity')) {
                return;
            }
            const normalizedQuantity = Math.max(1, Math.ceil(Number(input.value) || 0)) || 1;
            if (String(normalizedQuantity) !== input.value) {
                input.value = String(normalizedQuantity);
            }
            window.craftBPFlags = window.craftBPFlags || {};
            window.craftBPFlags.pendingFinalOutputQuantities = collectFinalOutputQuantityState();
            markPendingWorkspaceRefresh({ sourceTabName: 'plan' });
            persistCraftPageSessionState();
        });
    }

    updateFinalOutputQuantityButtonState();
}

function applyFinalOutputQuantitiesToInputs(entries) {
    window.craftBPFlags = window.craftBPFlags || {};
    const normalized = normalizeFinalOutputQuantityEntries(entries);
    window.craftBPFlags.pendingFinalOutputQuantities = normalized;

    if (!isPlanPaneHydrated()) {
        return false;
    }

    const byIndex = new Map(normalized.map((entry) => [entry.index, entry]));
    document.querySelectorAll('#tab-tree input.craft-final-output-quantity[data-final-output-index]').forEach((input) => {
        const outputIndex = Math.max(0, Number(input.getAttribute('data-final-output-index') || 0) || 0);
        const entry = byIndex.get(outputIndex);
        if (!entry) {
            return;
        }
        input.value = String(entry.quantity);
    });
    updateFinalOutputQuantityButtonState();
    return true;
}

function buildMaterialsTreeMarkup(nodes, level = 0) {
    if (!Array.isArray(nodes) || nodes.length === 0) {
        return '';
    }

    const marginLevel = Math.min(level + 1, 5);
    const listItems = nodes.map((node, index) => {
        const typeId = Number(node?.type_id || node?.typeId || 0) || 0;
        const typeName = String(node?.type_name || node?.typeName || typeId || '');
        const quantity = Math.max(0, Math.ceil(Number(node?.quantity ?? node?.qty ?? 0))) || 0;
        const children = readMaterialsTreeChildren(node);
        const hasChildren = children.length > 0;
        const isEditableFinalOutput = level === 0 && isProjectWorkspacePayload();
        const fallbackSwitchState = String(node?.project_inclusion_mode || node?.projectInclusionMode || 'prod').trim() || 'prod';
        const switchState = typeof window.SimulationAPI?.getSwitchState === 'function'
            ? (window.SimulationAPI.getSwitchState(typeId) || fallbackSwitchState)
            : fallbackSwitchState;
        const isUseless = switchState === 'useless';
        const isProd = !isUseless && switchState !== 'buy';
        const modeLabel = isUseless ? __('Useless') : (isProd ? __('Prod') : __('Buy'));
        const childMarkup = hasChildren ? buildMaterialsTreeMarkup(children, level + 1) : '';
        const trailingMarkup = isEditableFinalOutput
            ? `
                <span class="ms-auto d-inline-flex align-items-center gap-2" onclick="event.stopPropagation()">
                    <label class="small text-muted mb-0" for="craftFinalOutputQty${index}">${escapeHtml(__('Qty'))}</label>
                    <input
                        type="text"
                        class="form-control form-control-sm text-end craft-final-output-quantity"
                        id="craftFinalOutputQty${index}"
                        value="${quantity}"
                        data-final-output-index="${index}"
                        data-type-id="${typeId}"
                        onclick="event.stopPropagation()"
                        inputmode="numeric"
                        pattern="[0-9]*"
                        autocomplete="off"
                        style="width: 6rem;"
                    >
                    ${hasChildren ? `<span class="tree-mode-label mode-label badge px-2 py-1 fw-bold ${buildTreeModeBadgeClass(switchState)}" data-type-id="${typeId}" data-switch-state="${escapeHtml(switchState)}" style="font-size:0.85em;">${escapeHtml(modeLabel)}</span>` : ''}
                </span>
            `
            : `${hasChildren ? `
                        <span class="ms-auto d-inline-flex align-items-center justify-content-end gap-2 craft-tree-tail">
                            <span class="tree-mode-label mode-label badge px-2 py-1 fw-bold ${buildTreeModeBadgeClass(switchState)}" data-type-id="${typeId}" data-switch-state="${escapeHtml(switchState)}" style="font-size:0.85em;">${escapeHtml(modeLabel)}</span>
                        </span>` : `
                        <span class="ms-auto d-inline-flex align-items-center justify-content-end gap-2 craft-tree-tail">
                            <span class="text-muted small craft-tree-note">${escapeHtml(__('No craftable item'))}</span>
                            <span class="tree-mode-label mode-label badge px-2 py-1 fw-bold ${buildTreeModeBadgeClass('buy')}" data-type-id="${typeId}" data-switch-state="buy" style="font-size:0.85em;">${escapeHtml(__('Buy only'))}</span>
                        </span>`}`;

        return `
            <li class="craft-tree-branch">
                <details class="mb-2 ${hasChildren ? 'craft-tree-node--branch' : 'craft-tree-node--leaf'}">
                    <summary class="d-flex align-items-center gap-2 py-1" data-type-id="${typeId}" data-type-name="${escapeHtml(typeName)}" data-qty="${quantity}" data-tree-id="${typeId}">
                        ${hasChildren
                            ? '<span class="summary-icon"><i class="fas fa-caret-right"></i></span>'
                            : '<span class="me-2" style="width:2.5rem;display:inline-block;"></span>'}
                        <span class="blueprint-icon" style="width:28px;height:28px;">
                            <img src="https://images.evetech.net/types/${typeId}/icon?size=32" alt="${escapeHtml(typeName)}" loading="lazy" decoding="async" fetchpriority="low" style="width:28px;height:28px;object-fit:cover;border-radius:6px;background:#f3f4f6;" onerror="this.style.display='none';this.nextElementSibling.style.display='flex';">
                            <span class="fallback" style="display:none;"><i class="fas fa-cube"></i></span>
                        </span>
                        <span class="fw-bold">${escapeHtml(typeName)}</span>
                        <span class="text-muted">x${formatInteger(quantity)}</span>
                        ${trailingMarkup}
                    </summary>
                    ${childMarkup}
                </details>
            </li>
        `;
    }).join('');

    return `<ul class="list-unstyled ms-${marginLevel}">${listItems}</ul>`;
}

function renderPlanTreeFromPayload() {
    const treeTab = document.getElementById('tab-tree');
    if (!treeTab) {
        return false;
    }

    const tree = typeof window.SimulationAPI?.getCalculatedTree === 'function'
        ? window.SimulationAPI.getCalculatedTree()
        : (Array.isArray(window.BLUEPRINT_DATA?.materials_tree) ? window.BLUEPRINT_DATA.materials_tree : []);
    if (tree.length === 0) {
        treeTab.innerHTML = `<div class="alert alert-info mb-0">${escapeHtml(__('No sub-productions detected for this blueprint.'))}</div>`;
    } else {
        treeTab.innerHTML = buildMaterialsTreeMarkup(tree, 0);
    }

    delete treeTab.dataset.switchesInitialized;
    delete treeTab.dataset.summaryIconsInitialized;
    return true;
}

function refreshPlanTreeAfterStructureAssignment() {
    if (renderPlanTreeFromPayload()) {
        initializeBuyCraftSwitches();
        refreshTreeSummaryIcons();
        updateTreeModeBadges();
    }
}

function hydratePlanPane() {
    const planPane = document.getElementById('plan-pane');
    if (!planPane) {
        return false;
    }

    if (planPane.dataset.planHydrated === 'true') {
        return false;
    }

    const template = document.getElementById('plan-pane-template');
    if (!template) {
        return false;
    }

    planPane.appendChild(template.content.cloneNode(true));
    planPane.dataset.planHydrated = 'true';

    renderPlanTreeFromPayload();
    applyFinalOutputQuantitiesToInputs(window.craftBPFlags?.pendingFinalOutputQuantities);
    updatePlanMETEIndicators();

    const notice = document.getElementById('planPaneLazyNotice');
    if (notice) {
        notice.remove();
    }

    initializeBlueprintIcons();
    initializeCollapseHandlers();
    initializeBuyCraftSwitches();
    bindFinalOutputQuantityControls();

    if (Array.isArray(window.craftBPFlags?.pendingBuyTypeIds)) {
        applyBuyCraftStateFromBuyDecisions(window.craftBPFlags.pendingBuyTypeIds, {
            refreshTabs: false,
            refreshSimulation: false,
        });
    }

    try {
        getDashboardMaterialsOrdering();
    } catch (e) {
        // ignore
    }

    return true;
}

function replaceTreeMarkup(nextTreeNode) {
    const treeTab = document.getElementById('tab-tree');
    if (!nextTreeNode || !treeTab) {
        return;
    }

    renderPlanTreeFromPayload();
    updatePlanMETEIndicators();

    initializeBuyCraftSwitches();
    refreshTreeSummaryIcons();
    bindFinalOutputQuantityControls();
}

function updatePlanMETEIndicators(config = null) {
    const normalized = normalizeMETEConfig(config || buildDefaultMETEConfig());
    const meEl = document.getElementById('craftPlanMEValue');
    const teEl = document.getElementById('craftPlanTEValue');

    if (meEl) {
        meEl.textContent = String(normalized.mainME || 0);
    }
    if (teEl) {
        teEl.textContent = String(normalized.mainTE || 0);
    }
}

function updateFinalProductRowFromPayload(payload) {
    const tableBody = document.getElementById('financialItemsBody');
    if (!tableBody) {
        return;
    }

    updatePlanMETEIndicators();
    const outputs = prepareFinancialOutputDisplayEntries(getFinalOutputEntries(payload));
    if (outputs.length === 0) {
        return;
    }

    const preservedSaleValues = new Map();
    getFinalOutputRows().forEach((row) => {
        const typeId = Number(row.getAttribute('data-type-id') || 0) || 0;
        const saleInput = row.querySelector('.sale-price-unit');
        preservedSaleValues.set(typeId, {
            value: saleInput ? saleInput.value : '0',
            isManual: saleInput?.dataset.userModified === 'true',
        });
        row.remove();
    });

    outputs.forEach((output, index) => {
        const template = document.createElement('template');
        template.innerHTML = buildFinalOutputRowMarkup(output, index === 0).trim();
        const row = template.content.firstElementChild;
        if (!row) {
            return;
        }
        tableBody.appendChild(row);
        const typeId = Number(output?.type_id || output?.typeId || 0) || 0;
        const priceRecord = getSimulationPriceRecord(typeId);
        const fuzzworkInput = row.querySelector('.fuzzwork-price');
        const saleInput = row.querySelector('.sale-price-unit');
        const preserved = preservedSaleValues.get(typeId);
        const preservedValue = Number.parseFloat(preserved?.value) || 0;
        const salePrice = Number(priceRecord.sale || 0);

        if (saleInput) {
            if (salePrice > 0) {
                saleInput.value = salePrice.toFixed(2);
                updatePriceInputManualState(saleInput, true);
            } else if (preserved?.isManual && preservedValue > 0) {
                saleInput.value = preservedValue.toFixed(2);
                updatePriceInputManualState(saleInput, true);
                if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
                    window.SimulationAPI.setPrice(typeId, 'sale', preservedValue);
                }
            } else {
                saleInput.value = '0.00';
                updatePriceInputManualState(saleInput, false);
            }
        }
        applyFetchedPriceStateToRow(row, {
            ...priceRecord,
            sale: saleInput && saleInput.dataset.userModified === 'true' ? Number(saleInput.value) || 0 : salePrice,
        });
        if (typeof syncFinalOutputRowPriceState === 'function') {
            syncFinalOutputRowPriceState(row);
        }
        attachPriceInputListener(fuzzworkInput);
        attachPriceInputListener(saleInput);
    });

    syncFinancialOutputGroupRows();
}

function getLoadingOverlayElements() {
    return {
        overlay: document.getElementById('bpTabs-loading'),
        workspace: document.getElementById('craft-bp-workspace'),
        title: document.getElementById('craft-bp-loading-title'),
        message: document.getElementById('craft-bp-loading-message'),
        progressBar: document.getElementById('craft-bp-loading-progress-bar'),
        progressLabel: document.getElementById('craft-bp-loading-progress-label'),
        steps: document.getElementById('craft-bp-loading-steps'),
    };
}

function setLoadingOverlayCopy(title, message) {
    const elements = getLoadingOverlayElements();
    if (elements.title && title) {
        elements.title.textContent = title;
    }
    if (elements.message && message) {
        elements.message.textContent = message;
    }
}

const loadingOverlayState = {
    bootstrap: null,
    lastBootstrap: null,
    tickerId: null,
    hideTimerId: null,
    minimumVisibleUntil: 0,
    replayStartedAt: 0,
    replayCurrentStepStartedAt: 0,
    replayStepDurations: [],
    replayCurrentIndex: -1,
    replayRequestedIndex: -1,
};

function getLoadingNow() {
    if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
        return performance.now();
    }
    return Date.now();
}

function formatLoadingDuration(ms) {
    const value = Number(ms) || 0;
    if (value < 1000) {
        return `${Math.round(value)} ms`;
    }
    return `${(value / 1000).toFixed(1)} s`;
}

function getServerWorkspaceTimingSteps() {
    const timing = window.BLUEPRINT_DATA?.page?.workspace_timing;
    if (!timing || !Array.isArray(timing.steps) || timing.steps.length === 0) {
        return [];
    }

    const groupedSteps = [
        {
            id: 'loading-tree',
            label: __('Loading production tree'),
            detail: __('Preparing the production tree, required quantities, and timings.'),
            sourceIds: ['selected-items', 'type-names', 'materials-tree', 'cycle-summary', 'market-groups', 'production-times'],
        },
        {
            id: 'loading-structures',
            label: __('Calculating recommended structures'),
            detail: __('Selecting the best structures for each production line.'),
            sourceIds: ['structure-planner'],
        },
        {
            id: 'loading-blueprints',
            label: __('Loading blueprints'),
            detail: __('Preparing available blueprints and their options.'),
            sourceIds: ['blueprint-names', 'blueprint-configs', 'character-advisor'],
        },
    ];

    return groupedSteps
        .map((group) => {
            const matchingSteps = timing.steps.filter((step) => group.sourceIds.includes(String(step.id || '')));
            if (matchingSteps.length === 0) {
                return null;
            }

            const durationMs = matchingSteps.reduce((total, step) => {
                return total + Math.max(0, Number(step.duration_ms ?? step.durationMs ?? 0) || 0);
            }, 0);

            return {
                id: group.id,
                label: group.label,
                detail: group.detail,
                status: 'done',
                durationMs,
                startedAt: 0,
                completedAt: durationMs,
            };
        })
        .filter(Boolean);
}

function buildWorkspaceBootstrapSteps() {
    const serverSteps = getServerWorkspaceTimingSteps();
    const steps = [];

    if (serverSteps.length > 0) {
        steps.push(...serverSteps);
    } else {
        steps.push({
            id: 'loading-workspace-data',
            label: __('Loading workspace data'),
            detail: __('Preparing the data needed to open the workspace.'),
        });
    }

    steps.push(
        { id: 'loading-interface', label: __('Preparing the page'), detail: __('Restoring your session and setting up the workspace interface.') },
        { id: 'loading-prices', label: __('Loading prices'), detail: __('Fetching market prices and updating calculations.') },
        { id: 'finalize', label: __('Finalizing workspace'), detail: __('Applying the last updates before showing the page.') },
    );

    return steps;
}

function stopLoadingOverlayTicker() {
    if (loadingOverlayState.tickerId) {
        window.clearInterval(loadingOverlayState.tickerId);
        loadingOverlayState.tickerId = null;
    }
}

function resetLoadingOverlayReplayState() {
    loadingOverlayState.replayStartedAt = 0;
    loadingOverlayState.replayCurrentStepStartedAt = 0;
    loadingOverlayState.replayStepDurations = [];
    loadingOverlayState.replayCurrentIndex = -1;
    loadingOverlayState.replayRequestedIndex = -1;
}

function buildLoadingReplayDurations(steps, minimumVisibleMs) {
    const durations = Array.isArray(steps)
        ? steps.map((step) => Math.max(0, Number(step.durationMs) || 0))
        : [];

    if (durations.length === 0) {
        return [];
    }

    const totalMeasured = durations.reduce((sum, value) => sum + value, 0);
    const targetTotal = Math.max(Number(minimumVisibleMs) || 0, durations.length * 140);

    if (totalMeasured <= 0) {
        return durations.map(() => targetTotal / durations.length);
    }

    const scaled = durations.map((value) => Math.max(140, (value / totalMeasured) * targetTotal));
    const scaledTotal = scaled.reduce((sum, value) => sum + value, 0);
    const factor = scaledTotal > 0 ? targetTotal / scaledTotal : 1;
    return scaled.map((value) => value * factor);
}

function setLoadingReplayStepActive(nextIndex) {
    const sequence = loadingOverlayState.bootstrap;
    if (!sequence || !Array.isArray(sequence.steps)) {
        return;
    }

    sequence.steps.forEach((step, index) => {
        if (index < nextIndex) {
            step.status = 'done';
        } else if (index === nextIndex) {
            step.status = 'current';
        } else {
            step.status = 'pending';
        }
    });

    loadingOverlayState.replayCurrentIndex = nextIndex;
    loadingOverlayState.replayCurrentStepStartedAt = getLoadingNow();
}

function advanceLoadingOverlayReplay(forceComplete = false) {
    const sequence = loadingOverlayState.bootstrap;
    if (!sequence || !Array.isArray(sequence.steps) || sequence.steps.length === 0) {
        return;
    }

    if (loadingOverlayState.replayCurrentIndex < 0) {
        setLoadingReplayStepActive(0);
        renderLoadingOverlayBootstrap();
        return;
    }

    if (forceComplete) {
        sequence.steps.forEach((step) => {
            step.status = 'done';
        });
        loadingOverlayState.replayCurrentIndex = sequence.steps.length - 1;
        renderLoadingOverlayBootstrap();
        return;
    }

    if (loadingOverlayState.replayCurrentIndex >= loadingOverlayState.replayRequestedIndex) {
        renderLoadingOverlayBootstrap();
        return;
    }

    const currentIndex = loadingOverlayState.replayCurrentIndex;
    const currentDuration = Math.max(80, Number(loadingOverlayState.replayStepDurations[currentIndex]) || 0);
    const now = getLoadingNow();
    if ((now - loadingOverlayState.replayCurrentStepStartedAt) < currentDuration) {
        renderLoadingOverlayBootstrap();
        return;
    }

    const nextIndex = Math.min(currentIndex + 1, sequence.steps.length - 1);
    setLoadingReplayStepActive(nextIndex);
    renderLoadingOverlayBootstrap();
}

function clearLoadingOverlayHideTimer() {
    if (loadingOverlayState.hideTimerId) {
        window.clearTimeout(loadingOverlayState.hideTimerId);
        loadingOverlayState.hideTimerId = null;
    }
}

function hideLoadingIndicatorNow() {
    const elements = getLoadingOverlayElements();
    if (elements.workspace) {
        elements.workspace.classList.remove('is-loading');
        elements.workspace.setAttribute('aria-hidden', 'false');
    }
    if (elements.overlay) {
        elements.overlay.classList.add('is-hidden');
        elements.overlay.setAttribute('aria-busy', 'false');
    }
    resetLoadingOverlayBootstrap();
}

function renderLoadingOverlayBootstrap() {
    const elements = getLoadingOverlayElements();
    const sequence = loadingOverlayState.bootstrap;

    if (!elements.progressBar || !elements.progressLabel || !elements.steps) {
        return;
    }

    if (!sequence || !Array.isArray(sequence.steps) || sequence.steps.length === 0) {
        elements.progressBar.style.width = '0%';
        elements.progressLabel.textContent = '';
        elements.progressLabel.classList.add('d-none');
        elements.steps.innerHTML = '';
        elements.steps.classList.add('d-none');
        return;
    }

    const now = getLoadingNow();
    const completedCount = sequence.steps.filter((step) => step.status === 'done').length;
    const activeStep = sequence.steps.find((step) => step.status === 'current') || null;
    const progress = ((completedCount + (activeStep ? 0.5 : 0)) / sequence.steps.length) * 100;
    elements.progressBar.style.width = `${Math.max(0, Math.min(100, progress)).toFixed(0)}%`;
    elements.progressLabel.textContent = activeStep
        ? `${completedCount}/${sequence.steps.length} - ${activeStep.label}`
        : `${completedCount}/${sequence.steps.length} - ${__('Finishing workspace')}`;
    elements.progressLabel.classList.remove('d-none');
    elements.steps.classList.remove('d-none');

    elements.steps.innerHTML = sequence.steps.map((step, index) => {
        const detail = step.detail
            || (step.status === 'done'
                ? __('Done')
                : (step.status === 'current' ? __('In progress') : __('Queued')));

        return `
            <li class="craft-bp-loading-step is-${step.status}">
                <span class="craft-bp-loading-step__index">${index + 1}</span>
                <div>
                    <div class="craft-bp-loading-step__title">${escapeHtml(step.label || step.id || `Step ${index + 1}`)}</div>
                    <div class="craft-bp-loading-step__detail">${escapeHtml(detail)}</div>
                </div>
            </li>
        `;
    }).join('');
}

function ensureLoadingOverlayTicker() {
    if (loadingOverlayState.tickerId || !loadingOverlayState.bootstrap) {
        return;
    }
    loadingOverlayState.tickerId = window.setInterval(() => {
        if (!loadingOverlayState.bootstrap) {
            stopLoadingOverlayTicker();
            return;
        }
        advanceLoadingOverlayReplay(false);
    }, 100);
}

function startLoadingOverlayBootstrap(options = {}) {
    const steps = Array.isArray(options.steps) ? options.steps : [];
    const navigationEntry = (typeof performance !== 'undefined' && typeof performance.getEntriesByType === 'function')
        ? performance.getEntriesByType('navigation')[0]
        : null;
    const responseEndMs = navigationEntry ? (Number(navigationEntry.responseEnd) || 0) : 0;

    loadingOverlayState.bootstrap = {
        key: options.key || 'workspace-bootstrap',
        startedAt: 0,
        steps: steps.map((step) => ({
            id: step.id,
            label: step.label || step.id,
            detail: step.detail || '',
            status: step.status || 'pending',
            startedAt: step.startedAt ?? null,
            completedAt: step.completedAt ?? null,
            durationMs: step.durationMs ?? null,
        })),
    };
    const minimumVisibleMs = Math.max(0, Number(options.minimumVisibleMs) || 1200);
    loadingOverlayState.minimumVisibleUntil = getLoadingNow() + minimumVisibleMs;
    loadingOverlayState.replayStartedAt = getLoadingNow();
    loadingOverlayState.replayStepDurations = buildLoadingReplayDurations(loadingOverlayState.bootstrap.steps, minimumVisibleMs);
    loadingOverlayState.replayRequestedIndex = Math.max(0, loadingOverlayState.bootstrap.steps.length - 1);
    loadingOverlayState.replayCurrentIndex = -1;
    loadingOverlayState.replayCurrentStepStartedAt = loadingOverlayState.replayStartedAt;
    loadingOverlayState.bootstrap.steps.forEach((step) => {
        step.status = 'pending';
    });
    clearLoadingOverlayHideTimer();

    showLoadingIndicator({
        title: options.title || __('Preparing production workspace'),
        message: options.message || __('Loading workspace...'),
    });

    const serverStep = loadingOverlayState.bootstrap.steps.find((step) => step.id === 'loading-workspace-data') || null;
    if (serverStep && responseEndMs > 0) {
        serverStep.startedAt = 0;
        serverStep.completedAt = responseEndMs;
        serverStep.durationMs = responseEndMs;
        if (!serverStep.detail) {
            serverStep.detail = __('Preparing the data needed to open the workspace.');
        }
    }

    setLoadingReplayStepActive(0);
    renderLoadingOverlayBootstrap();

    ensureLoadingOverlayTicker();
}

function setLoadingOverlayBootstrapStep(stepId, options = {}) {
    const sequence = loadingOverlayState.bootstrap;
    if (!sequence || !Array.isArray(sequence.steps)) {
        return false;
    }

    const now = getLoadingNow();

    const targetStep = sequence.steps.find((step) => step.id === stepId);
    if (!targetStep) {
        return false;
    }
    const targetIndex = sequence.steps.findIndex((step) => step.id === stepId);

    targetStep.startedAt = Number(targetStep.startedAt) || now;
    if (typeof options.detail === 'string') {
        targetStep.detail = options.detail;
    }
    if (typeof options.label === 'string' && options.label) {
        targetStep.label = options.label;
    }

    if (targetIndex >= 0) {
        loadingOverlayState.replayRequestedIndex = Math.max(loadingOverlayState.replayRequestedIndex, targetIndex);
        if (options.complete === true) {
            loadingOverlayState.replayRequestedIndex = Math.max(
                loadingOverlayState.replayRequestedIndex,
                Math.min(targetIndex + 1, sequence.steps.length - 1)
            );
        }
    }

    if (options.title || options.message) {
        setLoadingOverlayCopy(options.title || null, options.message || null);
    }

    advanceLoadingOverlayReplay(false);
    ensureLoadingOverlayTicker();
    return true;
}

function completeLoadingOverlayBootstrap(options = {}) {
    const sequence = loadingOverlayState.bootstrap;
    if (!sequence || !Array.isArray(sequence.steps)) {
        return null;
    }

    const now = getLoadingNow();
    const replayDurationMs = Math.max(1600, sequence.steps.length * 180);
    const replayTailMs = 180;
    sequence.steps.forEach((step) => {
        step.durationMs = Number(step.durationMs) || 0;
        step.completedAt = step.completedAt ?? now;
        if (!step.detail) {
            step.detail = __('No additional startup work was recorded for this phase.');
        }
    });

    sequence.completedAt = now;
    loadingOverlayState.lastBootstrap = {
        key: sequence.key,
        totalDurationMs: Math.max(0, now - sequence.startedAt),
        completedAtIso: new Date().toISOString(),
        steps: sequence.steps.map((step) => ({
            id: step.id,
            label: step.label,
            detail: step.detail,
            status: 'done',
            durationMs: Number(step.durationMs) || 0,
        })),
    };

    window.CraftBPStartupMetrics = loadingOverlayState.lastBootstrap;

    if (options.title || options.message) {
        setLoadingOverlayCopy(options.title || null, options.message || null);
    }

    loadingOverlayState.minimumVisibleUntil = now + replayDurationMs + replayTailMs;
    loadingOverlayState.replayStartedAt = now;
    loadingOverlayState.replayCurrentStepStartedAt = now;
    loadingOverlayState.replayStepDurations = sequence.steps.map(() => replayDurationMs / Math.max(1, sequence.steps.length));
    loadingOverlayState.replayCurrentIndex = -1;
    loadingOverlayState.replayRequestedIndex = Math.max(0, sequence.steps.length - 1);
    sequence.steps.forEach((step) => {
        step.status = 'pending';
    });

    setLoadingReplayStepActive(0);
    renderLoadingOverlayBootstrap();
    ensureLoadingOverlayTicker();
    return loadingOverlayState.lastBootstrap;
}

function resetLoadingOverlayBootstrap() {
    loadingOverlayState.bootstrap = null;
    loadingOverlayState.minimumVisibleUntil = 0;
    resetLoadingOverlayReplayState();
    clearLoadingOverlayHideTimer();
    stopLoadingOverlayTicker();
    renderLoadingOverlayBootstrap();
}

let scheduledBlueprintRecalculationTimer = null;
let scheduledBlueprintRecalculationOptions = null;
let scheduledBlueprintRecalculationPromise = null;
let scheduledBlueprintRecalculationResolver = null;
let scheduledBlueprintRecalculationRejecter = null;

async function recalculateBlueprintWorkspace(options = {}) {
    const statusPusher = window.CraftBP && typeof window.CraftBP.pushStatus === 'function'
        ? window.CraftBP.pushStatus.bind(window.CraftBP)
        : null;
    const buyTypeIds = getCurrentBuyTypeIds();
    const url = buildCraftRecalculationUrl(options);

    if (statusPusher) {
        statusPusher(__('Refreshing production workspace…'), 'info');
    }

    showLoadingIndicator({
        title: __('Refreshing production workspace'),
        message: __('Applying blueprint changes and recalculating materials, costs and structures.'),
    });

    try {
        const snapshot = await fetchCraftPageSnapshot(url);
        syncBlueprintPayloadNode(snapshot.payload);
        updatePlanMETEIndicators();

        if (window.SimulationAPI && typeof window.SimulationAPI.replacePayload === 'function') {
            window.SimulationAPI.replacePayload(window.BLUEPRINT_DATA, {
                preservePrices: true,
                preserveStructures: true,
                preserveSwitches: false,
            });
        }

        replaceTreeMarkup(snapshot.treeNode);
        applyBuyCraftStateFromBuyDecisions(buyTypeIds, {
            refreshSimulation: false,
            refreshTabs: false,
        });
        updateFinalProductRowFromPayload(window.BLUEPRINT_DATA);

        const runsInput = document.getElementById('runsInput');
        if (runsInput) {
            runsInput.value = String(Math.max(1, parseInt(snapshot.payload?.num_runs || options.runs || runsInput.value || 1, 10) || 1));
        }

        const activeTabInput = document.getElementById('activeTabInput');
        if (activeTabInput) {
            activeTabInput.value = String(url.searchParams.get('active_tab') || getCurrentActiveBlueprintTab() || 'materials');
        }

        if (window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
            window.SimulationAPI.refreshFromDom();
        }

        // Some derived client state is refreshed after the payload swap; rerender the
        // visible production tree from the final in-memory payload so root quantities
        // stay aligned with the rest of the workspace.
        renderPlanTreeFromPayload();
        updatePlanMETEIndicators();
        initializeBuyCraftSwitches();
        refreshTreeSummaryIcons();

        refreshTabsAfterStateChange({ forceNeeded: true });
        clearPendingMETEChanges();
        syncCraftBrowserUrl();

        if (statusPusher) {
            statusPusher(__('Workspace updated'), 'success');
        }

        return window.BLUEPRINT_DATA;
    } finally {
        hideLoadingIndicator();
    }
}

function queueBlueprintWorkspaceRecalculation(options = {}) {
    const queueOptions = { ...(options || {}) };
    const delay = Number(queueOptions.delay);
    const shouldRunImmediately = queueOptions.immediate === true;

    delete queueOptions.delay;
    delete queueOptions.immediate;

    scheduledBlueprintRecalculationOptions = {
        ...(scheduledBlueprintRecalculationOptions || {}),
        ...queueOptions,
    };

    if (!scheduledBlueprintRecalculationPromise) {
        scheduledBlueprintRecalculationPromise = new Promise((resolve, reject) => {
            scheduledBlueprintRecalculationResolver = resolve;
            scheduledBlueprintRecalculationRejecter = reject;
        });
    }

    const queuedPromise = scheduledBlueprintRecalculationPromise;

    if (scheduledBlueprintRecalculationTimer) {
        window.clearTimeout(scheduledBlueprintRecalculationTimer);
        scheduledBlueprintRecalculationTimer = null;
    }

    const runQueuedRecalculation = () => {
        scheduledBlueprintRecalculationTimer = null;
        const nextOptions = scheduledBlueprintRecalculationOptions || {};
        const resolver = scheduledBlueprintRecalculationResolver;
        const rejecter = scheduledBlueprintRecalculationRejecter;

        scheduledBlueprintRecalculationOptions = null;
        scheduledBlueprintRecalculationPromise = null;
        scheduledBlueprintRecalculationResolver = null;
        scheduledBlueprintRecalculationRejecter = null;

        recalculateBlueprintWorkspace(nextOptions).then(resolver).catch(rejecter);
    };

    if (shouldRunImmediately) {
        runQueuedRecalculation();
    } else {
        scheduledBlueprintRecalculationTimer = window.setTimeout(
            runQueuedRecalculation,
            Number.isFinite(delay) ? Math.max(0, delay) : 250
        );
    }

    return queuedPromise;
}

function getCraftPageSessionStorageKey() {
    const productTypeId = getProductTypeIdValue();
    return `indy_hub:crafter:session:${window.location.pathname}:${productTypeId || 0}`;
}

function getCraftPageNavigationType() {
    try {
        if (window.performance && typeof window.performance.getEntriesByType === 'function') {
            const navigationEntries = window.performance.getEntriesByType('navigation');
            if (Array.isArray(navigationEntries) && navigationEntries.length > 0) {
                return navigationEntries[0].type || 'navigate';
            }
        }
        if (window.performance && window.performance.navigation) {
            if (window.performance.navigation.type === window.performance.navigation.TYPE_RELOAD) {
                return 'reload';
            }
        }
    } catch (error) {
        craftBPDebugLog('[CraftCache] Failed to inspect navigation type', error);
    }
    return 'navigate';
}

function isCraftPageReloadNavigation() {
    return getCraftPageNavigationType() === 'reload';
}

function withCraftPageSessionStorage(callback) {
    try {
        if (!window.sessionStorage || typeof callback !== 'function') {
            return null;
        }
        return callback(window.sessionStorage);
    } catch (error) {
        craftBPDebugLog('[CraftCache] Session storage unavailable', error);
        return null;
    }
}

function getCraftPageMETEStorageKey() {
    const bpTypeId = getCurrentBlueprintTypeId();
    return `indy_hub:crafter:mete:${window.location.pathname}:${bpTypeId || 0}`;
}

function showBlueprintSubTab(tabName) {
    const normalizedTab = String(tabName || '').trim();
    if (!normalizedTab) {
        return;
    }

    const tabBtn = document.querySelector(`#bpTabs .nav-link[data-bs-target="#tab-${normalizedTab}"]`);
    if (!tabBtn) {
        return;
    }

    if (window.bootstrap && window.bootstrap.Tab && typeof window.bootstrap.Tab.getOrCreateInstance === 'function') {
        window.bootstrap.Tab.getOrCreateInstance(tabBtn).show();
        return;
    }

    document.querySelectorAll('#bpTabs .nav-link').forEach((btn) => btn.classList.remove('active'));
    document.querySelectorAll('#bpTabsContent .tab-pane').forEach((pane) => pane.classList.remove('show', 'active'));
    tabBtn.classList.add('active');
    const targetSelector = tabBtn.getAttribute('data-bs-target');
    if (!targetSelector) {
        return;
    }
    const targetPane = document.querySelector(targetSelector);
    if (targetPane) {
        targetPane.classList.add('show', 'active');
    }
}

function applyCraftPageRunsValue(value) {
    const runsInput = document.getElementById('runsInput');
    if (!runsInput) {
        return;
    }
    runsInput.value = String(Math.max(1, parseInt(value, 10) || 1));
}

function collectManualPriceOverrides() {
    const overrides = new Map();
    const addOverride = (entry) => {
        const typeId = Number(entry?.typeId || entry?.type_id || 0) || 0;
        const priceType = String(entry?.priceType || entry?.price_type || '').trim();
        const value = Number.parseFloat(entry?.value) || 0;
        if (!(typeId > 0) || (priceType !== 'real' && priceType !== 'sale') || !(value > 0)) {
            return;
        }
        overrides.set(`${typeId}:${priceType}`, { typeId, priceType, value });
    };

    getSimulationPricesMap().forEach((record, key) => {
        const typeId = Number(key) || 0;
        if (!(typeId > 0) || !record || typeof record !== 'object') {
            return;
        }
        addOverride({ typeId, priceType: 'real', value: record.real });
        addOverride({ typeId, priceType: 'sale', value: record.sale });
    });

    Array.from(document.querySelectorAll('.real-price[data-type-id], .sale-price-unit[data-type-id]'))
        .filter((input) => input.dataset.userModified === 'true')
        .forEach((input) => addOverride({
            typeId: Number(input.getAttribute('data-type-id')) || 0,
            priceType: input.classList.contains('sale-price-unit') ? 'sale' : 'real',
            value: Number.parseFloat(input.value) || 0,
        }));

    return Array.from(overrides.values());
}

function normalizeCraftStockAllocations(rawAllocations) {
    const source = rawAllocations && typeof rawAllocations === 'object' && !Array.isArray(rawAllocations)
        ? rawAllocations
        : {};

    return Object.fromEntries(
        Object.entries(source)
            .map(([typeId, quantity]) => [String(Number(typeId) || 0), Math.max(0, Math.floor(Number(quantity) || 0))])
            .filter(([typeId, quantity]) => typeId !== '0' && quantity > 0)
    );
}

function getCraftCharacterStockSnapshot() {
    const snapshot = window.BLUEPRINT_DATA?.character_stock_snapshot;
    return snapshot && typeof snapshot === 'object'
        ? snapshot
        : { totals_by_type: {}, characters: [], locations: [], scope_missing: false, synced_at: '' };
}

function normalizeCraftStockLocationFilters(rawFilters) {
    return [...new Set(
        (Array.isArray(rawFilters) ? rawFilters : [])
            .map((value) => String(value || '').trim())
            .filter((value) => value)
    )];
}

function getCraftStockLocationEntries() {
    const locations = getCraftCharacterStockSnapshot()?.locations;
    return Array.isArray(locations) ? locations : [];
}

function getCraftSelectedStockLocationKeys() {
    window.craftBPFlags = window.craftBPFlags || {};
    const normalized = normalizeCraftStockLocationFilters(
        window.craftBPFlags.stockLocationFilters
        || window.craftBPFlags.restoredSessionState?.stockLocationFilters
        || window.BLUEPRINT_DATA?.workspace_state?.stockLocationFilters
    );
    window.craftBPFlags.stockLocationFilters = normalized;
    return normalized;
}

function setCraftSelectedStockLocationKeys(locationKeys, options = {}) {
    const normalized = normalizeCraftStockLocationFilters(locationKeys);
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.stockLocationFilters = normalized;

    if (options.refresh !== false) {
        renderCraftStockManagement();
    }
    if (options.persist !== false && typeof persistCraftPageSessionState === 'function') {
        persistCraftPageSessionState();
    }
    return normalized;
}

function getCraftFilteredLocationEntries(locationKeys = []) {
    const selectedKeys = normalizeCraftStockLocationFilters(locationKeys);
    const allLocations = getCraftStockLocationEntries();
    if (selectedKeys.length === 0) {
        return allLocations;
    }

    const selectedSet = new Set(selectedKeys);
    return allLocations.filter((entry) => selectedSet.has(String(entry?.location_key || '').trim()));
}

function getCraftRelevantStockLocationEntries(requiredTypeIds = []) {
    const normalizedTypeIds = new Set(
        (Array.isArray(requiredTypeIds) ? requiredTypeIds : [])
            .map((typeId) => String(Number(typeId) || 0))
            .filter((typeId) => typeId !== '0')
    );
    if (normalizedTypeIds.size === 0) {
        return [];
    }

    return getCraftStockLocationEntries().filter((entry) => {
        const itemsByType = entry?.items_by_type;
        if (!itemsByType || typeof itemsByType !== 'object') {
            return false;
        }
        return Array.from(normalizedTypeIds).some((typeId) => Math.max(0, Math.floor(Number(itemsByType[typeId] || 0))) > 0);
    });
}

function getCraftStockRefreshState() {
    const state = window.BLUEPRINT_DATA?.character_stock_refresh;
    return state && typeof state === 'object' ? state : {};
}

function setCraftStockRefreshNotice(state = {}) {
    const notice = document.getElementById('stockRefreshStatusNotice');
    if (!notice) {
        return;
    }

    notice.classList.remove('alert-info', 'alert-warning', 'alert-danger', 'd-none');
    notice.innerHTML = '';

    const appendReloadButton = () => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-sm btn-dark ms-2 py-0 fw-semibold';
        button.textContent = __('Reload');
        button.addEventListener('click', () => window.location.reload());
        notice.appendChild(button);
    };

    if (state.changed) {
        notice.classList.add('alert-warning');
        notice.appendChild(document.createTextNode(__('Character assets were refreshed after this project loaded. Reload the page to show the updated Stock tab.')));
        appendReloadButton();
        return;
    }

    if (state.running) {
        const total = Math.max(0, Math.floor(Number(state.total || 0)));
        const done = Math.max(0, Math.floor(Number(state.done || 0)));
        const progressText = total > 0 ? ` (${formatInteger(done)}/${formatInteger(total)})` : '';
        notice.classList.add('alert-info');
        notice.textContent = `${__('Refreshing character assets in the background. Stock may change when it finishes.')}${progressText}`;
        return;
    }

    if (state.error === 'missing_assets_scope') {
        notice.classList.add('alert-warning');
        notice.textContent = __('Character assets scope is missing. Stock data may be incomplete until assets access is granted.');
        return;
    }

    if (state.error === 'esi_down') {
        notice.classList.add('alert-warning');
        notice.textContent = __('ESI is temporarily unavailable. Stock uses the latest cached asset snapshot.');
        return;
    }

    if (state.error === 'no_assets_fetched') {
        notice.classList.add('alert-warning');
        notice.textContent = __('Character asset refresh finished, but no assets were returned. Stock uses the latest cached snapshot.');
        return;
    }

    if (state.error === 'stock_status_unavailable') {
        notice.classList.add('alert-warning');
        notice.textContent = state.message || __('Unable to refresh stock status. Stock uses the latest cached asset snapshot.');
        return;
    }

    if (state.error && state.error !== 'no_assets_fetched') {
        notice.classList.add('alert-danger');
        notice.textContent = __('Character asset refresh did not complete. Stock uses the latest cached asset snapshot.');
        return;
    }

    if (state.finished) {
        notice.classList.add('alert-info');
        notice.textContent = __('Character asset refresh finished. The Stock tab is already using the latest cached snapshot available at page load.');
        return;
    }

    notice.classList.add('d-none', 'alert-info');
}

function scheduleCraftStockRefreshStatusPolling() {
    window.craftBPFlags = window.craftBPFlags || {};
    if (window.craftBPFlags.stockRefreshPollingStarted) {
        return;
    }

    const url = String(window.BLUEPRINT_DATA?.urls?.craft_stock_refresh_status || '').trim();
    const initialSyncedAt = String(getCraftCharacterStockSnapshot().synced_at || '').trim();
    const initialState = getCraftStockRefreshState();
    setCraftStockRefreshNotice(initialState);
    if (!url || (!initialState.running && !initialState.error)) {
        return;
    }

    window.craftBPFlags.stockRefreshPollingStarted = true;
    const poll = () => {
        const statusUrl = new URL(url, window.location.origin);
        statusUrl.searchParams.set('since', initialSyncedAt);
        fetch(statusUrl.toString(), {
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
            credentials: 'same-origin',
        })
            .then((response) => (response.ok ? response.json() : Promise.reject(response)))
            .then((state) => {
                setCraftStockRefreshNotice(state);
                if (state.running) {
                    window.setTimeout(poll, 3000);
                    return;
                }
                window.craftBPFlags.stockRefreshPollingStarted = false;
            })
            .catch(() => {
                setCraftStockRefreshNotice({
                    running: false,
                    error: 'stock_status_unavailable',
                    message: __('Unable to refresh stock status. Please try again.'),
                });
                window.craftBPFlags.stockRefreshPollingStarted = false;
            });
    };
    window.setTimeout(poll, 3000);
}

function getCraftStockAllocations() {
    window.craftBPFlags = window.craftBPFlags || {};
    const normalized = normalizeCraftStockAllocations(
        window.craftBPFlags.stockAllocations
        || window.craftBPFlags.restoredSessionState?.stockAllocations
        || window.BLUEPRINT_DATA?.workspace_state?.stockAllocations
    );
    window.craftBPFlags.stockAllocations = normalized;
    return normalized;
}

function getCraftNormalizedStockAllocationsForCurrentPlan(stockPlan = getCraftStockPlanningRows()) {
    const requirements = new Map(
        stockPlan.rows.map((row) => [String(Number(row.typeId) || 0), Math.max(0, Math.ceil(Number(row.quantity) || 0))])
    );
    const normalized = {};

    Object.entries(getCraftStockAllocations()).forEach(([typeId, quantity]) => {
        const requiredQty = requirements.get(typeId) || 0;
        const availableQty = getCraftAvailableStockQty(typeId);
        const clampedQty = Math.min(requiredQty, availableQty, Math.max(0, Math.floor(Number(quantity) || 0)));
        if (typeId !== '0' && clampedQty > 0) {
            normalized[typeId] = clampedQty;
        }
    });

    // NB: do NOT overwrite craftBPFlags.stockAllocations with the
    // clamped view here. This function is called from rendering paths
    // (financial planner, stock tab) and clobbering the persistent
    // state with the current-plan view would silently drop user-saved
    // allocations whenever the current plan does not require them
    // (e.g. stale character stock snapshot, intermediate currently in
    // produce mode, runs reduced). Those entries must survive in the
    // DB so they reappear when the plan changes back. The persistent
    // state is only mutated by setCraftStockAllocation() and the
    // explicit reset button.
    return normalized;
}

window.getCraftNormalizedStockAllocationsForCurrentPlan = getCraftNormalizedStockAllocationsForCurrentPlan;
window.getCraftProdStockAllocationsForCurrentPlan = getCraftProdStockAllocationsForCurrentPlan;

function getCraftAvailableStockQty(typeId) {
    const totalsByType = getCraftCharacterStockSnapshot()?.totals_by_type;
    if (!totalsByType || typeof totalsByType !== 'object') {
        return 0;
    }
    return Math.max(0, Math.floor(Number(totalsByType[String(Number(typeId) || 0)] || 0)));
}

function getCraftAvailableStockQtyForLocations(typeId, locationKeys = []) {
    const normalizedFilters = normalizeCraftStockLocationFilters(locationKeys);
    if (normalizedFilters.length === 0) {
        return getCraftAvailableStockQty(typeId);
    }

    const normalizedTypeId = String(Number(typeId) || 0);
    return getCraftFilteredLocationEntries(normalizedFilters).reduce((total, entry) => {
        const itemsByType = entry?.items_by_type;
        if (!itemsByType || typeof itemsByType !== 'object') {
            return total;
        }
        return total + Math.max(0, Math.floor(Number(itemsByType[normalizedTypeId] || 0)));
    }, 0);
}

function getCraftStockCharacterBreakdown(typeId) {
    const normalizedTypeId = String(Number(typeId) || 0);
    return (Array.isArray(getCraftCharacterStockSnapshot()?.characters) ? getCraftCharacterStockSnapshot().characters : [])
        .map((character) => ({
            characterId: Number(character?.character_id || 0) || 0,
            characterName: String(character?.character_name || character?.character_id || ''),
            quantity: Math.max(0, Math.floor(Number(character?.items_by_type?.[normalizedTypeId] || 0))),
        }))
        .filter((entry) => entry.characterId > 0 && entry.quantity > 0);
}

function getCraftStockCharacterBreakdownForLocations(typeId, locationKeys = []) {
    const normalizedFilters = normalizeCraftStockLocationFilters(locationKeys);
    if (normalizedFilters.length === 0) {
        return getCraftStockCharacterBreakdown(typeId);
    }

    const normalizedTypeId = String(Number(typeId) || 0);
    const aggregated = new Map();
    getCraftFilteredLocationEntries(normalizedFilters).forEach((locationEntry) => {
        (Array.isArray(locationEntry?.characters) ? locationEntry.characters : []).forEach((character) => {
            const characterId = Number(character?.character_id || 0) || 0;
            const quantity = Math.max(0, Math.floor(Number(character?.items_by_type?.[normalizedTypeId] || 0)));
            if (!(characterId > 0) || !(quantity > 0)) {
                return;
            }

            const current = aggregated.get(characterId) || {
                characterId,
                characterName: String(character?.character_name || characterId),
                quantity: 0,
            };
            current.quantity += quantity;
            aggregated.set(characterId, current);
        });
    });

    return Array.from(aggregated.values())
        .filter((entry) => entry.quantity > 0)
        .sort((left, right) => {
            const leftName = String(left.characterName || '').toLowerCase();
            const rightName = String(right.characterName || '').toLowerCase();
            if (leftName !== rightName) {
                return leftName.localeCompare(rightName, window.getIndyHubLocale());
            }
            return left.characterId - right.characterId;
        });
}

function getCraftStockCharacterLocationBreakdownForLocations(typeId, locationKeys = []) {
    const normalizedFilters = normalizeCraftStockLocationFilters(locationKeys);
    const normalizedTypeId = String(Number(typeId) || 0);
    const sourceLocations = normalizedFilters.length > 0
        ? getCraftFilteredLocationEntries(normalizedFilters)
        : getCraftStockLocationEntries();

    const rows = [];
    sourceLocations.forEach((locationEntry) => {
        const locationName = String(locationEntry?.location_name || __('Unknown location')).trim() || __('Unknown location');
        (Array.isArray(locationEntry?.characters) ? locationEntry.characters : []).forEach((character) => {
            const quantity = Math.max(0, Math.floor(Number(character?.items_by_type?.[normalizedTypeId] || 0)));
            if (!(quantity > 0)) {
                return;
            }
            rows.push({
                characterId: Number(character?.character_id || 0) || 0,
                characterName: String(character?.character_name || character?.character_id || __('Unknown character')).trim() || __('Unknown character'),
                locationKey: String(locationEntry?.location_key || '').trim(),
                locationId: Number(locationEntry?.location_id || 0) || 0,
                locationName,
                quantity,
            });
        });
    });

    return rows.sort((left, right) => {
        const leftCharacter = String(left.characterName || '').toLowerCase();
        const rightCharacter = String(right.characterName || '').toLowerCase();
        if (leftCharacter !== rightCharacter) {
            return leftCharacter.localeCompare(rightCharacter, window.getIndyHubLocale());
        }
        const leftLocation = String(left.locationName || '').toLowerCase();
        const rightLocation = String(right.locationName || '').toLowerCase();
        if (leftLocation !== rightLocation) {
            return leftLocation.localeCompare(rightLocation, window.getIndyHubLocale());
        }
        return right.quantity - left.quantity;
    });
}

function openCraftStockBreakdownModal(typeId, itemName, locationKeys = []) {
    const modalEl = document.getElementById('stockCharacterLocationBreakdownModal');
    if (!modalEl || !(Number(typeId) > 0)) {
        return;
    }

    const titleEl = document.getElementById('stockCharacterLocationBreakdownModalLabel');
    const totalEl = document.getElementById('stockCharacterLocationBreakdownTotal');
    const emptyEl = document.getElementById('stockCharacterLocationBreakdownEmpty');
    const bodyEl = document.getElementById('stockCharacterLocationBreakdownRows');
    const breakdown = getCraftStockCharacterLocationBreakdownForLocations(typeId, locationKeys);
    const totalQty = breakdown.reduce((total, entry) => total + Math.max(0, Math.floor(Number(entry.quantity) || 0)), 0);

    if (titleEl) {
        titleEl.textContent = itemName
            ? `${__('Stock breakdown')}: ${itemName}`
            : __('Stock breakdown');
    }
    if (totalEl) {
        totalEl.textContent = formatInteger(totalQty);
    }
    if (emptyEl) {
        emptyEl.classList.toggle('d-none', breakdown.length > 0);
    }
    if (bodyEl) {
        bodyEl.innerHTML = breakdown.map((entry) => `
            <tr>
                <td>${escapeHtml(entry.characterName)}</td>
                <td>${escapeHtml(entry.locationName)}</td>
                <td class="text-end">${formatInteger(entry.quantity)}</td>
            </tr>
        `).join('');
    }

    if (window.bootstrap?.Modal && typeof window.bootstrap.Modal.getOrCreateInstance === 'function') {
        window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
    }
}

function getCraftFilteredStockAllocationSummary(typeId, requiredQty, locationKeys = [], stockAllocations = getCraftNormalizedStockAllocationsForCurrentPlan()) {
    const normalizedRequiredQty = Math.max(0, Math.ceil(Number(requiredQty) || 0));
    const availableQty = getCraftAvailableStockQtyForLocations(typeId, locationKeys);
    const requestedQty = Math.max(0, Math.floor(Number(stockAllocations[String(Number(typeId) || 0)] || 0)));
    const allocatedQty = Math.min(normalizedRequiredQty, availableQty, requestedQty);
    return {
        requiredQty: normalizedRequiredQty,
        availableQty,
        requestedQty,
        allocatedQty,
        remainingQty: Math.max(0, normalizedRequiredQty - allocatedQty),
        characters: getCraftStockCharacterBreakdownForLocations(typeId, locationKeys),
    };
}

function getCraftStockAllocationSummary(typeId, requiredQty, stockAllocations = getCraftNormalizedStockAllocationsForCurrentPlan()) {
    const normalizedRequiredQty = Math.max(0, Math.ceil(Number(requiredQty) || 0));
    const availableQty = getCraftAvailableStockQty(typeId);
    const requestedQty = Math.max(0, Math.floor(Number(stockAllocations[String(Number(typeId) || 0)] || 0)));
    const allocatedQty = Math.min(normalizedRequiredQty, availableQty, requestedQty);
    return {
        requiredQty: normalizedRequiredQty,
        availableQty,
        requestedQty,
        allocatedQty,
        remainingQty: Math.max(0, normalizedRequiredQty - allocatedQty),
        characters: getCraftStockCharacterBreakdown(typeId),
    };
}

function setCraftStockAllocation(typeId, quantity, options = {}) {
    const normalizedTypeId = String(Number(typeId) || 0);
    if (normalizedTypeId === '0') {
        return false;
    }

    const normalizedQuantity = Math.max(0, Math.floor(Number(quantity) || 0));
    const currentAllocations = getCraftStockAllocations();
    const currentQuantity = Math.max(0, Math.floor(Number(currentAllocations[normalizedTypeId] || 0)));
    if (currentQuantity === normalizedQuantity) {
        return false;
    }

    const nextAllocations = { ...currentAllocations };
    if (normalizedQuantity > 0) {
        nextAllocations[normalizedTypeId] = normalizedQuantity;
    } else {
        delete nextAllocations[normalizedTypeId];
    }
    window.craftBPFlags.stockAllocations = normalizeCraftStockAllocations(nextAllocations);

    if (options.refresh !== false) {
        refreshCraftStockAllocationSurfaces();
    }

    if (options.persist !== false) {
        persistCraftPageSessionState();
    }

    return true;
}

function updateFinancialStockRowsFromState() {
    const tableBody = document.getElementById('financialItemsBody');
    if (!tableBody || typeof applyFinancialRowStockState !== 'function') {
        return false;
    }

    const rowsByTypeId = new Map();
    tableBody.querySelectorAll('tr[data-type-id]').forEach((row) => {
        if (row.getAttribute('data-final-output') === 'true') {
            return;
        }
        const typeId = Number(row.getAttribute('data-type-id')) || 0;
        if (typeId > 0) {
            rowsByTypeId.set(typeId, row);
        }
    });

    if (rowsByTypeId.size === 0) {
        return false;
    }

    const stockAllocations = getCraftNormalizedStockAllocationsForCurrentPlan();
    getCraftSourceRequirementRows().forEach((item) => {
        const row = rowsByTypeId.get(Number(item.typeId) || 0);
        if (row) {
            applyFinancialRowStockState(row, item, stockAllocations);
        }
    });
    return true;
}

function refreshCraftStockAllocationSurfaces(options = {}) {
    const force = options.force !== false;
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.calculationRevision = (window.craftBPFlags.calculationRevision || 0) + 1;
    if (document.getElementById('stock-pane')?.classList.contains('active')) {
        // Quantities always come from SimulationAPI. Refresh hidden tables when
        // opened, instead of rebuilding every pane (and prices) on each click.
        window.SimulationAPI?.markTabsDirty?.(['materials', 'tree', 'financial', 'needed', 'cycles']);
        CRAFT_BP.planTreeDirty = true;
        updateStockManagementTabFromState(force);
        return;
    }
    if (typeof refreshTabsAfterStateChange === 'function') {
        refreshTabsAfterStateChange({ forceNeeded: force }).catch(() => {});
    } else {
        const fullFinancialRefresh = options.fullFinancialRefresh !== false;
        if (fullFinancialRefresh && typeof updateFinancialTabFromState === 'function') {
            updateFinancialTabFromState();
        } else {
            updateFinancialStockRowsFromState();
        }
        if (typeof updateStockManagementTabFromState === 'function') {
            updateStockManagementTabFromState(force);
        }
        if (typeof updateNeededTabFromState === 'function') {
            updateNeededTabFromState(force);
        }
    }
    if (typeof recalcFinancials === 'function') {
        recalcFinancials();
    }
}

function scheduleCraftStockAllocationSurfaceRefresh() {
    if (CRAFT_BP.stockAllocationRefreshScheduled) {
        CRAFT_BP.stockAllocationRefreshPending = true;
        return;
    }
    CRAFT_BP.stockAllocationRefreshScheduled = true;

    const tasks = [
        () => refreshCraftStockAllocationSurfaces({ force: true }),
        () => persistCraftPageSessionState(),
    ];

    const runNextTask = () => {
        const task = tasks.shift();
        if (!task) {
            CRAFT_BP.stockAllocationRefreshScheduled = false;
            if (CRAFT_BP.stockAllocationRefreshPending) {
                CRAFT_BP.stockAllocationRefreshPending = false;
                scheduleCraftStockAllocationSurfaceRefresh();
            }
            return;
        }
        task();
        window.setTimeout(runNextTask, 0);
    };

    window.setTimeout(runNextTask, 0);
}

function scheduleCraftStockAllocationCommit(typeId, quantity) {
    const normalizedTypeId = String(Number(typeId) || 0);
    if (normalizedTypeId === '0') {
        return;
    }

    CRAFT_BP.stockAllocationCommitQueue.set(
        normalizedTypeId,
        Math.max(0, Math.floor(Number(quantity) || 0))
    );

    if (CRAFT_BP.stockAllocationCommitScheduled) {
        return;
    }

    CRAFT_BP.stockAllocationCommitScheduled = true;
    window.setTimeout(flushCraftStockAllocationCommits, 0);
}

function flushCraftStockAllocationCommits() {
    CRAFT_BP.stockAllocationCommitScheduled = false;
    const queuedCommits = Array.from(CRAFT_BP.stockAllocationCommitQueue.entries());
    CRAFT_BP.stockAllocationCommitQueue.clear();
    const changed = queuedCommits.reduce((hasChanged, [queuedTypeId, queuedQuantity]) => (
        setCraftStockAllocation(queuedTypeId, queuedQuantity, { refresh: false, persist: false }) || hasChanged
    ), false);
    if (changed) {
        scheduleCraftStockAllocationSurfaceRefresh();
    }
}

function allocateCraftStockMaximum() {
    const { rows } = getCraftStockPlanningRows();
    const locations = getCraftSelectedStockLocationKeys();
    const availableRows = rows.map((item) => ({
        ...item,
        available: getCraftAvailableStockQtyForLocations(item.typeId, locations),
    })).filter((item) => item.available > 0);
    const allocations = new Map(Object.entries(getCraftProdStockAllocationsForCurrentPlan())
        .map(([typeId, quantity]) => [Number(typeId), quantity]));
    availableRows.filter((item) => item.rowKind === 'prod').forEach((item) => {
        allocations.set(item.typeId, Math.min(item.quantity, item.available));
    });

    // Let the demand engine account for stocked parents before allocating their
    // children. Commit the whole batch through the same path as manual inputs.
    const demand = window.SimulationAPI?.computeDemand?.({ stockAllocations: allocations });
    availableRows.forEach((item) => {
        const required = demand?.usableTree ? (demand.requirements.get(item.typeId) || 0) : item.quantity;
        scheduleCraftStockAllocationCommit(item.typeId, Math.min(required, item.available));
    });
}

function getCraftSourceRequirementRows() {
    const api = window.SimulationAPI;
    if (!api || typeof api.getFinancialItems !== 'function') {
        return [];
    }

    // NOTE: Items returned by getFinancialItems() are leafNeeds + buyCraftables.
    // Final-outputs are only present here when the user explicitly toggled them
    // to 'buy' mode (e.g. project workspace items set to all-buy). They MUST
    // appear as buy rows so their purchase cost is summed into Total Material
    // Cost. They will also remain as revenue rows (final-outputs are rendered
    // separately) which is correct: cost = buy price, revenue = sale price.
    const aggregated = new Map();
    const items = api.getFinancialItems() || [];

    items.forEach((item) => {
        const typeId = Number(item.typeId ?? item.type_id) || 0;
        if (!typeId) {
            return;
        }
        const quantity = Math.ceil(Number(item.quantity ?? item.qty ?? 0));
        if (quantity <= 0) {
            return;
        }
        const existing = aggregated.get(typeId) || {
            typeId,
            typeName: item.typeName || item.type_name || '',
            quantity: 0,
            marketGroup: item.marketGroup || item.market_group || '',
        };
        existing.quantity += quantity;
        if (!existing.marketGroup && (item.marketGroup || item.market_group)) {
            existing.marketGroup = item.marketGroup || item.market_group || '';
        }
        aggregated.set(typeId, existing);
    });

    const ordering = getDashboardMaterialsOrdering();
    return Array.from(aggregated.values()).sort((a, b) => {
        const typeA = Number(a.typeId) || 0;
        const typeB = Number(b.typeId) || 0;

        const dashboardA = ordering.itemOrder.get(typeA);
        const dashboardB = ordering.itemOrder.get(typeB);
        const groupA = a.marketGroup || ordering.fallbackGroupName;
        const groupB = b.marketGroup || ordering.fallbackGroupName;

        const groupIdxA = dashboardA ? dashboardA.groupIdx : (ordering.groupOrder.has(groupA) ? ordering.groupOrder.get(groupA) : Number.POSITIVE_INFINITY);
        const groupIdxB = dashboardB ? dashboardB.groupIdx : (ordering.groupOrder.has(groupB) ? ordering.groupOrder.get(groupB) : Number.POSITIVE_INFINITY);
        if (groupIdxA !== groupIdxB) {
            return groupIdxA - groupIdxB;
        }

        const itemIdxA = dashboardA ? dashboardA.itemIdx : Number.POSITIVE_INFINITY;
        const itemIdxB = dashboardB ? dashboardB.itemIdx : Number.POSITIVE_INFINITY;
        if (itemIdxA !== itemIdxB) {
            return itemIdxA - itemIdxB;
        }

        const groupCmp = String(groupA).localeCompare(String(groupB), window.getIndyHubLocale(), { sensitivity: 'base' });
        if (groupCmp !== 0) {
            return groupCmp;
        }
        return String(a.typeName).localeCompare(String(b.typeName), window.getIndyHubLocale(), { sensitivity: 'base' });
    });
}

function collectCraftStockDecisionModeSets() {
    const parentLockedTypeIds = new Set();
    const directBuyTypeIds = new Set();

    document.querySelectorAll('input.mat-switch[data-type-id]').forEach((switchEl) => {
        const typeId = Number(switchEl.getAttribute('data-type-id')) || 0;
        if (!(typeId > 0)) {
            return;
        }

        const isUseless = switchEl.dataset.fixedMode === 'useless' || switchEl.dataset.userState === 'useless';
        if (isUseless) {
            return;
        }

        const isLockedByParent = switchEl.dataset.lockedByParent === 'true' && switchEl.disabled;
        if (isLockedByParent) {
            parentLockedTypeIds.add(typeId);
            return;
        }

        if (!switchEl.checked) {
            directBuyTypeIds.add(typeId);
        }
    });

    const explicitBuyTypeIds = new Set(
        (typeof getCurrentBuyTypeIds === 'function' ? getCurrentBuyTypeIds() : [])
            .map((typeId) => Number(typeId) || 0)
            .filter((typeId) => typeId > 0)
            .filter((typeId) => !parentLockedTypeIds.has(typeId))
    );
    directBuyTypeIds.forEach((typeId) => explicitBuyTypeIds.add(typeId));

    return {
        parentLockedTypeIds,
        directBuyTypeIds,
        explicitBuyTypeIds,
    };
}

function getCraftStockPlanningRows() {
    const cyclesSummary = getCraftProductionCyclesSummary();
    const requirements = window.SimulationAPI?.computeDemand?.().requirements;
    const { parentLockedTypeIds, explicitBuyTypeIds } = collectCraftStockDecisionModeSets();

    const buyRows = getCraftSourceRequirementRows().map((item) => ({
        ...item,
        rowKind: 'buy',
    }));
    const buyTypeIdSet = new Set(
        buyRows
            .map((item) => Number(item.typeId) || 0)
            .filter((typeId) => typeId > 0)
    );

    explicitBuyTypeIds.forEach((typeId) => {
        if (buyTypeIdSet.has(typeId)) {
            return;
        }

        const entry = cyclesSummary[String(typeId)] || cyclesSummary[typeId] || null;
        if (!entry) {
            return;
        }

        const quantity = Math.max(0, Math.ceil(Number(entry.total_needed || entry.totalNeeded || 0))) || 0;
        if (!(quantity > 0)) {
            return;
        }

        buyRows.push({
            typeId,
            typeName: String(entry.type_name || entry.typeName || typeId),
            quantity,
            marketGroup: String(entry.market_group || entry.marketGroup || ''),
            rowKind: 'buy',
        });
        buyTypeIdSet.add(typeId);
    });

    const prodRows = Object.values(cyclesSummary)
        .map((entry) => {
            const typeId = Number(entry?.type_id || entry?.typeId || 0) || 0;
            if (!(typeId > 0)) {
                return null;
            }
            if (parentLockedTypeIds.has(typeId) || explicitBuyTypeIds.has(typeId) || buyTypeIdSet.has(typeId)) {
                return null;
            }

            // Production cycle quantities already exclude allocated stock. The
            // Stock tab needs the gross requirement so it only subtracts once.
            const quantity = Math.max(0, Math.ceil(Number(requirements?.get(typeId) ?? entry?.total_needed ?? entry?.totalNeeded ?? 0))) || 0;
            if (!(quantity > 0)) {
                return null;
            }

            return {
                typeId,
                typeName: String(entry?.type_name || entry?.typeName || typeId),
                quantity,
                marketGroup: String(entry?.market_group || entry?.marketGroup || ''),
                rowKind: 'prod',
            };
        })
        .filter(Boolean);

    return {
        buyRows,
        prodRows,
        rows: [...buyRows, ...prodRows],
        explicitBuyTypeIds,
        parentLockedTypeIds,
    };
}

function getCraftProdStockAllocationsForCurrentPlan() {
    const { parentLockedTypeIds, explicitBuyTypeIds } = collectCraftStockDecisionModeSets();
    const filtered = {};

    Object.entries(getCraftStockAllocations()).forEach(([typeId, quantity]) => {
        const numericTypeId = Number(typeId) || 0;
        if (!(numericTypeId > 0)) {
            return;
        }
        if (parentLockedTypeIds.has(numericTypeId) || explicitBuyTypeIds.has(numericTypeId)) {
            return;
        }
        const availableQty = getCraftAvailableStockQty(typeId);
        const clampedQty = Math.min(availableQty, Math.max(0, Math.floor(Number(quantity) || 0)));
        if (typeId !== '0' && clampedQty > 0) {
            filtered[typeId] = clampedQty;
        }
    });

    return filtered;
}

function collectCraftStockAllocationsFromDom() {
    const nextAllocations = {};
    document.querySelectorAll('.craft-stock-allocation-input[data-type-id]').forEach((input) => {
        const typeId = String(Number(input.getAttribute('data-type-id')) || 0);
        const quantity = Math.max(0, Math.floor(Number(input.value) || 0));
        if (typeId !== '0' && quantity > 0) {
            nextAllocations[typeId] = quantity;
        }
    });
    return normalizeCraftStockAllocations(nextAllocations);
}

function collectFuzzworkPriceSnapshot() {
    const snapshot = {};
    const prices = getSimulationPricesMap();

    prices.forEach((value, key) => {
        const typeId = Number(key) || 0;
        if (!(typeId > 0)) {
            return;
        }
        snapshot[String(typeId)] = Number(value?.fuzzwork) || 0;
    });

    return snapshot;
}

function applyManualPriceOverrides(overrides) {
    (Array.isArray(overrides) ? overrides : []).forEach((entry) => {
        const typeId = Number(entry?.typeId || entry?.type_id || 0) || 0;
        const priceType = String(entry?.priceType || entry?.price_type || '').trim();
        if (!(typeId > 0) || (priceType !== 'real' && priceType !== 'sale')) {
            return;
        }

        const value = Number.parseFloat(entry?.value) || 0;
        if (!(value > 0)) {
            return;
        }
        if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
            window.SimulationAPI.setPrice(typeId, priceType, value);
        }

        const selector = priceType === 'sale'
            ? `.sale-price-unit[data-type-id="${typeId}"]`
            : `.real-price[data-type-id="${typeId}"]`;
        const input = document.querySelector(selector);
        if (!input) {
            return;
        }

        input.value = value.toFixed(2);
        updatePriceInputManualState(input, true);
    });
}

function collectStructureAssignments() {
    if (!window.SimulationAPI || typeof window.SimulationAPI.getState !== 'function') {
        return [];
    }

    const state = window.SimulationAPI.getState() || {};
    return Array.from(mapLikeToMap(state.structureAssignments).entries())
        .map(([typeId, structureId]) => ({
            typeId: Number(typeId) || 0,
            structureId: Number(structureId) || 0,
        }))
        .filter((entry) => entry.typeId > 0 && entry.structureId > 0);
}

function applyStructureAssignments(assignments) {
    if (!window.SimulationAPI || typeof window.SimulationAPI.setStructureAssignment !== 'function') {
        return;
    }

    let changed = false;
    (Array.isArray(assignments) ? assignments : []).forEach((entry) => {
        const typeId = Number(entry?.typeId || entry?.type_id || 0) || 0;
        const structureId = Number(entry?.structureId || entry?.structure_id || 0) || 0;
        if (typeId > 0 && structureId > 0) {
            changed = window.SimulationAPI.setStructureAssignment(typeId, structureId) || changed;
        }
    });
    if (changed) {
        refreshPlanTreeAfterStructureAssignment();
    }
}

function isConfigurePaneHydrated() {
    const pane = document.getElementById('configure-pane');
    return Boolean(pane && pane.dataset.configHydrated === 'true');
}

function buildDefaultMETEConfig() {
    const config = {
        mainME: 0,
        mainTE: 0,
        blueprintConfigs: {}
    };
    const currentBpId = Number(getCurrentBlueprintTypeId() || 0) || 0;
    const blueprintConfigs = Array.isArray(window.BLUEPRINT_DATA?.page?.blueprint_configs)
        ? window.BLUEPRINT_DATA.page.blueprint_configs
        : [];

    blueprintConfigs.forEach((bp) => {
        const typeId = Number(bp?.type_id || 0) || 0;
        if (!(typeId > 0)) {
            return;
        }

        const me = Math.max(0, Math.min(parseInt(bp?.material_efficiency, 10) || 0, 10));
        const te = Math.max(0, Math.min(parseInt(bp?.time_efficiency, 10) || 0, 20));
        config.blueprintConfigs[String(typeId)] = { me, te };

        if (typeId === currentBpId) {
            config.mainME = me;
            config.mainTE = te;
        }
    });

    return config;
}

function normalizeMETEConfig(rawConfig) {
    const fallback = buildDefaultMETEConfig();
    const source = rawConfig && typeof rawConfig === 'object' ? rawConfig : {};
    const normalized = {
        mainME: fallback.mainME,
        mainTE: fallback.mainTE,
        blueprintConfigs: { ...fallback.blueprintConfigs }
    };
    const currentBpId = Number(getCurrentBlueprintTypeId() || 0) || 0;

    Object.entries(source.blueprintConfigs || {}).forEach(([typeId, bpConfig]) => {
        normalized.blueprintConfigs[String(typeId)] = {
            me: Math.max(0, Math.min(parseInt(bpConfig?.me, 10) || 0, 10)),
            te: Math.max(0, Math.min(parseInt(bpConfig?.te, 10) || 0, 20)),
        };
    });

    if (currentBpId > 0 && normalized.blueprintConfigs[String(currentBpId)]) {
        normalized.mainME = normalized.blueprintConfigs[String(currentBpId)].me;
        normalized.mainTE = normalized.blueprintConfigs[String(currentBpId)].te;
    } else {
        normalized.mainME = Math.max(0, Math.min(parseInt(source.mainME, 10) || normalized.mainME || 0, 10));
        normalized.mainTE = Math.max(0, Math.min(parseInt(source.mainTE, 10) || normalized.mainTE || 0, 20));
    }

    return normalized;
}

function applyMETEConfigToInputs(config) {
    if (!isConfigurePaneHydrated()) {
        return false;
    }

    const normalized = normalizeMETEConfig(config);
    Object.entries(normalized.blueprintConfigs || {}).forEach(([typeId, bpConfig]) => {
        const meInput = document.querySelector(`#configure-pane input[name="me_${typeId}"]`);
        const teInput = document.querySelector(`#configure-pane input[name="te_${typeId}"]`);
        if (meInput) {
            meInput.value = String(bpConfig.me);
        }
        if (teInput) {
            teInput.value = String(bpConfig.te);
        }
    });

    return true;
}

function applyDeferredCraftBlueprintInputState() {
    window.craftBPFlags = window.craftBPFlags || {};
    if (!isConfigurePaneHydrated()) {
        return false;
    }

    if (window.craftBPFlags.pendingMETEConfig) {
        applyMETEConfigToInputs(window.craftBPFlags.pendingMETEConfig);
    }

    if (Array.isArray(window.craftBPFlags.pendingBlueprintCopyRequests)) {
        applyBlueprintCopyRequestState(window.craftBPFlags.pendingBlueprintCopyRequests);
    }

    return true;
}

function collectBlueprintCopyRequestState() {
    if (!isConfigurePaneHydrated()) {
        return Array.isArray(window.craftBPFlags?.pendingBlueprintCopyRequests)
            ? window.craftBPFlags.pendingBlueprintCopyRequests
            : [];
    }

    return Array.from(document.querySelectorAll('select[id^="bpCopySelect"]')).map((select) => {
        const match = String(select.id || '').match(/^bpCopySelect(\d+)$/);
        const typeId = match ? (Number(match[1]) || 0) : 0;
        if (!(typeId > 0)) {
            return null;
        }

        const runsInput = document.getElementById(`bpRunsRequested${typeId}`);
        const copiesInput = document.getElementById(`bpCopiesRequested${typeId}`);
        return {
            typeId,
            selectValue: String(select.value || ''),
            runs: Math.max(1, parseInt(runsInput?.value || '1', 10) || 1),
            copies: Math.max(1, parseInt(copiesInput?.value || '1', 10) || 1),
        };
    }).filter(Boolean);
}

function applyBlueprintCopyRequestState(items) {
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.pendingBlueprintCopyRequests = Array.isArray(items) ? items : [];

    if (!isConfigurePaneHydrated()) {
        return;
    }

    (Array.isArray(items) ? items : []).forEach((entry) => {
        const typeId = Number(entry?.typeId || entry?.type_id || 0) || 0;
        if (!(typeId > 0)) {
            return;
        }

        const select = document.getElementById(`bpCopySelect${typeId}`);
        const runsInput = document.getElementById(`bpRunsRequested${typeId}`);
        const copiesInput = document.getElementById(`bpCopiesRequested${typeId}`);
        if (select && entry?.selectValue != null) {
            select.value = String(entry.selectValue);
        }
        if (runsInput) {
            runsInput.value = String(Math.max(1, parseInt(entry?.runs, 10) || 1));
        }
        if (copiesInput) {
            copiesInput.value = String(Math.max(1, parseInt(entry?.copies, 10) || 1));
        }
    });
}

function collectCraftPageSessionState() {
    return {
        buyTypeIds: getCurrentBuyTypeIds(),
        // Persist the raw user intent for stock allocations rather than the
        // current-plan-clamped view. Otherwise an allocation on an
        // intermediate that is not currently required (because of a runs
        // change, a buy/prod toggle, or a stale character stock snapshot)
        // would be silently zeroed out and dropped from the DB on save.
        // Display-time clamping still happens via
        // getCraftStockAllocationSummary() so the visible allocated qty is
        // always coherent with the current plan.
        stockAllocations: normalizeCraftStockAllocations(getCraftStockAllocations()),
        stockLocationFilters: normalizeCraftStockLocationFilters(getCraftSelectedStockLocationKeys()),
        runs: Math.max(1, parseInt(document.getElementById('runsInput')?.value || '1', 10) || 1),
        finalOutputQuantities: collectFinalOutputQuantityState(),
        activeBlueprintTab: getCurrentActiveBlueprintTab() || 'materials',
        manualPrices: collectManualPriceOverrides(),
        fuzzworkPrices: collectFuzzworkPriceSnapshot(),
        simulationName: String(document.getElementById('simulationName')?.value || ''),
        decisionBuyTolerance: String(document.getElementById('decisionBuyToleranceInput')?.value || ''),
        extraCostRows: collectFinancialExtraCostRows(),
        marketFees: getMarketFeeState(),
        revenueMode: getRevenueMode(),
        revenueTotalOverride: getRevenueTotalOverride(),
        outputGroupRevenueOverrides: getOutputGroupRevenueOverrides(),
        meTeConfig: getCurrentMETEConfig(),
        copyRequests: collectBlueprintCopyRequestState(),
        structure: {
            motherSystemInput: String(document.getElementById('structureMotherSystemInput')?.value || ''),
            selectedSolarSystemId: Number(structureMotherSystemState.selectedSolarSystemId || 0) || null,
            selectedSolarSystemName: String(structureMotherSystemState.selectedSolarSystemName || ''),
            assignments: collectStructureAssignments(),
        },
        pendingWorkspaceRefresh: Boolean(window.craftBPFlags?.hasPendingWorkspaceRefresh || window.craftBPFlags?.hasPendingMETEChanges),
        pendingWorkspaceSourceTab: String(window.craftBPFlags?.pendingWorkspaceSourceTab || ''),
        use_corp_blueprints: (() => {
            const toggle = document.getElementById('useCorpBlueprintsToggle');
            return toggle ? toggle.checked : false;
        })(),
        updatedAt: Date.now(),
    };
}

function applyCraftPageSessionState(parsedState) {
    if (!parsedState || typeof parsedState !== 'object') {
        return false;
    }

    const buyTypeIds = Array.isArray(parsedState?.buyTypeIds) ? parsedState.buyTypeIds : [];
    craftBPDebugLog('[CraftCache] Applying craft tree session state', parsedState);

    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.restoringSessionState = true;
    window.craftBPFlags.restoredSessionState = parsedState;
    window.craftBPFlags.pendingBuyTypeIds = buyTypeIds;
    window.craftBPFlags.pendingFinalOutputQuantities = normalizeFinalOutputQuantityEntries(parsedState?.finalOutputQuantities);
    window.craftBPFlags.stockAllocations = normalizeCraftStockAllocations(parsedState?.stockAllocations);
    window.craftBPFlags.stockLocationFilters = normalizeCraftStockLocationFilters(parsedState?.stockLocationFilters);
    window.craftBPFlags.revenueMode = normalizeRevenueMode(parsedState?.revenueMode);
    window.craftBPFlags.revenueTotalOverride = normalizeRevenueTotalOverride(parsedState?.revenueTotalOverride);
    window.craftBPFlags.outputGroupRevenueOverrides = normalizeOutputGroupRevenueOverrides(parsedState?.outputGroupRevenueOverrides);
    window.craftBPFlags.marketFees = normalizeMarketFeeState(
        parsedState?.marketFees,
        { preferSavedBroker: true }
    );

    applyCraftPageRunsValue(parsedState?.runs);
    applyFinalOutputQuantitiesToInputs(window.craftBPFlags.pendingFinalOutputQuantities);
    if (parsedState?.meTeConfig) {
        window.craftBPFlags.pendingMETEConfig = normalizeMETEConfig(parsedState.meTeConfig);
        applyMETEConfigToInputs(window.craftBPFlags.pendingMETEConfig);
    }
    applyBuyCraftStateFromBuyDecisions(buyTypeIds, {
        refreshTabs: false,
        refreshSimulation: false,
    });
    if (parsedState?.activeBlueprintTab) {
        if (parsedState.activeBlueprintTab === 'financial') {
            showCraftMainTab('buy');
        } else if (parsedState.activeBlueprintTab === 'stock') {
            showCraftMainTab('stock');
        } else if (parsedState.activeBlueprintTab === 'cycles') {
            showCraftMainTab('build');
        }
        showBlueprintSubTab(parsedState.activeBlueprintTab);
    }
    applyManualPriceOverrides(parsedState?.manualPrices);

    const simulationNameInput = document.getElementById('simulationName');
    if (simulationNameInput && parsedState?.simulationName != null) {
        simulationNameInput.value = String(parsedState.simulationName);
    }

    const decisionToleranceInput = document.getElementById('decisionBuyToleranceInput');
    if (decisionToleranceInput && parsedState?.decisionBuyTolerance != null) {
        decisionToleranceInput.value = String(parsedState.decisionBuyTolerance);
    }

    applyFinancialExtraCostRows(parsedState?.extraCostRows);

    if (typeof applyMarketFeeStateToInputs === 'function') {
        applyMarketFeeStateToInputs();
    }

    applyBlueprintCopyRequestState(parsedState?.copyRequests);

    const structureInput = document.getElementById('structureMotherSystemInput');
    if (structureInput && parsedState?.structure?.motherSystemInput != null) {
        structureInput.value = String(parsedState.structure.motherSystemInput);
    }

    if (parsedState?.structure) {
        structureMotherSystemState.selectedSolarSystemId = Number(parsedState.structure.selectedSolarSystemId || 0) || null;
        structureMotherSystemState.selectedSolarSystemName = String(parsedState.structure.selectedSolarSystemName || parsedState.structure.motherSystemInput || '');
        applyStructureAssignments(parsedState.structure.assignments);
    }

    if (window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
        window.SimulationAPI.refreshFromDom();
    }

    // Sync the revenue-mode UI controls with the freshly restored values
    // (idempotent: also re-applied by initializeRevenueModeControls when the
    // financial tab is initialized later in the bootstrap sequence).
    if (typeof applyRevenueModeToInputs === 'function') {
        applyRevenueModeToInputs();
    }

    const payloadWorkspaceState = window.BLUEPRINT_DATA?.workspace_state;
    const shouldRestorePendingWorkspaceRefresh = Boolean(
        parsedState?.pendingWorkspaceRefresh
        && payloadWorkspaceState?.pendingWorkspaceRefresh
    );

    if (shouldRestorePendingWorkspaceRefresh) {
        window.craftBPFlags.hasPendingWorkspaceRefresh = true;
        window.craftBPFlags.hasPendingMETEChanges = true;
        window.craftBPFlags.pendingWorkspaceSourceTab = String(parsedState.pendingWorkspaceSourceTab || '');
    } else {
        window.craftBPFlags.hasPendingWorkspaceRefresh = false;
        window.craftBPFlags.hasPendingMETEChanges = false;
        delete window.craftBPFlags.pendingWorkspaceSourceTab;
        delete window.craftBPFlags.pendingWorkspaceTargetTab;
    }
    updatePendingWorkspaceRefreshNotice();

    // Restore corp BP toggle state
    if (parsedState?.use_corp_blueprints != null) {
        const corpToggle = document.getElementById('useCorpBlueprintsToggle');
        if (corpToggle) {
            corpToggle.checked = Boolean(parsedState.use_corp_blueprints);
        }
    }

    window.craftBPFlags.restoringSessionState = false;
    return true;
}

function applyBuyCraftStateFromBuyDecisions(buyDecisions, options = {}) {
    const shouldRefreshSimulation = options.refreshSimulation !== false;
    const shouldRefreshTabs = options.refreshTabs !== false;
    const normalizedBuyDecisions = new Set(
        (Array.isArray(buyDecisions) ? buyDecisions : [])
            .map((typeId) => String(typeId || '').trim())
            .filter((typeId) => typeId)
    );

    if (window.SimulationAPI && typeof window.SimulationAPI.setSwitchState === 'function') {
        const seenTypeIds = new Set();
        const simulationState = typeof window.SimulationAPI.getState === 'function'
            ? window.SimulationAPI.getState()
            : null;
        const switchStateMap = simulationState?.switches;
        if (switchStateMap && typeof switchStateMap.forEach === 'function') {
            switchStateMap.forEach((entry, typeId) => {
                const numericTypeId = Number(typeId) || 0;
                if (!(numericTypeId > 0)) {
                    return;
                }
                const currentState = entry && typeof entry === 'object' ? entry.state : entry;
                if (currentState === 'useless') {
                    seenTypeIds.add(String(numericTypeId));
                    return;
                }
                const nextState = normalizedBuyDecisions.has(String(numericTypeId)) ? 'buy' : 'prod';
                window.SimulationAPI.setSwitchState(numericTypeId, nextState);
                seenTypeIds.add(String(numericTypeId));
            });
        }
        normalizedBuyDecisions.forEach((typeId) => {
            if (!seenTypeIds.has(String(typeId))) {
                window.SimulationAPI.setSwitchState(typeId, 'buy');
            }
        });
    }

    document.querySelectorAll('.mat-switch').forEach(function (switchEl) {
        if (switchEl.dataset.fixedMode === 'useless') {
            switchEl.dataset.userState = 'useless';
            switchEl.checked = false;
            updateSwitchLabel(switchEl);
            return;
        }

        const typeId = String(switchEl.getAttribute('data-type-id') || '').trim();
        const isBuy = typeId && normalizedBuyDecisions.has(typeId);
        switchEl.dataset.userState = isBuy ? 'buy' : 'prod';
        switchEl.checked = !isBuy;
        updateSwitchLabel(switchEl);
    });

    if (typeof window.refreshTreeSwitchHierarchy === 'function') {
        window.refreshTreeSwitchHierarchy();
    }
    if (shouldRefreshSimulation && window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
        window.SimulationAPI.refreshFromDom();
    }
    if (shouldRefreshTabs) {
        refreshTabsAfterStateChange(options.refreshTabOptions || {}).catch(() => {});
    }
}

function restoreCraftPageSessionState() {
    const storageKey = getCraftPageSessionStorageKey();

    if (!isCraftPageReloadNavigation()) {
        withCraftPageSessionStorage((storage) => {
            storage.removeItem(storageKey);
            storage.removeItem(getCraftPageMETEStorageKey());
        });
        return false;
    }

    try {
        const rawState = withCraftPageSessionStorage((storage) => storage.getItem(storageKey));
        if (!rawState) {
            return false;
        }
        const parsedState = JSON.parse(rawState);
        return applyCraftPageSessionState(parsedState);
    } catch (error) {
        console.error('[IndyHub] Failed to restore craft page session state', error);
        if (window.craftBPFlags) {
            window.craftBPFlags.restoringSessionState = false;
        }
        return false;
    }
}

function persistCraftPageSessionState() {
    try {
        if (window.craftBPFlags?.restoringSessionState) {
            return;
        }

        const sessionState = collectCraftPageSessionState();

        withCraftPageSessionStorage((storage) => {
            storage.setItem(
                getCraftPageSessionStorageKey(),
                JSON.stringify(sessionState)
            );
        });

        document.dispatchEvent(new CustomEvent('CraftBP:sessionStateChanged', {
            detail: {
                state: sessionState,
            }
        }));
    } catch (error) {
        craftBPDebugLog('[CraftCache] Failed to persist craft page session state', error);
    }
}

function initializeCraftPageSessionPersistence() {
    const persistOnChange = () => persistCraftPageSessionState();

    const runsInput = document.getElementById('runsInput');
    if (runsInput && runsInput.dataset.sessionPersistenceAttached !== 'true') {
        runsInput.addEventListener('input', persistOnChange);
        runsInput.addEventListener('change', persistOnChange);
        runsInput.dataset.sessionPersistenceAttached = 'true';
    }

    const simulationNameInput = document.getElementById('simulationName');
    if (simulationNameInput && simulationNameInput.dataset.sessionPersistenceAttached !== 'true') {
        simulationNameInput.addEventListener('input', persistOnChange);
        simulationNameInput.addEventListener('change', persistOnChange);
        simulationNameInput.dataset.sessionPersistenceAttached = 'true';
    }

    const decisionToleranceInput = document.getElementById('decisionBuyToleranceInput');
    if (decisionToleranceInput && decisionToleranceInput.dataset.sessionPersistenceAttached !== 'true') {
        decisionToleranceInput.addEventListener('input', persistOnChange);
        decisionToleranceInput.addEventListener('change', persistOnChange);
        decisionToleranceInput.dataset.sessionPersistenceAttached = 'true';
    }

    if (document.body && document.body.dataset.blueprintSessionPersistenceAttached !== 'true') {
        document.addEventListener('input', (event) => {
            const target = event.target;
            if (!target || !target.id) {
                return;
            }
            if (/^(bpCopySelect|bpRunsRequested|bpCopiesRequested)\d+$/.test(target.id)) {
                persistOnChange();
            }
        }, true);
        document.addEventListener('change', (event) => {
            const target = event.target;
            if (!target || !target.id) {
                return;
            }
            if (/^(bpCopySelect|bpRunsRequested|bpCopiesRequested)\d+$/.test(target.id)) {
                persistOnChange();
            }
        }, true);
        document.body.dataset.blueprintSessionPersistenceAttached = 'true';
    }

    document.querySelectorAll('#bpTabs .nav-link').forEach((button) => {
        if (button.dataset.sessionPersistenceAttached === 'true') {
            return;
        }
        button.addEventListener('shown.bs.tab', persistOnChange);
        button.dataset.sessionPersistenceAttached = 'true';
    });
}

/**
 * Public API for configuration
 */
window.CraftBP = {
    init: function(config) {
        CRAFT_BP.fuzzworkUrl = config.fuzzworkPriceUrl;
        CRAFT_BP.productTypeId = config.productTypeId;

        // Initialize financial calculations after configuration
        return initializeFinancialCalculations();
    },

    loadFuzzworkPrices: function(typeIds) {
        return fetchAllPrices(typeIds);
    },

    refreshFinancials: function() {
        if (window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
            window.SimulationAPI.refreshFromDom();
        }
        recalcFinancials();
    },

    refreshTabs: function(options = {}) {
        refreshTabsAfterStateChange(options);
    },

    persistSessionState: function() {
        persistCraftPageSessionState();
    },

    recalculate: function(options = {}) {
        return recalculateBlueprintWorkspace(options);
    },

    queueRecalculate: function(options = {}) {
        return queueBlueprintWorkspaceRecalculation(options);
    },

    markPendingWorkspaceRefresh: function(sourceTabName = '') {
        markPendingWorkspaceRefresh({ sourceTabName });
        persistCraftPageSessionState();
    },

    clearPendingWorkspaceRefresh: function() {
        clearPendingWorkspaceRefresh();
    },

    markPriceOverride: function(element, isManual = true) {
        updatePriceInputManualState(element, isManual);
    },

    pushStatus: function(message, variant = 'info') {
        const event = new CustomEvent('CraftBP:status', {
            detail: {
                message,
                variant
            }
        });
        document.dispatchEvent(event);
    },

    collectSessionState: function() {
        // A save can arrive before the deferred stock input batch runs.
        if (CRAFT_BP.stockAllocationCommitScheduled) {
            flushCraftStockAllocationCommits();
        }
        return collectCraftPageSessionState();
    },

    applySessionState: function(state) {
        return applyCraftPageSessionState(state);
    }
};

/**
 * Initialize the application
 */
document.addEventListener('DOMContentLoaded', function() {
    if (window.CraftBPLoading && typeof window.CraftBPLoading.stepBootstrap === 'function') {
        window.CraftBPLoading.stepBootstrap('loading-interface', {
            detail: __('Restoring your session and preparing the workspace interface.'),
            message: __('Preparing production workspace'),
        });
    }

    const scheduleStartupPhase = (callback) => {
        if (typeof window.requestAnimationFrame === 'function') {
            window.requestAnimationFrame(() => window.setTimeout(callback, 0));
            return;
        }
        window.setTimeout(callback, 0);
    };
    const startupPhases = [
        () => {
            updateSelectedStructureCalculationWarning();
            // Capture the initial dashboard Materials ordering before any UI updates replace the markup.
            try {
                getDashboardMaterialsOrdering();
            } catch (e) {
                // ignore
            }
            initializeBlueprintIcons();
            initializeCollapseHandlers();
        },
        () => {
            initializeBuyCraftSwitches();
            initializeDecisionStrategyTab();
        },
        () => {
            initializeCraftPageSessionPersistence();
            if (!restoreCraftPageSessionState()) {
                restoreBuyCraftStateFromURL();
            }
            initializeStructureMotherSystemControls();
        },
        () => {
            if (window.CraftBPLoading && typeof window.CraftBPLoading.stepBootstrap === 'function') {
                window.CraftBPLoading.stepBootstrap('loading-interface', {
                    detail: __('Opening the main workspace view.'),
                    message: __('Loading workspace...'),
                });
            }
            hydrateVisibleCraftStartupTab();
        },
        () => {
            persistCraftPageSessionState();
            syncCraftBrowserUrl();
        },
    ];
    const runStartupPhase = (index) => {
        if (index >= startupPhases.length) {
            return;
        }
        startupPhases[index]();
        scheduleStartupPhase(() => runStartupPhase(index + 1));
    };

    scheduleStartupPhase(() => runStartupPhase(0));
    // Financial calculations will be initialized via CraftBP.init()
});

/**
 * Initialize blueprint icon error handling
 */
function initializeBlueprintIcons() {
    document.querySelectorAll('.blueprint-icon img').forEach(function(img) {
        img.onerror = function() {
            this.style.display = 'none';
            if (this.nextElementSibling) {
                this.nextElementSibling.style.display = 'flex';
            }
        };
    });
}

/**
 * Initialize buy/craft switch handlers for material tree
 * DISABLED - Now handled by template event listeners to prevent page reloads
 */
function initializeBuyCraftSwitches() {
    const switchRoot = document.getElementById('decisionStrategySection') || document.getElementById('tab-tree');
    if (!switchRoot) {
        return;
    }

    if (switchRoot.dataset.switchesInitialized === 'true') {
        refreshTreeSwitchHierarchy();
        return;
    }
    switchRoot.dataset.switchesInitialized = 'true';

    window.refreshTreeSwitchHierarchy = refreshTreeSwitchHierarchy;

    const switches = getDecisionSwitchElements();
    switches.forEach(sw => {
        if (!sw.dataset.userState) {
            if (sw.disabled && sw.closest('.mat-switch-group')?.querySelector('.mode-label')?.textContent?.trim().toLowerCase() === 'useless') {
                sw.dataset.userState = 'useless';
                sw.dataset.fixedMode = 'useless';
            } else {
                sw.dataset.userState = sw.checked ? 'prod' : 'buy';
            }
        }
        if (!sw.dataset.parentLockDepth) {
            sw.dataset.parentLockDepth = '0';
        }
        if (!sw.dataset.lockedByParent) {
            sw.dataset.lockedByParent = 'false';
        }
        if (!sw.dataset.initialUserDisabled) {
            sw.dataset.initialUserDisabled = sw.disabled ? 'true' : 'false';
        }
        updateSwitchLabel(sw);
    });

    refreshTreeSwitchHierarchy();

    switchRoot.addEventListener('change', handleTreeSwitchChange, true);
}

function handleTreeSwitchChange(event) {
    const switchEl = event.target;
    if (!switchEl || !switchEl.classList || !switchEl.classList.contains('mat-switch')) {
        return;
    }

    if (switchEl.disabled || switchEl.dataset.fixedMode === 'useless') {
        event.preventDefault();
        return;
    }

    const newState = switchEl.checked ? 'prod' : 'buy';
    switchEl.dataset.userState = newState;
    updateSwitchLabel(switchEl);

    refreshTreeSwitchHierarchy();

    if (window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
        window.SimulationAPI.refreshFromDom();
    }

    refreshTabsAfterStateChange().catch(() => {});
}

function refreshTreeSwitchHierarchy() {
    getDecisionSwitchElements().forEach(applyParentLockState);
    updateTreeModeBadges();
}

if (typeof window !== 'undefined' && !window.refreshTreeSwitchHierarchy) {
    window.refreshTreeSwitchHierarchy = refreshTreeSwitchHierarchy;
}

function applyParentLockState(switchEl) {
    const group = switchEl.closest('.mat-switch-group');
    const toggleContainer = group ? group.querySelector('.form-switch') : null;
    const isFixedUseless = switchEl.dataset.fixedMode === 'useless' || switchEl.dataset.userState === 'useless';
    if (isFixedUseless) {
        switchEl.disabled = true;
        switchEl.checked = false;
        switchEl.dataset.lockedByParent = 'false';
        switchEl.dataset.parentLockDepth = '0';
        if (toggleContainer) {
            toggleContainer.classList.add('d-none');
        }
        updateSwitchLabel(switchEl);
        return;
    }

    const ancestorBuyCount = countBuyAncestors(switchEl);
    if (ancestorBuyCount > 0) {
        switchEl.disabled = true;
        switchEl.checked = false;
        switchEl.dataset.lockedByParent = 'true';
        switchEl.dataset.parentLockDepth = String(ancestorBuyCount);
        if (toggleContainer) {
            toggleContainer.classList.add('d-none');
        }
    } else {
        const desiredState = switchEl.dataset.userState || (switchEl.checked ? 'prod' : 'buy');
        switchEl.disabled = false;
        switchEl.dataset.lockedByParent = 'false';
        switchEl.dataset.parentLockDepth = '0';
        switchEl.checked = desiredState !== 'buy';
        if (toggleContainer) {
            toggleContainer.classList.remove('d-none');
        }
    }

    updateSwitchLabel(switchEl);
}

function countBuyAncestors(switchEl) {
    const explicitAncestorIds = String(switchEl?.dataset?.ancestorIds || '').split(',').map((entry) => Number(entry) || 0).filter((entry) => entry > 0);
    if (explicitAncestorIds.length > 0) {
        return explicitAncestorIds.reduce((count, ancestorId) => {
            const ancestorSwitch = document.querySelector(`input.mat-switch[data-type-id="${ancestorId}"]`);
            if (!ancestorSwitch) {
                return count;
            }
            const ancestorMode = ancestorSwitch.dataset.fixedMode;
            const ancestorForced = ancestorSwitch.dataset.lockedByParent === 'true';
            const ancestorIsBuy = (!ancestorSwitch.checked) || ancestorMode === 'useless';
            return (ancestorIsBuy || ancestorForced) ? count + 1 : count;
        }, 0);
    }

    let count = 0;
    let currentDetail = switchEl.closest('details');
    if (!currentDetail) {
        return 0;
    }

    currentDetail = currentDetail.parentElement ? currentDetail.parentElement.closest('details') : null;
    while (currentDetail) {
        const ancestorSwitch = currentDetail.querySelector('summary input.mat-switch');
        if (ancestorSwitch) {
            const ancestorMode = ancestorSwitch.dataset.fixedMode;
            const ancestorForced = ancestorSwitch.dataset.lockedByParent === 'true';
            const ancestorIsBuy = (!ancestorSwitch.checked) || ancestorMode === 'useless';
            if (ancestorIsBuy || ancestorForced) {
                count += 1;
            }
        }
        currentDetail = currentDetail.parentElement ? currentDetail.parentElement.closest('details') : null;
    }

    return count;
}

function updateDetailsCaret(detailsEl) {
    if (!detailsEl) {
        return;
    }
    const icon = detailsEl.querySelector(':scope > summary .summary-icon i');
    if (!icon) {
        return;
    }
    icon.classList.remove('fa-caret-right', 'fa-caret-down');
    icon.classList.add(detailsEl.open ? 'fa-caret-down' : 'fa-caret-right');
}

function refreshTreeSummaryIcons() {
    const treeTab = document.getElementById('tab-tree');
    if (!treeTab) {
        return;
    }
    treeTab.querySelectorAll('details').forEach(updateDetailsCaret);
}

function expandAllTreeNodes() {
    const treeTab = document.getElementById('tab-tree');
    if (!treeTab) {
        return;
    }
    treeTab.querySelectorAll('details').forEach(detailsEl => {
        if (!detailsEl.open) {
            detailsEl.open = true;
        }
        updateDetailsCaret(detailsEl);
    });
}

function collapseAllTreeNodes() {
    const treeTab = document.getElementById('tab-tree');
    if (!treeTab) {
        return;
    }
    treeTab.querySelectorAll('details').forEach(detailsEl => {
        if (detailsEl.open) {
            detailsEl.open = false;
        }
        updateDetailsCaret(detailsEl);
    });
}

function setTreeModeForAll(mode) {
    const switches = getDecisionSwitchElements();
    if (switches.length === 0) {
        return;
    }

    const desiredState = mode === 'buy' ? 'buy' : 'prod';

    switches.forEach(sw => {
        if (sw.dataset.fixedMode === 'useless' || sw.dataset.userState === 'useless') {
            return;
        }
        sw.dataset.userState = desiredState;
        sw.checked = desiredState !== 'buy';
    });

    refreshTreeSwitchHierarchy();
    const api = window.SimulationAPI;
    api?.refreshFromDom?.();
    // A purchased parent hides its descendants from the Decisions table.
    // Apply the same bulk choice to those recipes, keeping raw inputs and
    // excluded products untouched.
    api?.getState?.().tree.forEach((recipe, typeId) => {
        if (!recipe.craftable) return;
        const current = api.getSwitchState(typeId);
        if (current !== 'useless' && current !== desiredState) {
            api.setSwitchState(typeId, desiredState);
        }
    });

    refreshTabsAfterStateChange().catch(() => {});
}

let decisionStrategyPanelPromise = null;

function getDecisionBuyToleranceValue() {
    const input = document.getElementById('decisionBuyToleranceInput');
    const value = Number(input?.value || 0);
    return Number.isFinite(value) ? Math.max(0, value) : 0;
}

function getCraftDecisionBuyUnitPrice(typeId) {
    const state = (typeof window.SimulationAPI?.getState === 'function') ? window.SimulationAPI.getState() : null;
    const prices = state && state.prices ? state.prices : null;
    const record = prices && (prices instanceof Map ? prices.get(Number(typeId)) : prices[Number(typeId)]);
    const real = record ? (Number(record.real) || 0) : 0;
    if (real > 0) return real;
    const fuzz = record ? (Number(record.fuzzwork) || 0) : 0;
    if (fuzz > 0) return fuzz;
    return 0;
}

function getCraftDecisionSellUnitPrice(typeId) {
    const state = (typeof window.SimulationAPI?.getState === 'function') ? window.SimulationAPI.getState() : null;
    const prices = state && state.prices ? state.prices : null;
    const record = prices && (prices instanceof Map ? prices.get(Number(typeId)) : prices[Number(typeId)]);
    const sale = record ? (Number(record.sale) || 0) : 0;
    if (sale > 0) return sale;
    const fuzz = record ? (Number(record.fuzzwork) || 0) : 0;
    if (fuzz > 0) return fuzz;
    const real = record ? (Number(record.real) || 0) : 0;
    if (real > 0) return real;
    return 0;
}

function getCraftDecisionBuyUnitPriceOrInf(typeId) {
    const price = getCraftDecisionBuyUnitPrice(typeId);
    return price > 0 ? price : Number.POSITIVE_INFINITY;
}

async function ensureCraftDecisionPricesLoaded(nodes, options = {}) {
    if (!window.SimulationAPI || typeof window.SimulationAPI.setPrice !== 'function') {
        return false;
    }

    const allTypeIds = Array.from(collectTypeIdsFromMaterialsTree(nodes || []));
    if (!allTypeIds.length || typeof fetchAllPrices !== 'function') {
        return false;
    }

    const buttonIds = Array.isArray(options.buttonIds) ? options.buttonIds : [];
    const buttons = buttonIds
        .map((id) => document.getElementById(id))
        .filter(Boolean);

    buttons.forEach((button) => {
        button.disabled = true;
    });

    try {
        const prices = await fetchAllPrices(allTypeIds);
        allTypeIds.forEach((typeId) => {
            const raw = prices[typeId] ?? prices[String(parseInt(typeId, 10))];
            const price = raw != null ? (parseFloat(raw) || 0) : 0;
            if (price > 0) {
                window.SimulationAPI.setPrice(typeId, 'fuzzwork', price);
            }
        });

        if (typeof window.SimulationAPI.refreshFromDom === 'function') {
            window.SimulationAPI.refreshFromDom();
        }

        return true;
    } catch (error) {
        if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
            window.CraftBP.pushStatus(__('Failed to load prices for the decision center'), 'warning');
        }
        return false;
    } finally {
        buttons.forEach((button) => {
            button.disabled = false;
        });
    }
}

async function computeCraftDecisionAnalysis(options = {}) {
    const tree = window.BLUEPRINT_DATA?.materials_tree;
    if (!Array.isArray(tree) || tree.length === 0) {
        return { error: __('No production tree to analyze'), rows: [] };
    }

    if (!window.SimulationAPI || typeof window.SimulationAPI.getPrice !== 'function' || typeof window.SimulationAPI.setPrice !== 'function') {
        return { error: __('Prices are not ready yet'), rows: [] };
    }

    if (typeof window.SimulationAPI.refreshFromDom === 'function') {
        window.SimulationAPI.refreshFromDom();
    }

    if (options.ensurePrices) {
        await ensureCraftDecisionPricesLoaded(tree, {
            buttonIds: ['optimize-profit', 'decisionStrategyRefreshBtn'],
        });
    }

    // All scenarios below run synchronously against the same recipe and stock
    // snapshot. Reuse it instead of rebuilding it for every compared item.
    const calculateDemand = typeof window.SimulationAPI.createDemandCalculator === 'function'
        ? window.SimulationAPI.createDemandCalculator()
        : (config) => window.SimulationAPI.computeDemand(config);

    const toleranceISK = Number.isFinite(Number(options.toleranceISK))
        ? Math.max(0, Number(options.toleranceISK))
        : getDecisionBuyToleranceValue();
    const occurrencesByType = new Map();
    const nameByType = new Map();
    const depthByType = new Map();
    const ancestorPathsByType = new Map();

    function readTypeId(node) {
        return Number(node?.type_id || node?.typeId) || 0;
    }

    function readQty(node) {
        const quantity = Number(node?.quantity ?? node?.qty ?? 0);
        return Number.isFinite(quantity) ? Math.max(0, Math.ceil(quantity)) : 0;
    }

    function readProducedPerCycle(node) {
        const producedPerCycle = Number(node?.produced_per_cycle ?? node?.producedPerCycle ?? 0);
        return Number.isFinite(producedPerCycle) ? Math.max(0, Math.ceil(producedPerCycle)) : 0;
    }

    function readDecisionChildren(node) {
        return readMaterialsTreeChildren(node);
    }

    const analysisTree = tree;

    (function collectOccurrences(nodes, ancestorIds = []) {
        (Array.isArray(nodes) ? nodes : []).forEach((node) => {
            const typeId = readTypeId(node);
            const children = readDecisionChildren(node);
            const typeName = String(node?.type_name || node?.typeName || '');

            if (typeId && typeName && !node.is_synthetic_final_output && !nameByType.has(typeId)) {
                nameByType.set(typeId, typeName);
            }

            if (typeId && children.length > 0 && !node.is_synthetic_final_output) {
                if (!occurrencesByType.has(typeId)) {
                    occurrencesByType.set(typeId, []);
                }
                occurrencesByType.get(typeId).push(node);
                if (!ancestorPathsByType.has(typeId)) {
                    ancestorPathsByType.set(typeId, []);
                }
                ancestorPathsByType.get(typeId).push(ancestorIds.slice());
                if (!depthByType.has(typeId) || ancestorIds.length < depthByType.get(typeId)) {
                    depthByType.set(typeId, ancestorIds.length);
                }
            }

            if (children.length > 0) {
                const nextAncestorIds = typeId && !node.is_synthetic_final_output ? ancestorIds.concat(typeId) : ancestorIds;
                collectOccurrences(children, nextAncestorIds);
            }
        });
    })(analysisTree);

    const recipes = new Map();
    occurrencesByType.forEach((nodes, typeId) => {
        let best = null;
        let bestCycles = 0;
        nodes.forEach((node) => {
            const producedPerCycle = readProducedPerCycle(node);
            const needed = readQty(node);
            if (!producedPerCycle || !needed) {
                return;
            }
            const cycles = Math.max(1, Math.ceil(needed / producedPerCycle));
            if (cycles >= bestCycles) {
                bestCycles = cycles;
                best = node;
            }
        });

        if (!best) {
            return;
        }

        const producedPerCycle = readProducedPerCycle(best);
        recipes.set(typeId, { producedPerCycle, node: best });
    });

    const craftables = new Set(recipes.keys());
    const currentDecisions = getCurrentDecisionsFromSimulationOrDom();
    const decisions = new Map(currentDecisions);
    const hiddenByParentBuyCache = new Map();
    const dashboardOrdering = typeof getDashboardMaterialsOrdering === 'function'
        ? getDashboardMaterialsOrdering()
        : { groupOrder: new Map(), itemOrder: new Map(), fallbackGroupName: __('Other') };
    const decisionMarketGroupMap = window.BLUEPRINT_DATA?.market_group_map || {};

    function getDecisionMarketGroup(typeId) {
        const numericTypeId = Number(typeId) || 0;
        if (!(numericTypeId > 0)) {
            return dashboardOrdering.fallbackGroupName || __('Other');
        }
        const info = decisionMarketGroupMap[String(numericTypeId)] || decisionMarketGroupMap[numericTypeId];
        if (info && typeof info === 'object') {
            return info.group_name || info.groupName || dashboardOrdering.fallbackGroupName || __('Other');
        }
        return dashboardOrdering.fallbackGroupName || __('Other');
    }

    function isHiddenByParentBuy(typeId) {
        const numericTypeId = Number(typeId) || 0;
        if (!(numericTypeId > 0)) {
            return false;
        }
        if (hiddenByParentBuyCache.has(numericTypeId)) {
            return hiddenByParentBuyCache.get(numericTypeId);
        }

        const ancestorPaths = ancestorPathsByType.get(numericTypeId) || [];
        const hidden = ancestorPaths.length > 0 && ancestorPaths.every((ancestorIds) => (
            (Array.isArray(ancestorIds) ? ancestorIds : []).some((ancestorId) => {
                const ancestorMode = currentDecisions.get(ancestorId) || 'prod';
                return ancestorMode === 'buy' || ancestorMode === 'useless' || isHiddenByParentBuy(ancestorId);
            })
        ));

        hiddenByParentBuyCache.set(numericTypeId, hidden);
        return hidden;
    }

    function chooseMode({ buyTotal, prodTotal, currentMode }) {
        if (!Number.isFinite(prodTotal) && !Number.isFinite(buyTotal)) {
            return currentMode || 'prod';
        }
        if (!Number.isFinite(prodTotal)) {
            return 'buy';
        }
        if (!Number.isFinite(buyTotal)) {
            return 'prod';
        }
        if (buyTotal <= prodTotal + toleranceISK) {
            return 'buy';
        }
        return prodTotal < buyTotal ? 'prod' : 'buy';
    }

    function computeDemand(currentModes) {
        const result = calculateDemand({ decisions: currentModes });
        return new Map([...result.prodCraftables, ...result.buyCraftables]);
    }

    function createScenarioEvaluator(currentModes) {
        const scenarioCache = new Map();
        return function evaluateType(typeId, needed, forcedMode = null) {
            const quantity = Math.max(0, Math.ceil(Number(needed) || 0));
            const key = `${typeId}:${quantity}:${forcedMode || 'auto'}`;
            if (scenarioCache.has(key)) return scenarioCache.get(key);
            const buyUnit = getCraftDecisionBuyUnitPriceOrInf(typeId);
            const buyTotal = quantity > 0 ? buyUnit * quantity : 0;
            const recipe = recipes.get(typeId);
            const modes = new Map(currentModes);
            modes.set(typeId, 'prod');
            let prodTotal = recipe ? 0 : Number.POSITIVE_INFINITY;
            let cycles = 0;
            if (recipe && quantity > 0) {
                // Use the same complete job calculation as purchases and cycles,
                // including shared descendants, stock and integer batch rounding.
                // The displayed requirement already consumed this type's stock.
                const calculate = (rootId, required, skipRootStock = false) => calculateDemand({
                    decisions: modes,
                    roots: [{ typeId: rootId, quantity: required }],
                    skipStockForTypes: skipRootStock ? [rootId] : [],
                });
                const purchaseCost = (demand) => [...demand.leafNeeds, ...demand.buyCraftables].reduce(
                    (total, [childId, childQuantity]) => total + childQuantity * getCraftDecisionBuyUnitPriceOrInf(childId), 0);
                // Discover potential subproductions even below a currently bought
                // parent. Otherwise an all-Buy plan can hide a profitable chain.
                const dependencyOrder = [];
                const seen = new Set([typeId]);
                function collectDependencies(parentId) {
                    readDecisionChildren(recipes.get(parentId)?.node).forEach((child) => {
                        const childId = readTypeId(child);
                        if (!recipes.has(childId) || seen.has(childId)) return;
                        seen.add(childId);
                        collectDependencies(childId);
                        dependencyOrder.push(childId);
                    });
                }
                collectDependencies(typeId);
                dependencyOrder.forEach((childId) => {
                    if (currentModes.get(childId) !== 'useless') modes.set(childId, 'prod');
                });
                dependencyOrder.forEach((childId) => {
                    if (currentModes.get(childId) === 'useless') return;
                    const candidateQuantity = calculate(typeId, quantity, true).requirements.get(childId) || 0;
                    if (!(candidateQuantity > 0)) return;
                    const candidateProdCost = purchaseCost(calculate(childId, candidateQuantity));
                    const candidateBuyCost = candidateQuantity * getCraftDecisionBuyUnitPriceOrInf(childId);
                    modes.set(childId, chooseMode({ buyTotal: candidateBuyCost, prodTotal: candidateProdCost, currentMode: currentModes.get(childId) || 'prod' }));
                });
                const demand = calculate(typeId, quantity, true);
                cycles = demand.productionRuns.get(typeId) || 0;
                prodTotal = purchaseCost(demand);
            }
            const chosenMode = forcedMode || chooseMode({ buyTotal, prodTotal, currentMode: currentModes.get(typeId) || 'prod' });
            const produced = cycles * (recipe?.producedPerCycle || 0);
            const surplus = Math.max(0, produced - quantity);
            const sellUnit = getCraftDecisionSellUnitPrice(typeId);
            const result = {
                typeId,
                needed: quantity,
                buyUnit: getCraftDecisionBuyUnitPrice(typeId),
                buyTotal: Number.isFinite(buyTotal) ? buyTotal : null,
                prodTotal: Number.isFinite(prodTotal) ? prodTotal : null,
                prodUnit: quantity > 0 && Number.isFinite(prodTotal) ? prodTotal / quantity : null,
                chosenMode,
                chosenTotal: chosenMode === 'buy' ? buyTotal : prodTotal,
                cycles,
                produced,
                surplus,
                surplusCredit: Number.isFinite(sellUnit) && sellUnit > 0 ? sellUnit * surplus : 0,
            };
            scenarioCache.set(key, result);
            return result;
        };
    }

    function computeBestUnitCosts(demand, currentModes) {
        const bestUnitCost = new Map();
        const chosenMode = new Map();

        const evaluateScenario = createScenarioEvaluator(currentModes);
        demand.forEach((needed, typeId) => {
            if (!craftables.has(typeId) || !(needed > 0)) {
                return;
            }

            const scenario = evaluateScenario(typeId, needed, null);
            chosenMode.set(typeId, scenario.chosenMode);
            if (scenario.chosenMode === 'buy') {
                bestUnitCost.set(typeId, getCraftDecisionBuyUnitPriceOrInf(typeId));
                return;
            }
            if (Number.isFinite(scenario.prodUnit)) {
                bestUnitCost.set(typeId, scenario.prodUnit);
            }
        });

        craftables.forEach((typeId) => {
            if (!chosenMode.has(typeId)) {
                chosenMode.set(typeId, currentModes.get(typeId) || 'prod');
            }
        });

        return { bestUnitCost, chosenMode };
    }

    function computeCostsBreakdown(demand, currentModes) {
        const bestUnitCost = new Map();
        const chosenMode = new Map();
        const breakdown = new Map();

        const evaluateScenario = createScenarioEvaluator(currentModes);
        demand.forEach((needed, typeId) => {
            if (!craftables.has(typeId) || !(needed > 0)) {
                return;
            }

            const automaticScenario = evaluateScenario(typeId, needed, null);
            const buyScenario = evaluateScenario(typeId, needed, 'buy');
            const prodScenario = evaluateScenario(typeId, needed, 'prod');
            const mode = automaticScenario.chosenMode;

            chosenMode.set(typeId, mode);
            if (mode === 'prod' && Number.isFinite(prodScenario.prodUnit)) {
                bestUnitCost.set(typeId, prodScenario.prodUnit);
            } else {
                bestUnitCost.set(typeId, getCraftDecisionBuyUnitPriceOrInf(typeId));
            }

            breakdown.set(typeId, {
                typeId,
                name: nameByType.get(typeId) || '',
                needed,
                buyUnit: buyScenario.buyUnit,
                buyTotal: buyScenario.buyTotal,
                prodTotal: prodScenario.prodTotal,
                prodUnit: prodScenario.prodUnit,
                cycles: prodScenario.cycles,
                produced: prodScenario.produced,
                surplus: prodScenario.surplus,
                surplusCredit: prodScenario.surplusCredit,
                mode,
            });
        });

        return { breakdown, chosenMode };
    }

    let lastChangeCount = 0;
    for (let iteration = 0; iteration < 6; iteration += 1) {
        const demand = computeDemand(decisions);
        const { chosenMode } = computeBestUnitCosts(demand, decisions);
        let changed = 0;

        chosenMode.forEach((mode, typeId) => {
            const previousMode = decisions.get(typeId) || 'prod';
            if (previousMode !== mode) {
                decisions.set(typeId, mode);
                changed += 1;
            }
        });

        lastChangeCount = changed;
        if (changed === 0) {
            break;
        }
    }

    // Per-item comparisons cannot account for every saving from shared batches
    // and stock. Keep the current plan if their combined recommendation costs
    // more when the complete plan is calculated together.
    const planPurchaseCost = (modes) => {
        const demand = calculateDemand({ decisions: modes });
        return [...demand.leafNeeds, ...demand.buyCraftables].reduce(
            (total, [typeId, quantity]) => total + quantity * getCraftDecisionBuyUnitPriceOrInf(typeId), 0);
    };
    let recommendedDecisions = decisions;
    if (planPurchaseCost(decisions) > planPurchaseCost(currentDecisions)) {
        recommendedDecisions = new Map(currentDecisions);
        lastChangeCount = 0;
    }
    const displayDemand = computeDemand(currentDecisions);
    const { breakdown } = computeCostsBreakdown(displayDemand, recommendedDecisions);
    const rows = Array.from(displayDemand.keys())
        .map((typeId) => {
            const row = breakdown.get(typeId);
            if (!row) {
                return null;
            }

            const currentMode = currentDecisions.get(typeId) || 'prod';
            const recommendedMode = recommendedDecisions.get(typeId) || row.mode || currentMode;
            const buyTotal = row.buyTotal;
            const prodTotal = row.prodTotal;
            const deltaISK = Number.isFinite(buyTotal) && Number.isFinite(prodTotal)
                ? buyTotal - prodTotal
                : null;
            const ratio = Number.isFinite(buyTotal) && Number.isFinite(prodTotal) && prodTotal > 0
                ? (buyTotal / prodTotal)
                : null;
            const withinTolerance = deltaISK !== null && deltaISK >= 0 && deltaISK <= toleranceISK;
            const currentTotal = currentMode === 'buy' ? buyTotal : prodTotal;
            const recommendedTotal = recommendedMode === 'buy' ? buyTotal : prodTotal;
            const potentialSavings = Number.isFinite(currentTotal) && Number.isFinite(recommendedTotal)
                ? Math.max(0, currentTotal - recommendedTotal)
                : 0;
            const baseNote = row.buyTotal == null && row.prodTotal == null
                ? __('Missing buy and produce costs')
                : row.buyTotal == null
                    ? __('Missing buy price')
                    : row.prodTotal == null
                        ? __('Cannot estimate production cost')
                        : withinTolerance && recommendedMode === 'buy' && deltaISK > 0
                            ? __('Buy stays preferred because it remains inside the global tolerance')
                            : recommendedMode === 'buy'
                                ? __('Buying is currently the smarter choice')
                                : __('Producing is currently the smarter choice');
            const surplusNote = row.surplus > 0 && row.surplusCredit > 0
                ? __('Surplus resale is tracked separately and is not deducted from production cost.')
                : row.surplus > 0
                    ? __('Surplus from one cycle is tracked separately and is not deducted from production cost.')
                    : '';

            return {
                ...row,
                currentMode,
                recommendedMode,
                deltaISK,
                ratio,
                withinTolerance,
                potentialSavings,
                note: surplusNote ? `${baseNote} ${surplusNote}` : baseNote,
                ancestorIds: (ancestorPathsByType.get(typeId)?.[0] || []),
                depth: depthByType.get(typeId) || 0,
                hiddenByParentBuy: isHiddenByParentBuy(typeId),
                marketGroup: getDecisionMarketGroup(typeId),
            };
        })
        .filter(Boolean)
        .filter((row) => !row.hiddenByParentBuy)
        .sort((left, right) => {
            const modeRank = { prod: 0, buy: 1 };
            const leftModeRank = Object.prototype.hasOwnProperty.call(modeRank, left.currentMode) ? modeRank[left.currentMode] : 99;
            const rightModeRank = Object.prototype.hasOwnProperty.call(modeRank, right.currentMode) ? modeRank[right.currentMode] : 99;
            if (leftModeRank !== rightModeRank) {
                return leftModeRank - rightModeRank;
            }

            const leftGroup = left.marketGroup || dashboardOrdering.fallbackGroupName || __('Other');
            const rightGroup = right.marketGroup || dashboardOrdering.fallbackGroupName || __('Other');
            const leftHasGroup = dashboardOrdering.groupOrder.has(leftGroup);
            const rightHasGroup = dashboardOrdering.groupOrder.has(rightGroup);
            if (leftHasGroup && rightHasGroup) {
                const leftGroupIdx = dashboardOrdering.groupOrder.get(leftGroup);
                const rightGroupIdx = dashboardOrdering.groupOrder.get(rightGroup);
                if (leftGroupIdx !== rightGroupIdx) {
                    return leftGroupIdx - rightGroupIdx;
                }
            } else if (leftHasGroup !== rightHasGroup) {
                return leftHasGroup ? -1 : 1;
            } else {
                const groupCmp = String(leftGroup).localeCompare(String(rightGroup), window.getIndyHubLocale(), { sensitivity: 'base' });
                if (groupCmp !== 0) {
                    return groupCmp;
                }
            }

            const leftNeedsReview = left.currentMode !== left.recommendedMode ? 0 : 1;
            const rightNeedsReview = right.currentMode !== right.recommendedMode ? 0 : 1;
            if (leftNeedsReview !== rightNeedsReview) {
                return leftNeedsReview - rightNeedsReview;
            }

            const leftDashboardItem = dashboardOrdering.itemOrder.get(Number(left.typeId) || 0);
            const rightDashboardItem = dashboardOrdering.itemOrder.get(Number(right.typeId) || 0);
            const leftItemIdx = leftDashboardItem ? leftDashboardItem.itemIdx : Number.POSITIVE_INFINITY;
            const rightItemIdx = rightDashboardItem ? rightDashboardItem.itemIdx : Number.POSITIVE_INFINITY;
            if (leftItemIdx !== rightItemIdx) {
                return leftItemIdx - rightItemIdx;
            }

            return (right.potentialSavings || 0) - (left.potentialSavings || 0);
        });

    return {
        rows,
        currentDecisions,
        recommendedDecisions,
        toleranceISK,
        lastChangeCount,
        currentBuyCount: rows.filter((row) => row.currentMode === 'buy').length,
        recommendedBuyCount: rows.filter((row) => row.recommendedMode === 'buy').length,
        potentialSavingsISK: rows.reduce((sum, row) => sum + (row.potentialSavings || 0), 0),
    };
}

function renderDecisionStrategyPanel(options = {}) {
    const rowsBody = document.getElementById('decisionStrategyRows');
    if (!rowsBody) {
        return Promise.resolve(null);
    }

    const waitForPaint = () => new Promise((resolve) => {
        if (typeof window.requestAnimationFrame === 'function') {
            window.requestAnimationFrame(() => window.setTimeout(resolve, 0));
            return;
        }
        window.setTimeout(resolve, 0);
    });

    if (decisionStrategyPanelPromise && !options.force) {
        return decisionStrategyPanelPromise;
    }

    rowsBody.innerHTML = `
        <tr>
            <td colspan="8" class="text-center text-muted py-5">
                <i class="fas fa-spinner fa-spin me-2"></i>${escapeHtml(__('Loading decisions...'))}
            </td>
        </tr>
    `;
    const summaryEl = document.getElementById('decisionStrategySummary');
    if (summaryEl) {
        summaryEl.textContent = __('Loading decisions...');
    }

    decisionStrategyPanelPromise = (async () => {
        const analysis = await computeCraftDecisionAnalysis({
            ensurePrices: options.ensurePrices === true,
            toleranceISK: options.toleranceISK,
        });

        const nextSummaryEl = document.getElementById('decisionStrategySummary');
        const itemCountEl = document.getElementById('decisionStrategyItemCount');
        const currentBuyCountEl = document.getElementById('decisionStrategyCurrentBuyCount');
        const recommendedBuyCountEl = document.getElementById('decisionStrategyRecommendedBuyCount');
        const potentialSavingsEl = document.getElementById('decisionStrategyPotentialSavings');

        if (!analysis || analysis.error) {
            rowsBody.innerHTML = `
                <tr>
                    <td colspan="8" class="text-center text-muted py-4">${escapeHtml(analysis?.error || __('Decision analysis is unavailable.'))}</td>
                </tr>
            `;
            if (nextSummaryEl) {
                nextSummaryEl.textContent = analysis?.error || __('Decision analysis is unavailable.');
            }
            if (itemCountEl) itemCountEl.textContent = '0';
            if (currentBuyCountEl) currentBuyCountEl.textContent = '0';
            if (recommendedBuyCountEl) recommendedBuyCountEl.textContent = '0';
            if (potentialSavingsEl) potentialSavingsEl.textContent = formatPrice(0);
            updateTreeModeBadges();
            await waitForPaint();
            return analysis;
        }

        function buildDecisionRowMarkup(row) {
            const recommendationClass = row.recommendedMode === 'buy'
                ? 'bg-danger-subtle text-danger-emphasis'
                : 'bg-success-subtle text-success-emphasis';
            const recommendationLabel = row.recommendedMode === 'buy' ? __('Buy') : __('Produce');
            const deltaLabel = row.deltaISK == null
                ? '—'
                : `${row.deltaISK >= 0 ? '+' : '-'}${formatPrice(Math.abs(row.deltaISK))}`;
            const ratioLabel = row.ratio == null ? '—' : `${row.ratio.toFixed(2)}x`;
            const actionChecked = row.currentMode !== 'buy';

            return `
                <tr class="${row.currentMode !== row.recommendedMode ? 'craft-decision-row-needs-review' : ''}">
                    <td>
                        <div class="d-flex align-items-center gap-2">
                            <span class="blueprint-icon" style="width:28px;height:28px;">
                                <img src="https://images.evetech.net/types/${row.typeId}/icon?size=32" alt="${escapeHtml(row.name)}" loading="lazy" decoding="async" fetchpriority="low" style="width:28px;height:28px;object-fit:cover;border-radius:6px;background:#f3f4f6;" onerror="this.style.display='none';this.nextElementSibling.style.display='flex';">
                                <span class="fallback" style="display:none;"><i class="fas fa-cube"></i></span>
                            </span>
                            <div>
                                <div class="fw-semibold">${escapeHtml(row.name)}</div>
                                <div class="small text-muted">${escapeHtml(row.note)}</div>
                            </div>
                        </div>
                    </td>
                    <td class="text-end">${formatInteger(row.needed)}</td>
                    <td class="text-end">${row.buyTotal == null ? '—' : formatPrice(row.buyTotal)}</td>
                    <td class="text-end">${row.prodTotal == null ? '—' : formatPrice(row.prodTotal)}</td>
                    <td class="text-end">
                        <div class="fw-semibold ${row.deltaISK == null ? 'text-muted' : row.deltaISK > 0 ? 'text-danger' : row.deltaISK < 0 ? 'text-success' : 'text-body'}">${escapeHtml(deltaLabel)}</div>
                        ${row.withinTolerance ? `<div class="small text-muted">${escapeHtml(__('Inside tolerance'))}</div>` : ''}
                    </td>
                    <td class="text-end">${escapeHtml(ratioLabel)}</td>
                    <td>
                        <span class="badge ${recommendationClass}">${escapeHtml(recommendationLabel)}</span>
                        ${row.potentialSavings > 0 ? `<div class="small text-muted mt-1">${escapeHtml(__('Save'))} ${escapeHtml(formatPrice(row.potentialSavings))}</div>` : ''}
                    </td>
                    <td>
                        <div class="mat-switch-group d-inline-flex align-items-center gap-2">
                            <div class="form-switch mb-0">
                                <input class="form-check-input mat-switch" type="checkbox" data-type-id="${row.typeId}" data-user-state="${row.currentMode}" data-ancestor-ids="${escapeHtml((row.ancestorIds || []).join(','))}"${actionChecked ? ' checked' : ''}>
                            </div>
                            <span class="mode-label badge px-2 py-1 fw-bold ${buildTreeModeBadgeClass(row.currentMode === 'buy' ? 'buy' : 'prod')}">${escapeHtml(row.currentMode === 'buy' ? __('Buy') : __('Prod'))}</span>
                        </div>
                    </td>
                </tr>
            `;
        }

        const rowsMarkup = analysis.rows.length > 0
            ? (() => {
                const modeLabels = {
                    buy: __('Buy'),
                    prod: __('Prod'),
                };
                const sections = [];
                let currentMode = null;
                let currentCategory = null;

                analysis.rows.forEach((row) => {
                    const rowMode = row.currentMode === 'buy' ? 'buy' : 'prod';
                    const rowCategory = row.marketGroup || __('Other');

                    if (currentMode !== rowMode) {
                        currentMode = rowMode;
                        currentCategory = null;
                        const modeCount = analysis.rows.filter((entry) => (entry.currentMode === 'buy' ? 'buy' : 'prod') === rowMode).length;
                        sections.push(`
                            <tr class="table-secondary">
                                <td colspan="8" class="fw-semibold">${escapeHtml(modeLabels[rowMode] || rowMode)} <span class="text-muted fw-normal">(${escapeHtml(formatInteger(modeCount))})</span></td>
                            </tr>
                        `);
                    }

                    if (currentCategory !== rowCategory) {
                        currentCategory = rowCategory;
                        sections.push(`
                            <tr class="table-light">
                                <td colspan="8" class="ps-4 text-muted fw-semibold">${escapeHtml(rowCategory)}</td>
                            </tr>
                        `);
                    }

                    sections.push(buildDecisionRowMarkup(row));
                });

                return sections.join('');
            })()
            : `
                <tr>
                    <td colspan="8" class="text-center text-muted py-4">${escapeHtml(__('No craftable items require a buy / produce review.'))}</td>
                </tr>
            `;

        rowsBody.innerHTML = rowsMarkup;

        if (nextSummaryEl) {
            nextSummaryEl.textContent = analysis.rows.length > 0
                ? __(`Reviewed ${analysis.rows.length} craftable items. Global buy tolerance: ${formatPrice(analysis.toleranceISK)}.`)
                : __('No craftable items require a buy / produce review.');
        }
        if (itemCountEl) itemCountEl.textContent = formatInteger(analysis.rows.length);
        if (currentBuyCountEl) currentBuyCountEl.textContent = formatInteger(analysis.currentBuyCount);
        if (recommendedBuyCountEl) recommendedBuyCountEl.textContent = formatInteger(analysis.recommendedBuyCount);
        if (potentialSavingsEl) potentialSavingsEl.textContent = formatPrice(analysis.potentialSavingsISK || 0);

        initializeBuyCraftSwitches();
        refreshTreeSwitchHierarchy();
        updateTreeModeBadges();
        await waitForPaint();
        return analysis;
    })().finally(() => {
        decisionStrategyPanelPromise = null;
    });

    return decisionStrategyPanelPromise;
}

async function optimizeProfitabilityConfig() {
    const analysis = await renderDecisionStrategyPanel({
        ensurePrices: true,
        force: true,
        toleranceISK: getDecisionBuyToleranceValue(),
    });

    if (!analysis || !Array.isArray(analysis.rows) || analysis.rows.length === 0) {
        if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
            window.CraftBP.pushStatus(__('No production tree to optimize'), 'warning');
        }
        return;
    }

    const applied = { buy: 0, prod: 0 };
    analysis.recommendedDecisions.forEach((mode, typeId) => {
        if (window.SimulationAPI && typeof window.SimulationAPI.setSwitchState === 'function') {
            window.SimulationAPI.setSwitchState(typeId, mode);
        }
        document.querySelectorAll(`input.mat-switch[data-type-id="${typeId}"]`).forEach((switchEl) => {
            if (switchEl.dataset.fixedMode === 'useless') {
                return;
            }
            switchEl.dataset.userState = mode;
            switchEl.checked = mode !== 'buy';
            updateSwitchLabel(switchEl);
        });
        applied[mode] += 1;
    });

    refreshTreeSwitchHierarchy();
    if (window.SimulationAPI && typeof window.SimulationAPI.refreshFromDom === 'function') {
        window.SimulationAPI.refreshFromDom();
    }
    await refreshTabsAfterStateChange({ forceNeeded: true });
    if (getActiveCraftMainTabName() !== 'run_optimized' && typeof recalcFinancials === 'function') {
        recalcFinancials();
    }

    if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
        window.CraftBP.pushStatus(
            __(`Recommendations applied: ${applied.prod} produce, ${applied.buy} buy`),
            analysis.lastChangeCount === 0 ? 'info' : 'success'
        );
    }
}

function collectTypeIdsFromMaterialsTree(nodes, out = new Set()) {
    (Array.isArray(nodes) ? nodes : []).forEach((node) => {
        const tid = Number(node?.type_id || node?.typeId) || 0;
        if (tid > 0) out.add(String(tid));
        const kids = node && (node.sub_materials || node.subMaterials);
        if (Array.isArray(kids) && kids.length) {
            collectTypeIdsFromMaterialsTree(kids, out);
        }
    });
    return out;
}

function collectStartupPriceTypeIds(options = {}) {
    const visibleTypeIds = Array.isArray(options.visibleTypeIds) ? options.visibleTypeIds : [];
    const payload = options.payload || window.BLUEPRINT_DATA || {};
    const productTypeId = Number(options.productTypeId ?? CRAFT_BP.productTypeId ?? getProductTypeIdValue() ?? 0) || 0;
    const typeIds = new Set();

    visibleTypeIds.forEach((value) => {
        const tid = String(Number(value) || '').trim();
        if (tid && tid !== '0') {
            typeIds.add(tid);
        }
    });

    collectTypeIdsFromMaterialsTree(Array.isArray(payload?.materials_tree) ? payload.materials_tree : [], typeIds);

    getFinalOutputEntries(payload).forEach((entry) => {
        const tid = String(Number(entry?.type_id || 0) || '').trim();
        if (tid && tid !== '0') {
            typeIds.add(tid);
        }
    });

    if (productTypeId > 0) {
        typeIds.add(String(productTypeId));
    }

    return Array.from(typeIds);
}

function getCurrentDecisionsFromDom() {
    const decisions = new Map();
    getDecisionSwitchElements().forEach((sw) => {
        const id = Number(sw.getAttribute('data-type-id')) || 0;
        if (!id) return;
        if (sw.dataset.fixedMode === 'useless' || sw.dataset.userState === 'useless') return;
        decisions.set(id, sw.checked ? 'prod' : 'buy');
    });
    return decisions;
}

function syncSimulationSwitchStatesFromDom() {
    const api = window.SimulationAPI;
    if (!api || typeof api.setSwitchState !== 'function') return;

    getDecisionSwitchElements().forEach((sw) => {
        const id = Number(sw.getAttribute('data-type-id')) || 0;
        if (!id) return;
        if (sw.dataset.fixedMode === 'useless' || sw.dataset.userState === 'useless') {
            api.setSwitchState(id, 'useless');
            return;
        }
        api.setSwitchState(id, sw.checked ? 'prod' : 'buy');
    });
}

function getCurrentDecisionsFromSimulationOrDom() {
    const api = window.SimulationAPI;
    if (api && typeof api.getSwitchState === 'function') {
        const decisions = new Map();
        const simulationState = typeof api.getState === 'function' ? api.getState() : null;
        const switchStateMap = simulationState?.switches;

        if (switchStateMap && typeof switchStateMap.forEach === 'function') {
            switchStateMap.forEach((entry, typeId) => {
                const state = entry && typeof entry === 'object' ? entry.state : entry;
                if (state === 'buy' || state === 'prod' || state === 'useless') {
                    decisions.set(Number(typeId) || 0, state);
                }
            });
        }

        getDecisionSwitchElements().forEach((sw) => {
            const id = Number(sw.getAttribute('data-type-id')) || 0;
            if (!id || decisions.has(id)) return;
            const state = api.getSwitchState(id);
            if (state === 'buy' || state === 'prod' || state === 'useless') {
                decisions.set(id, state);
            }
        });

        // If SimulationAPI doesn't have any states yet, fall back to DOM.
        if (decisions.size > 0) return decisions;
    }

    return getCurrentDecisionsFromDom();
}

    /**
 * Collect current buy/craft decisions from the tree
 */
function getCurrentBuyCraftDecisions() {
    const buyDecisions = [];

    // Traverse the material tree and collect items marked for buying
    document.querySelectorAll('.mat-switch').forEach(function(switchEl) {
        const typeId = switchEl.getAttribute('data-type-id');
        if (!switchEl.checked) { // Unchecked means "buy" instead of "craft"
            buyDecisions.push(typeId);
        }
    });

    return buyDecisions;
}

/**
 * Update blueprint configurations based on buy/craft decisions
 * DISABLED - Now handled by template logic to prevent page reloads
 */
function updateBuyCraftDecisions() {
    // DISABLED - This function used to reload the page on every switch change
    // Now the template handles switch changes with immediate visual updates
    // and deferred URL/database updates when changing tabs
    craftBPDebugLog('updateBuyCraftDecisions: Disabled - handled by template logic');
}

/**
 * Restore buy/craft switch states from URL parameters
 */
function restoreBuyCraftStateFromURL() {
    const urlParams = new URLSearchParams(window.location.search);
    const buyList = urlParams.get('buy');

    if (buyList) {
        const buyDecisions = buyList.split(',').map(id => id.trim()).filter(id => id);
        craftBPDebugLog('Restoring buy decisions from URL:', buyDecisions);
        applyBuyCraftStateFromBuyDecisions(buyDecisions);
    }
}

/**
 * Update the label next to a switch based on its state
 */
function updateSwitchLabel(switchEl) {
    const group = switchEl.closest('.mat-switch-group');
    if (!group) {
        return;
    }
    const label = group.querySelector('.mode-label');
    if (!label) {
        return;
    }

    label.className = 'mode-label badge px-2 py-1 fw-bold';

    const isLockedByParent = switchEl.dataset.lockedByParent === 'true' && switchEl.disabled;

    if (switchEl.dataset.fixedMode === 'useless' || switchEl.dataset.userState === 'useless') {
        label.textContent = __('Useless');
        label.classList.add('bg-secondary', 'text-white');
        label.removeAttribute('title');
        return;
    }

    if (isLockedByParent) {
        label.textContent = __('Parent Buy');
        label.classList.add('bg-secondary', 'text-white');
        label.setAttribute('title', __('Inherited mode: a parent is set to Buy'));
        return;
    }

    if (switchEl.checked) {
        label.textContent = __('Prod');
        label.classList.add('bg-success', 'text-white');
    } else {
        label.textContent = __('Buy');
        label.classList.add('bg-danger', 'text-white');
    }

    label.removeAttribute('title');
}

/**
 * Initialize collapse/expand handlers for sub-levels
 */
function initializeCollapseHandlers() {
    document.querySelectorAll('.toggle-subtree').forEach(function(btn) {
        btn.addEventListener('click', function() {
            var targetId = btn.getAttribute('data-target');
            var subtree = document.getElementById(targetId);
            var icon = btn.querySelector('i');
            if (subtree) {
                var expanded = btn.getAttribute('aria-expanded') === 'true';
                subtree.classList.toggle('show', !expanded);
                btn.setAttribute('aria-expanded', !expanded);
                if (!expanded) {
                    icon.classList.remove('fa-chevron-right');
                    icon.classList.add('fa-chevron-down');
                } else {
                    icon.classList.remove('fa-chevron-down');
                    icon.classList.add('fa-chevron-right');
                }
            }
        });
    });

    const treeTab = document.getElementById('tab-tree');
    if (treeTab && !treeTab.dataset.summaryIconsInitialized) {
        treeTab.dataset.summaryIconsInitialized = 'true';
        treeTab.addEventListener('toggle', function(event) {
            if (event.target && event.target.tagName === 'DETAILS') {
                updateDetailsCaret(event.target);
            }
        });
        refreshTreeSummaryIcons();
    }

    const expandBtn = document.getElementById('expand-tree');
    if (expandBtn && expandBtn.dataset.treeControlsBound !== 'true') {
        expandBtn.dataset.treeControlsBound = 'true';
        expandBtn.addEventListener('click', function() {
            expandAllTreeNodes();
        });
    }

    const collapseBtn = document.getElementById('collapse-tree');
    if (collapseBtn && collapseBtn.dataset.treeControlsBound !== 'true') {
        collapseBtn.dataset.treeControlsBound = 'true';
        collapseBtn.addEventListener('click', function() {
            collapseAllTreeNodes();
        });
    }

    const setProdBtn = document.getElementById('set-tree-prod');
    if (setProdBtn && setProdBtn.dataset.treeControlsBound !== 'true') {
        setProdBtn.dataset.treeControlsBound = 'true';
        setProdBtn.addEventListener('click', function() {
            setTreeModeForAll('prod');
        });
    }

    const setBuyBtn = document.getElementById('set-tree-buy');
    if (setBuyBtn && setBuyBtn.dataset.treeControlsBound !== 'true') {
        setBuyBtn.dataset.treeControlsBound = 'true';
        setBuyBtn.addEventListener('click', function() {
            setTreeModeForAll('buy');
        });
    }

    const optimizeBtn = document.getElementById('optimize-profit');
    if (optimizeBtn && optimizeBtn.dataset.treeControlsBound !== 'true') {
        optimizeBtn.dataset.treeControlsBound = 'true';
        optimizeBtn.addEventListener('click', function() {
            optimizeProfitabilityConfig();
        });
    }
}

function initializeDecisionStrategyTab() {
    const tabBtn = document.getElementById('run-optimized-tab-btn');
    const refreshBtn = document.getElementById('decisionStrategyRefreshBtn');
    const toleranceInput = document.getElementById('decisionBuyToleranceInput');

    if (tabBtn && tabBtn.dataset.decisionStrategyBound !== 'true') {
        tabBtn.addEventListener('shown.bs.tab', () => {
            runCraftTabRefresh('run_optimized', __('Loading decisions'), () => renderDecisionStrategyPanel({ ensurePrices: true, force: true }));
        });
        tabBtn.dataset.decisionStrategyBound = 'true';
    }

    if (refreshBtn && refreshBtn.dataset.decisionStrategyBound !== 'true') {
        refreshBtn.addEventListener('click', () => {
            runCraftTabRefresh('run_optimized', __('Loading decisions'), () => renderDecisionStrategyPanel({ ensurePrices: true, force: true }));
        });
        refreshBtn.dataset.decisionStrategyBound = 'true';
    }

    if (toleranceInput && toleranceInput.dataset.decisionStrategyBound !== 'true') {
        const refreshAnalysis = () => {
            runCraftTabRefresh('run_optimized', __('Loading decisions'), () => renderDecisionStrategyPanel({ ensurePrices: false, force: true }));
        };
        toleranceInput.addEventListener('input', refreshAnalysis);
        toleranceInput.addEventListener('change', refreshAnalysis);
        toleranceInput.dataset.decisionStrategyBound = 'true';
    }
}

/**
 * Initialize financial calculations
 */
function initializeFinancialCalculations() {
    initializeDelegatedFinancialPriceInputs();
    initializeFinancialExtraCostsEditor();
    initializeMarketFeeControls();
    updateFinalProductRowFromPayload(window.BLUEPRINT_DATA || {});

    const recalcNowBtn = document.getElementById('recalcNowBtn');
    const isProjectWorkspace = Boolean(window.BLUEPRINT_DATA?.project_ref || window.BLUEPRINT_DATA?.project_id || window.BLUEPRINT_DATA?.is_temporary_project || window.BLUEPRINT_DATA?.temp_project_ref);
    if (recalcNowBtn && !isProjectWorkspace) {
        recalcNowBtn.addEventListener('click', () => {
            recalcNowBtn.classList.add('pulse');
            window.CraftBP.refreshFinancials();
            window.setTimeout(() => recalcNowBtn.classList.remove('pulse'), 600);
        });
    }

    bindFinalOutputQuantityControls();

    // Batch fetch Fuzzwork prices for display across the visible rows, the
    // production tree, the final outputs, and the main product type.
    const fetchInputs = Array.from(document.querySelectorAll('input.fuzzwork-price[data-type-id], input.sale-price-unit[data-type-id], input.real-price[data-type-id]'))
        .filter(inp => {
            const id = parseInt(inp.getAttribute('data-type-id'), 10);
            return id > 0;
        });
    const startupTypeIds = collectStartupPriceTypeIds({
        visibleTypeIds: fetchInputs.map(inp => inp.getAttribute('data-type-id')).filter(Boolean),
        payload: window.BLUEPRINT_DATA,
        productTypeId: CRAFT_BP.productTypeId || getProductTypeIdValue(),
    });
    const fullPriceTypeIds = [...new Set(startupTypeIds)];

    function stashFuzzworkPrices(prices, idsToStash = startupTypeIds) {
        if (!window.SimulationAPI || typeof window.SimulationAPI.setPrice !== 'function') {
            return;
        }
        (Array.isArray(idsToStash) ? idsToStash : []).forEach(tid => {
            const resolved = getFuzzworkPriceFromResponse(prices, tid);
            if (resolved.found && resolved.price > 0) {
                window.SimulationAPI.setPrice(tid, 'fuzzwork', resolved.price);
            }
        });
    }

    const restoredFuzzworkPrices = window.craftBPFlags?.restoredSessionState?.fuzzworkPrices;
    const hasRestoredFuzzworkPrices = Boolean(
        restoredFuzzworkPrices
        && typeof restoredFuzzworkPrices === 'object'
        && Object.keys(restoredFuzzworkPrices).length > 0
    );

    // Keep full scope accessible for explicit refresh actions.
    CRAFT_BP.fullPriceTypeIds = fullPriceTypeIds;

    // Split initialization into two phases:
    // Phase 1: quick (price stashing, immediate dom updates)
    // Phase 2: deferred (heavy financial tab rebuild)
    const initialFinancialSyncPromise = (() => {
        const pricePromise = (isProjectWorkspacePayload() && hasRestoredFuzzworkPrices)
            ? (() => {
                const restored = restoredFuzzworkPrices && typeof restoredFuzzworkPrices === 'object'
                    ? { ...restoredFuzzworkPrices }
                    : {};
                const missingTypeIds = startupTypeIds.filter((tid) => {
                    const key = String(tid || '').trim();
                    if (!key) {
                        return false;
                    }
                    if (!Object.prototype.hasOwnProperty.call(restored, key)) {
                        return true;
                    }
                    const numericValue = Number(restored[key]);
                    return !Number.isFinite(numericValue) || numericValue <= 0;
                });

                if (missingTypeIds.length === 0) {
                    return Promise.resolve(restored);
                }

                return fetchAllPrices(missingTypeIds).then((fetched) => ({
                    ...restored,
                    ...(fetched && typeof fetched === 'object' ? fetched : {}),
                }));
            })()
            : fetchAllPrices(startupTypeIds);

        return pricePromise.then(prices => {
            stashFuzzworkPrices(prices, startupTypeIds);
            populatePrices(fetchInputs, prices);
            applyManualPriceOverrides(window.craftBPFlags?.restoredSessionState?.manualPrices);

            const syncFinalOutputRows = () => {
                const fallbackPromises = [];
                document.querySelectorAll('#financialItemsBody tr[data-final-output="true"]').forEach((row) => {
                    const typeId = Number(row.getAttribute('data-type-id') || 0) || 0;
                    const resolved = getFuzzworkPriceFromResponse(prices, typeId);
                    if (resolved.found) {
                        if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
                            window.SimulationAPI.setPrice(typeId, 'fuzzwork', resolved.price);
                        }
                        const fuzzworkInput = row.querySelector('.fuzzwork-price');
                        if (fuzzworkInput) {
                            applyFuzzworkPriceInputState(fuzzworkInput, resolved.price);
                        }
                    }
                    if (typeof syncFinalOutputRowPriceState === 'function') {
                        syncFinalOutputRowPriceState(row);
                    }

                    const currentDisplayedPrice = Number(row.querySelector('.fuzzwork-price')?.value || 0);
                    if (currentDisplayedPrice <= 0 && typeof ensureFinalOutputRowPrice === 'function') {
                        fallbackPromises.push(
                            ensureFinalOutputRowPrice(row, getSimulationPriceRecord(typeId)).then(() => {
                                if (typeof syncFinalOutputRowPriceState === 'function') {
                                    syncFinalOutputRowPriceState(row);
                                }
                            })
                        );
                    }
                });
                return Promise.all(fallbackPromises);
            };

            syncFinalOutputRows();
            if (typeof updateFinalProductRowFromPayload === 'function') {
                updateFinalProductRowFromPayload(window.BLUEPRINT_DATA || {});
            }

            // Schedule heavy work to idle callback to prevent startup freeze
            if (typeof window.requestIdleCallback === 'function') {
                window.requestIdleCallback(() => {
                    if (typeof updateFinancialTabFromState === 'function') {
                        updateFinancialTabFromState();
                    }
                    syncFinalOutputRows().then(() => {
                        recalcFinancials();
                    });
                }, { timeout: 3000 });
            } else {
                window.setTimeout(() => {
                    if (typeof updateFinancialTabFromState === 'function') {
                        updateFinancialTabFromState();
                    }
                    syncFinalOutputRows().then(() => {
                        recalcFinancials();
                    });
                }, 100);
            }
        });
    })()

    // Bind Load Fuzzwork Prices button
    const loadBtn = document.getElementById('loadFuzzworkBtn');
    if (loadBtn) {
        loadBtn.addEventListener('click', function() {
            fetchAllPrices(CRAFT_BP.fullPriceTypeIds || startupTypeIds).then(prices => {
                stashFuzzworkPrices(prices, CRAFT_BP.fullPriceTypeIds || startupTypeIds);
                populatePrices(fetchInputs, prices);
                applyManualPriceOverrides(window.craftBPFlags?.restoredSessionState?.manualPrices);
                document.querySelectorAll('#financialItemsBody tr[data-final-output="true"]').forEach((row) => {
                    if (typeof syncFinalOutputRowPriceState === 'function') {
                        syncFinalOutputRowPriceState(row);
                    }
                });
                // Explicit user button click: do recalc immediately without deferring
                if (typeof updateFinancialTabFromState === 'function') {
                    updateFinancialTabFromState();
                }
                recalcFinancials();
                persistCraftPageSessionState();
            });
        });
    }

    const resetBtn = document.getElementById('resetManualPricesBtn');
    if (resetBtn) {
        resetBtn.addEventListener('click', () => {
            const priceInputs = document.querySelectorAll('.real-price[data-type-id], .sale-price-unit[data-type-id]');
            priceInputs.forEach(input => {
                const tid = input.getAttribute('data-type-id');
                const priceType = input.classList.contains('sale-price-unit') ? 'sale' : 'real';

                // Both Override columns reset to 0 / empty; calculations fall
                // back to the Reference (fuzzwork) price via SimulationAPI.
                input.value = '0';
                updatePriceInputManualState(input, false);

                if (window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function' && tid) {
                    window.SimulationAPI.setPrice(tid, priceType, 0);
                }
            });

            recalcFinancials();
            persistCraftPageSessionState();
            if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
                window.CraftBP.pushStatus(__('Manual overrides reset'), 'info');
            }
        });
    }

    // Initialize purchase list computation
    const computeButton = document.getElementById('compute-needed');
    if (computeButton) {
        computeButton.addEventListener('click', computeNeededPurchases);
    }

    const copyShoppingEveButton = document.getElementById('copyShoppingEve');
    if (copyShoppingEveButton) {
        copyShoppingEveButton.addEventListener('click', copyShoppingEveFormat);
    }

    // Initialize revenue mode controls (per-unit vs. total project revenue)
    initializeRevenueModeControls();

    // Initialize ME/TE configuration change handlers
    initializeMETEHandlers();
}

/**
 * Initialize ME/TE configuration change handlers
 */
function initializeMETEHandlers() {
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.hasPendingMETEChanges = Boolean(window.craftBPFlags.hasPendingMETEChanges);
    window.craftBPFlags.hasPendingWorkspaceRefresh = Boolean(window.craftBPFlags.hasPendingWorkspaceRefresh);
    updatePendingWorkspaceRefreshNotice();

    const storageKey = getCraftPageMETEStorageKey();

    // Restore ME/TE from localStorage on page load
    restoreMETEFromLocalStorage(storageKey);

    function saveMETEToLocalStorage() {
        const config = getCurrentMETEConfig();
        window.craftBPFlags = window.craftBPFlags || {};
        window.craftBPFlags.pendingMETEConfig = config;
        try {
            withCraftPageSessionStorage((storage) => {
                storage.setItem(storageKey, JSON.stringify(config));
            });
            craftBPDebugLog('ME/TE config saved to localStorage');
        } catch (error) {
            console.error('Error saving to localStorage:', error);
        }
    }

    function markMETEChanges() {
        saveMETEToLocalStorage();
        markPendingWorkspaceRefresh({ sourceTabName: 'configure' });
        persistCraftPageSessionState();
        craftBPDebugLog('Blueprint configuration changes detected - workspace refresh deferred until tab switch');
    }

    if (document.body && document.body.dataset.meteDelegatedAttached !== 'true') {
        document.addEventListener('input', (event) => {
            const target = event.target;
            if (target && (target.classList?.contains('bp-me-input') || target.classList?.contains('bp-te-input'))) {
                markMETEChanges();
            }
        }, true);
        document.addEventListener('change', (event) => {
            const target = event.target;
            if (target && (target.classList?.contains('bp-me-input') || target.classList?.contains('bp-te-input'))) {
                markMETEChanges();
            }
        }, true);
        document.body.dataset.meteDelegatedAttached = 'true';
    }

    const tabButtons = document.querySelectorAll('#craftMainTabs button[data-bs-toggle="tab"]');
    tabButtons.forEach(button => {
        button.addEventListener('shown.bs.tab', function(event) {
            const targetTab = event.target.getAttribute('data-tab-name');
            craftBPDebugLog(`Tab switched to: ${targetTab}`);

            if (targetTab === 'stock' && typeof updateStockManagementTabFromState === 'function') {
                updateStockManagementTabFromState(true);
            }

            const sourceTab = String(window.craftBPFlags?.pendingWorkspaceSourceTab || '').trim();

            if (targetTab && targetTab !== sourceTab && window.craftBPFlags?.hasPendingWorkspaceRefresh) {
                const recalculationTab = resolveRecalculationTabForMainTab(targetTab);
                window.craftBPFlags.pendingWorkspaceTargetTab = recalculationTab;
                window.craftBPFlags.switchingToTab = recalculationTab;
                craftBPDebugLog('Applying pending workspace changes...');
                applyPendingMETEChanges();
            }
        });
    });
    craftBPDebugLog(`Added tab change listeners to ${tabButtons.length} tabs`);
}

/**
 * Restore ME/TE configuration from localStorage
 */
function restoreMETEFromLocalStorage(storageKey) {
    try {
        if (!isCraftPageReloadNavigation()) {
            withCraftPageSessionStorage((storage) => {
                storage.removeItem(storageKey);
            });
            craftBPDebugLog('Cleared stale ME/TE config from sessionStorage');
            return;
        }

        const savedConfig = withCraftPageSessionStorage((storage) => storage.getItem(storageKey));
        if (!savedConfig) {
            craftBPDebugLog('No saved ME/TE config in localStorage');
            return;
        }

        const config = normalizeMETEConfig(JSON.parse(savedConfig));
        craftBPDebugLog('Restoring ME/TE from localStorage:', config);

        if (!window.craftBPFlags?.pendingMETEConfig) {
            window.craftBPFlags = window.craftBPFlags || {};
            window.craftBPFlags.pendingMETEConfig = config;
        }

        applyMETEConfigToInputs(window.craftBPFlags.pendingMETEConfig || config);

        craftBPDebugLog('ME/TE config restored from localStorage');
    } catch (error) {
        console.error('Error restoring from localStorage:', error);
    }
}

/**
 * Apply pending ME/TE changes by recalculating via AJAX without page reload
 * Called when user switches away from Config tab
 */
function applyPendingMETEChanges() {
    if (!window.craftBPFlags?.hasPendingWorkspaceRefresh) {
        return false;
    }

    craftBPDebugLog('Applying pending workspace changes via AJAX refresh...');

    try {
        const recalculateFn = window.CraftBP && typeof window.CraftBP.queueRecalculate === 'function'
            ? window.CraftBP.queueRecalculate.bind(window.CraftBP)
            : recalculateBlueprintWorkspace;

        recalculateFn({
            activeTab: window.craftBPFlags.pendingWorkspaceTargetTab || window.craftBPFlags.switchingToTab || 'materials',
            immediate: true,
        }).catch((error) => {
            console.error('Error applying pending workspace changes:', error);
            if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
                window.CraftBP.pushStatus(__('Unable to refresh workspace'), 'warning');
            }
        });
        return true;

    } catch (error) {
        console.error('Error applying pending workspace changes:', error);
        return false;
    }
}

/**
 * Get current ME/TE configuration from Config tab
 */
function getCurrentMETEConfig() {
    const config = normalizeMETEConfig(window.craftBPFlags?.pendingMETEConfig || buildDefaultMETEConfig());

    if (!isConfigurePaneHydrated()) {
        return config;
    }

    // Get ME/TE inputs from config tab
    const meTeInputs = document.querySelectorAll('#configure-pane input[name^="me_"], #configure-pane input[name^="te_"]');

    craftBPDebugLog(`getCurrentMETEConfig: Found ${meTeInputs.length} inputs`);

    meTeInputs.forEach(input => {
        const name = input.name;
        const value = parseInt(input.value) || 0;

        craftBPDebugLog(`Input ${name} = ${value}`);

        if (name.startsWith('me_')) {
            const typeId = name.replace('me_', '');
            if (!config.blueprintConfigs[typeId]) {
                config.blueprintConfigs[typeId] = {};
            }
            config.blueprintConfigs[typeId].me = Math.max(0, Math.min(value, 10));

            // If this is the main blueprint, store it separately
            const currentBpId = getCurrentBlueprintTypeId();
            if (parseInt(typeId) === parseInt(currentBpId)) {
                config.mainME = config.blueprintConfigs[typeId].me;
                craftBPDebugLog(`Detected main blueprint ME: ${config.mainME}`);
            }
        } else if (name.startsWith('te_')) {
            const typeId = name.replace('te_', '');
            if (!config.blueprintConfigs[typeId]) {
                config.blueprintConfigs[typeId] = {};
            }
            config.blueprintConfigs[typeId].te = Math.max(0, Math.min(value, 20));

            // If this is the main blueprint, store it separately
            const currentBpId = getCurrentBlueprintTypeId();
            if (parseInt(typeId) === parseInt(currentBpId)) {
                config.mainTE = config.blueprintConfigs[typeId].te;
                craftBPDebugLog(`Detected main blueprint TE: ${config.mainTE}`);
            }
        }
    });

    return config;
}

window.applyDeferredCraftBlueprintInputState = applyDeferredCraftBlueprintInputState;

/**
 * Get current blueprint type ID from the page
 */
function getCurrentBlueprintTypeId() {
    // First try to get from page data
    if (window.BLUEPRINT_DATA?.bp_type_id) {
        return window.BLUEPRINT_DATA.bp_type_id;
    }

    // Try to get from URL path
    const pathMatch = window.location.pathname.match(/\/craft\/(\d+)\//);
    if (pathMatch) {
        return pathMatch[1];
    }

    // Fallback: try to get from page data (legacy)
    return window.BLUEPRINT_DATA?.type_id;
}

/**
 * Show loading indicator during recalculation
 */
function showLoadingIndicator() {
    const options = arguments.length > 0 && arguments[0] ? arguments[0] : {};
    clearLoadingOverlayHideTimer();
    const elements = getLoadingOverlayElements();
    setLoadingOverlayCopy(
        options.title || __('Preparing production workspace'),
        options.message || __('We are synchronising materials, production tree and financial data.')
    );
    if (elements.workspace) {
        const activeElement = document.activeElement;
        if (activeElement instanceof HTMLElement && elements.workspace.contains(activeElement)) {
            activeElement.blur();
        }
        elements.workspace.classList.add('is-loading');
        elements.workspace.setAttribute('aria-hidden', 'true');
    }
    if (elements.overlay) {
        elements.overlay.classList.remove('is-hidden');
        elements.overlay.setAttribute('aria-busy', 'true');
    }
    renderLoadingOverlayBootstrap();
}

/**
 * Hide loading indicator
 */
function hideLoadingIndicator() {
    const remainingMs = Math.max(0, Number(loadingOverlayState.minimumVisibleUntil) - getLoadingNow());
    if (remainingMs > 0) {
        clearLoadingOverlayHideTimer();
        loadingOverlayState.hideTimerId = window.setTimeout(() => {
            loadingOverlayState.hideTimerId = null;
            hideLoadingIndicatorNow();
        }, remainingMs);
        return;
    }
    hideLoadingIndicatorNow();
}

window.CraftBPLoading = {
    show: showLoadingIndicator,
    hide: hideLoadingIndicator,
    startBootstrap: startLoadingOverlayBootstrap,
    stepBootstrap: setLoadingOverlayBootstrapStep,
    finishBootstrap: completeLoadingOverlayBootstrap,
    getLastBootstrap: () => loadingOverlayState.lastBootstrap,
};

if (document.getElementById('bpTabs-loading') && window.CraftBPLoading && typeof window.CraftBPLoading.startBootstrap === 'function') {
    window.CraftBPLoading.startBootstrap({
        title: __('Preparing production workspace'),
        message: __('Loading workspace...'),
        minimumVisibleMs: 1200,
        steps: buildWorkspaceBootstrapSteps(),
    });
}

/**
 * Format a number as a price with ISK suffix
 * @param {number} num - The number to format
 * @returns {string} Formatted price string
 */
function formatPrice(num) {
    return num.toLocaleString(window.getIndyHubLocale(), {minimumFractionDigits: 2, maximumFractionDigits: 2}) + ' ISK';
}

/**
 * Format a number with thousand separators
 * @param {number} num - The number to format
 * @returns {string} Formatted number string
 */
function formatNumber(num) {
    return num.toLocaleString(window.getIndyHubLocale(), {minimumFractionDigits: 2, maximumFractionDigits: 2});
}

function formatPercent(value, digits = 2) {
    const numericValue = Number(value) || 0;
    return `${numericValue.toFixed(digits)}%`;
}

function formatDurationCompact(totalSeconds) {
    const seconds = Math.max(0, Math.ceil(Number(totalSeconds) || 0));
    if (!(seconds > 0)) {
        return '0s';
    }

    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const remainingSeconds = seconds % 60;
    const parts = [];

    if (days > 0) {
        parts.push(`${days}d`);
    }
    if (hours > 0 || parts.length > 0) {
        parts.push(`${hours}h`);
    }
    if (minutes > 0 || parts.length > 0) {
        parts.push(`${minutes}m`);
    }
    if (parts.length === 0) {
        parts.push(`${remainingSeconds}s`);
    }

    return parts.join(' ');
}

function getEveJobLaunchMetrics(effectiveCycleSeconds, cycles) {
    const cycleSeconds = Math.max(0, Math.ceil(Number(effectiveCycleSeconds) || 0));
    const cycleCount = Math.max(0, Math.ceil(Number(cycles) || 0));

    if (!(cycleSeconds > 0) || !(cycleCount > 0)) {
        return {
            maxRunsPerJob: 0,
            jobsRequired: 0,
            lastRunStartSeconds: 0,
            exceedsLaunchWindow: false,
        };
    }

    const maxRunsPerJob = Math.max(1, Math.ceil(window.getCraftJobLaunchWindowSeconds() / cycleSeconds));
    const jobsRequired = Math.max(1, Math.ceil(cycleCount / maxRunsPerJob));
    const lastRunStartSeconds = Math.max(0, (cycleCount - 1) * cycleSeconds);

    return {
        maxRunsPerJob,
        jobsRequired,
        lastRunStartSeconds,
        exceedsLaunchWindow: cycleCount > maxRunsPerJob,
    };
}

const structureMotherSystemState = {
    searchTimer: null,
    suggestionsByName: new Map(),
    selectedSolarSystemId: null,
    selectedSolarSystemName: '',
    origin: null,
    jumpDistanceBySystemId: new Map(),
    initialized: false,
    applying: false
};

function getCraftBlueprintUrls() {
    return window.BLUEPRINT_DATA?.urls || {};
}

function getStructureMotherSystemStatusElement() {
    return document.getElementById('structureMotherSystemStatus');
}

function updateStructureMotherSystemStatus(message, variant = 'muted') {
    const statusEl = getStructureMotherSystemStatusElement();
    if (!statusEl) {
        return;
    }
    statusEl.textContent = message || '';
    statusEl.className = 'small mt-2';
    if (variant === 'danger') {
        statusEl.classList.add('text-danger');
        return;
    }
    if (variant === 'success') {
        statusEl.classList.add('text-success');
        return;
    }
    statusEl.classList.add('text-muted');
}

function formatJumpDistance(jumps) {
    if (jumps === null || jumps === undefined) {
        return __('Unreachable');
    }
    const numericJumps = Number(jumps);
    if (!Number.isFinite(numericJumps) || numericJumps < 0) {
        return __('Unreachable');
    }
    if (numericJumps === 0) {
        return __('0 jumps');
    }
    if (numericJumps === 1) {
        return __('1 jump');
    }
    return __(`${numericJumps} jumps`);
}

function populateStructureMotherSystemSuggestions(results) {
    const datalist = document.getElementById('structureMotherSystemSuggestions');
    if (!datalist) {
        return;
    }
    structureMotherSystemState.suggestionsByName = new Map();
    datalist.innerHTML = '';

    (Array.isArray(results) ? results : []).forEach((entry) => {
        const systemName = String(entry?.name || '').trim();
        if (!systemName) {
            return;
        }
        structureMotherSystemState.suggestionsByName.set(systemName.toLowerCase(), entry);
        const option = document.createElement('option');
        option.value = systemName;
        datalist.appendChild(option);
    });
}

async function fetchStructureMotherSystemSuggestions(query) {
    const urls = getCraftBlueprintUrls();
    if (!urls.structure_solar_system_search) {
        return;
    }
    const trimmedQuery = String(query || '').trim();
    if (trimmedQuery.length < 2) {
        populateStructureMotherSystemSuggestions([]);
        return;
    }
    const url = new URL(urls.structure_solar_system_search, window.location.origin);
    url.searchParams.set('q', trimmedQuery);
    const response = await fetch(url.toString(), {
        method: 'GET',
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
    });
    if (!response.ok) {
        throw new Error(`solar-system-search-${response.status}`);
    }
    const payload = await response.json();
    populateStructureMotherSystemSuggestions(Array.isArray(payload?.results) ? payload.results : []);
}

function syncStructureMotherSystemSelectionFromInput() {
    const input = document.getElementById('structureMotherSystemInput');
    if (!input) {
        return;
    }
    const typedName = String(input.value || '').trim();
    const exactSuggestion = structureMotherSystemState.suggestionsByName.get(typedName.toLowerCase()) || null;
    if (exactSuggestion) {
        structureMotherSystemState.selectedSolarSystemId = Number(exactSuggestion.id || 0) || null;
        structureMotherSystemState.selectedSolarSystemName = String(exactSuggestion.name || typedName);
        return;
    }
    // Without an exact match from suggestions, never keep a stale system id
    // from a previous selection because it can override the typed system name.
    structureMotherSystemState.selectedSolarSystemId = null;
    structureMotherSystemState.selectedSolarSystemName = typedName;
}

function getRelevantStructureSystemIds() {
    const systemIds = new Set();
    getStructurePlannerItems().forEach((item) => {
        const options = Array.isArray(item.options) ? item.options : [];
        options.forEach((option) => {
            const solarSystemId = Number(option.solar_system_id || option.solarSystemId || 0) || 0;
            if (solarSystemId > 0) {
                systemIds.add(solarSystemId);
            }
        });
    });
    return Array.from(systemIds.values());
}

function getExactJumpCountForOption(option) {
    if (!option || !structureMotherSystemState.origin) {
        return undefined;
    }
    const solarSystemId = Number(option.solar_system_id || option.solarSystemId || 0) || 0;
    if (!solarSystemId) {
        return undefined;
    }
    if (!structureMotherSystemState.jumpDistanceBySystemId.has(solarSystemId)) {
        return undefined;
    }
    return structureMotherSystemState.jumpDistanceBySystemId.get(solarSystemId);
}

function getDecoratedStructureOption(typeId, structureId) {
    if (!window.SimulationAPI || typeof window.SimulationAPI.getStructureOption !== 'function') {
        return null;
    }
    const baseOption = window.SimulationAPI.getStructureOption(typeId, structureId);
    if (!baseOption) {
        return null;
    }
    const jumps = getExactJumpCountForOption(baseOption);
    if (jumps === undefined) {
        return baseOption;
    }
    const distanceLabel = formatJumpDistance(jumps);
    return Object.assign({}, baseOption, {
        exact_jump_distance: jumps,
        exactJumpDistance: jumps,
        distance_label: distanceLabel,
        distanceLabel
    });
}

function getRankedStructureOptions(item) {
    const options = Array.isArray(item?.options) ? item.options.slice() : [];
    if (!structureMotherSystemState.origin) {
        return options;
    }
    return options
        .map((option, index) => ({
            option,
            index,
            jumps: getExactJumpCountForOption(option)
        }))
        .sort((left, right) => {
            const leftReachable = left.jumps !== null && left.jumps !== undefined;
            const rightReachable = right.jumps !== null && right.jumps !== undefined;
            if (leftReachable && rightReachable && left.jumps !== right.jumps) {
                return left.jumps - right.jumps;
            }
            if (leftReachable !== rightReachable) {
                return leftReachable ? -1 : 1;
            }
            return left.index - right.index;
        })
        .map((entry) => entry.option);
}

function getStructureOptionDisplaySortText(option, typeId) {
    const structureId = Number(option?.structureId || option?.structure_id || 0) || 0;
    const decoratedOption = structureId > 0
        ? (getStructurePlannerOption(typeId, structureId) || option)
        : option;
    return {
        name: String(decoratedOption?.name || ''),
        systemName: String(decoratedOption?.system_name || decoratedOption?.systemName || ''),
        label: String(buildStructureOptionLabel(decoratedOption || {})),
        structureId,
    };
}

function getAlphabetizedStructureOptions(item, typeId) {
    return (Array.isArray(item?.options) ? item.options : [])
        .map((option, index) => ({
            option,
            index,
            sortText: getStructureOptionDisplaySortText(option, typeId),
            isFav: isStructureFavorite(Number(option.structure_id || option.structureId || 0)),
        }))
        .sort((left, right) => {
            // Favorites first
            if (left.isFav !== right.isFav) {
                return left.isFav ? -1 : 1;
            }

            const nameCmp = left.sortText.name.localeCompare(right.sortText.name, window.getIndyHubLocale(), { sensitivity: 'base', numeric: true });
            if (nameCmp !== 0) {
                return nameCmp;
            }

            const systemCmp = left.sortText.systemName.localeCompare(right.sortText.systemName, window.getIndyHubLocale(), { sensitivity: 'base', numeric: true });
            if (systemCmp !== 0) {
                return systemCmp;
            }

            const labelCmp = left.sortText.label.localeCompare(right.sortText.label, window.getIndyHubLocale(), { sensitivity: 'base', numeric: true });
            if (labelCmp !== 0) {
                return labelCmp;
            }

            if (left.sortText.structureId !== right.sortText.structureId) {
                return left.sortText.structureId - right.sortText.structureId;
            }

            return left.index - right.index;
        })
        .map((entry) => entry.option);
}

function chooseNearestStructureOption(item) {
    const rankedOptions = getRankedStructureOptions(item);
    return rankedOptions.length > 0 ? rankedOptions[0] : null;
}

// ---------------------------------------------------------------------------
// Favorite structures
// ---------------------------------------------------------------------------

let _favoriteStructureIds = new Set();
let _favoriteStructureIdsInitialized = false;

function initFavoriteStructureIds(structures) {
    _favoriteStructureIds = new Set(
        (structures || [])
            .filter((s) => s.is_favorite || s.isFavorite)
            .map((s) => Number(s.structure_id || s.structureId || 0))
            .filter((id) => id > 0)
    );
    _favoriteStructureIdsInitialized = true;
}

function isStructureFavorite(structureId) {
    return _favoriteStructureIds.has(Number(structureId || 0));
}

async function toggleStructureFavorite(structureId) {
    const urls = getCraftBlueprintUrls();
    if (!urls.toggle_favorite_structure) {
        return;
    }
    try {
        const response = await fetch(urls.toggle_favorite_structure, {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCsrfToken() || '',
                'Content-Type': 'application/x-www-form-urlencoded',
            },
            body: `structure_id=${encodeURIComponent(Number(structureId || 0))}`,
        });
        if (!response.ok) {
            return;
        }
        const data = await response.json();
        if (data.is_favorite) {
            _favoriteStructureIds.add(Number(structureId));
        } else {
            _favoriteStructureIds.delete(Number(structureId));
        }
        renderStructurePlanner({ force: true });
    } catch (_err) {
        // silently ignore network errors
    }
}


async function applyStructureMotherSystemDistances() {
    const urls = getCraftBlueprintUrls();
    if (!urls.craft_structure_jump_distances) {
        updateStructureMotherSystemStatus(__('Jump-distance API unavailable.'), 'danger');
        return;
    }

    const input = document.getElementById('structureMotherSystemInput');
    const validateButton = document.getElementById('structureMotherSystemValidate');
    const typedName = String(input?.value || '').trim();
    syncStructureMotherSystemSelectionFromInput();

    if (!typedName) {
        structureMotherSystemState.origin = null;
        structureMotherSystemState.jumpDistanceBySystemId = new Map();
        updateStructureMotherSystemStatus(__('Enter a main production system first.'), 'danger');
        renderStructurePlanner();
        return;
    }

    let targetSystemIds = getRelevantStructureSystemIds();
    if (targetSystemIds.length === 0) {
        const loaded = await ensureFullStructurePlannerLoaded();
        if (loaded) {
            renderStructurePlanner();
            targetSystemIds = getRelevantStructureSystemIds();
        }
    }
    if (targetSystemIds.length === 0) {
        updateStructureMotherSystemStatus(__('No structure systems are available for the current production tree.'), 'danger');
        return;
    }

    structureMotherSystemState.applying = true;
    if (validateButton) {
        validateButton.disabled = true;
    }
    updateStructureMotherSystemStatus(__('Refreshing structure distances...'));

    try {
        const url = new URL(urls.craft_structure_jump_distances, window.location.origin);
        if (structureMotherSystemState.selectedSolarSystemId) {
            url.searchParams.set('solar_system_id', String(structureMotherSystemState.selectedSolarSystemId));
        }
        url.searchParams.set('solar_system_name', typedName);
        targetSystemIds.forEach((targetSystemId) => {
            url.searchParams.append('target_system_ids', String(targetSystemId));
        });

        const response = await fetch(url.toString(), {
            method: 'GET',
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        const payload = await response.json();
        if (!response.ok) {
            throw new Error(payload?.error || `jump-distance-${response.status}`);
        }

        structureMotherSystemState.origin = payload.origin || null;
        structureMotherSystemState.selectedSolarSystemId = Number(payload?.origin?.solar_system_id || 0) || null;
        structureMotherSystemState.selectedSolarSystemName = String(payload?.origin?.solar_system_name || typedName);
        if (input) {
            input.value = structureMotherSystemState.selectedSolarSystemName;
        }

        structureMotherSystemState.jumpDistanceBySystemId = new Map(
            (Array.isArray(payload?.distances) ? payload.distances : []).map((entry) => [
                Number(entry?.solar_system_id || 0) || 0,
                entry?.jumps ?? null
            ]).filter(([solarSystemId]) => solarSystemId > 0)
        );

        if (window.SimulationAPI && typeof window.SimulationAPI.setStructureAssignment === 'function') {
            getStructurePlannerItems().forEach((item) => {
                const nearestOption = chooseNearestStructureOption(item);
                const typeId = Number(item.typeId || item.type_id || 0) || 0;
                const structureId = Number(nearestOption?.structure_id || nearestOption?.structureId || 0) || 0;
                if (typeId > 0 && structureId > 0) {
                    window.SimulationAPI.setStructureAssignment(typeId, structureId);
                }
            });
            refreshPlanTreeAfterStructureAssignment();
        }

        renderStructurePlanner();
        markPendingWorkspaceRefresh({ sourceTabName: 'structure' });
        persistCraftPageSessionState();

        updateStructureMotherSystemStatus(
            __(`Nearest structures applied from ${structureMotherSystemState.selectedSolarSystemName}.`),
            'success'
        );
    } catch (error) {
        console.error('[IndyHub] Failed to refresh structure jump distances', error);
        updateStructureMotherSystemStatus(__('Unable to refresh exact jump distances for the selected system.'), 'danger');
    } finally {
        structureMotherSystemState.applying = false;
        if (validateButton) {
            validateButton.disabled = false;
        }
    }
}

function initializeStructureMotherSystemControls() {
    if (structureMotherSystemState.initialized) {
        return;
    }
    const input = document.getElementById('structureMotherSystemInput');
    const validateButton = document.getElementById('structureMotherSystemValidate');
    if (!input || !validateButton) {
        return;
    }

    input.addEventListener('input', () => {
        syncStructureMotherSystemSelectionFromInput();
        persistCraftPageSessionState();
        const query = String(input.value || '').trim();
        if (structureMotherSystemState.searchTimer) {
            window.clearTimeout(structureMotherSystemState.searchTimer);
        }
        structureMotherSystemState.searchTimer = window.setTimeout(() => {
            fetchStructureMotherSystemSuggestions(query).catch((error) => {
                console.error('[IndyHub] Solar system suggestions failed', error);
            });
        }, 180);
    });

    input.addEventListener('change', () => {
        syncStructureMotherSystemSelectionFromInput();
        persistCraftPageSessionState();
    });

    validateButton.addEventListener('click', () => {
        if (!structureMotherSystemState.applying) {
            applyStructureMotherSystemDistances();
        }
    });

    structureMotherSystemState.initialized = true;
    updateStructureMotherSystemStatus(__('Select your main production system, then validate to reassign by exact jumps.'));
}

function getStructurePlannerItems() {
    if (!window.SimulationAPI || typeof window.SimulationAPI.getStructureItems !== 'function') {
        return [];
    }
    const items = window.SimulationAPI.getStructureItems();
    if (!Array.isArray(items)) {
        return [];
    }
    if (typeof window.SimulationAPI.getProductionCycles !== 'function') {
        return items;
    }

    const productionCycles = window.SimulationAPI.getProductionCycles() || [];
    const activeTypeIds = new Set(
        productionCycles
            .map((entry) => Number(entry.typeId || entry.type_id || 0) || 0)
            .filter((typeId) => typeId > 0)
    );

    // Keep planner rows available for the final output even when cycle payloads
    // are temporarily empty or not yet synchronized with the active workspace.
    getFinalOutputTypeIds(window.BLUEPRINT_DATA).forEach((typeId) => {
        const numericTypeId = Number(typeId || 0) || 0;
        if (numericTypeId > 0) {
            activeTypeIds.add(numericTypeId);
        }
    });

    const rootProductTypeId = Number(window.BLUEPRINT_DATA?.product_type_id || window.BLUEPRINT_DATA?.productTypeId || 0) || 0;
    if (rootProductTypeId > 0) {
        activeTypeIds.add(rootProductTypeId);
    }

    if (activeTypeIds.size === 0) {
        return items;
    }

    const filteredItems = items.filter((item) => activeTypeIds.has(Number(item.typeId || item.type_id || 0) || 0));
    return filteredItems.length > 0 ? filteredItems : items;
}

function getStructurePlannerOption(typeId, structureId) {
    return getDecoratedStructureOption(typeId, structureId);
}

let structurePlannerPayloadRequest = null;

function hasFullStructurePlannerOptions() {
    const planner = window.SimulationAPI && typeof window.SimulationAPI.getStructurePlanner === 'function'
        ? window.SimulationAPI.getStructurePlanner()
        : (window.BLUEPRINT_DATA?.structure_planner || window.BLUEPRINT_DATA?.structurePlanner || {});
    const summary = planner && typeof planner === 'object' ? (planner.summary || {}) : {};
    return summary.has_full_options !== false && summary.hasFullOptions !== false;
}

function buildCurrentCraftPayloadUrl(extraParams = {}) {
    const base = window.BLUEPRINT_DATA?.urls?.craft_bp_payload;
    if (!base) {
        return null;
    }

    const url = new URL(base, window.location.origin);
    const includeFullStructureOptions = extraParams.include_full_structure_options;
    if (includeFullStructureOptions === undefined || includeFullStructureOptions === null || includeFullStructureOptions === '') {
        url.searchParams.set('include_full_structure_options', '1');
    } else {
        url.searchParams.set('include_full_structure_options', String(includeFullStructureOptions));
    }
    const currentParams = new URLSearchParams(window.location.search || '');
    currentParams.forEach((value, key) => {
        url.searchParams.set(key, value);
    });
    Object.entries(extraParams).forEach(([key, value]) => {
        if (value !== undefined && value !== null && value !== '') {
            url.searchParams.set(key, String(value));
        }
    });
    if (window.INDY_HUB_DEBUG) {
        url.searchParams.set('indy_debug', '1');
    }
    return url;
}

function ensureFullStructurePlannerLoaded() {
    if (hasFullStructurePlannerOptions()) {
        return Promise.resolve(true);
    }
    if (structurePlannerPayloadRequest) {
        return structurePlannerPayloadRequest;
    }

    const url = buildCurrentCraftPayloadUrl();
    if (!url) {
        return Promise.resolve(false);
    }

    structurePlannerPayloadRequest = fetch(url.toString(), {
        headers: {
            'X-Requested-With': 'XMLHttpRequest',
        },
    })
        .then((response) => {
            if (!response.ok) {
                throw new Error(`Unable to load structure planner (${response.status})`);
            }
            return response.json();
        })
        .then((nextPayload) => {
            const structurePlanner = nextPayload?.structure_planner || nextPayload?.structurePlanner || null;
            if (!structurePlanner) {
                return false;
            }
            if (window.SimulationAPI && typeof window.SimulationAPI.replaceStructurePlanner === 'function') {
                window.SimulationAPI.replaceStructurePlanner(structurePlanner, { preserveAssignments: true });
            }
            window.BLUEPRINT_DATA = window.BLUEPRINT_DATA || {};
            window.BLUEPRINT_DATA.structure_planner = structurePlanner;
            window.BLUEPRINT_DATA.structurePlanner = structurePlanner;
            return hasFullStructurePlannerOptions();
        })
        .catch((error) => {
            console.error('Error loading full structure planner payload:', error);
            return false;
        })
        .finally(() => {
            structurePlannerPayloadRequest = null;
        });

    return structurePlannerPayloadRequest;
}

function computeStructureInstallationSummary() {
    const summary = {
        estimatedItemValue: 0,
        jobCost: 0,
        facilityTax: 0,
        sccSurcharge: 0,
        totalInstallation: 0,
        rows: []
    };

    if (!window.SimulationAPI || typeof window.SimulationAPI.getProductionCycles !== 'function' || typeof window.SimulationAPI.getPrice !== 'function') {
        return summary;
    }

    const productionCycles = window.SimulationAPI.getProductionCycles() || [];
    const plannerItemsByTypeId = new Map(
        getStructurePlannerItems().map((item) => [Number(item.typeId || item.type_id || 0) || 0, item])
    );
    productionCycles.forEach((entry) => {
        const typeId = Number(entry.typeId || entry.type_id || 0) || 0;
        if (!typeId) {
            return;
        }

        const plannerItem = plannerItemsByTypeId.get(typeId) || null;
        const option = getStructurePlannerOption(typeId);
        if (!option) {
            return;
        }

        const cycles = Math.max(0, Math.ceil(Number(entry.cycles || 0))) || 0;
        const producedPerCycle = Math.max(0, Math.ceil(Number(entry.producedPerCycle || entry.produced_per_cycle || 0))) || 0;
        if (!(cycles > 0) || !(producedPerCycle > 0)) {
            return;
        }

        const recipeEstimatedItemValue = computeRecipeEstimatedItemValue(typeId);
        const plannerEstimatedItemValue = Number(
            plannerItem && (plannerItem.estimated_item_value || plannerItem.estimatedItemValue || 0)
        ) || 0;
        const plannerProducedPerCycle = Math.max(
            0,
            Math.ceil(Number(plannerItem && (plannerItem.produced_per_cycle || plannerItem.producedPerCycle || 0)) || 0)
        );
        let estimatedItemValue = recipeEstimatedItemValue.value;
        let estimatedItemValueSource = 'adjusted_components';
        if (!(estimatedItemValue > 0)) {
            estimatedItemValue = plannerEstimatedItemValue;
            estimatedItemValueSource = 'planner';
        }
        if (!(estimatedItemValue > 0)) {
            const priceInfo = window.SimulationAPI.getPrice(typeId, 'buy');
            const fallbackSale = window.SimulationAPI.getPrice(typeId, 'sale');
            const unitValue = (priceInfo && typeof priceInfo.value === 'number' && priceInfo.value > 0)
                ? priceInfo.value
                : ((fallbackSale && typeof fallbackSale.value === 'number') ? fallbackSale.value : 0);
            if (!(unitValue > 0)) {
                return;
            }
            estimatedItemValue = producedPerCycle * unitValue;
            estimatedItemValueSource = 'market_fallback';
        } else if (plannerProducedPerCycle > 0 && plannerProducedPerCycle !== producedPerCycle) {
            estimatedItemValue = estimatedItemValue * (producedPerCycle / plannerProducedPerCycle);
        }

        const systemCostIndexPercent = Number(option.system_cost_index_percent || option.systemCostIndexPercent || 0) || 0;
        const jobCostBonusPercent = Number(option.job_cost_bonus_percent || option.jobCostBonusPercent || 0) || 0;
        const taxPercent = Number(option.tax_percent || option.taxPercent || 0) || 0;
        const baseJobCost = Math.ceil(estimatedItemValue * (systemCostIndexPercent / 100));
        const adjustedJobCost = Math.ceil(baseJobCost * Math.max(0, 1 - (jobCostBonusPercent / 100)));
        const facilityTax = Math.ceil(estimatedItemValue * (taxPercent / 100));
        const sccPercent = Number(window.BLUEPRINT_DATA?.calculation_parameters?.scc_surcharge_percent ?? 4);
        const sccSurcharge = Math.ceil(estimatedItemValue * sccPercent / 100);
        const installationPerCycle = adjustedJobCost + facilityTax + sccSurcharge;
        const totalInstallation = installationPerCycle * cycles;

        summary.estimatedItemValue += estimatedItemValue * cycles;
        summary.jobCost += adjustedJobCost * cycles;
        summary.facilityTax += facilityTax * cycles;
        summary.sccSurcharge += sccSurcharge * cycles;
        summary.totalInstallation += totalInstallation;
        summary.rows.push({
            typeId,
            typeName: entry.typeName || entry.type_name || String(typeId),
            structureName: option.name || '',
            cycles,
            estimatedItemValue,
            estimatedItemValueTotal: estimatedItemValue * cycles,
            baseJobCost,
            adjustedJobCost,
            jobCostTotal: adjustedJobCost * cycles,
            facilityTax,
            facilityTaxTotal: facilityTax * cycles,
            sccSurcharge,
            sccSurchargeTotal: sccSurcharge * cycles,
            installationPerCycle,
            totalInstallation,
            systemCostIndexPercent,
            jobCostBonusPercent,
            taxPercent,
            estimatedItemValueSource,
            adjustedComponentCount: recipeEstimatedItemValue.componentCount,
            pricedAdjustedComponentCount: recipeEstimatedItemValue.pricedComponentCount,
            hasFullAdjustedPriceCoverage: recipeEstimatedItemValue.hasAllAdjustedPrices,
            distanceLabel: option.distance_label || option.distanceLabel || ''
        });
    });

    summary.rows.sort((a, b) => String(a.typeName).localeCompare(String(b.typeName), window.getIndyHubLocale(), { sensitivity: 'base' }));
    return summary;
}

function renderStructureFinancialSummary() {
    ensureStructureSummaryAdjustedPrices();
    const summary = computeStructureInstallationSummary();
    const estimatedItemValueEl = document.getElementById('structureSummaryEstimatedValue');
    const jobCostEl = document.getElementById('structureSummaryJobCost');
    const facilityTaxEl = document.getElementById('structureSummaryFacilityTax');
    const sccEl = document.getElementById('structureSummaryScc');
    const installationEl = document.getElementById('structureSummaryInstallation');
    const installationModalEl = document.getElementById('structureSummaryInstallationModal');
    const emptyEl = document.getElementById('structureSummaryEmpty');
    const modalEmptyEl = document.getElementById('structureSummaryModalEmpty');
    const rowsContainer = document.getElementById('structureCostRows');
    const detailsButton = document.getElementById('structureSummaryDetailsBtn');

    if (estimatedItemValueEl) {
        estimatedItemValueEl.textContent = formatPrice(summary.estimatedItemValue);
    }
    if (jobCostEl) {
        jobCostEl.textContent = formatPrice(summary.jobCost);
    }
    if (facilityTaxEl) {
        facilityTaxEl.textContent = formatPrice(summary.facilityTax);
    }
    if (sccEl) {
        sccEl.textContent = formatPrice(summary.sccSurcharge);
    }
    if (installationEl) {
        installationEl.textContent = formatPrice(summary.totalInstallation);
    }
    if (installationModalEl) {
        installationModalEl.textContent = formatPrice(summary.totalInstallation);
    }
    if (emptyEl) {
        emptyEl.classList.toggle('d-none', summary.rows.length > 0);
    }
    if (modalEmptyEl) {
        modalEmptyEl.classList.toggle('d-none', summary.rows.length > 0);
    }
    if (detailsButton) {
        detailsButton.disabled = summary.rows.length === 0;
    }
    if (rowsContainer) {
        rowsContainer.innerHTML = summary.rows.map((row) => `
            <tr>
                <td>${escapeHtml(row.typeName)}</td>
                <td>
                    <div class="fw-semibold">${escapeHtml(row.structureName)}</div>
                    ${row.distanceLabel ? `<div class="small text-muted">${escapeHtml(row.distanceLabel)}</div>` : ''}
                </td>
                <td class="text-end">${formatInteger(row.cycles)}</td>
                <td>
                    <div class="small"><span class="text-muted">${escapeHtml(__('EIV'))}</span> ${formatPrice(row.estimatedItemValue)} / ${escapeHtml(__('cycle'))}</div>
                    <div class="small"><span class="text-muted">${escapeHtml(__('Job'))}</span> ${formatPrice(row.adjustedJobCost)} · <span class="text-muted">${escapeHtml(__('Tax'))}</span> ${formatPrice(row.facilityTax)} · <span class="text-muted">${escapeHtml(__('SCC'))}</span> ${formatPrice(row.sccSurcharge)}</div>
                    <div class="small text-muted">${escapeHtml(__('Source'))} ${escapeHtml(row.estimatedItemValueSource)}${row.adjustedComponentCount > 0 ? ` · ${escapeHtml(__('Adjusted inputs'))} ${formatInteger(row.pricedAdjustedComponentCount)}/${formatInteger(row.adjustedComponentCount)}` : ''}</div>
                    <div class="small text-muted">SCI ${formatPercent(row.systemCostIndexPercent, 2)} · ${escapeHtml(__('Job bonus'))} ${formatPercent(row.jobCostBonusPercent, 2)} · ${escapeHtml(__('Tax'))} ${formatPercent(row.taxPercent, 2)}</div>
                </td>
                <td class="text-end">
                    <div class="fw-semibold">${formatPrice(row.totalInstallation)}</div>
                    <div class="small text-muted">${formatPrice(row.installationPerCycle)} / ${escapeHtml(__('cycle'))}</div>
                </td>
            </tr>
        `).join('');
    }

    return summary;
}

function buildStructureOptionLabel(option) {
    const systemName = option.system_name || option.systemName || '';
    const distanceLabel = option.distance_label || option.distanceLabel || '';
    const materialBonus = formatPercent(option.material_bonus_percent || option.materialBonusPercent || option.rig_material_bonus_percent || option.rigMaterialBonusPercent || 0, 2);
    const timeBonus = formatPercent(option.time_bonus_percent || option.timeBonusPercent || option.rig_time_bonus_percent || option.rigTimeBonusPercent || 0, 2);
    const jobCost = formatPercent(option.total_installation_cost_percent || option.totalInstallationCostPercent || 0, 2);
    const structureId = Number(option.structure_id || option.structureId || 0);
    const favPrefix = isStructureFavorite(structureId) ? '★ ' : '';
    return `${favPrefix}${option.name} · ${systemName} · ${distanceLabel || __('Standalone')} · ME ${materialBonus} · TE ${timeBonus} · Job ${jobCost}`;
}

function readStructureOptionNumber(option, snakeName, camelName, fallback = 0) {
    if (!option) {
        return fallback;
    }
    const value = option[snakeName] ?? option[camelName] ?? fallback;
    const numericValue = Number(value);
    return Number.isFinite(numericValue) ? numericValue : fallback;
}

function getStructureBonusBreakdowns(option) {
    const rows = option?.bonus_breakdowns || option?.bonusBreakdowns || [];
    return (Array.isArray(rows) ? rows : []).map((row) => ({
        source: String(row?.source || ''),
        label: String(row?.label || row?.source || ''),
        materialEfficiencyPercent: readStructureOptionNumber(row, 'material_efficiency_percent', 'materialEfficiencyPercent', 0),
        timeEfficiencyPercent: readStructureOptionNumber(row, 'time_efficiency_percent', 'timeEfficiencyPercent', 0),
        jobCostPercent: readStructureOptionNumber(row, 'job_cost_percent', 'jobCostPercent', 0),
    }));
}

function getStructureItemBlueprintTypeId(item) {
    const directBlueprintTypeId = Number(item?.blueprint_type_id || item?.blueprintTypeId || 0) || 0;
    if (directBlueprintTypeId > 0) {
        return directBlueprintTypeId;
    }

    const typeId = Number(item?.type_id || item?.typeId || 0) || 0;
    if (!(typeId > 0)) {
        return 0;
    }

    const timeMap = getCraftProductionTimeMap();
    const timeEntry = timeMap[String(typeId)] || timeMap[typeId] || null;
    return Number(timeEntry?.blueprint_type_id || timeEntry?.blueprintTypeId || 0) || 0;
}

function getStructureItemBlueprintME(item) {
    const blueprintTypeId = getStructureItemBlueprintTypeId(item);
    if (blueprintTypeId > 0) {
        return getCurrentBlueprintMEByTypeId(blueprintTypeId);
    }
    const directME = Number(item?.blueprint_material_efficiency || item?.blueprintMaterialEfficiency);
    return Number.isFinite(directME) ? Math.max(0, Math.min(directME, 10)) : 0;
}

function formatStructureBonusDetailLine(label, row, detailKey) {
    const value = formatPercent(row[detailKey], 2);
    const detailLabel = String(row.label || '').trim();
    return detailLabel && detailLabel !== label
        ? `${label}: ${value} (${detailLabel})`
        : `${label}: ${value}`;
}

function buildStructureEfficiencyTooltip(option, metric, item = null) {
    const specs = {
        material: {
            title: 'ME',
            totalSnake: 'material_bonus_percent',
            totalCamel: 'materialBonusPercent',
            detailKey: 'materialEfficiencyPercent',
            structureSnake: 'structure_material_bonus_percent',
            structureCamel: 'structureMaterialBonusPercent',
            rigSnake: 'rig_material_bonus_percent',
            rigCamel: 'rigMaterialBonusPercent',
        },
        time: {
            title: 'TE',
            totalSnake: 'time_bonus_percent',
            totalCamel: 'timeBonusPercent',
            detailKey: 'timeEfficiencyPercent',
            structureSnake: 'structure_time_bonus_percent',
            structureCamel: 'structureTimeBonusPercent',
            rigSnake: 'rig_time_bonus_percent',
            rigCamel: 'rigTimeBonusPercent',
        },
    };
    const spec = specs[metric];
    if (!spec) {
        return '';
    }

    const total = readStructureOptionNumber(option, spec.totalSnake, spec.totalCamel, 0);
    const lines = [spec.title];
    const details = getStructureBonusBreakdowns(option).filter((row) => row[spec.detailKey] > 0);
    if (metric === 'material') {
        lines.push(`${__('BP ME')}: ${formatPercent(getStructureItemBlueprintME(item), 2)}`);
    }

    const rigDetails = details.filter((row) => row.source.trim().toLowerCase() === 'rig');
    const structureDetails = details.filter((row) => row.source.trim().toLowerCase() !== 'rig');
    if (details.length > 0) {
        rigDetails.forEach((row) => {
            lines.push(formatStructureBonusDetailLine(__('Installed rig'), row, spec.detailKey));
        });
        structureDetails.forEach((row) => {
            lines.push(formatStructureBonusDetailLine(__('Structure role bonus'), row, spec.detailKey));
        });
    } else {
        const structureBonus = readStructureOptionNumber(option, spec.structureSnake, spec.structureCamel, 0);
        const rigBonus = readStructureOptionNumber(option, spec.rigSnake, spec.rigCamel, 0);
        if (rigBonus > 0) {
            lines.push(`${__('Installed rig')}: ${formatPercent(rigBonus, 2)}`);
        }
        if (structureBonus > 0) {
            lines.push(`${__('Structure role bonus')}: ${formatPercent(structureBonus, 2)}`);
        }
    }
    lines.push(`${__('Structure bonus total')}: ${formatPercent(total, 2)}`);
    return lines.join('\n');
}

function buildStructureJobTooltip(option, installationRow = null) {
    if (installationRow) {
        const lines = [__('Installation Cost Details')];
        lines.push(`${__('EIV')}: ${formatPrice(Number(installationRow.estimatedItemValue) || 0)} / ${__('cycle')}`);
        lines.push(`${__('Job')}: ${formatPrice(Number(installationRow.adjustedJobCost) || 0)} · ${__('Tax')}: ${formatPrice(Number(installationRow.facilityTax) || 0)} · ${__('SCC')}: ${formatPrice(Number(installationRow.sccSurcharge) || 0)}`);
        lines.push(`${__('Source')}: ${installationRow.estimatedItemValueSource || ''}${Number(installationRow.adjustedComponentCount || 0) > 0 ? ` · ${__('Adjusted inputs')} ${formatInteger(Number(installationRow.pricedAdjustedComponentCount) || 0)}/${formatInteger(Number(installationRow.adjustedComponentCount) || 0)}` : ''}`);
        lines.push(`SCI ${formatPercent(Number(installationRow.systemCostIndexPercent) || 0, 2)} · ${__('Job bonus')} ${formatPercent(Number(installationRow.jobCostBonusPercent) || 0, 2)} · ${__('Tax')} ${formatPercent(Number(installationRow.taxPercent) || 0, 2)}`);
        lines.push(`${__('Total')}: ${formatPrice(Number(installationRow.totalInstallation) || 0)}`);
        lines.push(`${formatPrice(Number(installationRow.installationPerCycle) || 0)} / ${__('cycle')}`);
        return lines.join('\n');
    }

    const systemCostIndex = readStructureOptionNumber(option, 'system_cost_index_percent', 'systemCostIndexPercent', 0);
    const jobBonus = readStructureOptionNumber(option, 'job_cost_bonus_percent', 'jobCostBonusPercent', 0);
    const adjustedJobCost = readStructureOptionNumber(option, 'adjusted_job_cost_percent', 'adjustedJobCostPercent', 0);
    const facilityTax = readStructureOptionNumber(option, 'facility_tax_percent', 'facilityTaxPercent', readStructureOptionNumber(option, 'tax_percent', 'taxPercent', 0));
    const sccSurcharge = readStructureOptionNumber(option, 'scc_surcharge_percent', 'sccSurchargePercent', 0);
    const totalInstallation = readStructureOptionNumber(option, 'total_installation_cost_percent', 'totalInstallationCostPercent', 0);
    const lines = [__('Job cost')];
    lines.push(`SCI: ${formatPercent(systemCostIndex, 2)}`);
    getStructureBonusBreakdowns(option)
        .filter((row) => row.jobCostPercent > 0)
        .forEach((row) => {
            lines.push(`${row.label || __('Job bonus')}: ${formatPercent(row.jobCostPercent, 2)}`);
        });
    if (jobBonus > 0) {
        lines.push(`${__('Total job bonus')}: ${formatPercent(jobBonus, 2)}`);
    }
    lines.push(`${__('Adjusted job')}: ${formatPercent(adjustedJobCost, 2)}`);
    lines.push(`${__('Facility tax')}: ${formatPercent(facilityTax, 2)}`);
    lines.push(`${__('SCC surcharge')}: ${formatPercent(sccSurcharge, 2)}`);
    lines.push(`${__('Total')}: ${formatPercent(totalInstallation, 2)}`);
    return lines.join('\n');
}

function renderStructureMetricCell(option, metric, context = {}) {
    if (!option) {
        return '0.00%';
    }
    const metricSpecs = {
        material: {
            value: readStructureOptionNumber(option, 'material_bonus_percent', 'materialBonusPercent', 0),
            title: buildStructureEfficiencyTooltip(option, 'material', context.item || null),
        },
        time: {
            value: readStructureOptionNumber(option, 'time_bonus_percent', 'timeBonusPercent', 0),
            title: buildStructureEfficiencyTooltip(option, 'time', context.item || null),
        },
        job: {
            value: readStructureOptionNumber(option, 'total_installation_cost_percent', 'totalInstallationCostPercent', 0),
            title: buildStructureJobTooltip(option, context.installationRow || null),
        },
    };
    const spec = metricSpecs[metric];
    if (!spec) {
        return '0.00%';
    }
    const title = escapeHtml(spec.title || '');
    return `<span class="craft-structure-metric" tabindex="0" title="${title}" aria-label="${title}">${formatPercent(spec.value, 2)}</span>`;
}

// ---------------------------------------------------------------------------
// Category-level structure assignments
// ---------------------------------------------------------------------------

const _CATEGORY_LABELS = {
    manufacturing: 'Manufacturing',
    manufacturing_capitals: 'Capital Manufacturing',
    manufacturing_super_capitals: 'Super-capital Manufacturing',
    biochemical_reactions: 'Biochemical Reactions',
    hybrid_reactions: 'Hybrid Reactions',
    composite_reactions: 'Composite Reactions',
};

function renderStructureCategoryAssignments(items) {
    const section = document.getElementById('structureCategorySection');
    const container = document.getElementById('structureCategoryRows');
    if (!section || !container) {
        return;
    }

    // Group items by group_name (e.g. "Construction Components", "Fuel Block"); skip items with no options
    const categoriesMap = new Map();
    items.forEach((item) => {
        const cat = String(item.group_name || item.serviceCategory || item.service_category || '');
        if (!cat) {
            return;
        }
        if (!categoriesMap.has(cat)) {
            categoriesMap.set(cat, []);
        }
        categoriesMap.get(cat).push(item);
    });

    // Hide the section when there's only one item total (no batch value)
    const totalItems = items.length;
    if (categoriesMap.size === 0 || totalItems < 2) {
        section.classList.add('d-none');
        container.innerHTML = '';
        return;
    }
    section.classList.remove('d-none');

    // Build an intersection of compatible structures per category (only structures valid for every item)
    const categoryStructures = new Map();
    categoriesMap.forEach((catItems, cat) => {
        let structureMap = null;
        catItems.forEach((item) => {
            const itemIds = new Set(
                (Array.isArray(item.options) ? item.options : [])
                    .map((opt) => Number(opt.structure_id || opt.structureId || 0))
                    .filter((sid) => sid > 0)
            );
            if (structureMap === null) {
                // Seed with first item's structures
                const opts = Array.isArray(item.options) ? item.options : [];
                structureMap = new Map();
                opts.forEach((opt) => {
                    const sid = Number(opt.structure_id || opt.structureId || 0);
                    if (sid > 0) structureMap.set(sid, opt);
                });
            } else {
                // Keep only structures present in this item too
                for (const sid of structureMap.keys()) {
                    if (!itemIds.has(sid)) structureMap.delete(sid);
                }
            }
        });
        categoryStructures.set(cat, structureMap || new Map());
    });

    container.innerHTML = Array.from(categoriesMap.entries()).map(([cat, catItems], index) => {
        const label = escapeHtml(_CATEGORY_LABELS[cat] || cat);
        const selectId = `structure-category-select-${index}`;
        const count = catItems.length;
        const structures = categoryStructures.get(cat) || new Map();
        const optionMarkup = Array.from(structures.values())
            .sort((a, b) => {
                const nameA = String(a.name || '');
                const nameB = String(b.name || '');
                return nameA.localeCompare(nameB, window.getIndyHubLocale(), { sensitivity: 'base', numeric: true });
            })
            .map((opt) => {
                const sid = Number(opt.structure_id || opt.structureId || 0);
                return `<option value="${sid}">${escapeHtml(opt.name || String(sid))}</option>`;
            }).join('');

        if (!optionMarkup) {
            return '';
        }

        return `<div class="list-group-item px-3 py-2" data-category="${escapeHtml(cat)}">
            <div class="row g-2 align-items-center">
                <div class="col-12 col-md-5 col-lg-4">
                    <label class="d-flex align-items-center gap-2 mb-0" for="${selectId}">
                        <span class="fw-semibold small">${label}</span>
                        <span class="badge text-bg-secondary rounded-pill flex-shrink-0">${count}</span>
                    </label>
                </div>
                <div class="col-12 col-md-7 col-lg-8">
                    <div class="input-group input-group-sm">
                        <select id="${selectId}" class="form-select form-select-sm structure-assignment-select category-structure-select">
                            <option value="">${escapeHtml(__('Select a structure\u2026'))}</option>
                            ${optionMarkup}
                        </select>
                        <button type="button" class="btn btn-sm btn-primary category-apply-btn" aria-label="${escapeHtml(__('Apply'))}: ${label}">
                            ${escapeHtml(__('Apply'))}
                        </button>
                    </div>
                </div>
            </div>
        </div>`;
    }).join('');

    // Bind Apply buttons
    container.querySelectorAll('[data-category]').forEach((row) => {
        const applyBtn = row.querySelector('.category-apply-btn');
        const select = row.querySelector('.category-structure-select');
        if (!applyBtn || !select) {
            return;
        }
        applyBtn.addEventListener('click', () => {
            const structureId = Number(select.value) || 0;
            if (!structureId || !window.SimulationAPI || typeof window.SimulationAPI.setStructureAssignment !== 'function') {
                return;
            }
            const cat = row.getAttribute('data-category');
            const catItems = categoriesMap.get(cat) || [];
            let applied = 0;
            catItems.forEach((item) => {
                const typeId = Number(item.type_id || item.typeId || 0);
                if (typeId > 0) {
                    const ok = window.SimulationAPI.setStructureAssignment(typeId, structureId);
                    if (ok) {
                        applied += 1;
                    }
                }
            });
            if (applied > 0) {
                refreshPlanTreeAfterStructureAssignment();
                renderStructurePlanner();
                markPendingWorkspaceRefresh({ sourceTabName: 'structure' });
                persistCraftPageSessionState();
            }
        });
    });
}

function buildStructureCalculationWarning(plannerData) {
    const invalid = Array.isArray(plannerData?.invalid_structures) ? plannerData.invalid_structures : [];
    const invalidItems = Array.isArray(plannerData?.invalid_items) ? plannerData.invalid_items : [];
    if (invalid.length === 0 && invalidItems.length === 0) return '';
    const entries = invalid.map((entry) => `<li>${escapeHtml(entry.name || String(entry.structure_id))}: ${escapeHtml(entry.error || '')}</li>`)
        .concat(invalidItems.map((entry) => `<li>${escapeHtml(entry.type_name || String(entry.type_id))}: ${escapeHtml(entry.error || '')}</li>`)).join('');
    return `<div class="alert alert-warning" role="alert" data-industry-calculation-warning="true">${escapeHtml(__('Some industry calculations are unavailable. Review the errors below before relying on this plan.'))}<ul class="mb-0">${entries}</ul></div>`;
}

function isStructureCalculationErrorSelected(entry, assignments) {
    const structureId = Number(entry.structure_id);
    if (entry.selection_only) {
        return (entry.selected_type_ids || []).some((typeId) => Number(assignments.get(Number(typeId))) === structureId);
    }
    return Array.from(assignments.values()).some((selectedId) => Number(selectedId) === structureId);
}

function updateSelectedStructureCalculationWarning() {
    const anchor = document.getElementById('craftMainTabs');
    if (!anchor) return;
    const api = window.SimulationAPI;
    const planner = api?.getStructurePlanner?.() || {};
    const assignments = mapLikeToMap(api?.getState?.().structureAssignments);
    const invalid = (Array.isArray(planner.invalid_structures) ? planner.invalid_structures : [])
        .filter((entry) => isStructureCalculationErrorSelected(entry, assignments));
    let notice = document.getElementById('craftSelectedStructureCalculationWarning');
    const invalidItems = Array.isArray(planner.invalid_items) ? planner.invalid_items : [];
    if (invalid.length === 0 && invalidItems.length === 0) {
        notice?.remove();
        return;
    }
    if (!notice) {
        notice = document.createElement('div');
        notice.id = 'craftSelectedStructureCalculationWarning';
        anchor.parentNode.insertBefore(notice, anchor);
    }
    notice.innerHTML = buildStructureCalculationWarning({ invalid_structures: invalid, invalid_items: invalidItems });
}

function renderStructurePlanner(options = {}) {
    updateSelectedStructureCalculationWarning();
    const summaryContainer = document.getElementById('structurePlannerSummary');
    const rowsContainer = document.getElementById('structurePlannerRows');
    const emptyContainer = document.getElementById('structurePlannerEmpty');
    const forceRender = options && options.force === true;

    if (!forceRender && getActiveCraftMainTabName() !== 'structure') {
        return;
    }

    if (!summaryContainer || !rowsContainer || !emptyContainer) {
        return;
    }

    // Sync favorite state from server-provided structure data so dropdowns stay current
    const plannerData = window.SimulationAPI && typeof window.SimulationAPI.getStructurePlanner === 'function'
        ? window.SimulationAPI.getStructurePlanner()
        : null;
    if (!_favoriteStructureIdsInitialized && plannerData?.structures) {
        initFavoriteStructureIds(plannerData.structures);
    }

    const needsFullStructureOptions = !hasFullStructurePlannerOptions();

    if (needsFullStructureOptions) {
        ensureFullStructurePlannerLoaded().then((loaded) => {
            if (loaded) {
                renderStructurePlanner();
            }
        });
    }

    const items = getStructurePlannerItems();
    const currentAssignments = mapLikeToMap(window.SimulationAPI?.getState?.().structureAssignments);
    const calculationWarning = buildStructureCalculationWarning({
        ...plannerData,
        invalid_structures: (Array.isArray(plannerData.invalid_structures) ? plannerData.invalid_structures : [])
            .filter((entry) => !entry.selection_only || isStructureCalculationErrorSelected(entry, currentAssignments)),
    });

    if (items.length === 0) {
        summaryContainer.innerHTML = calculationWarning;
        rowsContainer.innerHTML = '';
        emptyContainer.classList.remove('d-none');
        renderStructureCategoryAssignments([]);
        return;
    }

    renderStructureCategoryAssignments(items);
    emptyContainer.classList.add('d-none');
    const uniqueStructureNames = new Set();
    let weightedMaterialBonus = 0;
    let weightedItemCount = 0;

    items.forEach((item) => {
        const option = getStructurePlannerOption(item.typeId || item.type_id);
        if (!option) {
            return;
        }
        if (option.name) {
            uniqueStructureNames.add(option.name);
        }
        weightedMaterialBonus += Number(option.material_bonus_percent || option.materialBonusPercent || 0) || 0;
        weightedItemCount += 1;
    });

    const summary = computeStructureInstallationSummary();
    const installationRowsByTypeId = new Map(
        (Array.isArray(summary.rows) ? summary.rows : [])
            .map((row) => [Number(row.typeId || row.type_id || 0) || 0, row])
            .filter(([typeId]) => typeId > 0)
    );
    const averageMaterialBonus = weightedItemCount > 0 ? (weightedMaterialBonus / weightedItemCount) : 0;

    summaryContainer.innerHTML = `${calculationWarning}
        <div class="craft-structure-summary-card">
            <div class="craft-structure-summary-label">${__('Selected network')}</div>
            <div class="craft-structure-summary-value">${formatInteger(uniqueStructureNames.size)}</div>
            <div class="craft-structure-summary-meta">${Array.from(uniqueStructureNames).slice(0, 3).map(escapeHtml).join(' · ') || __('No selection')}</div>
        </div>
        <div class="craft-structure-summary-card">
            <div class="craft-structure-summary-label">${__('Average material bonus')}</div>
            <div class="craft-structure-summary-value">${formatPercent(averageMaterialBonus, 2)}</div>
            <div class="craft-structure-summary-meta">${__('Based on currently assigned produced items')}</div>
        </div>
        <div class="craft-structure-summary-card">
            <div class="craft-structure-summary-label">${__('Installation total')}</div>
            <div class="craft-structure-summary-value">${formatPrice(summary.totalInstallation)}</div>
            <div class="craft-structure-summary-meta">${__('Included in Buy and Plan profitability')}</div>
        </div>
    `;

    if (needsFullStructureOptions) {
        summaryContainer.insertAdjacentHTML('afterbegin', `<div class="alert alert-info mb-3">${escapeHtml(__('Loading complete structure options…'))}</div>`);
    }

    rowsContainer.innerHTML = items.map((item) => {
        const typeId = Number(item.typeId || item.type_id || 0) || 0;
        const recommendedStructureId = Number(item.recommendedStructureId || item.recommended_structure_id || 0) || 0;
        const selectedStructureId = Number(item.selectedStructureId || item.selected_structure_id || recommendedStructureId || 0) || 0;
        const selectedOption = getStructurePlannerOption(typeId, selectedStructureId);
        const nearestOption = structureMotherSystemState.origin ? chooseNearestStructureOption(item) : null;
        const recommendedName = nearestOption
            ? String(nearestOption.name || item.recommendedStructureName || item.recommended_structure_name || __('No recommendation'))
            : (item.recommendedStructureName || item.recommended_structure_name || __('No recommendation'));
        const distanceLabel = selectedOption ? (selectedOption.distance_label || selectedOption.distanceLabel || '') : '';
        const installationRow = installationRowsByTypeId.get(typeId) || null;
        const recommendedDistanceLabel = nearestOption
            ? formatJumpDistance(getExactJumpCountForOption(nearestOption))
            : (item.recommendedDistanceLabel || item.recommended_distance_label || '');
        const itemGroupLabel = item.groupName || item.group_name || item.categoryName || item.category_name || item.activityLabel || item.activity_label || '';
        const options = getAlphabetizedStructureOptions(item, typeId);
        let optionMarkup = options.map((option) => {
            const structureId = Number(option.structureId || option.structure_id || 0) || 0;
            const decoratedOption = getStructurePlannerOption(typeId, structureId) || option;
            return `<option value="${structureId}" ${structureId === selectedStructureId ? 'selected' : ''}>${escapeHtml(buildStructureOptionLabel(decoratedOption))}</option>`;
        }).join('');
        if (selectedStructureId > 0 && !options.some((option) => Number(option.structureId || option.structure_id) === selectedStructureId)) {
            optionMarkup = `<option value="${selectedStructureId}" selected disabled>${escapeHtml(__('Selected structure cannot be calculated'))}</option>` + optionMarkup;
        }
        const recommendedIdForApply = nearestOption
            ? (Number(nearestOption.structureId || nearestOption.structure_id || 0) || 0)
            : recommendedStructureId;
        const hasRecommendation = recommendedIdForApply > 0
            && options.some((option) => (Number(option.structureId || option.structure_id || 0) || 0) === recommendedIdForApply);
        const isAlreadyRecommended = hasRecommendation && recommendedIdForApply === selectedStructureId;

        return `
            <tr>
                <td>
                    <div class="fw-semibold">${escapeHtml(item.typeName || item.type_name || String(typeId))}</div>
                    <div class="small text-muted">${escapeHtml(itemGroupLabel)}</div>
                </td>
                <td>
                    <div class="fw-semibold">${escapeHtml(recommendedName)}</div>
                    <div class="small text-muted">${escapeHtml(recommendedDistanceLabel)}</div>
                </td>
                <td>
                    <div class="d-flex align-items-center gap-1">
                        <button type="button" class="btn btn-outline-primary btn-sm structure-assign-recommended-btn" data-type-id="${typeId}" data-recommended-structure-id="${recommendedIdForApply}" title="${escapeHtml(__('Reset to recommended structure'))}" aria-label="${escapeHtml(__('Reset to recommended structure'))}" ${hasRecommendation ? '' : 'disabled'} ${isAlreadyRecommended ? 'disabled' : ''}>
                            <i class="fas fa-undo"></i>
                        </button>
                        <select class="form-select form-select-sm structure-assignment-select" data-type-id="${typeId}">
                            ${optionMarkup}
                        </select>
                    </div>
                </td>
                <td class="text-end fw-semibold">${renderStructureMetricCell(selectedOption, 'material', { item })}</td>
                <td class="text-end fw-semibold">${renderStructureMetricCell(selectedOption, 'time', { item })}</td>
                <td class="text-end fw-semibold">${renderStructureMetricCell(selectedOption, 'job', { installationRow })}</td>
                <td><span class="badge bg-secondary-subtle text-secondary-emphasis">${escapeHtml(distanceLabel || __('Standalone'))}</span></td>
            </tr>
        `;
    }).join('');

    const applyStructureAssignment = (typeId, structureId) => {
        if (!typeId || !structureId || !window.SimulationAPI || typeof window.SimulationAPI.setStructureAssignment !== 'function') {
            return;
        }
        window.SimulationAPI.setStructureAssignment(typeId, structureId);
        refreshPlanTreeAfterStructureAssignment();
        renderStructurePlanner();
        markPendingWorkspaceRefresh({ sourceTabName: 'structure' });
        persistCraftPageSessionState();
    };

    rowsContainer.querySelectorAll('.structure-assignment-select').forEach((select) => {
        if (select.dataset.boundChange === 'true') {
            return;
        }
        select.addEventListener('change', () => {
            applyStructureAssignment(Number(select.getAttribute('data-type-id')) || 0, Number(select.value) || 0);
        });
        select.dataset.boundChange = 'true';
    });

    rowsContainer.querySelectorAll('.structure-assign-recommended-btn').forEach((button) => {
        if (button.dataset.boundClick === 'true') {
            return;
        }
        button.addEventListener('click', () => {
            applyStructureAssignment(
                Number(button.getAttribute('data-type-id')) || 0,
                Number(button.getAttribute('data-recommended-structure-id')) || 0
            );
        });
        button.dataset.boundClick = 'true';
    });
}

// ---------------------------------------------------------------------------
// Market fees (database-backed character preference + project state)
// ---------------------------------------------------------------------------

let marketFeePatchSequence = 0;
const MARKET_PURPOSE_SALE = 'market_sale';
const MARKET_PURPOSE_PERSONAL = 'personal_use';

function getMarketFeeCsrfToken() {
    const match = document.cookie.match(/csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : '';
}

function normalizeMarketFeePercent(value) {
    const numeric = Number.parseFloat(value);
    if (!Number.isFinite(numeric)) {
        return 0;
    }
    return Math.min(100, Math.max(0, numeric));
}

function getMarketFeeProfiles() {
    const payload = window.BLUEPRINT_DATA?.market_fee_profiles;
    return payload && typeof payload === 'object' ? payload : { characters: [], default_character_id: null };
}

function getMarketFeeCharacters() {
    const characters = getMarketFeeProfiles().characters;
    return Array.isArray(characters) ? characters : [];
}

function getMarketFeeCharacter(characterId) {
    const normalizedId = Number(characterId) || 0;
    return getMarketFeeCharacters().find((entry) => Number(entry?.character_id || 0) === normalizedId) || null;
}

function getDefaultBrokerFeeForCharacter(character) {
    if (!character || typeof character !== 'object') {
        return 0;
    }
    if (character.saved_broker_fee_percent != null) {
        return normalizeMarketFeePercent(character.saved_broker_fee_percent);
    }
    return normalizeMarketFeePercent(character.estimated_broker_fee_percent);
}

function normalizeMarketFeeState(rawState, options = {}) {
    const state = rawState && typeof rawState === 'object' ? rawState : {};
    const rawPurpose = String(state.purpose || '').trim().toLowerCase();
    const purpose = [MARKET_PURPOSE_SALE, MARKET_PURPOSE_PERSONAL].includes(rawPurpose)
        ? rawPurpose
        : '';
    const characters = getMarketFeeCharacters();
    const availableIds = new Set(characters.map((entry) => Number(entry?.character_id || 0)).filter((id) => id > 0));
    let sellerCharacterId = Number(state.sellerCharacterId || 0) || 0;
    if (!availableIds.has(sellerCharacterId)) {
        const payloadDefault = Number(getMarketFeeProfiles().default_character_id || 0) || 0;
        sellerCharacterId = availableIds.has(payloadDefault)
            ? payloadDefault
            : (characters.length > 0 ? Number(characters[0].character_id || 0) : 0);
    }

    const character = getMarketFeeCharacter(sellerCharacterId);
    const hasStoredBrokerValue = Object.prototype.hasOwnProperty.call(state, 'brokerFeePercent');
    const brokerFeePercent = options.preferCharacterDefault
        || options.preferSavedBroker
        || !hasStoredBrokerValue
        ? getDefaultBrokerFeeForCharacter(character)
        : normalizeMarketFeePercent(state.brokerFeePercent);

    return {
        purpose,
        sellerCharacterId: sellerCharacterId || null,
        brokerFeePercent,
        safetyTaxPercent: normalizeMarketFeePercent(state.safetyTaxPercent),
    };
}

function getMarketFeeState() {
    window.craftBPFlags = window.craftBPFlags || {};
    if (window.craftBPFlags.marketFees && typeof window.craftBPFlags.marketFees === 'object') {
        return normalizeMarketFeeState(window.craftBPFlags.marketFees);
    }
    const restored = window.craftBPFlags?.restoredSessionState?.marketFees
        ?? window.BLUEPRINT_DATA?.workspace_state?.marketFees;
    window.craftBPFlags.marketFees = normalizeMarketFeeState(
        restored,
        { preferSavedBroker: true }
    );
    return window.craftBPFlags.marketFees;
}

function getSalesTaxPercentForCharacter(character) {
    // The literal is a compatibility fallback for pre-parameter payloads.
    return normalizeMarketFeePercent(character?.sales_tax_percent ?? getMarketFeeProfiles().default_sales_tax_percent ?? 7.5);
}

function setMarketFeePersistStatus(message, variant = 'secondary') {
    const status = document.getElementById('marketFeePersistStatus');
    if (!status) {
        return;
    }
    status.textContent = message;
    status.className = `badge bg-${variant}-subtle text-${variant}-emphasis`;
}

function populateMarketFeeCharacterSelect() {
    const select = document.getElementById('marketFeeSellerCharacter');
    if (!select) {
        return;
    }
    const characters = getMarketFeeCharacters();
    select.innerHTML = '';
    if (characters.length === 0) {
        const option = document.createElement('option');
        option.value = '';
        option.textContent = __('No character available');
        select.appendChild(option);
        select.disabled = true;
        return;
    }
    characters.forEach((character) => {
        const option = document.createElement('option');
        option.value = String(Number(character.character_id || 0));
        option.textContent = String(character.name || character.character_id || '');
        select.appendChild(option);
    });
    select.disabled = false;
}

function applyMarketFeeStateToInputs() {
    const state = getMarketFeeState();
    const character = getMarketFeeCharacter(state.sellerCharacterId);
    const appliesMarketFees = state.purpose === MARKET_PURPOSE_SALE;
    const sellerSelect = document.getElementById('marketFeeSellerCharacter');
    const brokerInput = document.getElementById('marketFeeBrokerPercent');
    const salesTaxInput = document.getElementById('marketFeeSalesTaxPercent');
    const safetyInput = document.getElementById('marketFeeSafetyTaxPercent');
    const brokerHint = document.getElementById('marketFeeBrokerHint');
    const salesTaxHint = document.getElementById('marketFeeSalesTaxHint');
    const forSellSwitch = document.getElementById('marketForSellSwitch');
    const forSellValue = document.getElementById('marketForSellValue');
    const feesSection = document.getElementById('marketFeesSection');

    if (forSellSwitch) {
        forSellSwitch.checked = appliesMarketFees;
    }
    if (forSellValue) {
        forSellValue.textContent = appliesMarketFees ? __('Yes') : __('No');
        forSellValue.className = appliesMarketFees
            ? 'badge bg-success-subtle text-success-emphasis ms-2'
            : 'badge bg-secondary-subtle text-secondary-emphasis ms-2';
    }
    if (feesSection) {
        feesSection.classList.toggle('d-none', !appliesMarketFees);
    }
    document.querySelectorAll('.market-fee-summary-row').forEach((row) => {
        row.classList.toggle('d-none', !appliesMarketFees);
    });

    if (sellerSelect) {
        sellerSelect.value = state.sellerCharacterId ? String(state.sellerCharacterId) : '';
        sellerSelect.disabled = !appliesMarketFees || getMarketFeeCharacters().length === 0;
    }
    if (brokerInput) {
        brokerInput.value = normalizeMarketFeePercent(state.brokerFeePercent).toFixed(2);
        brokerInput.disabled = !appliesMarketFees || !character;
    }
    if (salesTaxInput) {
        salesTaxInput.value = getSalesTaxPercentForCharacter(character).toFixed(3).replace(/0+$/, '').replace(/\.$/, '');
        salesTaxInput.disabled = !appliesMarketFees || !character;
    }
    if (safetyInput) {
        safetyInput.value = normalizeMarketFeePercent(state.safetyTaxPercent).toFixed(2);
        safetyInput.disabled = !appliesMarketFees || !character;
    }
    if (brokerHint) {
        if (!character) {
            brokerHint.textContent = __('Select a character to calculate market fees.');
        } else if (character.saved_broker_fee_percent != null) {
            brokerHint.textContent = __('Saved rate for this character.');
        } else {
            brokerHint.textContent = __('Estimated from Broker Relations; standings are not included.');
        }
    }
    if (salesTaxHint) {
        salesTaxHint.textContent = character?.skills_missing
            ? __('Skill snapshot unavailable; using the base rate.')
            : `${__('Accounting')} ${Number(character?.accounting_level || 0)}`;
    }
}

function setMarketFeeState(nextState, options = {}) {
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.marketFees = normalizeMarketFeeState(nextState, options);
    if (options.syncInputs !== false) {
        applyMarketFeeStateToInputs();
    }
    if (options.recalc !== false && typeof recalcFinancials === 'function') {
        recalcFinancials();
    }
    if (options.persistSession !== false && typeof persistCraftPageSessionState === 'function') {
        persistCraftPageSessionState();
    }
}

async function persistMarketFeeWorkspaceState() {
    const state = getMarketFeeState();
    const updateUrl = String(window.BLUEPRINT_DATA?.urls?.update_workspace_state || '').trim();
    if (!updateUrl || !state.purpose) {
        setMarketFeePersistStatus(__('Not saved'), 'secondary');
        return;
    }

    const requestSequence = ++marketFeePatchSequence;
    setMarketFeePersistStatus(__('Saving…'), 'info');
    try {
        const response = await fetch(updateUrl, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getMarketFeeCsrfToken(),
            },
            credentials: 'same-origin',
            body: JSON.stringify({ marketFees: state }),
        });
        if (!response.ok) {
            throw new Error(`Market fee workspace update failed (${response.status})`);
        }
        if (requestSequence !== marketFeePatchSequence) {
            return;
        }
        const character = getMarketFeeCharacter(state.sellerCharacterId);
        if (character && state.purpose === MARKET_PURPOSE_SALE) {
            character.saved_broker_fee_percent = normalizeMarketFeePercent(state.brokerFeePercent);
        }
        setMarketFeePersistStatus(__('Saved'), 'success');
        applyMarketFeeStateToInputs();
    } catch (error) {
        if (requestSequence !== marketFeePatchSequence) {
            return;
        }
        console.error('[CraftMarketFees] Unable to save market fee preferences', error);
        setMarketFeePersistStatus(__('Save failed'), 'danger');
    }
}

function initializeMarketFeeControls() {
    const sellerSelect = document.getElementById('marketFeeSellerCharacter');
    const brokerInput = document.getElementById('marketFeeBrokerPercent');
    const safetyInput = document.getElementById('marketFeeSafetyTaxPercent');
    const forSellSwitch = document.getElementById('marketForSellSwitch');

    populateMarketFeeCharacterSelect();
    applyMarketFeeStateToInputs();

    if (sellerSelect && sellerSelect.dataset.marketFeesBound !== 'true') {
        sellerSelect.addEventListener('change', () => {
            const selectedCharacterId = Number(sellerSelect.value || 0) || null;
            setMarketFeeState(
                {
                    ...getMarketFeeState(),
                    sellerCharacterId: selectedCharacterId,
                },
                { preferCharacterDefault: true }
            );
            persistMarketFeeWorkspaceState();
        });
        sellerSelect.dataset.marketFeesBound = 'true';
    }

    if (brokerInput && brokerInput.dataset.marketFeesBound !== 'true') {
        brokerInput.addEventListener('input', () => {
            setMarketFeePersistStatus(__('Not saved'), 'secondary');
            setMarketFeeState({
                ...getMarketFeeState(),
                brokerFeePercent: brokerInput.value,
            }, { persistSession: true, syncInputs: false });
        });
        brokerInput.addEventListener('change', () => {
            setMarketFeeState({
                ...getMarketFeeState(),
                brokerFeePercent: brokerInput.value,
            });
            persistMarketFeeWorkspaceState();
        });
        brokerInput.dataset.marketFeesBound = 'true';
    }

    if (safetyInput && safetyInput.dataset.marketFeesBound !== 'true') {
        safetyInput.addEventListener('input', () => {
            setMarketFeePersistStatus(__('Not saved'), 'secondary');
            setMarketFeeState({
                ...getMarketFeeState(),
                safetyTaxPercent: safetyInput.value,
            }, { persistSession: true, syncInputs: false });
        });
        safetyInput.addEventListener('change', () => {
            setMarketFeeState({
                ...getMarketFeeState(),
                safetyTaxPercent: safetyInput.value,
            });
            persistMarketFeeWorkspaceState();
        });
        safetyInput.dataset.marketFeesBound = 'true';
    }

    if (forSellSwitch && forSellSwitch.dataset.marketFeesBound !== 'true') {
        forSellSwitch.addEventListener('change', () => {
            setMarketFeeState({
                ...getMarketFeeState(),
                purpose: forSellSwitch.checked ? MARKET_PURPOSE_SALE : MARKET_PURPOSE_PERSONAL,
            });
            persistMarketFeeWorkspaceState();
        });
        forSellSwitch.dataset.marketFeesBound = 'true';
    }

    const currentState = getMarketFeeState();
    const currentCharacter = getMarketFeeCharacter(currentState.sellerCharacterId);
    const persistedWorkspaceState = window.BLUEPRINT_DATA?.workspace_state?.marketFees;
    const hasPersistedState = Boolean(
        currentState.purpose && (currentCharacter?.saved_broker_fee_percent != null
        || Number(persistedWorkspaceState?.sellerCharacterId || 0) === Number(currentState.sellerCharacterId || 0)
        || String(persistedWorkspaceState?.purpose || '') === currentState.purpose)
    );
    setMarketFeePersistStatus(
        hasPersistedState ? __('Saved') : __('Not saved'),
        hasPersistedState ? 'success' : 'secondary'
    );

}

function computeMarketFeeAmounts(grossMarketRevenue) {
    const taxableRevenue = Math.max(0, Number(grossMarketRevenue) || 0);
    const state = getMarketFeeState();
    const character = getMarketFeeCharacter(state.sellerCharacterId);
    if (state.purpose !== MARKET_PURPOSE_SALE || !character) {
        return { brokerFee: 0, salesTax: 0, safetyTax: 0, total: 0 };
    }
    const brokerFee = Math.round(taxableRevenue * (normalizeMarketFeePercent(state.brokerFeePercent) / 100));
    const salesTax = Math.round(taxableRevenue * (getSalesTaxPercentForCharacter(character) / 100));
    const safetyTax = Math.round(taxableRevenue * (normalizeMarketFeePercent(state.safetyTaxPercent) / 100));
    return {
        brokerFee,
        salesTax,
        safetyTax,
        total: brokerFee + salesTax + safetyTax,
    };
}

// ---------------------------------------------------------------------------
// Revenue mode (per-unit sale prices vs. lump-sum total project revenue)
// ---------------------------------------------------------------------------

const REVENUE_MODE_PER_UNIT = 'per_unit';
const REVENUE_MODE_TOTAL = 'total';

function normalizeRevenueMode(value) {
    return String(value || '').trim().toLowerCase() === REVENUE_MODE_TOTAL
        ? REVENUE_MODE_TOTAL
        : REVENUE_MODE_PER_UNIT;
}

function normalizeRevenueTotalOverride(value) {
    const num = Number.parseFloat(value);
    return Number.isFinite(num) && num > 0 ? num : 0;
}

function normalizeOutputGroupRevenueOverrides(rawValue) {
    if (!rawValue || typeof rawValue !== 'object' || Array.isArray(rawValue)) {
        return {};
    }
    const normalized = {};
    Object.entries(rawValue).forEach(([groupKey, overrideValue]) => {
        const key = String(groupKey || '').trim();
        if (!key) {
            return;
        }
        const price = normalizeRevenueTotalOverride(overrideValue);
        if (price > 0) {
            normalized[key] = price;
        }
    });
    return normalized;
}

function getOutputGroupRevenueOverrides() {
    window.craftBPFlags = window.craftBPFlags || {};
    if (
        window.craftBPFlags.outputGroupRevenueOverrides
        && typeof window.craftBPFlags.outputGroupRevenueOverrides === 'object'
        && !Array.isArray(window.craftBPFlags.outputGroupRevenueOverrides)
    ) {
        return window.craftBPFlags.outputGroupRevenueOverrides;
    }

    const restored = window.craftBPFlags?.restoredSessionState?.outputGroupRevenueOverrides
        ?? window.BLUEPRINT_DATA?.workspace_state?.outputGroupRevenueOverrides;
    const normalized = normalizeOutputGroupRevenueOverrides(restored);
    window.craftBPFlags.outputGroupRevenueOverrides = normalized;
    return normalized;
}

function getOutputGroupRevenueOverride(groupKey) {
    const key = String(groupKey || '').trim();
    if (!key) {
        return 0;
    }
    const overrides = getOutputGroupRevenueOverrides();
    return normalizeRevenueTotalOverride(overrides[key]);
}

function applyOutputGroupRevenueOverrideInputs() {
    const mode = getRevenueMode();
    document.querySelectorAll('.financial-output-group-override').forEach((input) => {
        const groupKey = String(input.getAttribute('data-output-group-key') || '').trim();
        const value = getOutputGroupRevenueOverride(groupKey);
        const formatted = value > 0 ? value.toFixed(2) : '0';
        if (input.value !== formatted) {
            input.value = formatted;
        }
        input.disabled = mode === REVENUE_MODE_TOTAL;
    });

    document.querySelectorAll('.financial-output-group-override-reset').forEach((button) => {
        const groupKey = String(button.getAttribute('data-output-group-key') || '').trim();
        button.disabled = mode === REVENUE_MODE_TOTAL || getOutputGroupRevenueOverride(groupKey) <= 0;
    });
}

function setOutputGroupRevenueOverride(groupKey, value, options = {}) {
    const key = String(groupKey || '').trim();
    if (!key) {
        return;
    }
    const normalizedValue = normalizeRevenueTotalOverride(value);
    const nextOverrides = {
        ...getOutputGroupRevenueOverrides(),
    };

    if (normalizedValue > 0) {
        nextOverrides[key] = normalizedValue;
    } else {
        delete nextOverrides[key];
    }

    window.craftBPFlags.outputGroupRevenueOverrides = nextOverrides;

    if (options.syncInputs !== false) {
        applyOutputGroupRevenueOverrideInputs();
    }
    if (options.recalc !== false && typeof recalcFinancials === 'function') {
        recalcFinancials();
    }
    if (options.persist !== false && typeof persistCraftPageSessionState === 'function') {
        persistCraftPageSessionState();
    }
}

window.setOutputGroupRevenueOverride = setOutputGroupRevenueOverride;

function getRevenueMode() {
    window.craftBPFlags = window.craftBPFlags || {};
    if (window.craftBPFlags.revenueMode === REVENUE_MODE_TOTAL
        || window.craftBPFlags.revenueMode === REVENUE_MODE_PER_UNIT) {
        return window.craftBPFlags.revenueMode;
    }
    const restored = window.craftBPFlags?.restoredSessionState?.revenueMode
        || window.BLUEPRINT_DATA?.workspace_state?.revenueMode;
    const normalized = normalizeRevenueMode(restored);
    window.craftBPFlags.revenueMode = normalized;
    return normalized;
}

function getRevenueTotalOverride() {
    window.craftBPFlags = window.craftBPFlags || {};
    if (Number.isFinite(window.craftBPFlags.revenueTotalOverride)) {
        return Math.max(0, Number(window.craftBPFlags.revenueTotalOverride));
    }
    const restored = window.craftBPFlags?.restoredSessionState?.revenueTotalOverride
        ?? window.BLUEPRINT_DATA?.workspace_state?.revenueTotalOverride;
    const normalized = normalizeRevenueTotalOverride(restored);
    window.craftBPFlags.revenueTotalOverride = normalized;
    return normalized;
}

function setRevenueMode(mode, options = {}) {
    const normalized = normalizeRevenueMode(mode);
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.revenueMode = normalized;
    applyRevenueModeToInputs();
    if (options.recalc !== false && typeof recalcFinancials === 'function') {
        recalcFinancials();
    }
    if (options.persist !== false && typeof persistCraftPageSessionState === 'function') {
        persistCraftPageSessionState();
    }
}

function setRevenueTotalOverride(value, options = {}) {
    const normalized = normalizeRevenueTotalOverride(value);
    window.craftBPFlags = window.craftBPFlags || {};
    window.craftBPFlags.revenueTotalOverride = normalized;
    if (options.recalc !== false && typeof recalcFinancials === 'function') {
        recalcFinancials();
    }
    // Re-sync the visible input with the normalized value so the UI cannot
    // diverge from the persisted/computed override (e.g. when the user types
    // a negative or non-numeric value, the field would otherwise still show
    // the raw text while calculations and persistence use the normalized 0).
    // Skipped during 'input' events (syncInput=false) to avoid disrupting
    // the cursor while the user is still typing — the 'change' handler
    // performs the resync on blur/Enter.
    if (options.syncInput !== false && typeof applyRevenueModeToInputs === 'function') {
        applyRevenueModeToInputs();
    }
    if (options.persist !== false && typeof persistCraftPageSessionState === 'function') {
        persistCraftPageSessionState();
    }
}

function applyRevenueModeToInputs() {
    const mode = getRevenueMode();
    const totalGroup = document.getElementById('financialRevenueTotalGroup');
    const totalInput = document.getElementById('financialRevenueTotalOverride');
    const modeSelect = document.getElementById('financialRevenueMode');
    const hint = document.getElementById('financialRevenueModeHint');

    if (modeSelect && modeSelect.value !== mode) {
        modeSelect.value = mode;
    }
    if (totalInput) {
        const override = getRevenueTotalOverride();
        const formatted = override > 0 ? override.toFixed(2) : '0';
        if (totalInput.value !== formatted) {
            totalInput.value = formatted;
        }
    }
    if (totalGroup) {
        totalGroup.hidden = mode !== REVENUE_MODE_TOTAL;
    }
    if (hint) {
        hint.textContent = mode === REVENUE_MODE_TOTAL
            ? __('Set one fixed sale price for the whole fitted ship/project; per-item sale prices are ignored in this mode.')
            : __('Set sale prices per output item (ship + fit items). Revenue is the sum of each item price × quantity.');
    }

    // Disable/enable per-unit sale-price inputs on final-output rows so the
    // user clearly sees they have no effect when total mode is on. The inputs
    // remain visible (non-destructive) so they can be tweaked freely; their
    // values are re-used the moment the mode flips back to per-unit.
    document.querySelectorAll('#financialItemsBody tr[data-final-output="true"] .sale-price-unit').forEach((input) => {
        if (mode === REVENUE_MODE_TOTAL) {
            input.setAttribute('disabled', 'disabled');
            input.classList.add('craft-revenue-input-disabled');
        } else {
            input.removeAttribute('disabled');
            input.classList.remove('craft-revenue-input-disabled');
        }
    });

    applyOutputGroupRevenueOverrideInputs();
}

function initializeRevenueModeControls() {
    const modeSelect = document.getElementById('financialRevenueMode');
    const totalInput = document.getElementById('financialRevenueTotalOverride');

    if (modeSelect && modeSelect.dataset.revenueModeBound !== 'true') {
        modeSelect.value = getRevenueMode();
        modeSelect.addEventListener('change', () => {
            setRevenueMode(modeSelect.value);
        });
        modeSelect.dataset.revenueModeBound = 'true';
    }

    if (totalInput && totalInput.dataset.revenueOverrideBound !== 'true') {
        const override = getRevenueTotalOverride();
        totalInput.value = override > 0 ? override.toFixed(2) : '0';
        // While the user is still typing, only update the stored value and
        // recompute totals — do NOT rewrite the input back, otherwise the
        // cursor/selection jumps as soon as the value is normalized.
        totalInput.addEventListener('input', () => {
            setRevenueTotalOverride(totalInput.value, { syncInput: false });
        });
        // On blur / Enter, re-sync the visible input with the normalized
        // value so any invalid entry (negative, NaN, etc.) is visibly
        // corrected to match the persisted/computed override.
        totalInput.addEventListener('change', () => {
            setRevenueTotalOverride(totalInput.value);
        });
        totalInput.dataset.revenueOverrideBound = 'true';
    }

    applyRevenueModeToInputs();
}

function getFinancialRowLabel(row) {
    return String(row?.querySelector('.craft-planner-item-name')?.textContent || '').trim()
        || String(row?.getAttribute('data-type-id') || '').trim()
        || __('Unknown item');
}

function getFinancialRowEffectiveUnitPrice(row, priceKind) {
    const typeId = Number(row?.getAttribute('data-type-id') || 0) || 0;
    const overrideSelector = priceKind === 'sale' ? '.sale-price-unit' : '.real-price';
    const overrideValue = Number.parseFloat(row?.querySelector(overrideSelector)?.value) || 0;
    if (overrideValue > 0) {
        return overrideValue;
    }

    if (window.SimulationAPI && typeof window.SimulationAPI.getPrice === 'function' && typeId) {
        const info = window.SimulationAPI.getPrice(typeId, priceKind === 'sale' ? 'sale' : 'buy');
        const apiValue = info && typeof info.value === 'number' ? info.value : 0;
        if (apiValue > 0) {
            return apiValue;
        }
    }

    return Number.parseFloat(row?.querySelector('.fuzzwork-price')?.value) || 0;
}

function getZeroPricedFinancialRows(revenueMode) {
    return Array.from(document.querySelectorAll('#financialItemsBody tr[data-type-id]'))
        .reduce((groups, row) => {
            const label = getFinancialRowLabel(row);
            if (row.getAttribute('data-final-output') === 'true') {
                const outputGroupKey = String(row.dataset.outputGroup || '').trim();
                const hasGroupOverride = revenueMode !== REVENUE_MODE_TOTAL
                    && getOutputGroupRevenueOverride(outputGroupKey) > 0;
                if (revenueMode !== REVENUE_MODE_TOTAL && !hasGroupOverride && getFinancialRowEffectiveUnitPrice(row, 'sale') <= 0) {
                    groups.revenue.push(label);
                }
                return groups;
            }
            if (getFinancialRowEffectiveUnitPrice(row, 'buy') <= 0) {
                groups.buy.push(label);
            }
            return groups;
        }, { buy: [], revenue: [] });
}

function normalizeFinancialExtraCostType(value) {
    const normalized = String(value || '').trim().toLowerCase();
    return normalized === 'revenue' ? 'revenue' : 'expense';
}

function createFinancialExtraCostRowElement(entry = {}) {
    const row = document.createElement('tr');
    row.dataset.extraCostRow = 'true';

    const name = String(entry?.name || '').trim();
    const type = normalizeFinancialExtraCostType(entry?.type);
    const quantity = Math.max(0, Number(entry?.quantity || 0));
    const unitPrice = Math.max(0, Number(entry?.unitPrice ?? entry?.price ?? 0));

    row.innerHTML = `
        <td>
            <input type="text" class="form-control form-control-sm financial-extra-name" placeholder="${escapeHtml(__('e.g. Blueprint copies'))}" value="${escapeHtml(name)}">
        </td>
        <td class="text-center">
            <select class="form-select form-select-sm financial-extra-type">
                <option value="expense">${escapeHtml(__('Expense'))}</option>
                <option value="revenue">${escapeHtml(__('Revenue'))}</option>
            </select>
        </td>
        <td class="text-end">
            <input type="number" min="0" step="1" class="form-control form-control-sm text-end financial-extra-qty" value="${Number.isFinite(quantity) ? quantity : 0}">
        </td>
        <td class="text-end">
            <input type="number" min="0" step="0.01" class="form-control form-control-sm text-end financial-extra-price" value="${Number.isFinite(unitPrice) ? unitPrice : 0}">
        </td>
        <td class="text-end fw-semibold financial-extra-line-total">0 ISK</td>
        <td class="text-end">
            <button type="button" class="btn btn-outline-danger btn-sm financial-extra-remove" title="${escapeHtml(__('Remove line'))}">
                <i class="fas fa-trash"></i>
            </button>
        </td>
    `;

    const typeSelect = row.querySelector('.financial-extra-type');
    if (typeSelect) {
        typeSelect.value = type;
    }

    return row;
}

function collectFinancialExtraCostRows() {
    const rows = Array.from(document.querySelectorAll('#financialExtraCostsBody tr[data-extra-cost-row="true"]'));
    return rows
        .map((row) => {
            const name = String(row.querySelector('.financial-extra-name')?.value || '').trim();
            const type = normalizeFinancialExtraCostType(row.querySelector('.financial-extra-type')?.value);
            const quantity = Math.max(0, Number.parseFloat(row.querySelector('.financial-extra-qty')?.value) || 0);
            const unitPrice = Math.max(0, Number.parseFloat(row.querySelector('.financial-extra-price')?.value) || 0);
            if (!name && quantity <= 0 && unitPrice <= 0) {
                return null;
            }
            return {
                name,
                type,
                quantity,
                unitPrice,
            };
        })
        .filter(Boolean);
}

function applyFinancialExtraCostRows(entries) {
    const body = document.getElementById('financialExtraCostsBody');
    if (!body) {
        return;
    }
    body.innerHTML = '';

    (Array.isArray(entries) ? entries : []).forEach((entry) => {
        body.appendChild(createFinancialExtraCostRowElement(entry));
    });
}

function computeFinancialExtraCostTotals() {
    let expenseTotal = 0;
    let revenueTotal = 0;

    document.querySelectorAll('#financialExtraCostsBody tr[data-extra-cost-row="true"]').forEach((row) => {
        const type = normalizeFinancialExtraCostType(row.querySelector('.financial-extra-type')?.value);
        const quantity = Math.max(0, Number.parseFloat(row.querySelector('.financial-extra-qty')?.value) || 0);
        const unitPrice = Math.max(0, Number.parseFloat(row.querySelector('.financial-extra-price')?.value) || 0);
        const amount = quantity * unitPrice;
        const signedAmount = type === 'revenue' ? amount : -amount;

        const lineTotalEl = row.querySelector('.financial-extra-line-total');
        if (lineTotalEl) {
            lineTotalEl.textContent = formatPrice(signedAmount);
            lineTotalEl.classList.remove('text-danger', 'text-success', 'text-muted');
            if (amount <= 0) {
                lineTotalEl.classList.add('text-muted');
            } else if (type === 'revenue') {
                lineTotalEl.classList.add('text-success');
            } else {
                lineTotalEl.classList.add('text-danger');
            }
        }

        if (type === 'revenue') {
            revenueTotal += amount;
        } else {
            expenseTotal += amount;
        }
    });

    return {
        expenseTotal,
        revenueTotal,
    };
}

function initializeFinancialExtraCostsEditor() {
    const body = document.getElementById('financialExtraCostsBody');
    const addButton = document.getElementById('addFinancialExtraCostRowBtn');
    if (!body) {
        return;
    }

    if (addButton && addButton.dataset.boundExtraCosts !== 'true') {
        addButton.addEventListener('click', () => {
            body.appendChild(createFinancialExtraCostRowElement());
            if (typeof recalcFinancials === 'function') {
                recalcFinancials();
            }
            persistCraftPageSessionState();
        });
        addButton.dataset.boundExtraCosts = 'true';
    }

    if (body.dataset.boundExtraCosts !== 'true') {
        body.addEventListener('click', (event) => {
            const removeButton = event.target.closest('.financial-extra-remove');
            if (!removeButton) {
                return;
            }
            const row = removeButton.closest('tr[data-extra-cost-row="true"]');
            if (row) {
                row.remove();
            }
            if (typeof recalcFinancials === 'function') {
                recalcFinancials();
            }
            persistCraftPageSessionState();
        });

        body.addEventListener('input', (event) => {
            const target = event.target;
            if (!target || !target.classList) {
                return;
            }
            if (
                target.classList.contains('financial-extra-name')
                || target.classList.contains('financial-extra-type')
                || target.classList.contains('financial-extra-qty')
                || target.classList.contains('financial-extra-price')
            ) {
                if (typeof recalcFinancials === 'function') {
                    recalcFinancials();
                }
                persistCraftPageSessionState();
            }
        });

        body.addEventListener('change', (event) => {
            const target = event.target;
            if (!target || !target.classList) {
                return;
            }
            if (
                target.classList.contains('financial-extra-type')
                || target.classList.contains('financial-extra-qty')
                || target.classList.contains('financial-extra-price')
            ) {
                if (typeof recalcFinancials === 'function') {
                    recalcFinancials();
                }
                persistCraftPageSessionState();
            }
        });

        body.dataset.boundExtraCosts = 'true';
    }
}

function triggerZeroPriceAlertAnimation(alertEl) {
    if (!alertEl || (typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches)) {
        return;
    }
    alertEl.classList.remove('craft-zero-price-alert--pulse');
    const scheduleAnimation = typeof window.requestAnimationFrame === 'function'
        ? window.requestAnimationFrame.bind(window)
        : (callback) => window.setTimeout(callback, 0);
    scheduleAnimation(() => {
        if (!alertEl.classList.contains('d-none')) {
            alertEl.classList.add('craft-zero-price-alert--pulse');
        }
    });
}

function updateQuickMarginZeroPriceAlert(zeroPricedRows) {
    const alertEl = document.getElementById('quickMarginZeroPriceAlert');
    if (!alertEl) {
        return;
    }

    const buyNames = Array.isArray(zeroPricedRows)
        ? zeroPricedRows.filter(Boolean)
        : (zeroPricedRows?.buy || []).filter(Boolean);
    const revenueNames = Array.isArray(zeroPricedRows?.revenue)
        ? zeroPricedRows.revenue.filter(Boolean)
        : [];
    const missingCount = buyNames.length + revenueNames.length;
    if (missingCount === 0) {
        alertEl.textContent = '';
        alertEl.classList.add('d-none');
        alertEl.removeAttribute('title');
        return;
    }

    const parts = [];
    if (buyNames.length > 0) {
        parts.push(buyNames.length === 1
            ? __('1 Buy line has no price')
            : `${formatInteger(buyNames.length)} ${__('Buy lines have no price')}`);
    }
    if (revenueNames.length > 0) {
        parts.push(revenueNames.length === 1
            ? __('1 Revenue target has no sale price')
            : `${formatInteger(revenueNames.length)} ${__('Revenue targets have no sale price')}`);
    }

    const nextText = parts.join(' · ');
    const shouldAnimate = alertEl.classList.contains('d-none') || alertEl.textContent !== nextText;
    alertEl.textContent = nextText;
    alertEl.setAttribute('title', buyNames.concat(revenueNames).slice(0, 8).join(', '));
    alertEl.classList.remove('d-none');
    if (shouldAnimate) {
        triggerZeroPriceAlertAnimation(alertEl);
    }
}

/**
 * Recalculate financial totals
 */
function recalcFinancials() {
    let materialCostTotal = 0;
    let materialInvestmentTotal = 0;
    let stockValueTotal = 0;
    let revTotal = 0;
    const outputRevenueGroups = new Map();

    document.querySelectorAll('#financialItemsBody tr').forEach(tr => {
        const qtyCell = tr.querySelector('[data-qty]');
        if (!qtyCell) {
            return;
        }

        let rawQty = null;
        if (typeof qtyCell.getAttribute === 'function') {
            rawQty = qtyCell.getAttribute('data-qty');
        }
        if ((rawQty === null || rawQty === undefined || rawQty === '') && qtyCell.dataset) {
            rawQty = qtyCell.dataset.qty;
        }
        if (rawQty === null || rawQty === undefined || rawQty === '') {
            return;
        }

        const qty = Math.max(0, Math.ceil(parseFloat(rawQty))) || 0;
        const costInput = tr.querySelector('.real-price');
        const revInput = tr.querySelector('.sale-price-unit');

        if (costInput) {
            const typeId = Number(tr.getAttribute('data-type-id')) || 0;
            let unitCost = parseFloat(costInput.value) || 0;

            // If real price is 0, fall back to fuzzwork.
            if (unitCost <= 0) {
                if (window.SimulationAPI && typeof window.SimulationAPI.getPrice === 'function' && typeId) {
                    const info = window.SimulationAPI.getPrice(typeId, 'buy');
                    unitCost = info && typeof info.value === 'number' ? info.value : 0;
                } else {
                    const fuzzInp = tr.querySelector('.fuzzwork-price');
                    unitCost = parseFloat(fuzzInp ? fuzzInp.value : 0) || 0;
                }
            }

            const cost = unitCost * qty;
            const allocatedQty = Math.max(0, Math.floor(Number(tr.dataset.stockAllocatedQty || 0)));
            const remainingQty = Math.max(0, Math.ceil(Number(tr.dataset.buyRemainingQty || Math.max(0, qty - allocatedQty))));
            const investmentCost = unitCost * remainingQty;
            const stockValue = unitCost * allocatedQty;
            const totalCostEl = tr.querySelector('.total-cost');
            if (totalCostEl) {
                totalCostEl.innerHTML = stockValue > 0
                    ? `${escapeHtml(formatPrice(investmentCost))}<div class="small text-muted">${escapeHtml(__('Full cost'))}: ${escapeHtml(formatPrice(cost))}</div>`
                    : escapeHtml(formatPrice(investmentCost));
            }
            materialCostTotal += cost;
            materialInvestmentTotal += investmentCost;
            stockValueTotal += stockValue;
        }

        if (revInput) {
            const typeId = Number(tr.getAttribute('data-type-id')) || 0;
            let unitRev = parseFloat(revInput.value) || 0;

            // If the Override is left empty (0), fall back to the Reference
            // (fuzzwork) price exactly like the .real-price column does for
            // material rows. This keeps revenue calculations correct without
            // the UI having to auto-fill the Override input.
            if (unitRev <= 0) {
                if (window.SimulationAPI && typeof window.SimulationAPI.getPrice === 'function' && typeId) {
                    const info = window.SimulationAPI.getPrice(typeId, 'sale');
                    unitRev = info && typeof info.value === 'number' ? info.value : 0;
                } else {
                    const fuzzInp = tr.querySelector('.fuzzwork-price');
                    unitRev = parseFloat(fuzzInp ? fuzzInp.value : 0) || 0;
                }
            }

            const rev = unitRev * qty;
            const totalRevenueEl = tr.querySelector('.total-revenue');
            if (totalRevenueEl) {
                totalRevenueEl.textContent = formatPrice(rev);
            }
            revTotal += rev;

            const outputGroupKey = String(tr.dataset.outputGroup || '').trim();
            if (outputGroupKey) {
                if (!outputRevenueGroups.has(outputGroupKey)) {
                    outputRevenueGroups.set(outputGroupKey, {
                        rows: [],
                        totalQty: 0,
                        totalRevenue: 0,
                    });
                }
                const groupState = outputRevenueGroups.get(outputGroupKey);
                groupState.rows.push({ row: tr, qty, revenue: rev });
                groupState.totalQty += qty;
                groupState.totalRevenue += rev;
            }
        }
    });

    // ----- Revenue mode override -----------------------------------------
    // When the user opts for a single lump-sum sale price for the whole
    // project (typical for fits / multi-output projects), the per-row
    // sum we just computed is replaced by the override and the per-row
    // total-revenue cells are repainted accordingly so the table totals
    // and the KPI block stay coherent.
    const revenueMode = getRevenueMode();
    const revenueTotalOverride = getRevenueTotalOverride();
    if (revenueMode !== REVENUE_MODE_TOTAL && outputRevenueGroups.size > 0) {
        outputRevenueGroups.forEach((groupState, groupKey) => {
            const groupOverride = getOutputGroupRevenueOverride(groupKey);
            if (!(groupOverride > 0)) {
                return;
            }

            revTotal += groupOverride - (Number(groupState.totalRevenue) || 0);

            const rowCount = groupState.rows.length;
            const totalQty = Math.max(0, Number(groupState.totalQty) || 0);
            let distributedTotal = 0;
            groupState.rows.forEach((entry, index) => {
                const targetEl = entry.row.querySelector('.total-revenue');
                if (!targetEl) {
                    return;
                }

                let distributedValue = 0;
                if (index === rowCount - 1) {
                    distributedValue = Math.max(0, groupOverride - distributedTotal);
                } else if (rowCount <= 1) {
                    distributedValue = groupOverride;
                } else if (totalQty > 0) {
                    distributedValue = (Math.max(0, Number(entry.qty) || 0) / totalQty) * groupOverride;
                } else {
                    distributedValue = groupOverride / rowCount;
                }

                distributedTotal += distributedValue;
                targetEl.textContent = formatPrice(distributedValue);
            });
        });
    }

    const zeroPricedRows = getZeroPricedFinancialRows(revenueMode);
    if (revenueMode === REVENUE_MODE_TOTAL) {
        revTotal = revenueTotalOverride;
        const finalOutputRows = Array.from(document.querySelectorAll('#financialItemsBody tr[data-final-output="true"]'));
        const totalFinalQty = finalOutputRows.reduce((sum, row) => {
            const qtyCell = row.querySelector('[data-qty]');
            const rawQty = qtyCell ? (qtyCell.getAttribute('data-qty') || qtyCell.dataset?.qty || '0') : '0';
            const qty = Math.max(0, Math.ceil(parseFloat(rawQty))) || 0;
            return sum + qty;
        }, 0);
        finalOutputRows.forEach((row) => {
            const totalRevenueEl = row.querySelector('.total-revenue');
            if (!totalRevenueEl) {
                return;
            }
            if (totalFinalQty > 0 && finalOutputRows.length > 1) {
                // Distribute the lump-sum revenue across rows proportionally
                // to their final quantity so each row still shows a coherent
                // per-row revenue figure (informational only).
                const qtyCell = row.querySelector('[data-qty]');
                const rawQty = qtyCell ? (qtyCell.getAttribute('data-qty') || qtyCell.dataset?.qty || '0') : '0';
                const qty = Math.max(0, Math.ceil(parseFloat(rawQty))) || 0;
                const share = totalFinalQty > 0 ? (qty / totalFinalQty) * revenueTotalOverride : 0;
                totalRevenueEl.textContent = formatPrice(share);
            } else {
                totalRevenueEl.textContent = formatPrice(revenueTotalOverride);
            }
        });
    }

    // Credit any craft-cycle surplus (extra produced due to cycle rounding).
    // IMPORTANT: This must depend on the current Buy/Prod switches.
    // We therefore compute cycles from SimulationAPI state when available.
    let surplusRevenue = 0;
    try {
        const productTypeId = Number(CRAFT_BP.productTypeId) || 0;

        if (window.SimulationAPI && typeof window.SimulationAPI.getPrice === 'function') {
            const hasLiveCycles = typeof window.SimulationAPI.getProductionCycles === 'function';
            const cycles = hasLiveCycles ? (window.SimulationAPI.getProductionCycles() || []) : null;

            if (hasLiveCycles) {
                // SimulationAPI is the source of truth. An empty array means
                // no production is happening (e.g. every item is in *Buy*
                // mode), so there is no rounding surplus to credit. Do NOT
                // fall back to the static `craft_cycles_summary` here — it is
                // computed server-side under the "produce everything" view
                // and would inject phantom surplus revenue that ignores the
                // user's Buy/Prod choices.
                cycles.forEach(entry => {
                    const typeId = Number(entry.typeId || entry.type_id || 0) || 0;
                    const surplusQty = Number(entry.surplus) || 0;
                    if (!typeId || surplusQty <= 0) return;
                    if (productTypeId && typeId === productTypeId) return;

                    const priceInfo = window.SimulationAPI.getPrice(typeId, 'sale');
                    const unitPrice = priceInfo && typeof priceInfo.value === 'number' ? priceInfo.value : 0;
                    if (unitPrice > 0) {
                        surplusRevenue += unitPrice * surplusQty;
                    }
                });
            } else {
                // Fallback for older payloads that do not expose
                // getProductionCycles. Note: does NOT reflect switch state.
                const cyclesSummary = window.BLUEPRINT_DATA?.craft_cycles_summary || {};
                Object.keys(cyclesSummary).forEach(key => {
                    const entry = cyclesSummary[key] || {};
                    const typeId = Number(entry.type_id || key) || 0;
                    const surplusQty = Number(entry.surplus) || 0;
                    if (!typeId || surplusQty <= 0) return;
                    if (productTypeId && typeId === productTypeId) return;

                    const priceInfo = window.SimulationAPI.getPrice(typeId, 'sale');
                    const unitPrice = priceInfo && typeof priceInfo.value === 'number' ? priceInfo.value : 0;
                    if (unitPrice > 0) {
                        surplusRevenue += unitPrice * surplusQty;
                    }
                });
            }
        }
    } catch (e) {
        console.warn('Unable to compute surplus revenue credit:', e);
    }

    const surplusWrapperEl = document.getElementById('financialSurplusWrapper');
    const surplusValueEl = document.getElementById('financialSummarySurplus');
    // In lump-sum revenue mode the user has already declared the total
    // sale price for the whole project, so we do NOT credit surplus from
    // production rounding on top — that would double-count revenue. The
    // surplus block is hidden in that mode.
    const showSurplus = revenueMode !== REVENUE_MODE_TOTAL && surplusRevenue > 0;
    if (surplusValueEl) {
        surplusValueEl.textContent = formatPrice(showSurplus ? surplusRevenue : 0);
    }
    if (surplusWrapperEl) {
        surplusWrapperEl.classList.toggle('d-none', !showSurplus);
    }

    if (revenueMode !== REVENUE_MODE_TOTAL) {
        revTotal += surplusRevenue;
    }

    // Market fees apply to sale proceeds, not to manually entered fixed
    // revenues. Keep the gross figure visible while using net proceeds for
    // profit so the user can audit every deduction independently.
    const grossMarketRevenueTotal = revTotal;
    const marketFeeAmounts = computeMarketFeeAmounts(grossMarketRevenueTotal);

    const structureSummary = renderStructureFinancialSummary();
    const extraTotals = computeFinancialExtraCostTotals();
    const fixedExpenseTotal = Number(extraTotals.expenseTotal || 0);
    const fixedRevenueTotal = Number(extraTotals.revenueTotal || 0);

    revTotal += fixedRevenueTotal;
    const netRevenueTotal = revTotal - marketFeeAmounts.total;
    const installationCostTotal = structureSummary.totalInstallation;
    const costTotal = materialCostTotal + installationCostTotal + fixedExpenseTotal;
    const investmentNeededTotal = materialInvestmentTotal + installationCostTotal + fixedExpenseTotal;

    const profit = netRevenueTotal - costTotal;
    // Margin = profit / revenue (not markup on cost).
    // When revenue is zero, keep the display meaningful instead of forcing 0%.
    let marginValue = 0;
    if (revTotal > 0) {
        marginValue = (profit / revTotal) * 100;
    } else if (profit < 0) {
        marginValue = -100;
    } else if (profit > 0) {
        marginValue = 100;
    }
    const marginText = marginValue.toFixed(1);

    const grandTotalMaterialCostEl = document.querySelector('.grand-total-material-cost');
    const grandTotalMaterialInvestmentEl = document.querySelector('.grand-total-material-investment');
    const grandTotalInstallationEl = document.querySelector('.grand-total-installation');
    const grandTotalFacilityTaxEl = document.querySelector('.grand-total-facility-tax');
    const grandTotalExtraExpensesEl = document.querySelector('.grand-total-extra-expenses');
    const grandTotalExtraRevenueEl = document.querySelector('.grand-total-extra-revenue');
    const grandTotalStockValueEl = document.querySelector('.grand-total-stock-value');
    const grandTotalInvestmentNeededEl = document.querySelector('.grand-total-investment-needed');
    const grandTotalCostEl = document.querySelector('.grand-total-cost');
    const grandTotalRevEl = document.querySelector('.grand-total-rev');
    const grandTotalBrokerFeeEl = document.querySelector('.grand-total-broker-fee');
    const grandTotalSalesTaxEl = document.querySelector('.grand-total-sales-tax');
    const grandTotalSafetyTaxEl = document.querySelector('.grand-total-safety-tax');
    const grandTotalNetRevenueEl = document.querySelector('.grand-total-net-revenue');
    const profitEl = document.querySelector('.profit');
    const profitPctEl = document.querySelector('.profit-pct');

    if (grandTotalMaterialCostEl) {
        grandTotalMaterialCostEl.textContent = formatPrice(materialCostTotal);
    }

    if (grandTotalMaterialInvestmentEl) {
        grandTotalMaterialInvestmentEl.textContent = formatPrice(materialInvestmentTotal);
    }

    if (grandTotalInstallationEl) {
        grandTotalInstallationEl.textContent = formatPrice(installationCostTotal);
    }

    if (grandTotalFacilityTaxEl) {
        grandTotalFacilityTaxEl.textContent = formatPrice(structureSummary.facilityTax);
    }

    if (grandTotalExtraExpensesEl) {
        grandTotalExtraExpensesEl.textContent = formatPrice(fixedExpenseTotal);
    }

    if (grandTotalExtraRevenueEl) {
        grandTotalExtraRevenueEl.textContent = formatPrice(fixedRevenueTotal);
    }

    if (grandTotalStockValueEl) {
        grandTotalStockValueEl.textContent = formatPrice(stockValueTotal);
    }

    if (grandTotalInvestmentNeededEl) {
        grandTotalInvestmentNeededEl.textContent = formatPrice(investmentNeededTotal);
    }

    if (grandTotalCostEl) {
        grandTotalCostEl.textContent = formatPrice(costTotal);
    }

    if (grandTotalRevEl) {
        grandTotalRevEl.textContent = formatPrice(revTotal);
    }

    if (grandTotalBrokerFeeEl) {
        grandTotalBrokerFeeEl.textContent = `-${formatPrice(marketFeeAmounts.brokerFee)}`;
    }

    if (grandTotalSalesTaxEl) {
        grandTotalSalesTaxEl.textContent = `-${formatPrice(marketFeeAmounts.salesTax)}`;
    }

    if (grandTotalSafetyTaxEl) {
        grandTotalSafetyTaxEl.textContent = `-${formatPrice(marketFeeAmounts.safetyTax)}`;
    }

    if (grandTotalNetRevenueEl) {
        grandTotalNetRevenueEl.textContent = formatPrice(netRevenueTotal);
    }

    if (profitEl && profitEl.childNodes.length > 0) {
        profitEl.childNodes[0].textContent = formatPrice(profit) + ' ';
        if (profitPctEl) {
            profitPctEl.textContent = `(${marginText}%)`;
        }
    }

    const summaryCostEl = document.getElementById('financialSummaryCost');
    if (summaryCostEl) {
        summaryCostEl.textContent = formatPrice(costTotal);
    }

    const summaryMaterialCostEl = document.getElementById('financialSummaryMaterialCost');
    if (summaryMaterialCostEl) {
        summaryMaterialCostEl.textContent = formatPrice(materialCostTotal);
    }

    const summaryStockValueEl = document.getElementById('financialSummaryStockValue');
    if (summaryStockValueEl) {
        summaryStockValueEl.textContent = formatPrice(stockValueTotal);
    }

    const summaryInvestmentNeededEl = document.getElementById('financialSummaryInvestmentNeeded');
    if (summaryInvestmentNeededEl) {
        summaryInvestmentNeededEl.textContent = formatPrice(investmentNeededTotal);
    }

    const summaryInstallationCostEl = document.getElementById('financialSummaryInstallationCost');
    if (summaryInstallationCostEl) {
        summaryInstallationCostEl.textContent = formatPrice(installationCostTotal);
    }

    const summaryFacilityTaxEl = document.getElementById('financialSummaryFacilityTaxInline');
    if (summaryFacilityTaxEl) {
        summaryFacilityTaxEl.textContent = formatPrice(structureSummary.facilityTax);
    }

    const summaryExtraExpensesEl = document.getElementById('financialSummaryExtraExpenses');
    if (summaryExtraExpensesEl) {
        summaryExtraExpensesEl.textContent = formatPrice(fixedExpenseTotal);
    }

    const summaryExtraRevenueEl = document.getElementById('financialSummaryExtraRevenue');
    if (summaryExtraRevenueEl) {
        summaryExtraRevenueEl.textContent = formatPrice(fixedRevenueTotal);
    }

    const summaryRevenueEl = document.getElementById('financialSummaryRevenue');
    if (summaryRevenueEl) {
        summaryRevenueEl.textContent = formatPrice(revTotal);
    }

    const summaryProfitEl = document.getElementById('financialSummaryProfit');
    if (summaryProfitEl) {
        summaryProfitEl.textContent = formatPrice(profit);
        summaryProfitEl.classList.remove('text-success', 'text-danger');
        summaryProfitEl.classList.add(profit >= 0 ? 'text-success' : 'text-danger');
    }

    const summaryMarginEl = document.getElementById('financialSummaryMargin');
    if (summaryMarginEl) {
        summaryMarginEl.textContent = `${marginText}%`;
        summaryMarginEl.classList.remove('bg-success-subtle', 'text-success-emphasis', 'bg-danger-subtle', 'text-danger-emphasis');
        if (profit >= 0) {
            summaryMarginEl.classList.add('bg-success-subtle', 'text-success-emphasis');
        } else {
            summaryMarginEl.classList.add('bg-danger-subtle', 'text-danger-emphasis');
        }
    }

    const summaryUpdatedEl = document.getElementById('financialSummaryUpdated');
    const heroProfitEl = document.getElementById('heroProfit');
    const heroMarginEl = document.getElementById('heroMargin');
    const heroUpdatedEl = document.getElementById('heroUpdated');
    const quickProfitEl = document.getElementById('quickProfit');
    const quickMarginEl = document.getElementById('quickMargin');

    if (heroProfitEl) {
        heroProfitEl.textContent = formatPrice(profit);
        const profitCard = heroProfitEl.closest('.hero-kpi');
        if (profitCard) {
            profitCard.classList.toggle('negative', profit < 0);
            profitCard.classList.toggle('positive', profit >= 0);
        }
    }

    if (quickProfitEl) {
        quickProfitEl.textContent = formatPrice(profit);
        quickProfitEl.classList.remove('text-success', 'text-danger');
        quickProfitEl.classList.add(profit >= 0 ? 'text-success' : 'text-danger');
    }

    if (heroMarginEl) {
        heroMarginEl.textContent = `${marginText}%`;
        const marginCard = heroMarginEl.closest('.hero-kpi');
        if (marginCard) {
            marginCard.classList.toggle('negative', marginValue < 0);
            marginCard.classList.toggle('positive', marginValue >= 0);
        }
    }

    if (quickMarginEl) {
        quickMarginEl.textContent = `${marginText}%`;
    }
    updateQuickMarginZeroPriceAlert(zeroPricedRows);

    applyFinancialPlannerFilters();

    const now = new Date();
    const formattedTime = now.toLocaleTimeString(window.getIndyHubLocale(), { hour: '2-digit', minute: '2-digit' });

    if (summaryUpdatedEl) {
        summaryUpdatedEl.textContent = formattedTime;
        summaryUpdatedEl.setAttribute('title', now.toLocaleString(window.getIndyHubLocale()));
    }

    if (heroUpdatedEl) {
        heroUpdatedEl.textContent = formattedTime;
        heroUpdatedEl.setAttribute('title', now.toLocaleString(window.getIndyHubLocale()));
    }
}

/**
 * Batch fetch prices from Fuzzwork API
 * @param {Array} typeIds - Array of EVE type IDs
 * @returns {Promise<Object>} Promise resolving to price data
 */
async function fetchAllPrices(typeIds) {
    const ids = Array.isArray(typeIds) ? typeIds : [];
    const numericIds = ids
        .map(id => String(id).trim())
        .filter(Boolean)
        .filter(id => /^\d+$/.test(id));
    const uniqueTypeIds = [...new Set(numericIds)];

    if (uniqueTypeIds.length === 0) {
        console.warn('fetchAllPrices called without valid type IDs');
        return {};
    }

    if (!CRAFT_BP.fuzzworkUrl) {
        const fallbackUrl = window.BLUEPRINT_DATA?.fuzzwork_price_url;
        if (fallbackUrl) {
            CRAFT_BP.fuzzworkUrl = fallbackUrl;
        }
    }

    const baseUrl = CRAFT_BP.fuzzworkUrl;
    if (!baseUrl) {
        console.error('No Fuzzwork URL configured; skipping price fetch.');
        return {};
    }

    const chunkSize = 180;
    const chunks = [];
    for (let index = 0; index < uniqueTypeIds.length; index += chunkSize) {
        chunks.push(uniqueTypeIds.slice(index, index + chunkSize));
    }

    const mergedData = {};

    try {
        for (const chunk of chunks) {
            const separator = baseUrl.includes('?') ? '&' : '?';
            const requestUrl = `${baseUrl}${separator}type_id=${chunk.join(',')}`;
            craftBPDebugLog('[CraftBP] Loading Fuzzwork prices from', requestUrl);
            const resp = await fetch(requestUrl, { credentials: 'same-origin' });
            if (!resp.ok) {
                console.error('Fuzzwork price request failed:', resp.status, resp.statusText, 'chunk size:', chunk.length);
                try {
                    const errorPayload = await resp.json();
                    console.error('Fuzzwork response body:', errorPayload);
                } catch (jsonErr) {
                    console.error('Unable to parse error response JSON', jsonErr);
                }
                continue;
            }
            const data = await resp.json();
            if (data && typeof data === 'object') {
                Object.assign(mergedData, data);
            }
        }
        craftBPDebugLog('[CraftBP] Fuzzwork prices received', mergedData);
        return mergedData;
    } catch (e) {
        console.error('Error fetching prices from Fuzzwork.', e);
        return {};
    }
}

async function fetchFuzzworkAggregates(typeIds) {
    const requestUrl = buildPriceRequestUrl(typeIds, { full: true });
    if (!requestUrl) {
        console.error('No Fuzzwork URL configured; skipping aggregates fetch.');
        return {};
    }

    try {
        craftBPDebugLog('[CraftBP] Loading Fuzzwork aggregates from', requestUrl);
        const resp = await fetch(requestUrl, { credentials: 'same-origin' });
        if (!resp.ok) {
            console.error('Fuzzwork aggregates request failed:', resp.status, resp.statusText);
            return {};
        }
        const data = await resp.json();
        craftBPDebugLog('[CraftBP] Fuzzwork aggregates received', data);
        return data && typeof data === 'object' ? data : {};
    } catch (e) {
        console.error('Error fetching aggregates from Fuzzwork, URL:', requestUrl, e);
        return {};
    }
}

function flattenFuzzworkEntry(entry) {
    const flat = {};
    if (!entry || typeof entry !== 'object') return flat;

    Object.keys(entry).forEach(k => {
        const v = entry[k];
        if (v && typeof v === 'object' && !Array.isArray(v)) {
            Object.keys(v).forEach(sub => {
                flat[`${k}.${sub}`] = v[sub];
            });
        } else {
            flat[k] = v;
        }
    });

    return flat;
}

function sortFuzzworkColumnKeys(keys) {
    const groupOrder = ['buy', 'sell'];
    const subOrder = ['volume', 'min', 'max', 'avg', 'median', 'percentile', 'wavg', 'stddev'];

    function keyRank(k) {
        const parts = String(k).split('.');
        const group = parts[0] || '';
        const sub = parts[1] || '';

        const gIdx = groupOrder.includes(group) ? groupOrder.indexOf(group) : groupOrder.length;
        const sIdx = subOrder.includes(sub) ? subOrder.indexOf(sub) : subOrder.length;

        return { gIdx, sIdx, group, sub, full: k };
    }

    return [...keys]
        .map(k => ({ k, r: keyRank(k) }))
        .sort((a, b) => {
            if (a.r.gIdx !== b.r.gIdx) return a.r.gIdx - b.r.gIdx;
            if (a.r.group !== b.r.group) return a.r.group.localeCompare(b.r.group, window.getIndyHubLocale());
            if (a.r.sIdx !== b.r.sIdx) return a.r.sIdx - b.r.sIdx;
            if (a.r.sub !== b.r.sub) return a.r.sub.localeCompare(b.r.sub, window.getIndyHubLocale());
            return a.r.full.localeCompare(b.r.full, window.getIndyHubLocale());
        })
        .map(x => x.k);
}

/**
 * Populate price inputs with fetched data
 * @param {Array} allInputs - Array of input elements
 * @param {Object} prices - Price data from API
 */
function populatePrices(allInputs, prices) {
    // Populate the read-only Reference (fuzzwork-price) column and stash
    // every fetched price in the SimulationAPI under the 'fuzzwork' slot.
    //
    // The editable Override columns (.real-price for inputs, .sale-price-unit
    // for outputs) are intentionally *not* auto-filled here. They must stay
    // at their initial value (0 / empty) until the user explicitly types a
    // value, otherwise the UI would falsely advertise a manual override on
    // every output row. recalcFinancials() falls back to the SimulationAPI
    // 'fuzzwork' slot when the Override input is left at 0, so calculations
    // remain correct without polluting the user's data.
    allInputs.forEach(inp => {
        const tid = inp.getAttribute('data-type-id');
        const resolved = getFuzzworkPriceFromResponse(prices, tid);
        let price = resolved.found ? resolved.price : Number(getSimulationPriceRecord(tid).fuzzwork || 0);
        if (!Number.isFinite(price)) price = 0;

        const isFuzzworkInput = inp.classList.contains('fuzzwork-price');

        if (isFuzzworkInput) {
            applyFuzzworkPriceInputState(inp, price);
        }

        if (resolved.found && window.SimulationAPI && typeof window.SimulationAPI.setPrice === 'function') {
            window.SimulationAPI.setPrice(tid, 'fuzzwork', price);
        }
    });

    if (typeof syncFinalOutputRowPriceState === 'function') {
        document.querySelectorAll('#financialItemsBody tr[data-final-output="true"]').forEach((row) => {
            syncFinalOutputRowPriceState(row);
        });
    }
}

function updateMaterialsTabFromState() {
    const planPaneHydrated = hydratePlanPane();
    const deferredPlanRefresh = CRAFT_BP.planTreeDirty;
    if (deferredPlanRefresh && isPlanPaneHydrated()) {
        refreshPlanTreeAfterStructureAssignment();
        CRAFT_BP.planTreeDirty = false;
    }
    // Plan's profit cards read the financial rows. Bring those rows current
    // when returning from Stock/Decisions, even if Buy has not been opened yet.
    const financialRefresh = deferredPlanRefresh && getActiveCraftMainTabName() === 'plan'
        && window.SimulationAPI?.isTabDirty?.('financial') && typeof updateFinancialTabFromState === 'function'
        ? updateFinancialTabFromState()
        : Promise.resolve();

    const container = document.getElementById('materialsGroupsContainer');
    if (!container || !window.SimulationAPI || typeof window.SimulationAPI.getFinancialItems !== 'function') {
        return financialRefresh;
    }

    const emptyState = document.getElementById('materialsEmptyState');
    // See getCraftSourceRequirementRows: do not filter out final-outputs here
    // either. When the user sets project items to 'buy', they must show up as
    // materials to purchase.
    const fallbackGroupName = __('Other');
    const aggregated = new Map();
    const items = window.SimulationAPI.getFinancialItems() || [];

    items.forEach(item => {
        const typeId = Number(item.typeId ?? item.type_id);
        if (!typeId) {
            return;
        }
        const quantity = Math.ceil(Number(item.quantity ?? item.qty ?? 0));
        if (quantity <= 0) {
            return;
        }
        const existing = aggregated.get(typeId) || {
            typeId,
            typeName: item.typeName || item.type_name || '',
            quantity: 0,
            marketGroup: item.marketGroup || item.market_group || ''
        };
        existing.quantity += quantity;
        aggregated.set(typeId, existing);
    });

    const groups = new Map();
    aggregated.forEach(entry => {
        const groupName = entry.marketGroup ? entry.marketGroup : fallbackGroupName;
        if (!groups.has(groupName)) {
            groups.set(groupName, []);
        }
        groups.get(groupName).push(entry);
    });

    if (groups.size === 0) {
        container.innerHTML = '';
        if (emptyState) {
            emptyState.style.display = '';
        }
        if (typeof window.updateCraftQuickStats === 'function') {
            window.updateCraftQuickStats();
        }
        if (planPaneHydrated && typeof recalcFinancials === 'function') {
            recalcFinancials();
        }
        return financialRefresh;
    }

    const sortedGroups = Array.from(groups.entries()).sort((a, b) => a[0].localeCompare(b[0], window.getIndyHubLocale(), { sensitivity: 'base' }));
    container.innerHTML = '';

    sortedGroups.forEach(([groupName, groupItems]) => {
        groupItems.sort((a, b) => a.typeName.localeCompare(b.typeName, window.getIndyHubLocale(), { sensitivity: 'base' }));
        const rowsHtml = groupItems.map(item => `
            <tr data-type-id="${item.typeId}">
                <td class="fw-semibold">
                    <div class="d-flex align-items-center gap-3">
                        <img src="https://images.evetech.net/types/${item.typeId}/icon?size=32" alt="${escapeHtml(item.typeName)}" loading="lazy" decoding="async" fetchpriority="low" class="rounded" style="width:30px;height:30px;background:#f3f4f6;" onerror="this.style.display='none';">
                        <span class="fw-bold">${escapeHtml(item.typeName)}</span>
                    </div>
                </td>
                <td class="text-end">
                    <span class="badge bg-primary text-white" data-qty="${item.quantity}">${formatInteger(item.quantity)}</span>
                </td>
            </tr>
        `).join('');

        const card = document.createElement('div');
        card.className = 'card shadow-sm mb-4';
        card.innerHTML = `
            <div class="card-header d-flex align-items-center justify-content-between bg-body-secondary">
                <span class="fw-semibold">
                    <i class="fas fa-layer-group text-primary me-2"></i>${escapeHtml(groupName)}
                </span>
                <span class="small text-body-secondary fw-semibold">${groupItems.length}</span>
            </div>
            <div class="card-body p-0">
                <div class="table-responsive">
                    <table class="table table-hover table-sm align-middle mb-0">
                        <thead class="table-light">
                            <tr>
                                <th>${__('Material')}</th>
                                <th class="text-end">${__('Quantity')}</th>
                            </tr>
                        </thead>
                        <tbody>${rowsHtml}</tbody>
                    </table>
                </div>
            </div>
        `;
        container.appendChild(card);
    });

    if (emptyState) {
        emptyState.style.display = 'none';
    }

    if (typeof window.updateCraftQuickStats === 'function') {
        window.updateCraftQuickStats();
    }

    if (typeof recalcFinancials === 'function') {
        recalcFinancials();
    }
    return financialRefresh;
}

function updateNeededTabFromState(force = false) {
    const neededTab = document.getElementById('tab-needed');
    if (!neededTab) {
        return;
    }
    if (!force && !neededTab.classList.contains('active')) {
        return;
    }
    if (typeof computeNeededPurchases === 'function') {
        computeNeededPurchases();
    }
}

function updateStockManagementTabFromState(force = false) {
    const stockPane = document.getElementById('stock-pane');
    if (!stockPane) {
        return;
    }
    if (!force && !stockPane.classList.contains('active')) {
        return;
    }
    renderCraftStockManagement();
}

function initializeStockManagementInteractions() {
    const rowsBody = document.getElementById('stockManagementRows');
    const maxButton = document.getElementById('stockMaxAllocationsBtn');
    const resetButton = document.getElementById('stockResetAllocationsBtn');
    const locationFilterSelect = document.getElementById('stockLocationFilterSelect');
    const locationFilterClearButton = document.getElementById('stockLocationFilterClearBtn');
    if (rowsBody && rowsBody.dataset.stockBound !== 'true') {
        const readStockInputValue = (input) => {
            const typeId = Number(input.getAttribute('data-type-id')) || 0;
            const maxQty = Math.max(0, Math.floor(Number(input.getAttribute('max') || 0)));
            const rawValue = String(input.value || '').trim();
            if (rawValue === '') {
                return { typeId, maxQty, nextValue: null };
            }
            const nextValue = Math.min(maxQty, Math.max(0, Math.floor(Number(rawValue) || 0)));
            return { typeId, maxQty, nextValue };
        };

        const handleStockInput = (event) => {
            const input = event.target.closest('.craft-stock-allocation-input[data-type-id]');
            if (!input) {
                return;
            }

            const { maxQty, nextValue } = readStockInputValue(input);
            if (nextValue !== null && nextValue >= maxQty && Number(input.value) > maxQty) {
                input.value = String(maxQty);
            }
        };

        const handleStockChange = (event) => {
            const input = event.target.closest('.craft-stock-allocation-input[data-type-id]');
            if (!input) {
                return;
            }

            const { typeId, nextValue } = readStockInputValue(input);
            if (!typeId) {
                return;
            }
            const normalizedValue = nextValue === null ? 0 : nextValue;
            input.value = String(normalizedValue);
            scheduleCraftStockAllocationCommit(typeId, normalizedValue);
        };

        const handleStockKeydown = (event) => {
            if (event.key !== 'Enter') {
                return;
            }
            const input = event.target.closest('.craft-stock-allocation-input[data-type-id]');
            if (!input) {
                return;
            }

            const { typeId, nextValue } = readStockInputValue(input);
            if (!typeId) {
                return;
            }
            event.preventDefault();
            const normalizedValue = nextValue === null ? 0 : nextValue;
            input.value = String(normalizedValue);
            scheduleCraftStockAllocationCommit(typeId, normalizedValue);
        };

        const handleBreakdownClick = (event) => {
            const trigger = event.target.closest('.craft-stock-breakdown-trigger[data-type-id]');
            if (!trigger) {
                return;
            }

            event.preventDefault();
            const typeId = Number(trigger.getAttribute('data-type-id') || 0) || 0;
            const itemName = String(trigger.getAttribute('data-item-name') || '').trim();
            openCraftStockBreakdownModal(typeId, itemName, getCraftSelectedStockLocationKeys());
        };

        const handleStockMaxClick = (event) => {
            const button = event.target.closest('.craft-stock-max-btn[data-type-id]');
            if (!button || button.disabled) {
                return;
            }
            const input = button.closest('.craft-stock-allocation-control')?.querySelector('.craft-stock-allocation-input');
            if (!input || input.disabled) {
                return;
            }

            event.preventDefault();
            const { typeId, maxQty } = readStockInputValue(input);
            input.value = String(maxQty);
            scheduleCraftStockAllocationCommit(typeId, maxQty);
        };

        rowsBody.addEventListener('input', handleStockInput);
        rowsBody.addEventListener('change', handleStockChange);
        rowsBody.addEventListener('keydown', handleStockKeydown);
        rowsBody.addEventListener('click', handleBreakdownClick);
        rowsBody.addEventListener('click', handleStockMaxClick);
        rowsBody.dataset.stockBound = 'true';
    }

    if (maxButton && maxButton.dataset.stockBound !== 'true') {
        maxButton.addEventListener('click', allocateCraftStockMaximum);
        maxButton.dataset.stockBound = 'true';
    }

    if (resetButton && resetButton.dataset.stockBound !== 'true') {
        resetButton.addEventListener('click', () => {
            window.craftBPFlags = window.craftBPFlags || {};
            CRAFT_BP.stockAllocationCommitQueue.clear();
            CRAFT_BP.stockAllocationRefreshPending = false;
            window.craftBPFlags.stockAllocations = {};
            refreshCraftStockAllocationSurfaces();
            persistCraftPageSessionState();
        });
        resetButton.dataset.stockBound = 'true';
    }

    if (locationFilterSelect && locationFilterSelect.dataset.stockBound !== 'true') {
        locationFilterSelect.addEventListener('change', () => {
            const selected = Array.from(locationFilterSelect.selectedOptions || []).map((option) => option.value);
            setCraftSelectedStockLocationKeys(selected, { refresh: true, persist: true });
        });
        locationFilterSelect.dataset.stockBound = 'true';
    }

    if (locationFilterClearButton && locationFilterClearButton.dataset.stockBound !== 'true') {
        locationFilterClearButton.addEventListener('click', () => {
            if (locationFilterSelect) {
                Array.from(locationFilterSelect.options || []).forEach((option) => {
                    option.selected = false;
                });
            }
            setCraftSelectedStockLocationKeys([], { refresh: true, persist: true });
        });
        locationFilterClearButton.dataset.stockBound = 'true';
    }
}

function renderCraftStockManagement() {
    const rowsBody = document.getElementById('stockManagementRows');
    if (!rowsBody) {
        return;
    }

    const api = window.SimulationAPI;
    const stockPlan = getCraftStockPlanningRows();
    const rows = stockPlan.rows;
    const explicitBuyTypeIds = stockPlan.explicitBuyTypeIds;
    const relevantLocationEntries = getCraftRelevantStockLocationEntries(rows.map((item) => item.typeId));
    const relevantLocationKeySet = new Set(
        relevantLocationEntries
            .map((entry) => String(entry?.location_key || '').trim())
            .filter((value) => value)
    );
    const selectedLocationKeys = getCraftSelectedStockLocationKeys()
        .filter((value) => relevantLocationKeySet.has(String(value || '').trim()));
    if (selectedLocationKeys.length !== getCraftSelectedStockLocationKeys().length) {
        setCraftSelectedStockLocationKeys(selectedLocationKeys, { refresh: false, persist: false });
    }
    const selectedLocationSet = new Set(selectedLocationKeys);
    const locationFilterSelect = document.getElementById('stockLocationFilterSelect');
    const locationFilterSummary = document.getElementById('stockLocationFilterSummary');
    const locationFilterClearButton = document.getElementById('stockLocationFilterClearBtn');

    if (locationFilterClearButton) {
        locationFilterClearButton.disabled = selectedLocationKeys.length === 0;
    }

    if (locationFilterSelect) {
        locationFilterSelect.innerHTML = relevantLocationEntries.map((entry) => {
            const locationKey = String(entry?.location_key || '').trim();
            const locationName = String(entry?.location_name || __('Unknown location')).trim();
            const totalQty = Object.values(entry?.items_by_type || {}).reduce((total, value) => total + Math.max(0, Math.floor(Number(value) || 0)), 0);
            return `<option value="${escapeHtml(locationKey)}"${selectedLocationSet.has(locationKey) ? ' selected' : ''}>${escapeHtml(locationName)} (${formatInteger(totalQty)})</option>`;
        }).join('');
    }

    if (locationFilterSummary) {
        if (relevantLocationEntries.length === 0) {
            locationFilterSummary.textContent = __('No stock locations contain items required by the current plan.');
        } else if (selectedLocationKeys.length === 0) {
            locationFilterSummary.textContent = __('Showing stock from all relevant cached locations.');
        } else {
            locationFilterSummary.textContent = `${formatInteger(selectedLocationKeys.length)} ${selectedLocationKeys.length === 1 ? __('location selected') : __('locations selected')}`;
        }
    }

    // Share one clamped snapshot for this render; computing the entire plan for
    // each line made a Stock click quadratic in the number of materials.
    const stockAllocations = getCraftNormalizedStockAllocationsForCurrentPlan(stockPlan);
    const summarizedRows = rows.map((item) => ({
        item,
        stockSummary: getCraftFilteredStockAllocationSummary(item.typeId, item.quantity, selectedLocationKeys, stockAllocations),
    }));
    const summarizedBuyRows = summarizedRows.filter(({ item }) => item.rowKind !== 'prod');
    const visibleRows = summarizedRows.filter(({ stockSummary }) => stockSummary.availableQty > 0);
    const visibleBuyRows = visibleRows.filter(({ item }) => item.rowKind !== 'prod');
    const visibleProdRows = visibleRows.filter(({ item }) => item.rowKind === 'prod');
    const hiddenZeroStockCount = Math.max(0, rows.length - visibleRows.length);
    let totalRequiredQty = 0;
    let totalAllocatedQty = 0;
    let totalRemainingQty = 0;
    let totalStockValue = 0;

    summarizedBuyRows.forEach(({ item, stockSummary }) => {
        const unitInfo = api && typeof api.getPrice === 'function' ? api.getPrice(item.typeId, 'buy') : { value: 0 };
        const unitPrice = unitInfo && typeof unitInfo.value === 'number' ? unitInfo.value : 0;
        totalRequiredQty += stockSummary.requiredQty;
        totalAllocatedQty += stockSummary.allocatedQty;
        totalRemainingQty += stockSummary.remainingQty;
        totalStockValue += unitPrice * stockSummary.allocatedQty;
    });

    const renderStockRow = ({ item, stockSummary }) => {
        const maxAllocatable = Math.min(stockSummary.requiredQty, stockSummary.availableQty);
        const unitInfo = api && typeof api.getPrice === 'function' ? api.getPrice(item.typeId, 'buy') : { value: 0 };
        const unitPrice = unitInfo && typeof unitInfo.value === 'number' ? unitInfo.value : 0;
        const stockValue = unitPrice * stockSummary.allocatedQty;
        const remainingValue = unitPrice * stockSummary.remainingQty;
        const breakdownCount = stockSummary.characters.length;
        const isProdRow = item.rowKind === 'prod';

        const characterMarkup = breakdownCount > 0
            ? `
                <button
                    type="button"
                    class="btn btn-link btn-sm p-0 text-start align-baseline text-decoration-none craft-stock-breakdown-trigger"
                    data-type-id="${item.typeId}"
                    data-item-name="${escapeHtml(item.typeName)}"
                    title="${escapeHtml(__('View character / location details'))}"
                    aria-label="${escapeHtml(__('View character / location details'))}: ${escapeHtml(item.typeName)}"
                >
                    ${escapeHtml(__('Details'))}
                </button>
            `
            : `<span class="small text-muted">${escapeHtml(getCraftCharacterStockSnapshot().scope_missing ? __('Assets scope missing') : __('No cached stock'))}</span>`;

        return `
            <tr>
                <td>
                    <div class="d-flex align-items-center gap-2">
                        <img src="https://images.evetech.net/types/${item.typeId}/icon?size=32" alt="${escapeHtml(item.typeName)}" loading="lazy" decoding="async" fetchpriority="low" class="rounded eve-type-icon eve-type-icon--28" onerror="this.style.display='none';">
                        <div>
                            <div class="fw-semibold">${escapeHtml(item.typeName)}${isProdRow ? ` <span class="badge rounded-pill text-bg-secondary ms-1">${escapeHtml(__('Prod candidate'))}</span>` : ''}</div>
                            <div class="small text-muted">${escapeHtml(item.marketGroup || __('Other'))}</div>
                        </div>
                    </div>
                </td>
                <td class="text-end">${formatInteger(stockSummary.requiredQty)}</td>
                <td class="text-end">${formatInteger(stockSummary.availableQty)}</td>
                <td class="craft-stock-use-cell">
                    <div class="input-group input-group-sm craft-stock-allocation-control">
                        <input type="number" min="0" max="${maxAllocatable}" step="1" class="form-control text-end craft-stock-allocation-input" data-type-id="${item.typeId}" aria-label="${escapeHtml(__('Use'))}: ${escapeHtml(item.typeName)}" value="${stockSummary.allocatedQty}" ${maxAllocatable > 0 ? '' : 'disabled'}>
                        <button type="button" class="btn btn-primary craft-stock-max-btn" data-type-id="${item.typeId}" aria-label="${escapeHtml(__('Max'))}: ${escapeHtml(item.typeName)}" title="${escapeHtml(__('Max'))}: ${formatInteger(maxAllocatable)}" ${maxAllocatable > 0 ? '' : 'disabled'}>${escapeHtml(__('Max'))}</button>
                    </div>
                </td>
                <td class="text-end">${isProdRow ? `${formatInteger(stockSummary.remainingQty)}<div class="small text-muted" title="${escapeHtml(__('Allocated stock reduces the quantity still to produce and its child-material demand.'))}">${escapeHtml(__('to produce'))}</div>` : formatInteger(stockSummary.remainingQty)}</td>
                <td class="text-end">${formatPrice(stockValue)}</td>
                <td>
                    <div class="craft-stock-breakdown">${characterMarkup}
                    ${!isProdRow && remainingValue > 0 ? `<div class="small text-muted mt-1">${escapeHtml(__('Still to buy'))}: ${escapeHtml(formatPrice(remainingValue))}</div>` : ''}
                    </div>
                </td>
            </tr>
        `;
    };

    const renderedRows = [];
    if (visibleBuyRows.length > 0) {
        renderedRows.push(`
            <tr class="table-active craft-stock-section-row">
                <td colspan="7" class="small fw-semibold text-uppercase">${escapeHtml(__('Buy-required items'))}</td>
            </tr>
        `);
        visibleBuyRows.forEach((entry) => renderedRows.push(renderStockRow(entry)));
    }
    if (visibleProdRows.length > 0) {
        renderedRows.push(`
            <tr class="table-active craft-stock-section-row">
                <td colspan="7" class="small fw-semibold text-uppercase">${escapeHtml(__('Prod items'))}</td>
            </tr>
        `);
        visibleProdRows.forEach((entry) => renderedRows.push(renderStockRow(entry)));
    }

    rowsBody.innerHTML = renderedRows.length > 0
        ? renderedRows.join('')
        : `
            <tr>
                <td colspan="7" class="text-center text-muted py-4">${escapeHtml(__('No required items have cached stock available right now.'))}</td>
            </tr>
        `;

    const setText = (id, value) => {
        const element = document.getElementById(id);
        if (element) {
            element.textContent = value;
        }
    };

    setText('stockSummaryLineCount', formatInteger(visibleRows.length));
    setText('stockSummaryRequiredQty', formatInteger(totalRequiredQty));
    setText('stockSummaryAllocatedQty', formatInteger(totalAllocatedQty));
    setText('stockSummaryRemainingQty', formatInteger(totalRemainingQty));
    setText('stockSummaryValue', formatPrice(totalStockValue));

    const maxButton = document.getElementById('stockMaxAllocationsBtn');
    if (maxButton) {
        maxButton.disabled = visibleRows.length === 0;
    }

    const availableOnlyNotice = document.getElementById('stockAvailableOnlyNotice');
    if (availableOnlyNotice) {
        const baseText = selectedLocationKeys.length > 0
            ? __('Showing only items with cached stock in the selected locations.')
            : __('Showing only items with cached stock available.');
        const hiddenText = hiddenZeroStockCount > 0
            ? ` ${formatInteger(hiddenZeroStockCount)} ${hiddenZeroStockCount === 1 ? __('line with 0 stock is hidden.') : __('lines with 0 stock are hidden.')}`
            : '';
        availableOnlyNotice.textContent = `${baseText}${hiddenText}`;
    }

    const syncEl = document.getElementById('stockSummaryUpdated');
    if (syncEl) {
        syncEl.textContent = getCraftCharacterStockSnapshot().synced_at
            ? new Date(getCraftCharacterStockSnapshot().synced_at).toLocaleString(window.getIndyHubLocale())
            : __('No asset sync yet');
    }

    const scopeMissingEl = document.getElementById('stockScopeMissingNotice');
    if (scopeMissingEl) {
        scopeMissingEl.classList.toggle('d-none', !getCraftCharacterStockSnapshot().scope_missing);
    }

    scheduleCraftStockRefreshStatusPolling();
    initializeStockManagementInteractions();
}

/**
 * Compute needed purchase list based on user selections
 */
let lastComputedShoppingEveText = '';
let shoppingCopiedToastTimer = null;

function computeNeededPurchases() {
    const tbody = document.querySelector('#needed-table tbody');
    const totalEl = document.querySelector('.purchase-total');
    const eveFormatEl = document.getElementById('shoppingEveFormat');
    if (!tbody) {
        return;
    }

    tbody.innerHTML = '';
    if (totalEl) {
        totalEl.textContent = formatPrice(0);
    }
    lastComputedShoppingEveText = '';
    if (eveFormatEl) {
        eveFormatEl.value = '';
    }

    const api = window.SimulationAPI;
    if (!api || typeof api.getNeededMaterials !== 'function') {
        return;
    }

    const rows = getCraftSourceRequirementRows().map((row) => ({
        typeId: row.typeId,
        name: row.typeName,
        qty: row.quantity,
        marketGroup: row.marketGroup,
    }));
    const typeIds = rows.map(r => String(r.typeId));

    // Ensure we have fuzzwork prices where possible, but keep real prices as user overrides.
    const ensurePrices = (typeIdsToFetch) => {
        if (!typeIdsToFetch || typeIdsToFetch.length === 0) {
            return Promise.resolve({});
        }
        if (typeof fetchAllPrices !== 'function') {
            return Promise.resolve({});
        }
        return fetchAllPrices(typeIdsToFetch).then((prices) => {
            try {
                typeIdsToFetch.forEach((tid) => {
                    const raw = prices[tid] ?? prices[String(parseInt(tid, 10))];
                    const price = raw != null ? (parseFloat(raw) || 0) : 0;
                    if (price > 0 && api && typeof api.setPrice === 'function') {
                        api.setPrice(tid, 'fuzzwork', price);
                    }
                });
            } catch (e) {
                // ignore
            }
            return prices || {};
        });
    };

    ensurePrices(typeIds).finally(() => {
        let totalCost = 0;
        const eveLines = [];
        const stockAllocations = getCraftNormalizedStockAllocationsForCurrentPlan();
        rows.forEach((item) => {
            const stockSummary = getCraftStockAllocationSummary(item.typeId, item.qty, stockAllocations);
            const unitInfo = (api && typeof api.getPrice === 'function') ? api.getPrice(item.typeId, 'buy') : { value: 0 };
            const unit = unitInfo && typeof unitInfo.value === 'number' ? unitInfo.value : 0;
            const remainingQty = Math.max(0, Math.ceil(Number(stockSummary.remainingQty || 0))) || 0;
            const line = (unit > 0 ? unit : 0) * remainingQty;
            totalCost += line;

            if (remainingQty > 0) {
                eveLines.push(`${item.name || String(item.typeId)}\t${remainingQty}`);
            }

            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td>${escapeHtml(item.name || String(item.typeId))}</td>
                <td class="text-end">
                    <div>${formatInteger(remainingQty)}</div>
                    ${stockSummary.allocatedQty > 0 ? `<div class="small text-muted">${escapeHtml(__('Stock'))}: ${formatNumber(stockSummary.allocatedQty)} / ${formatNumber(stockSummary.requiredQty)}</div>` : ''}
                </td>
                <td class="text-end">${formatPrice(unit)}</td>
                <td class="text-end">${formatPrice(line)}</td>
            `;
            tbody.appendChild(tr);
        });

        if (totalEl) {
            totalEl.textContent = formatPrice(totalCost);
        }
        lastComputedShoppingEveText = eveLines.join('\n');
        if (eveFormatEl) {
            eveFormatEl.value = lastComputedShoppingEveText;
        }
        copyShoppingEveFormat({
            preferredText: lastComputedShoppingEveText,
            successMessage: __('Copied'),
            showCopiedToast: true,
        });
    });
}

function showShoppingCopiedToast(message, tone = 'success') {
    const toast = document.getElementById('shoppingCopiedToast');
    if (!toast) {
        return;
    }

    toast.textContent = message || __('Copied');
    toast.classList.remove('text-bg-success', 'text-bg-warning');
    toast.classList.add(tone === 'warning' ? 'text-bg-warning' : 'text-bg-success');
    toast.classList.remove('d-none');

    if (shoppingCopiedToastTimer) {
        window.clearTimeout(shoppingCopiedToastTimer);
    }

    shoppingCopiedToastTimer = window.setTimeout(() => {
        toast.classList.add('d-none');
    }, 1700);
}

function copyShoppingEveFormat(options = {}) {
    const preferredText = typeof options.preferredText === 'string' ? options.preferredText : '';
    const successMessage = options.successMessage || __('EVE shopping list copied.');
    const showCopiedToast = options.showCopiedToast !== false;
    const eveFormatEl = document.getElementById('shoppingEveFormat');

    const text = (preferredText || lastComputedShoppingEveText || eveFormatEl?.value || '').trim();
    if (!text) {
        showShoppingCopiedToast(__('Compute before copy'), 'warning');
        if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
            window.CraftBP.pushStatus(__('No shopping lines to copy. Click Compute first.'), 'warning');
        }
        return;
    }

    const onSuccess = () => {
        if (showCopiedToast) {
            showShoppingCopiedToast(__('Copied'));
        }
        if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
            window.CraftBP.pushStatus(successMessage, 'success');
        }
    };

    const onFailure = () => {
        if (eveFormatEl) {
            eveFormatEl.focus();
            eveFormatEl.select();
        }
        if (window.CraftBP && typeof window.CraftBP.pushStatus === 'function') {
            window.CraftBP.pushStatus(__('Clipboard unavailable. Press Ctrl+C after selection.'), 'info');
        }
    };

    const legacyCopy = () => {
        try {
            const temp = document.createElement('textarea');
            temp.value = text;
            temp.setAttribute('readonly', 'readonly');
            temp.style.position = 'fixed';
            temp.style.left = '-9999px';
            document.body.appendChild(temp);
            temp.focus();
            temp.select();
            const copied = document.execCommand('copy');
            document.body.removeChild(temp);
            return copied;
        } catch (error) {
            return false;
        }
    };

    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        navigator.clipboard.writeText(text)
            .then(onSuccess)
            .catch(() => {
                if (legacyCopy()) {
                    onSuccess();
                    return;
                }
                onFailure();
            });
        return;
    }

    if (legacyCopy()) {
        onSuccess();
        return;
    }

    onFailure();
}

/**
 * Set configuration values from Django template
 * @param {string} fuzzworkUrl - URL for Fuzzwork API
 * @param {string} productTypeId - Product type ID
 */
function setCraftBPConfig(fuzzworkUrl, productTypeId) {
    CRAFT_BP.fuzzworkUrl = fuzzworkUrl;
    CRAFT_BP.productTypeId = productTypeId;
}

window.updateMaterialsTabFromState = updateMaterialsTabFromState;
window.updateFinancialTabFromState = updateFinancialTabFromState;
window.updateNeededTabFromState = updateNeededTabFromState;
window.updateStockManagementTabFromState = updateStockManagementTabFromState;

function getCraftProductionCyclesSummary() {
    if (window.SimulationAPI && typeof window.SimulationAPI.getProductionCycles === 'function') {
        const summary = {};
        const productionCycles = window.SimulationAPI.getProductionCycles() || [];

        productionCycles.forEach((entry) => {
            const typeId = Number(entry.typeId || entry.type_id || 0) || 0;
            if (!(typeId > 0)) {
                return;
            }

            summary[String(typeId)] = {
                type_id: typeId,
                type_name: entry.typeName || entry.type_name || '',
                market_group: entry.marketGroup || entry.market_group || '',
                total_needed: Math.max(0, Math.ceil(Number(entry.totalNeeded || entry.total_needed || 0))) || 0,
                produced_per_cycle: Math.max(0, Math.ceil(Number(entry.producedPerCycle || entry.produced_per_cycle || 0))) || 0,
                cycles: Math.max(0, Math.ceil(Number(entry.cycles || 0))) || 0,
                total_produced: Math.max(0, Math.ceil(Number(entry.totalProduced || entry.total_produced || 0))) || 0,
                surplus: Math.max(0, Math.ceil(Number(entry.surplus || 0))) || 0,
            };
        });

        return summary;
    }

    const staticSummary = window.BLUEPRINT_DATA?.craft_cycles_summary || {};
    const summary = {};
    Object.keys(staticSummary).forEach((key) => {
        const entry = staticSummary[key] || {};
        const typeId = Number(entry.type_id || key) || 0;
        if (!(typeId > 0)) {
            return;
        }
        summary[String(typeId)] = {
            type_id: typeId,
            type_name: entry.type_name || entry.typeName || '',
            market_group: entry.market_group || entry.marketGroup || '',
            total_needed: Math.max(0, Math.ceil(Number(entry.total_needed || entry.totalNeeded || 0))) || 0,
            produced_per_cycle: Math.max(0, Math.ceil(Number(entry.produced_per_cycle || entry.producedPerCycle || 0))) || 0,
            cycles: Math.max(0, Math.ceil(Number(entry.cycles || 0))) || 0,
            total_produced: Math.max(0, Math.ceil(Number(entry.total_produced || entry.totalProduced || 0))) || 0,
            surplus: Math.max(0, Math.ceil(Number(entry.surplus || 0))) || 0,
        };
    });
    return summary;
}

function getBuildFinalOutputQuantity(output, finalRow) {
    const payloadQuantity = Math.max(0, Math.ceil(Number(output?.quantity || output?.qty || 0))) || 0;
    if (payloadQuantity > 0) {
        return payloadQuantity;
    }

    const finalQtyEl = finalRow ? finalRow.querySelector('[data-qty]') : null;
    return Math.max(
        0,
        Math.ceil(
            Number(
                (finalQtyEl && (finalQtyEl.getAttribute('data-qty') || finalQtyEl.dataset?.qty))
                || 0
            )
        )
    ) || 0;
}

function getCurrentBuildFinalProductRows(cyclesSummary) {
    const runs = Math.max(0, Math.ceil(Number(document.getElementById('runsInput')?.value || window.BLUEPRINT_DATA?.num_runs || 0))) || 0;

    return getFinalOutputEntries(window.BLUEPRINT_DATA)
        .map((output) => {
            const typeId = Number(output?.type_id || output?.typeId || 0) || 0;
            if (!(typeId > 0)) {
                return null;
            }

            const summaryEntry = cyclesSummary[String(typeId)] || cyclesSummary[typeId] || null;
            const finalRow = getFinalOutputRows().find((row) => (Number(row.getAttribute('data-type-id') || 0) || 0) === typeId) || null;
            const finalQty = getBuildFinalOutputQuantity(output, finalRow);
            const summaryProducedPerCycle = summaryEntry
                ? (Math.max(0, Math.ceil(Number(summaryEntry.produced_per_cycle || summaryEntry.producedPerCycle || 0))) || 0)
                : 0;
            const payloadProducedPerCycle = Math.max(0, Math.ceil(Number(output?.produced_per_cycle || output?.producedPerCycle || 0))) || 0;
            const producedPerCycle = summaryProducedPerCycle > 0 ? summaryProducedPerCycle : payloadProducedPerCycle;

            // Build tab must only show lines with an actual production cycle.
            // Non-producible fit items (no blueprint / no cycle output) are
            // valid Outputs for revenue, but should not appear in Build.
            if (!(producedPerCycle > 0)) {
                return null;
            }

            const totalNeeded = finalQty > 0
                ? finalQty
                : (summaryEntry ? (Math.max(0, Math.ceil(Number(summaryEntry.total_needed || summaryEntry.totalNeeded || 0))) || 0) : 0);
            const cycles = producedPerCycle > 0
                ? Math.ceil(totalNeeded / producedPerCycle)
                : (summaryEntry ? (Math.max(0, Math.ceil(Number(summaryEntry.cycles || 0))) || 0) : runs);
            const totalProduced = producedPerCycle > 0
                ? producedPerCycle * cycles
                : (summaryEntry ? (Math.max(0, Math.ceil(Number(summaryEntry.total_produced || summaryEntry.totalProduced || 0))) || 0) : totalNeeded);
            const surplus = Math.max(totalProduced - totalNeeded, 0);

            if (!(totalNeeded > 0) && !(cycles > 0) && !(producedPerCycle > 0) && !(totalProduced > 0)) {
                return null;
            }

            return {
                type_id: typeId,
                type_name: output?.type_name || output?.typeName || '',
                total_needed: totalNeeded,
                produced_per_cycle: producedPerCycle,
                cycles,
                total_produced: totalProduced,
                surplus,
            };
        })
        .filter(Boolean);
}

function getCurrentBuildFinalProductRow(cyclesSummary) {
    return getCurrentBuildFinalProductRows(cyclesSummary)[0] || null;
}

function renderBuildCycleRow(entry, options = {}) {
    const typeId = Number(entry?.type_id || entry?.typeId || 0) || 0;
    const typeName = entry?.type_name || entry?.typeName || String(typeId || '');
    const totalNeeded = Math.max(0, Math.ceil(Number(entry?.total_needed || entry?.totalNeeded || 0))) || 0;
    const producedPerCycle = Math.max(0, Math.ceil(Number(entry?.produced_per_cycle || entry?.producedPerCycle || 0))) || 0;
    const cycles = Math.max(0, Math.ceil(Number(entry?.cycles || 0))) || 0;
    const totalProduced = Math.max(0, Math.ceil(Number(entry?.total_produced || entry?.totalProduced || 0))) || 0;
    const surplus = Math.max(0, Math.ceil(Number(entry?.surplus || 0))) || 0;
    const isFinalProduct = options.finalProduct === true;
    const iconAlt = escapeHtml(typeName);
    const nameHtml = isFinalProduct
        ? `<span class="small fw-bold d-block"><i class="fas fa-star text-warning me-1"></i>${escapeHtml(typeName)}</span>`
        : `<span class="small fw-semibold">${escapeHtml(typeName)}</span>`;
    const surplusHtml = surplus > 0
        ? `<span class="badge bg-success-subtle text-success fw-semibold">+${formatInteger(surplus)}</span>`
        : `<span class="badge bg-secondary-subtle text-secondary">0</span>`;
    const outputPerCycleHtml = `<span class="fw-semibold text-primary">${formatInteger(producedPerCycle)}</span>`;
    const cyclesNeededHtml = `<span class="fw-semibold text-info">${formatInteger(cycles)}</span>`;

    const outputCycleCellClass = 'text-end text-xs border-start border-end-0 border-secondary-subtle';
    const cyclesNeededCellClass = `text-end text-xs border-start-0 border-end border-secondary-subtle${isFinalProduct ? ' fw-bold' : ''}`;

    return `
        <tr data-type-id="${typeId}">
            <td>
                <div class="d-flex align-items-center gap-2">
                    <img src="https://images.evetech.net/types/${typeId}/icon?size=32" alt="${iconAlt}" loading="lazy" decoding="async" fetchpriority="low" class="rounded eve-type-icon eve-type-icon--30" onerror="this.style.display='none';">
                    <div class="flex-grow-1">
                        ${nameHtml}
                    </div>
                </div>
            </td>
            <td class="text-end text-xs${isFinalProduct ? ' fw-bold' : ''}">${formatInteger(totalNeeded)}</td>
            <td class="${outputCycleCellClass}">${outputPerCycleHtml}</td>
            <td class="${cyclesNeededCellClass}">${cyclesNeededHtml}</td>
            <td class="text-end text-success text-xs${isFinalProduct ? ' fw-bold' : ' fw-semibold'}">${formatInteger(totalProduced)}</td>
            <td class="text-end text-xs">${surplusHtml}</td>
        </tr>
    `;
}

function sortBuildCycleEntries(entries) {
    const ordering = getDashboardMaterialsOrdering();
    const marketGroupMap = window.BLUEPRINT_DATA?.market_group_map || {};
    const fallbackGroupName = ordering.fallbackGroupName || __('Other');

    const groupNameFor = (entry) => {
        const explicitGroup = entry?.market_group || entry?.marketGroup || '';
        if (explicitGroup) {
            return explicitGroup;
        }
        const typeId = Number(entry?.type_id || entry?.typeId || 0) || 0;
        const info = marketGroupMap[String(typeId)] || marketGroupMap[typeId];
        if (info && typeof info === 'object') {
            return info.group_name || info.groupName || fallbackGroupName;
        }
        return fallbackGroupName;
    };

    return entries.slice().sort((a, b) => {
        const typeA = Number(a?.type_id || a?.typeId || 0) || 0;
        const typeB = Number(b?.type_id || b?.typeId || 0) || 0;
        const groupA = groupNameFor(a);
        const groupB = groupNameFor(b);

        const hasA = ordering.groupOrder.has(groupA);
        const hasB = ordering.groupOrder.has(groupB);
        if (hasA && hasB) {
            const groupIdxA = ordering.groupOrder.get(groupA);
            const groupIdxB = ordering.groupOrder.get(groupB);
            if (groupIdxA !== groupIdxB) {
                return groupIdxA - groupIdxB;
            }
        } else if (hasA !== hasB) {
            return hasA ? -1 : 1;
        } else {
            const groupCmp = String(groupA).localeCompare(String(groupB), window.getIndyHubLocale(), { sensitivity: 'base' });
            if (groupCmp !== 0) {
                return groupCmp;
            }
        }

        const dashA = ordering.itemOrder.get(typeA);
        const dashB = ordering.itemOrder.get(typeB);
        const itemIdxA = dashA ? dashA.itemIdx : Number.POSITIVE_INFINITY;
        const itemIdxB = dashB ? dashB.itemIdx : Number.POSITIVE_INFINITY;
        if (itemIdxA !== itemIdxB) {
            return itemIdxA - itemIdxB;
        }

        return String(a?.type_name || a?.typeName || '').localeCompare(String(b?.type_name || b?.typeName || ''), window.getIndyHubLocale(), { sensitivity: 'base' });
    });
}

function updateBuildTabFromState() {
    const buildPane = document.getElementById('build-pane');
    if (!buildPane) {
        return;
    }

    const cyclesSummary = getCraftProductionCyclesSummary();
    const finalProductRows = getCurrentBuildFinalProductRows(cyclesSummary);
    const finalOutputTypeIds = new Set(finalProductRows.map((entry) => Number(entry?.type_id || 0) || 0).filter((typeId) => typeId > 0));
    const cycleEntries = sortBuildCycleEntries(
        Object.values(cyclesSummary).filter((entry) => !finalOutputTypeIds.has(Number(entry?.type_id || entry?.typeId || 0) || 0))
    );

    if (finalProductRows.length === 0 && cycleEntries.length === 0) {
        buildPane.innerHTML = `<div class="alert alert-info">${escapeHtml(__('No cycles data available.'))}</div>`;
        return;
    }

    const allEntries = [...finalProductRows, ...cycleEntries];
    const categoryByType = new Map((window.SimulationAPI?.getStructureItems?.() || []).map(item => [
        Number(item.typeId || item.type_id), item.group_name || item.serviceCategory || item.service_category || '',
    ]));
    const marketGroups = window.BLUEPRINT_DATA?.market_group_map || {};
    const groups = new Map();
    allEntries.forEach(entry => {
        const typeId = Number(entry.type_id || entry.typeId);
        const marketGroup = marketGroups[typeId] || {};
        const category = categoryByType.get(typeId) || entry.market_group || entry.marketGroup
            || marketGroup.group_name || marketGroup.groupName || __('Other');
        if (!groups.has(category)) groups.set(category, []);
        groups.get(category).push(entry);
    });
    const rowsHtml = Array.from(groups.entries())
        .sort(([a], [b]) => String(a).localeCompare(String(b), window.getIndyHubLocale(), { sensitivity: 'base', numeric: true }))
        .map(([category, entries]) => `
            <tbody data-build-category="${escapeHtml(category)}">
                <tr class="table-active craft-build-category-row">
                    <th colspan="6" scope="rowgroup" class="bg-body text-body">${escapeHtml(_CATEGORY_LABELS[category] || category)}
                        <span class="badge text-bg-secondary rounded-pill ms-2">${formatInteger(entries.length)}</span>
                    </th>
                </tr>
                ${entries.map(entry => renderBuildCycleRow(entry, {
                    finalProduct: finalOutputTypeIds.has(Number(entry.type_id || entry.typeId)),
                })).join('')}
            </tbody>
        `).join('');
    const kpis = allEntries.reduce((acc, entry) => {
        acc.needed += Math.max(0, Math.ceil(Number(entry?.total_needed || entry?.totalNeeded || 0))) || 0;
        acc.cycles += Math.max(0, Math.ceil(Number(entry?.cycles || 0))) || 0;
        acc.produced += Math.max(0, Math.ceil(Number(entry?.total_produced || entry?.totalProduced || 0))) || 0;
        acc.surplus += Math.max(0, Math.ceil(Number(entry?.surplus || 0))) || 0;
        return acc;
    }, { needed: 0, cycles: 0, produced: 0, surplus: 0 });

    buildPane.innerHTML = `
        <section class="craft-section">
            <h3 class="craft-section-title">
                <i class="fas fa-sync text-info"></i> ${escapeHtml(__('Cycles'))}
                <span class="small text-body-secondary fw-semibold ms-2">${formatInteger(finalProductRows.length + cycleEntries.length)} ${escapeHtml(__('lines'))}</span>
            </h3>
            <div class="small text-muted mb-3">${escapeHtml(__('Output/cycle'))} × ${escapeHtml(__('Cycles needed'))} = ${escapeHtml(__('Qty produced'))}</div>

            <div class="row g-2 mb-3">
                <div class="col-6 col-xl-3">
                    <div class="card border-0 shadow-sm h-100">
                        <div class="card-body py-2">
                            <div class="small text-muted text-uppercase fw-semibold">${escapeHtml(__('Qty needed'))}</div>
                            <div class="h5 mb-0 fw-bold">${formatInteger(kpis.needed)}</div>
                        </div>
                    </div>
                </div>
                <div class="col-6 col-xl-3">
                    <div class="card border-0 shadow-sm h-100">
                        <div class="card-body py-2">
                            <div class="small text-muted text-uppercase fw-semibold">${escapeHtml(__('Cycles needed'))}</div>
                            <div class="h5 mb-0 fw-bold">${formatInteger(kpis.cycles)}</div>
                        </div>
                    </div>
                </div>
                <div class="col-6 col-xl-3">
                    <div class="card border-0 shadow-sm h-100">
                        <div class="card-body py-2">
                            <div class="small text-muted text-uppercase fw-semibold">${escapeHtml(__('Qty produced'))}</div>
                            <div class="h5 mb-0 fw-bold text-success-emphasis">${formatInteger(kpis.produced)}</div>
                        </div>
                    </div>
                </div>
                <div class="col-6 col-xl-3">
                    <div class="card border-0 shadow-sm h-100">
                        <div class="card-body py-2">
                            <div class="small text-muted text-uppercase fw-semibold">${escapeHtml(__('Qty surplus'))}</div>
                            <div class="h5 mb-0 fw-bold ${kpis.surplus > 0 ? 'text-success-emphasis' : 'text-body-secondary'}">${formatInteger(kpis.surplus)}</div>
                        </div>
                    </div>
                </div>
            </div>

            <div class="table-responsive craft-cycles-table craft-stack-container craft-table-text-120">
                <table class="table table-sm table-hover align-middle mb-0 craft-stackable-table"
                    style="--craft-col-1: ${cssCustomPropertyString(__('Item'))}; --craft-col-2: ${cssCustomPropertyString(__('Qty needed'))}; --craft-col-3: ${cssCustomPropertyString(__('Output/cycle'))}; --craft-col-4: ${cssCustomPropertyString(__('Cycles needed'))}; --craft-col-5: ${cssCustomPropertyString(__('Qty produced'))}; --craft-col-6: ${cssCustomPropertyString(__('Qty surplus'))};">
                    <thead class="table-light">
                        <tr>
                            <th>${escapeHtml(__('Item'))}</th>
                            <th class="text-center">${escapeHtml(__('Qty needed'))}</th>
                            <th class="text-center border-top border-bottom border-start border-end-0 border-secondary-subtle">${escapeHtml(__('Output/cycle'))}</th>
                            <th class="text-center border-top border-bottom border-start-0 border-end border-secondary-subtle">${escapeHtml(__('Cycles needed'))}</th>
                            <th class="text-center">${escapeHtml(__('Qty produced'))}</th>
                            <th class="text-center">${escapeHtml(__('Qty surplus'))}</th>
                        </tr>
                    </thead>
                    ${rowsHtml}
                </table>
            </div>
        </section>
    `;
}

function getCraftProductionTimeMap() {
    const timeMap = window.BLUEPRINT_DATA?.production_time_map || window.BLUEPRINT_DATA?.productionTimeMap;
    if (!timeMap || typeof timeMap !== 'object') {
        return {};
    }
    return timeMap;
}

function getCraftCharacterAdvisor() {
    const advisor = window.BLUEPRINT_DATA?.craft_character_advisor || window.BLUEPRINT_DATA?.craftCharacterAdvisor;
    if (!advisor || typeof advisor !== 'object') {
        return { characters: [], items: {}, summary: {} };
    }
    return advisor;
}

function getCraftCharacterAdvisorEntry(typeId) {
    const advisor = getCraftCharacterAdvisor();
    const items = advisor.items || {};
    return items[String(typeId)] || items[typeId] || null;
}

function estimateCraftElapsedSeconds(row) {
    const cycles = Math.max(0, Math.ceil(Number(row?.cycles || 0) || 0));
    const cycleSeconds = Math.max(0, Math.ceil(Number(row?.effectiveCycleSeconds || 0) || 0));
    if (!(cycles > 0) || !(cycleSeconds > 0)) {
        return 0;
    }

    const availableSlots = Math.max(0, Math.ceil(Number(row?.availableSlots || 0) || 0));
    const totalSlots = Math.max(0, Math.ceil(Number(row?.totalSlots || 0) || 0));
    const parallelSlots = Math.max(1, availableSlots > 0 ? availableSlots : totalSlots || 1);
    return Math.max(1, Math.ceil(cycles / parallelSlots) * cycleSeconds);
}

function renderCraftCapabilitySummary(summary) {
    const characterCount = Math.max(0, Math.ceil(Number(summary?.characters || 0) || 0));
    if (!(characterCount > 0)) {
        return '';
    }

    return `
        <section class="craft-section mb-4">
            <h3 class="craft-section-title">
                <i class="fas fa-user-gear text-primary"></i> ${escapeHtml(__('Character production capability'))}
            </h3>
            <div class="craft-kpi-row mb-0">
                <div class="craft-kpi craft-kpi-sm">
                    <span class="craft-kpi-label">${escapeHtml(__('Characters'))}</span>
                    <span class="craft-kpi-value">${formatInteger(characterCount)}</span>
                </div>
                <div class="craft-kpi craft-kpi-sm">
                    <span class="craft-kpi-label">${escapeHtml(__('Eligible items'))}</span>
                    <span class="craft-kpi-value">${formatInteger(summary?.eligible_items || 0)}</span>
                </div>
                <div class="craft-kpi craft-kpi-sm">
                    <span class="craft-kpi-label">${escapeHtml(__('Blocked items'))}</span>
                    <span class="craft-kpi-value">${formatInteger(summary?.blocked_items || 0)}</span>
                </div>
                <div class="craft-kpi craft-kpi-sm">
                    <span class="craft-kpi-label">${escapeHtml(__('Missing skill data'))}</span>
                    <span class="craft-kpi-value">${formatInteger(summary?.missing_skill_data_characters || 0)}</span>
                </div>
            </div>
        </section>
    `;
}

function getCurrentBlueprintMEByTypeId(blueprintTypeId) {
    const numericBlueprintTypeId = Number(blueprintTypeId || 0) || 0;
    if (!(numericBlueprintTypeId > 0)) {
        return 0;
    }

    const meteConfig = getCurrentMETEConfig();
    const configEntry = meteConfig.blueprintConfigs[String(numericBlueprintTypeId)] || meteConfig.blueprintConfigs[numericBlueprintTypeId] || null;
    if (configEntry && configEntry.me !== undefined) {
        return Math.max(0, Math.min(Number(configEntry.me) || 0, 10));
    }

    const currentBlueprintTypeId = Number(getCurrentBlueprintTypeId() || 0) || 0;
    if (numericBlueprintTypeId === currentBlueprintTypeId) {
        return Math.max(0, Math.min(Number(meteConfig.mainME || 0) || 0, 10));
    }

    return 0;
}

function getCurrentBlueprintTEByTypeId(blueprintTypeId) {
    const numericBlueprintTypeId = Number(blueprintTypeId || 0) || 0;
    if (!(numericBlueprintTypeId > 0)) {
        return 0;
    }

    const meteConfig = getCurrentMETEConfig();
    const configEntry = meteConfig.blueprintConfigs[String(numericBlueprintTypeId)] || meteConfig.blueprintConfigs[numericBlueprintTypeId] || null;
    if (configEntry && configEntry.te !== undefined) {
        return Math.max(0, Math.min(Number(configEntry.te) || 0, 20));
    }

    const currentBlueprintTypeId = Number(getCurrentBlueprintTypeId() || 0) || 0;
    if (numericBlueprintTypeId === currentBlueprintTypeId) {
        return Math.max(0, Math.min(Number(meteConfig.mainTE || 0) || 0, 20));
    }

    return 0;
}

function getCurrentProductionCycleInfoByTypeId() {
    const cyclesSummary = getCraftProductionCyclesSummary();
    const byTypeId = new Map();

    Object.values(cyclesSummary).forEach((entry) => {
        const typeId = Number(entry?.type_id || entry?.typeId || 0) || 0;
        if (typeId > 0) {
            byTypeId.set(typeId, entry);
        }
    });

    getCurrentBuildFinalProductRows(cyclesSummary).forEach((finalProductRow) => {
        const typeId = Number(finalProductRow?.type_id || 0) || 0;
        if (typeId > 0) {
            byTypeId.set(typeId, finalProductRow);
        }
    });

    return byTypeId;
}

function getCraftProductionTimeRows() {
    const timeMap = getCraftProductionTimeMap();
    const advisor = getCraftCharacterAdvisor();
    const currentCyclesByTypeId = getCurrentProductionCycleInfoByTypeId();
    const productTypeId = getProductTypeIdValue();

    return Object.values(timeMap)
        .map((entry) => {
            const typeId = Number(entry?.type_id || entry?.typeId || 0) || 0;
            if (!(typeId > 0)) {
                return null;
            }

            const cycleInfo = currentCyclesByTypeId.get(typeId) || null;
            if (!cycleInfo) {
                return null;
            }

            const advisorEntry = getCraftCharacterAdvisorEntry(typeId);
            const bestCharacter = advisorEntry?.best_character || advisorEntry?.bestCharacter || null;

            const blueprintTypeId = Number(entry?.blueprint_type_id || entry?.blueprintTypeId || 0) || 0;
            const baseTimeSeconds = Math.max(0, Math.ceil(Number(entry?.base_time_seconds || entry?.baseTimeSeconds || 0))) || 0;
            const tePercent = getCurrentBlueprintTEByTypeId(blueprintTypeId);
            const structureOption = (window.SimulationAPI && typeof window.SimulationAPI.getStructureOption === 'function')
                ? window.SimulationAPI.getStructureOption(typeId)
                : null;
            const structureTimeBonusPercent = Number(
                structureOption?.time_bonus_percent
                || structureOption?.timeBonusPercent
                || structureOption?.rig_time_bonus_percent
                || structureOption?.rigTimeBonusPercent
                || 0
            ) || 0;
            const characterTimeBonusPercent = Number(
                bestCharacter?.time_bonus_percent
                || bestCharacter?.timeBonusPercent
                || 0
            ) || 0;
            const effectiveCycleSeconds = baseTimeSeconds > 0
                ? Math.max(
                    1,
                    Math.ceil(
                        baseTimeSeconds
                        * Math.max(0, 1 - (tePercent / 100))
                        * Math.max(0, 1 - (structureTimeBonusPercent / 100))
                        * Math.max(0, 1 - (characterTimeBonusPercent / 100))
                    )
                )
                : 0;
            const cycles = Math.max(0, Math.ceil(Number(cycleInfo?.cycles || 0))) || 0;
            const totalSeconds = effectiveCycleSeconds > 0 ? effectiveCycleSeconds * cycles : 0;
            const launchMetrics = getEveJobLaunchMetrics(effectiveCycleSeconds, cycles);

            const row = {
                typeId,
                typeName: entry?.type_name || entry?.typeName || cycleInfo?.type_name || cycleInfo?.typeName || String(typeId),
                blueprintTypeId,
                activityId: Number(entry?.activity_id || entry?.activityId || 0) || 0,
                activityLabel: entry?.activity_label || entry?.activityLabel || '',
                producedPerCycle: Math.max(0, Math.ceil(Number(cycleInfo?.produced_per_cycle || cycleInfo?.producedPerCycle || entry?.produced_per_cycle || entry?.producedPerCycle || 0))) || 0,
                totalNeeded: Math.max(0, Math.ceil(Number(cycleInfo?.total_needed || cycleInfo?.totalNeeded || 0))) || 0,
                cycles,
                totalProduced: Math.max(0, Math.ceil(Number(cycleInfo?.total_produced || cycleInfo?.totalProduced || 0))) || 0,
                surplus: Math.max(0, Math.ceil(Number(cycleInfo?.surplus || 0))) || 0,
                baseTimeSeconds,
                tePercent,
                structureTimeBonusPercent,
                characterTimeBonusPercent,
                effectiveCycleSeconds,
                totalSeconds,
                maxRunsPerJob: launchMetrics.maxRunsPerJob,
                jobsRequired: launchMetrics.jobsRequired,
                lastRunStartSeconds: launchMetrics.lastRunStartSeconds,
                exceedsLaunchWindow: launchMetrics.exceedsLaunchWindow,
                structureName: structureOption?.name || __('Unassigned'),
                structureSystemName: structureOption?.system_name || structureOption?.systemName || '',
                hasBaseTime: baseTimeSeconds > 0,
                isFinalProduct: typeId === productTypeId,
                characterName: bestCharacter?.name || __('No eligible character'),
                availableSlots: Math.max(0, Math.ceil(Number(bestCharacter?.available_slots || bestCharacter?.availableSlots || 0) || 0)),
                totalSlots: Math.max(0, Math.ceil(Number(bestCharacter?.total_slots || bestCharacter?.totalSlots || 0) || 0)),
                hasEligibleCharacter: Boolean(bestCharacter),
                usesTotalSlotsFallback: !(Math.max(0, Math.ceil(Number(bestCharacter?.available_slots || bestCharacter?.availableSlots || 0) || 0)) > 0) && (Math.max(0, Math.ceil(Number(bestCharacter?.total_slots || bestCharacter?.totalSlots || 0) || 0)) > 0),
                blockedCharacters: Array.isArray(advisorEntry?.blocked_characters || advisorEntry?.blockedCharacters)
                    ? (advisorEntry?.blocked_characters || advisorEntry?.blockedCharacters)
                    : [],
            };
            row.elapsedSeconds = estimateCraftElapsedSeconds(row);

            return row;
        })
        .filter(Boolean)
        .sort((left, right) => {
            if (left.isFinalProduct !== right.isFinalProduct) {
                return left.isFinalProduct ? -1 : 1;
            }
            if (right.elapsedSeconds !== left.elapsedSeconds) {
                return right.elapsedSeconds - left.elapsedSeconds;
            }
            return String(left.typeName).localeCompare(String(right.typeName), window.getIndyHubLocale(), { sensitivity: 'base' });
        });
}

function buildCraftProductionSteps(rows) {
    const rowByTypeId = new Map(rows.map((row) => [row.typeId, row]));
    const craftedTypeIds = new Set(rowByTypeId.keys());
    const dependencyMap = new Map();

    rows.forEach((row) => {
        const recipe = getRecipeEntryForType(row.typeId);
        const deps = getRecipeInputsPerCycle(recipe, false)
            .map((input) => Number(input?.type_id || input?.typeId || 0) || 0)
            .filter((typeId) => craftedTypeIds.has(typeId));
        dependencyMap.set(row.typeId, Array.from(new Set(deps)));
    });

    const memo = new Map();
    const inProgress = new Set();
    const resolveStep = (typeId) => {
        if (memo.has(typeId)) {
            return memo.get(typeId);
        }
        if (inProgress.has(typeId)) {
            return 1;
        }
        inProgress.add(typeId);
        const deps = dependencyMap.get(typeId) || [];
        const stepIndex = deps.length === 0 ? 1 : (1 + Math.max(...deps.map(resolveStep)));
        inProgress.delete(typeId);
        memo.set(typeId, stepIndex);
        return stepIndex;
    };

    const stepsByIndex = new Map();
    rows.forEach((row) => {
        const stepIndex = resolveStep(row.typeId);
        if (!stepsByIndex.has(stepIndex)) {
            stepsByIndex.set(stepIndex, []);
        }
        stepsByIndex.get(stepIndex).push(row);
    });

    const steps = Array.from(stepsByIndex.entries())
        .sort((left, right) => left[0] - right[0])
        .map(([stepIndex, stepRows]) => {
            const orderedRows = stepRows.slice().sort((left, right) => {
                if ((right.elapsedSeconds || right.totalSeconds) !== (left.elapsedSeconds || left.totalSeconds)) {
                    return (right.elapsedSeconds || right.totalSeconds) - (left.elapsedSeconds || left.totalSeconds);
                }
                return String(left.typeName).localeCompare(String(right.typeName), window.getIndyHubLocale(), { sensitivity: 'base' });
            });
            const timedRows = orderedRows.filter((row) => row.hasBaseTime);
            return {
                stepIndex,
                rows: orderedRows,
                parallelSeconds: timedRows.length > 0 ? Math.max(...timedRows.map((row) => row.elapsedSeconds || row.totalSeconds)) : 0,
                serialSeconds: timedRows.reduce((sum, row) => sum + row.totalSeconds, 0),
            };
        });

    return {
        steps,
        totalWorkloadSeconds: rows.filter((row) => row.hasBaseTime).reduce((sum, row) => sum + row.totalSeconds, 0),
        criticalPathSeconds: steps.reduce((sum, step) => sum + step.parallelSeconds, 0),
        totalJobCount: rows.filter((row) => row.hasBaseTime).reduce((sum, row) => sum + (Number(row.jobsRequired) || 0), 0),
        splitJobCount: rows.filter((row) => row.hasBaseTime && (Number(row.jobsRequired) || 0) > 1).length,
    };
}

function renderCraftTimingTableRow(row) {
    const totalTimeHtml = row.hasBaseTime
        ? `<span class="fw-semibold">${escapeHtml(formatDurationCompact(row.elapsedSeconds || row.totalSeconds))}</span><div class="small text-muted">${escapeHtml(__('Workload'))} ${escapeHtml(formatDurationCompact(row.totalSeconds))}</div>`
        : `<span class="text-muted">${escapeHtml(__('Unavailable'))}</span>`;
    const cycleTimeHtml = row.hasBaseTime
        ? escapeHtml(formatDurationCompact(row.effectiveCycleSeconds))
        : escapeHtml(__('Unavailable'));
    const jobsHtml = row.hasBaseTime
        ? `${formatInteger(row.jobsRequired)} ${escapeHtml(row.jobsRequired === 1 ? __('job') : __('jobs'))}`
        : `<span class="text-muted">${escapeHtml(__('Unavailable'))}</span>`;
    const structureLabel = row.structureSystemName
        ? `${row.structureName} · ${row.structureSystemName}`
        : row.structureName;
    const launchWindowHint = row.hasBaseTime
        ? (row.exceedsLaunchWindow
            ? `${escapeHtml(__('Max'))} ${formatInteger(row.maxRunsPerJob)} / ${escapeHtml(__('job'))} · ${escapeHtml(__('Last run starts at'))} ${escapeHtml(formatDurationCompact(row.lastRunStartSeconds))}`
            : `${escapeHtml(__('Last run starts at'))} ${escapeHtml(formatDurationCompact(row.lastRunStartSeconds))}`)
        : escapeHtml(__('Unavailable'));
    const characterHint = row.hasEligibleCharacter
        ? `${escapeHtml(__('Best character'))} ${escapeHtml(row.characterName)} · ${escapeHtml(__('Skill bonus'))} ${formatPercent(row.characterTimeBonusPercent, 2)} · ${escapeHtml(__('Slots available'))} ${formatInteger(row.availableSlots)} / ${formatInteger(row.totalSlots)}`
        : `<span class="text-warning-emphasis">${escapeHtml(__('No eligible character can currently run this activity.'))}</span>`;
    const characterHtml = row.hasEligibleCharacter
        ? `<div class="small fw-semibold">${escapeHtml(row.characterName)}</div><div class="small text-muted">${formatInteger(row.availableSlots)} / ${formatInteger(row.totalSlots)} ${escapeHtml(row.usesTotalSlotsFallback ? __('using total slots') : __('available now'))}</div>`
        : `<span class="badge bg-warning-subtle text-warning-emphasis">${escapeHtml(__('Blocked'))}</span>`;

    return `
        <tr data-type-id="${row.typeId}">
            <td>
                <div class="d-flex align-items-center gap-2">
                    <img src="https://images.evetech.net/types/${row.typeId}/icon?size=32" alt="${escapeHtml(row.typeName)}" loading="lazy" decoding="async" fetchpriority="low" class="rounded eve-type-icon eve-type-icon--30" onerror="this.style.display='none';">
                    <div>
                        <div class="small ${row.isFinalProduct ? 'fw-bold' : 'fw-semibold'}">${row.isFinalProduct ? `<i class="fas fa-star text-warning me-1"></i>` : ''}${escapeHtml(row.typeName)}</div>
                        <div class="small text-muted">${escapeHtml(row.activityLabel || __('Production'))}</div>
                        <div class="small text-muted">${launchWindowHint}</div>
                        <div class="small text-muted">${characterHint}</div>
                    </div>
                </div>
            </td>
            <td class="text-end text-xs">${formatPercent(row.tePercent, 0)}</td>
            <td class="text-end text-xs">${formatPercent(row.structureTimeBonusPercent, 2)}</td>
            <td class="text-end text-xs">${formatPercent(row.characterTimeBonusPercent, 2)}</td>
            <td class="text-end text-xs">${cycleTimeHtml}</td>
            <td class="text-end text-xs">${formatInteger(row.cycles)}</td>
            <td class="text-end text-xs">${jobsHtml}</td>
            <td class="text-end text-xs">${totalTimeHtml}</td>
            <td class="text-end text-xs">${characterHtml}</td>
            <td class="text-end text-xs"><span class="badge bg-secondary-subtle text-secondary-emphasis">${escapeHtml(structureLabel)}</span></td>
        </tr>
    `;
}

function updateCraftTimingTabFromState() {
    const pane = document.getElementById('timing-pane');
    if (!pane) {
        return;
    }

    const timeMap = getCraftProductionTimeMap();
    const rows = getCraftProductionTimeRows();
    const advisor = getCraftCharacterAdvisor();
    if (Object.keys(timeMap).length === 0) {
        pane.innerHTML = `<div class="alert alert-warning mb-0">${escapeHtml(__('Production durations are unavailable. Sync SDE blueprint activities to populate time data.'))}</div>`;
        return;
    }
    if (rows.length === 0) {
        pane.innerHTML = `<div class="alert alert-info mb-0">${escapeHtml(__('No production timings are available for the current production plan.'))}</div>`;
        return;
    }

    const plan = buildCraftProductionSteps(rows);
    const missingRows = rows.filter((row) => !row.hasBaseTime);
    const splitRows = rows.filter((row) => row.hasBaseTime && row.exceedsLaunchWindow);

    pane.innerHTML = `
        ${renderCraftCapabilitySummary(advisor.summary)}
        <div class="craft-kpi-row mb-4">
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Timed items'))}</span>
                <span class="craft-kpi-value">${formatInteger(rows.length - missingRows.length)}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Total workload'))}</span>
                <span class="craft-kpi-value">${escapeHtml(formatDurationCompact(plan.totalWorkloadSeconds))}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Critical path'))}</span>
                <span class="craft-kpi-value">${escapeHtml(formatDurationCompact(plan.criticalPathSeconds))}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Total jobs'))}</span>
                <span class="craft-kpi-value">${formatInteger(plan.totalJobCount)}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Missing times'))}</span>
                <span class="craft-kpi-value">${formatInteger(missingRows.length)}</span>
            </div>
        </div>
        ${(advisor.summary?.missing_skill_data_characters || 0) > 0 ? `<div class="alert alert-warning">${escapeHtml(__('Some characters are missing skill data. Refresh skills to improve this estimate.'))}</div>` : ''}
        ${(advisor.summary?.blocked_items || 0) > 0 ? `<div class="alert alert-warning">${escapeHtml(__('Some items currently have no eligible character with the required skills and slots.'))}</div>` : ''}
        ${splitRows.length > 0 ? `<div class="alert alert-info">${escapeHtml(__('EVE Online uses a 30-day launch window per job, not a hard cap on total duration. Items flagged here need multiple jobs because the last run would otherwise start after 30 days.'))}</div>` : ''}
        ${missingRows.length > 0 ? `<div class="alert alert-warning">${escapeHtml(__('Some items are missing base activity times, so their durations are shown as unavailable.'))}</div>` : ''}
        <section class="craft-section">
            <h3 class="craft-section-title">
                <i class="fas fa-clock text-body-secondary"></i> ${escapeHtml(__('Production Times'))}
            </h3>
            <div class="table-responsive craft-cycles-table craft-stack-container craft-table-text-120">
                <table class="table table-sm table-hover align-middle mb-0 craft-stackable-table"
                    style="--craft-col-1: ${cssCustomPropertyString(__('Item'))}; --craft-col-2: ${cssCustomPropertyString('TE')}; --craft-col-3: ${cssCustomPropertyString(__('Structure bonus'))}; --craft-col-4: ${cssCustomPropertyString(__('Skill bonus'))}; --craft-col-5: ${cssCustomPropertyString(__('Time / cycle'))}; --craft-col-6: ${cssCustomPropertyString(__('Cycles'))}; --craft-col-7: ${cssCustomPropertyString(__('Jobs'))}; --craft-col-8: ${cssCustomPropertyString(__('Elapsed'))}; --craft-col-9: ${cssCustomPropertyString(__('Character'))}; --craft-col-10: ${cssCustomPropertyString(__('Structure'))};">
                    <thead class="table-light">
                        <tr>
                            <th>${escapeHtml(__('Item'))}</th>
                            <th class="text-center">TE</th>
                            <th class="text-center">${escapeHtml(__('Structure bonus'))}</th>
                            <th class="text-center">${escapeHtml(__('Skill bonus'))}</th>
                            <th class="text-center">${escapeHtml(__('Time / cycle'))}</th>
                            <th class="text-center">${escapeHtml(__('Cycles'))}</th>
                            <th class="text-center">${escapeHtml(__('Jobs'))}</th>
                            <th class="text-center">${escapeHtml(__('Elapsed'))}</th>
                            <th class="text-center">${escapeHtml(__('Character'))}</th>
                            <th class="text-center">${escapeHtml(__('Structure'))}</th>
                        </tr>
                    </thead>
                    <tbody>${rows.map(renderCraftTimingTableRow).join('')}</tbody>
                </table>
            </div>
        </section>
    `;
}

function renderCraftStepItem(row) {
    const durationLabel = row.hasBaseTime ? formatDurationCompact(row.elapsedSeconds || row.totalSeconds) : __('Unavailable');
    const cycleLabel = row.hasBaseTime ? formatDurationCompact(row.effectiveCycleSeconds) : __('Unavailable');
    const jobLabel = row.hasBaseTime
        ? `${formatInteger(row.jobsRequired)} ${row.jobsRequired === 1 ? __('job') : __('jobs')}`
        : __('Unavailable');
    const structureLabel = row.structureSystemName
        ? `${row.structureName} · ${row.structureSystemName}`
        : row.structureName;
    const launchWindowLabel = row.hasBaseTime
        ? (row.exceedsLaunchWindow
            ? `${__('Max')} ${formatInteger(row.maxRunsPerJob)} / ${__('job')} · ${__('Last run starts at')} ${formatDurationCompact(row.lastRunStartSeconds)}`
            : `${__('Last run starts at')} ${formatDurationCompact(row.lastRunStartSeconds)}`)
        : __('Unavailable');
    const characterLabel = row.hasEligibleCharacter
        ? `${__('Best character')} ${row.characterName} · ${__('Skill bonus')} ${formatPercent(row.characterTimeBonusPercent, 2)} · ${__('Slots available')} ${formatInteger(row.availableSlots)} / ${formatInteger(row.totalSlots)}`
        : __('No eligible character can currently run this activity.');

    return `
        <div class="border rounded-3 p-3 bg-body-tertiary">
            <div class="d-flex justify-content-between align-items-start gap-3">
                <div>
                    <div class="fw-semibold">${row.isFinalProduct ? `<i class="fas fa-star text-warning me-1"></i>` : ''}${escapeHtml(row.typeName)}</div>
                    <div class="small text-muted">${escapeHtml(row.activityLabel || __('Production'))}</div>
                </div>
                <span class="badge bg-primary-subtle text-primary-emphasis">${escapeHtml(durationLabel)}</span>
            </div>
            <div class="small text-muted mt-2">
                ${escapeHtml(__('Cycles'))} ${formatInteger(row.cycles)} · ${escapeHtml(__('Time / cycle'))} ${escapeHtml(cycleLabel)} · ${escapeHtml(__('Jobs'))} ${escapeHtml(jobLabel)} · TE ${formatPercent(row.tePercent, 0)} · ${escapeHtml(__('Structure bonus'))} ${formatPercent(row.structureTimeBonusPercent, 2)}
            </div>
            <div class="small text-muted mt-1">${escapeHtml(characterLabel)}</div>
            <div class="small text-muted mt-1">${escapeHtml(launchWindowLabel)}</div>
            <div class="small text-muted mt-1">${escapeHtml(structureLabel)}</div>
        </div>
    `;
}

function updateCraftStepsTabFromState() {
    const pane = document.getElementById('steps-pane');
    if (!pane) {
        return;
    }

    const timeMap = getCraftProductionTimeMap();
    const rows = getCraftProductionTimeRows();
    if (Object.keys(timeMap).length === 0) {
        pane.innerHTML = `<div class="alert alert-warning mb-0">${escapeHtml(__('Production durations are unavailable. Sync SDE blueprint activities to populate time data.'))}</div>`;
        return;
    }
    if (rows.length === 0) {
        pane.innerHTML = `<div class="alert alert-info mb-0">${escapeHtml(__('No production steps are available for the current production plan.'))}</div>`;
        return;
    }

    const plan = buildCraftProductionSteps(rows);
    const missingRows = rows.filter((row) => !row.hasBaseTime);
    const splitRows = rows.filter((row) => row.hasBaseTime && row.exceedsLaunchWindow);
    const stepsHtml = plan.steps.map((step) => `
        <section class="craft-section mb-3">
            <div class="craft-section-header-with-actions">
                <h3 class="craft-section-title">
                    <i class="fas fa-list-ol text-success"></i> ${escapeHtml(__('Step'))} ${formatInteger(step.stepIndex)}
                </h3>
                <div class="small text-muted">
                    ${escapeHtml(__('Parallel stage'))} ${escapeHtml(formatDurationCompact(step.parallelSeconds))} · ${escapeHtml(__('Serial sum'))} ${escapeHtml(formatDurationCompact(step.serialSeconds))}
                </div>
            </div>
            <div class="small text-muted mb-3">${step.stepIndex === 1 ? escapeHtml(__('Start with the deepest craftable inputs.')) : escapeHtml(__('Run this step after the previous one is secured.'))}</div>
            <div class="d-grid gap-3">${step.rows.map(renderCraftStepItem).join('')}</div>
        </section>
    `).join('');

    pane.innerHTML = `
        <div class="craft-kpi-row mb-4">
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Steps'))}</span>
                <span class="craft-kpi-value">${formatInteger(plan.steps.length)}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Critical path'))}</span>
                <span class="craft-kpi-value">${escapeHtml(formatDurationCompact(plan.criticalPathSeconds))}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Total jobs'))}</span>
                <span class="craft-kpi-value">${formatInteger(plan.totalJobCount)}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Total workload'))}</span>
                <span class="craft-kpi-value">${escapeHtml(formatDurationCompact(plan.totalWorkloadSeconds))}</span>
            </div>
            <div class="craft-kpi craft-kpi-sm">
                <span class="craft-kpi-label">${escapeHtml(__('Missing times'))}</span>
                <span class="craft-kpi-value">${formatInteger(missingRows.length)}</span>
            </div>
        </div>
        ${splitRows.length > 0 ? `<div class="alert alert-info">${escapeHtml(__('Some items must be split into multiple jobs because EVE Online only requires the last run to start within a 30-day launch window. Total duration may exceed 30 days and still remain valid.'))}</div>` : ''}
        ${missingRows.length > 0 ? `<div class="alert alert-warning">${escapeHtml(__('Some steps include items without base activity times, so their duration cannot be scheduled precisely yet.'))}</div>` : ''}
        ${stepsHtml}
    `;
}

window.getCraftProductionCyclesSummary = getCraftProductionCyclesSummary;
window.updateBuildTabFromState = updateBuildTabFromState;
window.updateCraftTimingTabFromState = updateCraftTimingTabFromState;
window.updateCraftStepsTabFromState = updateCraftStepsTabFromState;

// One-time sort for the server-rendered Cycles table on the Build tab.
// This keeps the UI consistent with the dashboard category ordering.
function sortBuildCyclesTable() {
    const buildPane = document.getElementById('build-pane');
    if (!buildPane) {
        return;
    }

    const table = buildPane.querySelector('table');
    const tbody = table ? table.querySelector('tbody') : null;
    if (!tbody) {
        return;
    }

    const rows = Array.from(tbody.querySelectorAll('tr[data-type-id]'));
    if (rows.length === 0) {
        return;
    }

    const finalOutputTypeIds = getFinalOutputTypeIds();
    const payload = window.BLUEPRINT_DATA || {};
    const marketGroupMap = payload.market_group_map || {};
    const ordering = getDashboardMaterialsOrdering();

    const groupNameFor = (typeId) => {
        const info = marketGroupMap[String(typeId)] || marketGroupMap[typeId];
        if (info && typeof info === 'object') {
            return info.group_name || info.groupName || ordering.fallbackGroupName;
        }
        return ordering.fallbackGroupName;
    };

    const nameForRow = (row) => {
        const label = row.querySelector('.small.fw-semibold, .small.fw-bold');
        return (label && label.textContent ? label.textContent.trim() : '').toLowerCase();
    };

    const isFinalProductRow = (row) => {
        if (row.classList.contains('table-primary') || row.getAttribute('data-final-output') === 'true') {
            return true;
        }
        const tid = Number(row.getAttribute('data-type-id')) || 0;
        return finalOutputTypeIds.has(tid);
    };

    const finalRows = rows.filter(isFinalProductRow);
    const otherRows = rows.filter(r => !isFinalProductRow(r));

    otherRows.sort((a, b) => {
        const typeA = Number(a.getAttribute('data-type-id')) || 0;
        const typeB = Number(b.getAttribute('data-type-id')) || 0;
        const groupA = groupNameFor(typeA);
        const groupB = groupNameFor(typeB);

        const hasA = ordering.groupOrder.has(groupA);
        const hasB = ordering.groupOrder.has(groupB);

        if (hasA && hasB) {
            const groupIdxA = ordering.groupOrder.get(groupA);
            const groupIdxB = ordering.groupOrder.get(groupB);
            if (groupIdxA !== groupIdxB) {
                return groupIdxA - groupIdxB;
            }
        } else if (hasA !== hasB) {
            // Known dashboard groups first, then the rest.
            return hasA ? -1 : 1;
        } else {
            // Neither group exists in the dashboard list -> sort groups alphabetically.
            const groupCmp = String(groupA).localeCompare(String(groupB), window.getIndyHubLocale(), { sensitivity: 'base' });
            if (groupCmp !== 0) {
                return groupCmp;
            }
        }

        // If the row type happens to exist in dashboard materials list, keep its exact item order.
        const dashA = ordering.itemOrder.get(typeA);
        const dashB = ordering.itemOrder.get(typeB);
        const itemIdxA = dashA ? dashA.itemIdx : Number.POSITIVE_INFINITY;
        const itemIdxB = dashB ? dashB.itemIdx : Number.POSITIVE_INFINITY;
        if (itemIdxA !== itemIdxB) {
            return itemIdxA - itemIdxB;
        }

        return nameForRow(a).localeCompare(nameForRow(b), window.getIndyHubLocale(), { sensitivity: 'base' });
    });

    // Re-append in desired order.
    finalRows.forEach(r => tbody.appendChild(r));
    otherRows.forEach(r => tbody.appendChild(r));
}

try {
    document.addEventListener('DOMContentLoaded', () => {
        hydrateVisibleCraftStartupTab();

        const planTabBtn = document.querySelector('#plan-tab-btn');
        if (planTabBtn) {
            planTabBtn.addEventListener('shown.bs.tab', () => {
                if (typeof updateMaterialsTabFromState === 'function') {
                    runCraftTabRefresh('plan', __('Loading plan'), () => updateMaterialsTabFromState());
                }
            });
        }

        const buyTabBtn = document.querySelector('#buy-tab-btn');
        if (buyTabBtn) {
            buyTabBtn.addEventListener('shown.bs.tab', () => {
                const financialDirty = window.SimulationAPI && typeof window.SimulationAPI.isTabDirty === 'function'
                    ? window.SimulationAPI.isTabDirty('financial')
                    : true;
                const hasFinancialRows = !!document.querySelector('#financialItemsBody tr[data-type-id]');
                if (typeof updateFinancialTabFromState === 'function' && (financialDirty || !hasFinancialRows)) {
                    runCraftTabRefresh('buy', __('Loading buy data'), () => updateFinancialTabFromState());
                } else if (typeof window.applyFinancialPlannerFilters === 'function') {
                    window.applyFinancialPlannerFilters();
                }
            });
        }

        const buildTabBtn = document.querySelector('#build-tab-btn');
        if (buildTabBtn) {
            buildTabBtn.addEventListener('shown.bs.tab', () => {
                if (typeof updateBuildTabFromState === 'function') {
                    runCraftTabRefresh('build', __('Loading build data'), () => updateBuildTabFromState());
                } else {
                    runCraftTabRefresh('build', __('Loading build data'), () => sortBuildCyclesTable());
                }
            });
        }

        const timingTabBtn = document.querySelector('#timing-tab-btn');
        if (timingTabBtn) {
            timingTabBtn.addEventListener('shown.bs.tab', () => {
                if (typeof updateCraftTimingTabFromState === 'function') {
                    runCraftTabRefresh('timing', __('Loading timing data'), () => updateCraftTimingTabFromState());
                }
            });
        }

        const stepsTabBtn = document.querySelector('#steps-tab-btn');
        if (stepsTabBtn) {
            stepsTabBtn.addEventListener('shown.bs.tab', () => {
                if (typeof updateCraftStepsTabFromState === 'function') {
                    runCraftTabRefresh('steps', __('Loading steps data'), () => updateCraftStepsTabFromState());
                }
            });
        }

        const structureTabBtn = document.querySelector('#structure-tab-btn');
        if (structureTabBtn) {
            structureTabBtn.addEventListener('shown.bs.tab', () => {
                if (typeof renderStructurePlanner === 'function') {
                    runCraftTabRefresh('structure', __('Loading structure data'), () => renderStructurePlanner({ force: true }));
                }
            });
        }

        const configureTabBtn = document.querySelector('#configure-tab-btn');
        if (configureTabBtn) {
            configureTabBtn.addEventListener('shown.bs.tab', () => {
                runCraftTabRefresh('configure', __('Loading blueprints'), () => {
                    if (typeof window.updateConfigTabFromState === 'function') {
                        window.updateConfigTabFromState();
                    }
                    if (typeof window.validateBlueprintRuns === 'function') {
                        window.validateBlueprintRuns();
                    }
                });
            });
        }
    });
} catch (e) {
    // ignore
}
