/**
 * app.js — Frontend Application Controller
 * Production Work Order Assembler (Single-Module Unified Edition)
 */

(function () {
    'use strict';

    const state = {
        inputMode: 'manual', // 'manual' | 'sheets'
        googleConfigured: false,
        presets: [],
        orderMap: {},
        scenarios: [],
        entries: [],         // [{ orderId, specKey }]
        lastDetectResult: null,
        selectedPreviewOrder: '',

        // Manual Workspace state
        wsActiveOrder: '',
        wsActiveDocType: 'order_info',
        wsFiles: {},         // { `${orderId}__${docType}`: [{ found, name, fileId, pageCount }] }
        wsThumbs: {},        // { `${fileId}`: { pageNum: imgUrl } }
        wsQueue: {},         // { orderId: [{ docType, fileId, fileName, pageIndex }] }
        wsSplitInit: false,
        wsSortable: null,

        // Lightbox state
        lbScale: 1.0,
        lbRotation: 0,
    };

    const $ = (id) => document.getElementById(id);

    // ── Utilities ─────────────────────────────────────────────

    function showScreen(screenId) {
        document.querySelectorAll('.screen').forEach((el) => el.classList.remove('active'));
        const target = $(screenId);
        if (target) target.classList.add('active');
    }

    function showError(msg) {
        const box = $('input-error-box');
        if (!msg) {
            box.classList.add('hidden');
            box.textContent = '';
            return;
        }
        box.textContent = msg;
        box.classList.remove('hidden');
    }

    function showToast(message, type = 'info', actionLabel = '', actionCb = null) {
        const container = $('toast-container');
        const toast = document.createElement('div');
        toast.className = `toast ${type === 'success' ? 'toast--success' : type === 'error' ? 'toast--error' : ''}`;

        const textEl = document.createElement('div');
        textEl.textContent = message;
        toast.appendChild(textEl);

        if (actionLabel && typeof actionCb === 'function') {
            const actions = document.createElement('div');
            actions.className = 'toast__actions';
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'toast__btn';
            btn.textContent = actionLabel;
            btn.addEventListener('click', () => {
                actionCb();
                toast.remove();
            });
            actions.appendChild(btn);
            toast.appendChild(actions);
        }

        container.appendChild(toast);
        setTimeout(() => {
            if (toast.parentNode) toast.remove();
        }, actionLabel ? 8000 : 4500);
    }

    function parseManualTextarea() {
        const raw = ($('manual-orders-textarea').value || '').split(/\r?\n/);
        const entries = [];
        const seen = new Set();
        for (const line of raw) {
            const trimmed = line.trim();
            if (!trimmed) continue;
            const parts = trimmed.split(/[\t,;]+/);
            const orderId = (parts[0] || '').trim();
            const specKey = (parts[1] || '').trim();
            if (!orderId || seen.has(orderId)) continue;
            seen.add(orderId);
            entries.push({ orderId, specKey });
        }
        return entries;
    }

    function getActiveEntries() {
        if (state.inputMode === 'sheets') {
            const presetName = $('preset-select').value;
            return state.orderMap[presetName] || [];
        }
        return parseManualTextarea();
    }

    function getFolderInputs() {
        return {
            order_info: ($('input-oi-folder').value || '').trim(),
            specifications: ($('input-sp-folder').value || '').trim(),
            output: ($('input-output-folder').value || '').trim(),
        };
    }

    function getDetectionOptions() {
        return {
            order_info: {
                is_drive: $('flag-oi-drive').checked,
                method: $('select-oi-method').value,
                boundary_scan: $('flag-oi-boundary').checked,
                ocr_enabled: $('flag-oi-ocr').checked,
            },
            specifications: {
                is_drive: $('flag-sp-drive').checked,
                entire_file: $('flag-sp-entire').checked,
                dedup_enabled: $('flag-sp-dedup').checked,
                method: $('select-sp-method').value,
                ocr_enabled: $('flag-sp-ocr').checked,
            },
        };
    }

    function applyDetectionOptions(options) {
        const oi = (options && options.order_info) || {};
        const sp = (options && options.specifications) || {};

        $('flag-oi-drive').checked = Boolean(oi.is_drive);
        $('select-oi-method').value = oi.method || 'barcode_text';
        $('flag-oi-boundary').checked = Boolean(oi.boundary_scan);
        $('flag-oi-ocr').checked = Boolean(oi.ocr_enabled);

        $('flag-sp-drive').checked = Boolean(sp.is_drive);
        $('flag-sp-entire').checked = Boolean(sp.entire_file);
        $('flag-sp-dedup').checked = Boolean(sp.dedup_enabled);
        $('select-sp-method').value = sp.method || 'text_barcode';
        $('flag-sp-ocr').checked = Boolean(sp.ocr_enabled);

        syncEntireFileFlagState();
    }

    function syncEntireFileFlagState() {
        const entireOn = $('flag-sp-entire').checked;
        const scanControls = $('sp-scan-controls');
        scanControls.classList.toggle('disabled', entireOn);
        $('select-sp-method').disabled = entireOn;
        $('flag-sp-ocr').disabled = entireOn;
    }

    function updateManualOrderCount() {
        const count = parseManualTextarea().length;
        $('manual-order-count').textContent = `${count} ${count === 1 ? 'order' : 'orders'}`;
    }

    function setInputMode(mode) {
        state.inputMode = mode;
        $('tab-manual-input').classList.toggle('active', mode === 'manual');
        $('tab-sheets-input').classList.toggle('active', mode === 'sheets');
        $('manual-input-panel').classList.toggle('hidden', mode !== 'manual');
        $('sheets-input-panel').classList.toggle('hidden', mode !== 'sheets');
    }

    // ── Sample Scenarios ──────────────────────────────────────

    function renderSampleMenu(scenarios) {
        const menu = $('sample-menu');
        menu.innerHTML = '';
        for (const sc of scenarios || []) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'dropdown__item';
            btn.innerHTML = `<strong>${sc.title}</strong><small>${sc.description}</small>`;
            btn.addEventListener('click', () => {
                $('sample-dropdown').classList.remove('open');
                loadSampleScenario(sc.id);
            });
            menu.appendChild(btn);
        }
    }

    async function loadSampleScenario(scenarioId) {
        showError('');
        try {
            const res = await window.pywebview.api.load_sample_scenario(scenarioId);
            if (!res || !res.success) {
                showError((res && res.error) || 'Failed to load sample scenario.');
                return;
            }
            setInputMode('manual');
            const lines = (res.entries || []).map((e) => (e.specKey ? `${e.orderId}, ${e.specKey}` : e.orderId));
            $('manual-orders-textarea').value = lines.join('\n');
            updateManualOrderCount();

            $('input-oi-folder').value = res.orderInfoFolder || '';
            $('input-sp-folder').value = res.specificationsFolder || '';
            $('input-output-folder').value = res.outputFolder || '';
            applyDetectionOptions(res.options || {});

            $('scenario-banner-text').textContent = `Demo Loaded: ${res.title}`;
            $('scenario-banner').classList.remove('hidden');
            showToast(`Loaded ${res.title}`, 'success');
        } catch (err) {
            showError(String(err));
        }
    }

    // ── Google Sheets Presets ─────────────────────────────────

    function renderSheetsPresets() {
        const configured = state.googleConfigured && state.presets.length > 0;
        $('sheets-not-configured').classList.toggle('hidden', configured);
        $('sheets-configured-controls').classList.toggle('hidden', !configured);

        const sel = $('preset-select');
        sel.innerHTML = '<option value="">-- Select a preset --</option>';
        for (const p of state.presets) {
            const opt = document.createElement('option');
            opt.value = p.name;
            opt.textContent = p.name;
            sel.appendChild(opt);
        }
    }

    function onPresetChanged() {
        const name = $('preset-select').value;
        const preset = state.presets.find((p) => p.name === name);
        const orders = state.orderMap[name] || [];

        if (preset) {
            $('input-oi-folder').value = preset.orderInfoFolder || '';
            $('input-sp-folder').value = preset.specificationsFolder || '';
            $('input-output-folder').value = preset.outputFolder || '';
            $('flag-oi-drive').checked = /drive\.google\.com/i.test(preset.orderInfoFolder || '');
            $('flag-sp-drive').checked = /drive\.google\.com/i.test(preset.specificationsFolder || '');
        }

        $('sheets-order-count').textContent = `${orders.length} ${orders.length === 1 ? 'order' : 'orders'}`;
        const tbody = $('sheets-orders-tbody');
        tbody.innerHTML = '';
        if (!orders.length) {
            tbody.innerHTML = '<tr><td colspan="3" class="text-muted text-center">No orders found in this tab.</td></tr>';
            return;
        }
        orders.forEach((entry, idx) => {
            const tr = document.createElement('tr');
            tr.innerHTML = `<td>${idx + 1}</td><td><code>${entry.orderId}</code></td><td>${entry.specKey ? `<code>${entry.specKey}</code>` : '<span class="text-muted">—</span>'}</td>`;
            tbody.appendChild(tr);
        });
    }

    // ── Auto Detect Flow ──────────────────────────────────────

    function validateBeforeRun() {
        showError('');
        const entries = getActiveEntries();
        const folders = getFolderInputs();

        if (!entries.length) {
            showError('Please enter at least one Order ID (or click "Load Sample Data" for an instant demo).');
            return null;
        }
        if (!folders.order_info && !folders.specifications) {
            showError('Please provide at least an Order Info Folder or a Specifications Folder.');
            return null;
        }
        if (!folders.output) {
            showError('Please specify an Output Folder.');
            return null;
        }
        return { entries, folders, options: getDetectionOptions() };
    }

    function startAutoDetect() {
        const payload = validateBeforeRun();
        if (!payload) return;

        state.entries = payload.entries;
        $('waiting-title').textContent = 'Running Auto Detect…';
        $('waiting-message').textContent = 'Discovering PDFs across folders…';
        $('waiting-progress-fill').style.width = '12%';
        $('waiting-modal').classList.remove('hidden');

        window.pywebview.api.run_auto_detect(
            JSON.stringify(payload.entries),
            JSON.stringify({ order_info: payload.folders.order_info, specifications: payload.folders.specifications }),
            JSON.stringify(payload.options)
        );
    }

    window._onAutoDetectProgress = function (info) {
        if (!info) return;
        if (info.message) $('waiting-message').textContent = info.message;
        if (info.total && info.total > 0) {
            const pct = Math.min(95, Math.max(15, Math.round((info.current / info.total) * 100)));
            $('waiting-progress-fill').style.width = `${pct}%`;
        }
    };

    window._onAutoDetectDone = function (result) {
        $('waiting-modal').classList.add('hidden');
        if (!result || !result.success) {
            showError((result && result.error) || 'Auto Detect failed.');
            return;
        }

        state.lastDetectResult = result;
        renderResultsScreen(result);
        showScreen('results-screen');
    };

    function renderResultsScreen(result) {
        const summary = result.summary || {};
        const orderIds = state.entries.map((e) => e.orderId);
        const tbody = $('results-tbody');
        tbody.innerHTML = '';

        let matchedOrders = 0;
        let totalPages = 0;

        for (const oid of orderIds) {
            const row = summary[oid] || { orderId: oid, specKey: '', orderInfoPages: 0, specPages: 0 };
            const rowTotal = (row.orderInfoPages || 0) + (row.specPages || 0);
            if (rowTotal > 0) matchedOrders += 1;
            totalPages += rowTotal;

            const oiCell = row.orderInfoPages > 0
                ? `<span class="ok-count">${row.orderInfoPages}</span>${row.orderInfoMethod ? `<span class="method-tag">${row.orderInfoMethod}</span>` : ''}`
                : `<span class="zero-pill">0</span>`;

            let spCell = `<span class="zero-pill">0</span>`;
            if (row.specPages > 0) {
                const countStr = row.specRawPages && row.specRawPages > row.specPages
                    ? `<span class="ok-count">${row.specPages}</span><span class="method-tag dedup-tag">${row.specRawPages} → ${row.specPages} dedup</span>`
                    : `<span class="ok-count">${row.specPages}</span>${row.specMethod ? `<span class="method-tag">${row.specMethod}</span>` : ''}`;
                spCell = countStr;
            }

            const tr = document.createElement('tr');
            tr.dataset.orderId = oid;
            tr.innerHTML = `
                <td><strong>${oid}</strong></td>
                <td>${row.specKey ? `<code>${row.specKey}</code>` : '<span class="text-muted">—</span>'}</td>
                <td>${oiCell}</td>
                <td>${spCell}</td>
                <td><strong>${rowTotal}</strong></td>
                <td><button type="button" class="btn btn--ghost btn--sm btn-preview-order" data-oid="${oid}" ${rowTotal === 0 ? 'disabled' : ''}>👁 Preview</button></td>
            `;
            tbody.appendChild(tr);
        }

        $('stat-matched').textContent = `${matchedOrders} / ${orderIds.length} Orders Matched`;
        $('stat-pages').textContent = `${totalPages} Pages Ready`;
        $('stat-elapsed').textContent = `${((result.elapsedMs || 0) / 1000).toFixed(2)}s`;

        const warnBox = $('results-warnings');
        if (result.errors && result.errors.length) {
            warnBox.innerHTML = `<strong>Warnings:</strong><br>${result.errors.map((e) => `• ${e}`).join('<br>')}`;
            warnBox.classList.remove('hidden');
        } else {
            warnBox.classList.add('hidden');
        }

        $('btn-auto-export').disabled = totalPages === 0;
        $('preview-grid').innerHTML = '<div class="empty-state">Click <strong>Preview</strong> on any order row to inspect pages directly from RAM.</div>';
        $('preview-title').textContent = 'Instant Packet Preview';
        $('preview-subtitle').textContent = 'Zero-I/O rendering directly from memory buffers.';

        // Bind Preview buttons and auto-preview the first matched order
        tbody.querySelectorAll('.btn-preview-order').forEach((btn) => {
            btn.addEventListener('click', () => openOrderPreview(btn.dataset.oid));
        });

        const firstMatched = orderIds.find((oid) => {
            const r = summary[oid];
            return r && (r.orderInfoPages + r.specPages) > 0;
        });
        if (firstMatched) openOrderPreview(firstMatched);
    }

    function openOrderPreview(orderId) {
        if (!state.lastDetectResult) return;
        state.selectedPreviewOrder = orderId;

        document.querySelectorAll('#results-tbody tr').forEach((tr) => {
            tr.classList.toggle('active-row', tr.dataset.orderId === orderId);
        });

        const slots = (state.lastDetectResult.assembly && state.lastDetectResult.assembly[orderId]) || {};
        $('preview-title').textContent = `Packet Preview — ${orderId}`;
        $('preview-subtitle').textContent = 'Click any page card to open high-resolution Lightbox.';

        const grid = $('preview-grid');
        grid.innerHTML = '';

        const sections = [
            { key: 'order_info', label: 'Order Info' },
            { key: 'specifications', label: 'Spec' },
        ];

        let cardCount = 0;
        for (const sec of sections) {
            const items = slots[sec.key] || [];
            items.forEach((item, seqIdx) => {
                cardCount += 1;
                const cardId = `preview-${sec.key}-${seqIdx}`;
                const card = document.createElement('div');
                card.className = 'preview-card';
                card.id = cardId;
                card.innerHTML = `
                    <img src="" alt="${sec.label} p.${item.pageIndex}">
                    <div class="preview-card__footer">
                        <span>${sec.label}</span>
                        <span>p.${item.pageIndex}</span>
                    </div>
                `;
                card.addEventListener('click', () => openRamLightbox(orderId, sec.key, seqIdx, `${orderId} — ${sec.label} (p.${item.pageIndex})`));
                grid.appendChild(card);
            });
        }

        if (cardCount === 0) {
            grid.innerHTML = '<div class="empty-state">No matched pages for this order.</div>';
            return;
        }

        window.pywebview.api.fetch_auto_detect_preview(orderId, JSON.stringify(slots), 96);
    }

    window._onAutoDetectPreviewReady = function (orderId, cardsMap) {
        if (orderId !== state.selectedPreviewOrder) return;
        for (const [cardId, imgUrl] of Object.entries(cardsMap || {})) {
            const card = $(cardId);
            if (card) {
                const img = card.querySelector('img');
                if (img) img.src = imgUrl;
            }
        }
    };

    function runAutoExport() {
        const folders = getFolderInputs();
        const mode = document.querySelector('input[name="auto-export-mode"]:checked').value;
        const orderIds = state.entries.map((e) => e.orderId);

        $('auto-export-progress').classList.remove('hidden');
        $('auto-export-progress-fill').style.width = '10%';
        $('btn-auto-export').disabled = true;

        window.pywebview.api.export_from_auto_detect(
            JSON.stringify(orderIds),
            folders.output,
            mode
        );
    }

    // ── Manual 3-Panel Workspace ──────────────────────────────

    function startManualWorkspace() {
        const payload = validateBeforeRun();
        if (!payload) return;

        state.entries = payload.entries;
        state.wsFiles = {};
        state.wsThumbs = {};
        state.wsQueue = {};
        payload.entries.forEach((e) => {
            state.wsQueue[e.orderId] = [];
        });

        $('waiting-title').textContent = 'Fetching Source PDFs…';
        $('waiting-message').textContent = 'Scanning folders and reading PDF metadata…';
        $('waiting-progress-fill').style.width = '30%';
        $('waiting-modal').classList.remove('hidden');

        window.pywebview.api.pre_fetch_all_pdfs(
            JSON.stringify(payload.entries),
            JSON.stringify({ order_info: payload.folders.order_info, specifications: payload.folders.specifications }),
            JSON.stringify(payload.options)
        );
    }

    window._onPdfMetaReady = function (orderId, docType, meta) {
        const key = `${orderId}__${docType}`;
        if (!state.wsFiles[key]) state.wsFiles[key] = [];
        if (meta && meta.found) {
            state.wsFiles[key].push(meta);
        }
    };

    window._onPreFetchDone = function () {
        $('waiting-modal').classList.add('hidden');
        showScreen('workspace-screen');

        if (!state.wsSplitInit && typeof window.Split === 'function') {
            window.Split(['#ws-pane-orders', '#ws-pane-source', '#ws-pane-queue'], {
                sizes: [22, 50, 28],
                minSize: [180, 320, 220],
                gutterSize: 5,
            });
            state.wsSplitInit = true;
        }

        renderWsOrdersList();
        if (state.entries.length > 0) {
            selectWsOrder(state.entries[0].orderId);
        }
    };

    function renderWsOrdersList(filterText = '') {
        const list = $('ws-orders-list');
        list.innerHTML = '';
        const q = filterText.trim().toLowerCase();
        const filtered = state.entries.filter((e) => !q || e.orderId.toLowerCase().includes(q));
        $('ws-order-count').textContent = String(filtered.length);

        for (const e of filtered) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = `ws-order-item ${e.orderId === state.wsActiveOrder ? 'active' : ''}`;
            const qLen = (state.wsQueue[e.orderId] || []).length;
            btn.innerHTML = `<span>${e.orderId}</span><span class="count-badge">${qLen}</span>`;
            btn.addEventListener('click', () => selectWsOrder(e.orderId));
            list.appendChild(btn);
        }
    }

    function selectWsOrder(orderId) {
        state.wsActiveOrder = orderId;
        $('ws-active-order').textContent = orderId;
        renderWsOrdersList($('ws-order-search').value || '');
        renderWsThumbnails();
        renderWsQueue();
    }

    function renderWsThumbnails() {
        const container = $('ws-thumbnails-container');
        container.innerHTML = '';
        const oid = state.wsActiveOrder;
        const dtype = state.wsActiveDocType;
        const files = state.wsFiles[`${oid}__${dtype}`] || [];

        $('ws-file-summary').textContent = `${files.length} file(s) found in ${dtype === 'order_info' ? 'Order Info' : 'Specifications'}`;

        if (!files.length) {
            container.innerHTML = '<div class="empty-state">No matching PDF files found for this order in this folder.</div>';
            return;
        }

        files.forEach((f, fileIdx) => {
            const section = document.createElement('div');
            const title = document.createElement('div');
            title.className = 'ws-file-section-title';
            title.textContent = `${f.name} (${f.pageCount} pages)`;
            section.appendChild(title);

            const grid = document.createElement('div');
            grid.className = 'ws-thumb-grid';
            const thumbsMap = state.wsThumbs[f.fileId] || {};
            const maxRender = Math.min(f.pageCount, 30);

            for (let p = 1; p <= maxRender; p += 1) {
                const card = document.createElement('div');
                card.className = 'ws-thumb-card';
                card.dataset.fileId = f.fileId;
                card.dataset.page = String(p);
                const imgSrc = thumbsMap[p] || '';
                card.innerHTML = `
                    <img src="${imgSrc}" alt="Page ${p}">
                    <div class="ws-thumb-card__bar">
                        <span>Page ${p}</span>
                        <button type="button" class="ws-zoom-btn" title="Zoom">🔍</button>
                    </div>
                `;
                card.querySelector('.ws-zoom-btn').addEventListener('click', (ev) => {
                    ev.stopPropagation();
                    openFileLightbox(f.fileId, p, `${f.name} — Page ${p}`);
                });
                card.addEventListener('click', () => {
                    addPageToWsQueue(oid, { docType: dtype, fileId: f.fileId, fileName: f.name, pageIndex: p });
                });
                grid.appendChild(card);
            }

            section.appendChild(grid);
            container.appendChild(section);

            if (!thumbsMap[1]) {
                window.pywebview.api.fetch_page_range(oid, dtype, f.fileId, 1, maxRender, fileIdx, 76);
            }
        });
    }

    window._onPageRangeReady = function (orderId, docType, startPage, pagesMap, fileIdx) {
        const files = state.wsFiles[`${orderId}__${docType}`] || [];
        const fileObj = files[fileIdx];
        if (!fileObj) return;

        if (!state.wsThumbs[fileObj.fileId]) state.wsThumbs[fileObj.fileId] = {};
        Object.assign(state.wsThumbs[fileObj.fileId], pagesMap || {});

        if (orderId === state.wsActiveOrder && docType === state.wsActiveDocType) {
            document.querySelectorAll(`.ws-thumb-card[data-file-id="${CSS.escape(fileObj.fileId)}"]`).forEach((card) => {
                const p = card.dataset.page;
                if (pagesMap && pagesMap[p]) {
                    const img = card.querySelector('img');
                    if (img) img.src = pagesMap[p];
                }
            });
        }
    };

    function addPageToWsQueue(orderId, item) {
        if (!state.wsQueue[orderId]) state.wsQueue[orderId] = [];
        state.wsQueue[orderId].push(item);
        renderWsQueue();
        renderWsOrdersList($('ws-order-search').value || '');
    }

    function renderWsQueue() {
        const list = $('ws-queue-list');
        const oid = state.wsActiveOrder;
        const queue = state.wsQueue[oid] || [];
        $('ws-queue-count').textContent = String(queue.length);
        list.innerHTML = '';

        if (!queue.length) {
            list.innerHTML = '<div class="empty-state">Click page thumbnails to build the print queue for this order.</div>';
            return;
        }

        queue.forEach((item, idx) => {
            const row = document.createElement('div');
            row.className = 'ws-queue-item';
            const tag = item.docType === 'order_info' ? 'Order Info' : 'Spec';
            row.innerHTML = `
                <span><strong>${idx + 1}.</strong> [${tag}] ${item.fileName} — p.${item.pageIndex}</span>
                <button type="button" class="ws-queue-item__remove" title="Remove">&times;</button>
            `;
            row.querySelector('.ws-queue-item__remove').addEventListener('click', () => {
                state.wsQueue[oid].splice(idx, 1);
                renderWsQueue();
                renderWsOrdersList($('ws-order-search').value || '');
            });
            list.appendChild(row);
        });

        if (state.wsSortable) {
            state.wsSortable.destroy();
            state.wsSortable = null;
        }
        if (typeof window.Sortable === 'function') {
            state.wsSortable = new window.Sortable(list, {
                animation: 150,
                onEnd: (evt) => {
                    const arr = state.wsQueue[oid];
                    const [moved] = arr.splice(evt.oldIndex, 1);
                    arr.splice(evt.newIndex, 0, moved);
                    renderWsQueue();
                },
            });
        }
    }

    function runManualExport() {
        const folders = getFolderInputs();
        const mode = document.querySelector('input[name="ws-export-mode"]:checked').value;
        $('ws-export-progress').classList.remove('hidden');
        $('ws-export-progress-fill').style.width = '10%';
        $('btn-ws-export').disabled = true;

        window.pywebview.api.export_assembly(
            JSON.stringify(state.wsQueue),
            folders.output,
            mode
        );
    }

    // ── Shared Export Callbacks ───────────────────────────────

    window._onExportProgress = function (pct) {
        $('auto-export-progress-fill').style.width = `${pct}%`;
        $('ws-export-progress-fill').style.width = `${pct}%`;
    };

    window._onExportDone = function (res) {
        $('btn-auto-export').disabled = false;
        $('btn-ws-export').disabled = false;
        $('auto-export-progress').classList.add('hidden');
        $('ws-export-progress').classList.add('hidden');

        if (!res || !res.success) {
            showToast((res && res.error) || 'Export failed.', 'error');
            return;
        }
        showToast(
            `Exported ${res.file_count} PDF file(s) (${res.page_count} total pages).`,
            'success',
            'Open Output Folder',
            () => window.pywebview.api.open_folder(res.output_folder)
        );
    };

    // ── Lightbox ──────────────────────────────────────────────

    function applyLightboxTransform() {
        $('lightbox-img').style.transform = `scale(${state.lbScale}) rotate(${state.lbRotation}deg)`;
    }

    function showLightbox(url, caption) {
        state.lbScale = 1.0;
        state.lbRotation = 0;
        $('lightbox-caption').textContent = caption;
        $('lightbox-img').src = url;
        applyLightboxTransform();
        $('lightbox-modal').classList.remove('hidden');
    }

    async function openRamLightbox(orderId, docType, seqIdx, caption) {
        const res = await window.pywebview.api.get_ram_preview_hires(orderId, docType, seqIdx);
        if (res && res.success) {
            showLightbox(res.url, caption);
        } else {
            showToast((res && res.error) || 'Unable to load high-res preview.', 'error');
        }
    }

    async function openFileLightbox(fileId, pageIndex, caption) {
        const res = await window.pywebview.api.get_page_hires_by_path(fileId, pageIndex);
        if (res && res.success) {
            showLightbox(res.url, caption);
        } else {
            showToast((res && res.error) || 'Unable to load high-res preview.', 'error');
        }
    }

    // ── Event Binding & Bootstrap ─────────────────────────────

    function bindEvents() {
        $('tab-manual-input').addEventListener('click', () => setInputMode('manual'));
        $('tab-sheets-input').addEventListener('click', () => setInputMode('sheets'));
        $('manual-orders-textarea').addEventListener('input', updateManualOrderCount);
        $('preset-select').addEventListener('change', onPresetChanged);

        // Sample dropdown toggle
        $('btn-sample-menu').addEventListener('click', (ev) => {
            ev.stopPropagation();
            $('sample-dropdown').classList.toggle('open');
        });
        document.addEventListener('click', () => $('sample-dropdown').classList.remove('open'));
        $('btn-clear-scenario').addEventListener('click', () => $('scenario-banner').classList.add('hidden'));

        // Flag cross-dependency
        $('flag-sp-entire').addEventListener('change', syncEntireFileFlagState);

        // Browse folder helpers
        async function bindBrowse(btnId, inputId, driveCheckboxId) {
            $(btnId).addEventListener('click', async () => {
                const chosen = await window.pywebview.api.browse_folder_dialog();
                if (chosen) {
                    $(inputId).value = chosen;
                    if (driveCheckboxId) $(driveCheckboxId).checked = false;
                }
            });
        }
        bindBrowse('btn-browse-oi', 'input-oi-folder', 'flag-oi-drive');
        bindBrowse('btn-browse-sp', 'input-sp-folder', 'flag-sp-drive');
        bindBrowse('btn-browse-output', 'input-output-folder', null);

        // Main actions
        $('btn-run-auto').addEventListener('click', startAutoDetect);
        $('btn-open-manual').addEventListener('click', startManualWorkspace);
        $('btn-cancel-detect').addEventListener('click', () => window.pywebview.api.cancel_auto_detect());

        // Results screen actions
        $('btn-results-back').addEventListener('click', () => {
            window.pywebview.api.clear_auto_detect_ram_cache();
            showScreen('input-screen');
        });
        $('btn-auto-export').addEventListener('click', runAutoExport);

        // Manual workspace actions
        $('btn-workspace-back').addEventListener('click', () => showScreen('input-screen'));
        $('ws-order-search').addEventListener('input', (ev) => renderWsOrdersList(ev.target.value));
        $('ws-source-tabs').querySelectorAll('.source-tab').forEach((tab) => {
            tab.addEventListener('click', () => {
                $('ws-source-tabs').querySelectorAll('.source-tab').forEach((t) => t.classList.remove('active'));
                tab.classList.add('active');
                state.wsActiveDocType = tab.dataset.docType;
                renderWsThumbnails();
            });
        });
        $('btn-ws-add-all').addEventListener('click', () => {
            const oid = state.wsActiveOrder;
            const dtype = state.wsActiveDocType;
            const files = state.wsFiles[`${oid}__${dtype}`] || [];
            files.forEach((f) => {
                for (let p = 1; p <= f.pageCount; p += 1) {
                    addPageToWsQueue(oid, { docType: dtype, fileId: f.fileId, fileName: f.name, pageIndex: p });
                }
            });
        });
        $('btn-ws-clear-queue').addEventListener('click', () => {
            if (state.wsActiveOrder) {
                state.wsQueue[state.wsActiveOrder] = [];
                renderWsQueue();
                renderWsOrdersList($('ws-order-search').value || '');
            }
        });
        $('btn-ws-export').addEventListener('click', runManualExport);

        // Lightbox controls
        $('btn-lb-zoom-in').addEventListener('click', () => {
            state.lbScale = Math.min(3.0, state.lbScale + 0.25);
            applyLightboxTransform();
        });
        $('btn-lb-zoom-out').addEventListener('click', () => {
            state.lbScale = Math.max(0.5, state.lbScale - 0.25);
            applyLightboxTransform();
        });
        $('btn-lb-rotate').addEventListener('click', () => {
            state.lbRotation = (state.lbRotation + 90) % 360;
            applyLightboxTransform();
        });
        $('btn-lb-close').addEventListener('click', () => $('lightbox-modal').classList.add('hidden'));
        $('lightbox-modal').addEventListener('click', (ev) => {
            if (ev.target === $('lightbox-modal')) $('lightbox-modal').classList.add('hidden');
        });
    }

    async function bootstrap() {
        bindEvents();
        syncEntireFileFlagState();
        try {
            const data = await window.pywebview.api.get_initial_data();
            if (data && data.success) {
                $('pill-version').textContent = `v${data.version || '1.0.0'}`;
                state.googleConfigured = Boolean(data.googleConfigured);
                state.presets = data.presets || [];
                state.orderMap = data.orderMap || {};
                state.scenarios = data.scenarios || [];

                const gPill = $('pill-google-status');
                if (state.googleConfigured) {
                    gPill.textContent = 'Google Sheets Ready';
                    gPill.className = 'status-pill status-pill--ok';
                } else {
                    gPill.textContent = 'Offline Demo Mode';
                    gPill.className = 'status-pill status-pill--muted';
                }

                const oPill = $('pill-ocr-status');
                if (data.tesseractAvailable) {
                    oPill.textContent = 'OCR: Ready';
                    oPill.className = 'status-pill status-pill--ok';
                } else {
                    oPill.textContent = 'OCR: Not Installed';
                    oPill.className = 'status-pill status-pill--warn';
                }

                renderSampleMenu(state.scenarios);
                renderSheetsPresets();
            }
        } catch (err) {
            showToast(`Startup warning: ${err}`, 'error');
        } finally {
            const overlay = $('app-loading-overlay');
            if (overlay) overlay.classList.add('hidden');
        }
    }

    window.addEventListener('pywebviewready', bootstrap);
})();
