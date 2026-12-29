class FactCheckerApp {
    constructor() {
        this.apiUrl = window.location.protocol === 'file:' ? 'http://localhost:5001/api' : '/api';   // Use API routes for Vercel serverless functions
        this.initializeElements();
        this.bindEvents();
        this.initializeTheme();
        this.updateResultsHeader('Analysis Complete', false);
        this.populateFromUrlParams();
    }

    populateFromUrlParams() {
        try {
            const params = new URLSearchParams(window.location.search);
            const text = params.get('text');
            if (!text || !this.textInput) return;
            this.textInput.value = text.slice(0, 20000);
            this.textInput.dispatchEvent(new Event('input'));
            this.textInput.focus();
            window.history.replaceState({}, document.title, window.location.pathname);
        } catch (_) {}
    }

    initializeElements() {
        this.textInput = document.getElementById('textInput');
        this.factCheckBtn = document.getElementById('factCheckBtn');
        this.clearBtn = document.getElementById('clearBtn');
        this.loadingSection = document.getElementById('loadingSection');
        this.resultsSection = document.getElementById('resultsSection');
        this.resultsTitle = document.getElementById('resultsTitle');
        this.resultsContainer = document.getElementById('resultsContainer');
        this.themeToggle = document.getElementById('themeToggle');
        this.imageDrop = document.getElementById('imageDrop');
        this.imageInput = document.getElementById('imageInput');
        this.imagePreview = document.getElementById('imagePreview');
        this.copyReportBtn = document.getElementById('copyReportBtn');
        this.exportMenu = document.querySelector('.export-menu');
        this.exportMenuBtn = document.getElementById('exportMenuBtn');
        this.exportPopover = document.getElementById('exportPopover');
        this.downloadCardBtn = document.getElementById('downloadCardBtn');
        this.downloadReportBtn = document.getElementById('downloadReportBtn');
        this.ambientGradient = document.getElementById('ambientGradient');
        this.welcomeSection = document.getElementById('welcomeSection');
        this.mainScrollable = document.querySelector('.main-scrollable');
        this.bottomArea = document.querySelector('.bottom-area');
        this.brandLogo = document.getElementById('brandLogo');
        this.analyzeImageBtn = null;
        this.lastResult = null;
        this.currentAbortController = null;
        this.isChecking = false;
        this.checkCancelled = false;
    }

    bindEvents() {
        this.factCheckBtn.addEventListener('click', () => this.handleFactCheck());
        this.clearBtn.addEventListener('click', () => this.handleClear());
        if (this.themeToggle) {
            this.themeToggle.addEventListener('click', () => this.toggleTheme());
        }
        if (this.copyReportBtn) {
            this.copyReportBtn.addEventListener('click', () => this.copyReport());
        }
        if (this.exportMenuBtn && this.exportPopover) {
            this.exportMenuBtn.addEventListener('click', (e) => {
                const shouldOpen = this.exportPopover.hidden;
                const focusTarget = shouldOpen && e.detail === 0 ? 'first' : null;
                this.setExportPopoverOpen(shouldOpen, { focusTarget });
            });
            this.exportMenuBtn.addEventListener('keydown', (e) => {
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    e.preventDefault();
                    this.setExportPopoverOpen(true, { focusTarget: e.key === 'ArrowUp' ? 'last' : 'first' });
                }
            });
            document.addEventListener('click', (e) => {
                if (this.exportPopover.hidden || !this.exportMenu) return;
                if (!this.exportMenu.contains(e.target)) {
                    this.setExportPopoverOpen(false);
                }
            });
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape' && !this.exportPopover.hidden) {
                    const restoreFocus = Boolean(this.exportMenu && this.exportMenu.contains(document.activeElement));
                    this.setExportPopoverOpen(false, { restoreFocus });
                }
            });
            if (this.exportMenu) {
                this.exportMenu.addEventListener('focusout', (e) => {
                    if (this.exportPopover.hidden) return;
                    if (e.relatedTarget && !this.exportMenu.contains(e.relatedTarget)) {
                        this.setExportPopoverOpen(false);
                    }
                });
            }
        }
        if (this.downloadCardBtn) {
            this.downloadCardBtn.addEventListener('click', () => this.downloadShareCard());
        }
        if (this.downloadReportBtn) {
            this.downloadReportBtn.addEventListener('click', () => this.exportShareCard());
        }
        if (this.imageDrop) {
            this.imageDrop.addEventListener('click', () => this.imageInput.click());
            this.imageDrop.addEventListener('dragover', (e) => { e.preventDefault(); });
            this.imageDrop.addEventListener('drop', (e) => {
                e.preventDefault();
                const files = Array.from(e.dataTransfer.files || []).filter(f => f.type.startsWith('image/'));
                if (files.length) this.loadImages(files);
            });
        }
        if (this.imageInput) {
            this.imageInput.addEventListener('change', (e) => {
                const files = Array.from(e.target.files || []).filter(f => f.type.startsWith('image/'));
                if (files.length) this.loadImages(files);
            });
        }
        // single button handles both

        // Allow Enter to trigger fact check
        this.textInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                this.handleFactCheck();
            }
        });

        // Also allow Enter to send if focus is on the prompt container
        // when image is loaded and textarea is hidden
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey && this.imageDataUrl) {
                const active = document.activeElement;
                if (active && (active.classList.contains('remove') || active.id === 'clearBtn' || active.id === 'themeToggle')) {
                    return; // Let the focused button handle its own click
                }
                e.preventDefault();
                this.handleFactCheck();
            }
        });

        // Handle pasting images
        document.addEventListener('paste', (e) => {
            // Ignore if pasting into a specific input that might want text
            // But actually we want to catch it globally if it's an image.
            const clipboardData = e.clipboardData || (e.originalEvent && e.originalEvent.clipboardData);
            if (!clipboardData) return;
            const items = clipboardData.items;
            const files = [];
            for (let index in items) {
                const item = items[index];
                if (item.kind === 'file' && item.type.startsWith('image/')) {
                    files.push(item.getAsFile());
                }
            }
            if (files.length > 0) {
                e.preventDefault();
                this.loadImages(files);
            }
        });

        // Auto-resize textarea and manage scrollbar
        this.textInput.addEventListener('input', function() {
            this.style.height = 'auto';
            const maxHeight = window.innerWidth <= 600 ? 120 : 200;
            if (this.scrollHeight > maxHeight) {
                this.style.height = maxHeight + 'px';
                this.style.overflowY = 'auto';
            } else {
                this.style.height = this.scrollHeight + 'px';
                this.style.overflowY = 'hidden';
            }
        });

        // Responsive placeholder for different screen sizes
        const updatePlaceholder = () => {
            if (!this.textInput) return;
            if (window.innerWidth <= 480) {
                this.textInput.placeholder = 'Verify a claim...';
            } else if (window.innerWidth <= 768) {
                this.textInput.placeholder = 'Verify a claim or link...';
            } else {
                this.textInput.placeholder = 'Verify a claim, paste a link or drop an image...';
            }
        };
        updatePlaceholder();
        window.addEventListener('resize', updatePlaceholder);

        // Tap prompt container to focus input on mobile & desktop
        const promptContainer = document.querySelector('.prompt-container');
        if (promptContainer) {
            promptContainer.addEventListener('click', (e) => {
                if (e.target.closest('button') || e.target.closest('.dropzone') || e.target.closest('.image-preview')) return;
                if (this.textInput && document.activeElement !== this.textInput && this.textInput.style.display !== 'none') {
                    this.textInput.focus();
                }
            });
        }
    }

    async loadImages(files) {
        // Single image for now
        const file = files[0];

        // Check file size (limit to 5MB)
        if (file.size > 5 * 1024 * 1024) {
            alert('Image file is too large. Please use an image smaller than 5MB.');
            return;
        }

        const reader = new FileReader();
        reader.onload = () => {
            this.imageDataUrl = reader.result;
            this.renderImagePreview(this.imageDataUrl);
        };
        reader.readAsDataURL(file);
    }

    renderImagePreview(dataUrl) {
        if (!this.imagePreview) return;
        this.imagePreview.style.opacity = '';
        this.imagePreview.style.transition = '';
        this.imagePreview.classList.remove('hidden');
        if (this.textInput) {
            this.textInput.style.display = 'none';
        }
        this.imagePreview.innerHTML = `
            <div class="thumb">
                <img src="${this.escapeAttribute(dataUrl)}" alt="Uploaded image preview" />
                <button class="remove" type="button" aria-label="Remove image" title="Remove image">
                    <i class="fas fa-xmark" aria-hidden="true"></i>
                </button>
            </div>
        `;
        this.imagePreview.querySelector('.remove').addEventListener('click', () => {
            this.imageDataUrl = null;
            this.imagePreview.classList.add('hidden');
            this.imagePreview.innerHTML = '';
            if (this.textInput) {
                this.textInput.style.display = '';
            }
            this.updateFactCheckButtonState();
        });
        this.updateFactCheckButtonState();
    }

    initializeTheme() {
        const html = document.documentElement;
        const stored = localStorage.getItem('verity-theme');
        const current = html.getAttribute('data-theme') || stored || 'light';
        this.applyTheme(current);
        // Reveal icon after initial theme applied (avoid FOUC)
        const icon = document.querySelector('.icon-btn i');
        if (icon) icon.style.visibility = 'visible';

        // If no stored preference, follow system changes
        if (!stored && window.matchMedia) {
            const mm = window.matchMedia('(prefers-color-scheme: dark)');
            if (mm.addEventListener) {
                mm.addEventListener('change', (e) => {
                    if (!localStorage.getItem('verity-theme')) {
                        this.applyTheme(e.matches ? 'dark' : 'light');
                    }
                });
            } else if (mm.addListener) {
                // Safari
                mm.addListener((e) => {
                    if (!localStorage.getItem('verity-theme')) {
                        this.applyTheme(e.matches ? 'dark' : 'light');
                    }
                });
            }
        }
    }

    applyTheme(theme) {
        document.documentElement.setAttribute('data-theme', theme);
        this.updateThemeIcon(theme);
        if (this.brandLogo) {
            this.brandLogo.src = theme === 'dark' ? 'assets/AD_logo.png' : 'assets/AD_logo_black.png';
            this.brandLogo.onerror = () => {
                this.brandLogo.onerror = null;
                this.brandLogo.src = theme === 'dark' ? 'assets/logo.png' : 'assets/logo_black.png';
            };
        }
        if (typeof mysticalEngine !== 'undefined' && typeof mysticalEngine.setTheme === 'function') {
            mysticalEngine.setTheme(theme);
        }
    }

    toggleTheme() {
        const current = document.documentElement.getAttribute('data-theme') || 'light';
        const next = current === 'dark' ? 'light' : 'dark';
        this.applyTheme(next);
        try { localStorage.setItem('verity-theme', next); } catch (_) {}
    }

    updateThemeIcon(theme) {
        if (!this.themeToggle) return;
        const icon = this.themeToggle.querySelector('i');
        if (!icon) return;
        icon.className = `fas ${theme === 'dark' ? 'fa-sun' : 'fa-moon'}`;
        this.themeToggle.setAttribute('aria-label', `Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`);
        this.themeToggle.title = `Switch to ${theme === 'dark' ? 'light' : 'dark'} mode`;
    }

     updateFactCheckButtonState() {
        if (!this.factCheckBtn) return;
        const hasImage = Boolean(this.imageDataUrl);
        const icon = this.factCheckBtn.querySelector('i');
        const label = this.factCheckBtn.querySelector('.btn-label');
        if (icon) icon.className = `fas fa-arrow-up`;
        if (label) label.textContent = hasImage ? 'Analyze Image' : 'Fact Check Now';
    }

    async handleFactCheck() {
        if (this.isChecking) {
            this.cancelFactCheck();
            return;
        }

        const text = this.textInput.value.trim();
        const hasImage = Boolean(this.imageDataUrl);

        if (!text && !hasImage) {
            alert('Please enter text/URL or upload an image.');
            return;
        }

        if (typeof mysticalEngine === 'undefined' || mysticalEngine.reducedMotion.matches) {
            this.executeFactCheck(text, hasImage);
        } else if (hasImage) {
            const imgElement = this.imagePreview.querySelector('img');
            mysticalEngine.shatterImage(imgElement, () => this.executeFactCheck(text, hasImage));
        } else {
            mysticalEngine.shatterText(this.textInput, () => this.executeFactCheck(text, hasImage));
        }
    }

    async executeFactCheck(text, hasImage) {
        const controller = new AbortController();
        this.currentAbortController = controller;
        this.checkCancelled = false;
        this.showLoading();
        let reveal = false;
        try {
            let response;
            if (hasImage) {
                const payload = { image_data_url: this.imageDataUrl };
                const url = `${this.apiUrl}/fact-check-image`;

                response = await this.fetchWithTransientRetry(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                    signal: controller.signal
                });
            } else {
                const payload = { ...this.buildPayload(text), fast: true };
                response = await this.fetchWithTransientRetry(`${this.apiUrl}/fact-check`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                    signal: controller.signal
                });
            }

            if (!response.ok) {
                const errorText = await response.text();
                console.error('HTTP Error:', response.status, errorText);
                throw new Error(`HTTP ${response.status}: ${errorText}`);
            }

            const data = await response.json();
            this.displayResults(data);
            reveal = Boolean(data.fact_check_results?.length);

            if (data && data.explanations_pending && !this.checkCancelled) {
                this.fetchExplanationsProgressive(data, controller.signal);
            }
        } catch (error) {
            if (error.name === 'AbortError' || this.checkCancelled) {
                return;
            }
            console.error('Fact-check error:', error);
            this.showError(`Failed to fact-check: ${error.message}`);
        } finally {
            this.hideLoading(this.checkCancelled, reveal);
        }
    }

    async fetchExplanationsProgressive(data, signal) {
        const resultItems = Array.isArray(data.fact_check_results) ? data.fact_check_results : [];
        const pending = resultItems
            .filter(item => item && item.claim && item.result && item.result.explanation_pending)
            .map(item => ({
                claim: item.claim,
                verdict: item.result.verdict || 'INSUFFICIENT EVIDENCE',
                sensitivity: item.result.sensitivity || 'medium',
                is_time_sensitive: Boolean(item.result.is_time_sensitive),
                is_local: Boolean(item.result.is_local),
                policy_note: item.result.policy_note || '',
                evidence: Array.isArray(item.result.evidence) ? item.result.evidence.slice(0, 6) : [],
            }));
        if (!pending.length) return;

        try {
            const resp = await fetch(`${this.apiUrl}/fact-check/explain`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ claims: pending }),
                signal,
            });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const payload = await resp.json();
            if (this.checkCancelled || this.lastResult !== data) return;

            const updates = Array.isArray(payload.explanations) ? payload.explanations : [];
            const updateMap = new Map(
                updates
                    .filter(u => u && u.claim && u.explanation)
                    .map(u => [this.normalizeClaimKey(u.claim), u.explanation])
            );

            resultItems.forEach((item) => {
                if (!item || !item.result) return;
                const key = this.normalizeClaimKey(item.claim || '');
                const freshText = updateMap.get(key);
                if (freshText) {
                    item.result.explanation = freshText;
                } else if (item.result.explanation_pending) {
                    item.result.explanation = this.buildFallbackExplanation(item);
                }
                item.result.explanation_pending = false;
            });
            data.explanations_pending = false;

            const fallbackMap = new Map(
                resultItems
                    .filter(item => item && item.claim && item.result)
                    .map(item => [this.normalizeClaimKey(item.claim), item.result.explanation || ''])
            );
            const cards = this.resultsContainer.querySelectorAll('.claim-result[data-claim-key]');
            cards.forEach((card) => {
                const key = card.getAttribute('data-claim-key') || '';
                const expNode = card.querySelector('.explanation-text');
                if (!expNode) return;
                const nextText = updateMap.get(key) || (expNode.classList.contains('explanation-pending') ? fallbackMap.get(key) : '');
                if (nextText) {
                    expNode.textContent = nextText;
                }
                expNode.classList.remove('explanation-pending');
            });
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            if (this.lastResult !== data) return;
            const fallbackMap = new Map();
            resultItems.forEach((item) => {
                if (!item || !item.result) return;
                if (item.result.explanation_pending) {
                    const fallback = this.buildFallbackExplanation(item);
                    item.result.explanation = fallback;
                    item.result.explanation_pending = false;
                    fallbackMap.set(this.normalizeClaimKey(item.claim || ''), fallback);
                }
            });
            data.explanations_pending = false;
            this.resultsContainer.querySelectorAll('.claim-result[data-claim-key]').forEach((card) => {
                const expNode = card.querySelector('.explanation-text.explanation-pending');
                if (!expNode) return;
                const key = card.getAttribute('data-claim-key') || '';
                const fallback = fallbackMap.get(key);
                if (fallback) {
                    expNode.textContent = fallback;
                }
                expNode.classList.remove('explanation-pending');
            });
        }
    }

    buildFallbackExplanation(item) {
        const result = item && item.result ? item.result : {};
        if (result.policy_note) return String(result.policy_note);
        const evidence = Array.isArray(result.evidence) ? result.evidence : [];
        const hosts = [...new Set(
            evidence
                .map((entry, idx) => (entry && (entry.host || (entry.url ? this.humanizeSource(entry.url, idx + 1) : ''))) || '')
                .filter(Boolean)
        )].slice(0, 3);
        if (hosts.length) {
            return `Checked ${hosts.join(', ')}. Detailed summary is unavailable right now — review the cited sources below.`;
        }
        const verdict = String(result.verdict || '').toUpperCase();
        if (verdict.includes('INSUFFICIENT') || verdict.includes('UNVERIFIABLE')) {
            return 'Not enough credible reporting found to verify this claim yet.';
        }
        return 'Detailed summary is unavailable right now — review the cited sources below.';
    }

    async fetchWithTransientRetry(url, options, retries = 1) {
        let lastError;
        for (let attempt = 0; attempt <= retries; attempt++) {
            try {
                return await fetch(url, options);
            } catch (err) {
                lastError = err;
                const msg = String((err && err.message) || '').toLowerCase();
                const isTransient = msg.includes('load failed') || msg.includes('failed to fetch') || msg.includes('network error');
                if ((err && err.name === 'AbortError') || !isTransient || attempt === retries) {
                    throw err;
                }
                await new Promise(resolve => setTimeout(resolve, 250));
            }
        }
        throw lastError;
    }

    normalizeClaimKey(text) {
        return String(text || '').replace(/^\[image\]\s*/i, '').trim().toLowerCase().replace(/\s+/g, ' ');
    }

    cancelFactCheck() {
        if (!this.isChecking) return;
        this.checkCancelled = true;
        if (this.currentAbortController) {
            this.currentAbortController.abort();
        }
    }

    buildPayload(input) {
        const trimmed = input.trim();
        if (!trimmed) return { text: '' };

        const hasScheme = /^https?:\/\//i.test(trimmed);
        const noSpaces = !/\s/.test(trimmed);
        const looksLikeDomain = /^[\w.-]+\.[a-z]{2,}(?::\d+)?(?:[\/?#].*)?$/i.test(trimmed);

        if (hasScheme || (noSpaces && looksLikeDomain)) {
            const url = hasScheme ? trimmed : `https://${trimmed}`;
            return { url };
        }

        return { text: trimmed };
    }

    handleClear() {
        this.lastResult = null;
        this.resultsContainer.replaceChildren();
        this.textInput.value = '';
        this.textInput.style.height = 'auto';
        this.textInput.style.color = ''; // Restore text color after magical transition
        this.hideResults();
        if (this.welcomeSection) this.welcomeSection.classList.remove('hidden');
        // Exit results-mode: restore footer
        if (this.bottomArea) this.bottomArea.classList.remove('results-mode');
        // Restore clear button to icon-only
        this.clearBtn.innerHTML = '<i class="fas fa-eraser"></i>';

        // Remove image
        this.imageDataUrl = null;
        if (this.imagePreview) {
            this.imagePreview.classList.add('hidden');
            this.imagePreview.innerHTML = '';
        }
        if (this.textInput) {
            this.textInput.style.display = '';
        }
        this.updateFactCheckButtonState();
        this.updateResultsHeader();

        if (typeof mysticalEngine !== 'undefined') {
            mysticalEngine.resetInput();
        }
        this.textInput.focus();
    }

    showLoading() {
        this.isChecking = true;
        if (this.welcomeSection) this.welcomeSection.classList.add('hidden');
        this.loadingSection.classList.remove('hidden');
        this.resultsSection.classList.add('hidden');
        if (this.bottomArea) {
            this.bottomArea.classList.remove('results-mode');
            this.bottomArea.classList.add('checking-mode');
        }
        this.factCheckBtn.disabled = false;
        this.factCheckBtn.title = 'Cancel check';
        this.factCheckBtn.setAttribute('aria-label', 'Cancel check');
        this.factCheckBtn.innerHTML = '<i class="fas fa-stop"></i><span class="btn-label hidden-label">Cancel</span>';
        // Start cloud morph animation
        if (typeof mysticalEngine !== 'undefined') {
            mysticalEngine.startCloudLoading();
        }
    }

    hideLoading(cancelled, reveal) {
        this.isChecking = false;
        this.currentAbortController = null;
        if (this.bottomArea) this.bottomArea.classList.remove('checking-mode');
        this.factCheckBtn.disabled = false;
        this.factCheckBtn.title = 'Fact Check Now';
        this.factCheckBtn.setAttribute('aria-label', 'Fact Check Now');
        this.updateFactCheckButtonState();
        this.loadingSection.classList.add('hidden');
        if (cancelled && this.resultsSection.classList.contains('hidden') && this.welcomeSection) {
            this.welcomeSection.classList.remove('hidden');
        }

        // Measure the final scroll viewport only after the loading layout is gone.
        if (typeof mysticalEngine !== 'undefined') {
            mysticalEngine.disperseCloud(reveal && !cancelled ? this.mainScrollable : null);
        }
    }

    hideResults() {
        this.resultsSection.classList.add('hidden');
    }

    displayResults(data) {

        this.resultsContainer.innerHTML = '';
        this.lastResult = data;
        const resultItems = Array.isArray(data.fact_check_results) ? data.fact_check_results : [];
        const blockingMessage = data.analysis_error || data.image_analysis_error;
        const hasBlockingError = Boolean(blockingMessage && !resultItems.length);
        this.updateResultsHeader(hasBlockingError ? 'Check blocked' : 'Analysis Complete', resultItems.length > 0);

        const missingImages = data.images_detected === 0 && data.image_detection_info?.image_detected;
        const imageNotice = data.image_analysis_error || data.image_detection_message ||
            data.image_analysis_skipped_reason || (missingImages && 'Images in the post were inaccessible.');
        if (imageNotice && !hasBlockingError) {
            const note = document.createElement('p');
            note.className = 'image-notice';
            note.textContent = data.image_analysis_error
                ? `Image analysis failed. ${this.getFriendlyErrorMessage(imageNotice)}`
                : imageNotice;
            this.resultsContainer.appendChild(note);
        }

        if (hasBlockingError) {
            const msgDiv = document.createElement('div');
            msgDiv.className = 'analysis-error-card';
            msgDiv.setAttribute('role', 'alert');
            const friendlyMsg = this.getFriendlyErrorMessage(blockingMessage);
            msgDiv.innerHTML = `<strong><i class="fas fa-triangle-exclamation"></i> We couldn’t complete this check</strong><p>${this.escapeHtml(friendlyMsg)}</p><p>Please try again in a moment. If the problem continues, contact the site owner.</p>`;
            this.resultsContainer.appendChild(msgDiv);
        }

        if (resultItems.length) {
            const claims = resultItems.flatMap(item => this.extractSubClaims(item) || [item]);
            this.renderClaims(claims);
        }
        const ignored = data.claim_breakdown?.ignored_claims;
        const reasons = Array.isArray(ignored) ? ignored.map(item => item?.reason).filter(Boolean).join(' ') : '';
        if (!hasBlockingError && (reasons || !resultItems.length)) {
            const note = document.createElement('p');
            note.className = reasons ? 'ignored-note' : 'empty-result';
            note.textContent = reasons || 'No factual claims found to verify.';
            this.resultsContainer.appendChild(note);
        }

        if (data.source_url && this.isSafeHttpUrl(data.source_url)) {
            const source = document.createElement('details');
            source.className = 'original-source';
            source.open = !resultItems.length;
            const title = data.source_title || new URL(data.source_url).hostname;
            source.innerHTML = `
                <summary>Submitted page · ${this.escapeHtml(title)}</summary>
                <a href="${this.escapeAttribute(data.source_url)}" target="_blank" rel="noopener">${this.escapeHtml(data.source_url)}</a>
            `;
            if (typeof data.images_detected === 'number') {
                const count = document.createElement('p');
                count.textContent = `Images detected: ${data.images_detected}`;
                source.appendChild(count);
            }
            const selected = data.selected_image_url || data.debug_image_urls?.[0];
            if (selected && this.isSafeHttpUrl(selected)) {
                const thumb = document.createElement('a');
                thumb.href = selected;
                thumb.target = '_blank';
                thumb.rel = 'noopener';
                thumb.innerHTML = `<img src="${this.escapeAttribute(selected)}" loading="lazy" alt="Image from submitted page"> Open image`;
                source.appendChild(thumb);
            }
            this.resultsContainer.appendChild(source);
        }

        this.resultsSection.classList.remove('hidden');

        // Keep the report actions and New Check together below the scrollable area.
        if (this.bottomArea) this.bottomArea.classList.add('results-mode');
        this.clearBtn.innerHTML = '<i class="fas fa-plus" aria-hidden="true"></i><span class="clear-label">New Check</span>';
        this.mainScrollable.scrollTo({ top: 0, behavior: 'instant' });
    }

    setExportPopoverOpen(isOpen, { focusTarget = null, restoreFocus = false } = {}) {
        if (!this.exportPopover || !this.exportMenuBtn) return;
        const shouldOpen = Boolean(isOpen) && !this.exportMenuBtn.disabled;
        this.exportPopover.hidden = !shouldOpen;
        this.exportMenuBtn.setAttribute('aria-expanded', String(shouldOpen));
        if (shouldOpen && focusTarget) {
            const controls = [this.downloadCardBtn, this.downloadReportBtn].filter(el => el && !el.disabled);
            const target = focusTarget === 'last' ? controls[controls.length - 1] : controls[0];
            if (target) target.focus({ preventScroll: true });
        } else if (!shouldOpen && restoreFocus && !this.exportMenuBtn.disabled) {
            this.exportMenuBtn.focus({ preventScroll: true });
        }
    }

    updateResultsHeader(title = 'Analysis Complete', canExport = false) {
        if (this.resultsTitle) {
            this.resultsTitle.textContent = title;
            this.resultsTitle.classList.toggle('sr-only', canExport);
        }
        const reportFooter = document.querySelector('.report-footer');
        if (reportFooter) {
            reportFooter.hidden = !canExport;
        }
        this.setExportPopoverOpen(false);
        [this.copyReportBtn, this.exportMenuBtn, this.downloadCardBtn, this.downloadReportBtn].forEach((button) => {
            if (!button) return;
            button.disabled = !canExport;
            button.setAttribute('aria-disabled', String(!canExport));
        });
    }

    extractSubClaims(result) {
        if (!result || !result.result || !result.result.explanation) return null;

        let exp = result.result.explanation;
        if (typeof exp !== 'string') return null;

        try {
            let jsonStr = exp;

            if (jsonStr.includes('```')) {
                const match = jsonStr.match(/```(?:json)?\s*([\s\S]*?)\s*```/i);
                if (match && match[1]) {
                    jsonStr = match[1];
                }
            }

            if (jsonStr.trim().startsWith('json ')) {
                jsonStr = jsonStr.trim().substring(5);
            }

            const processParsedJson = (parsed) => {
                let claimsArray = null;
                if (Array.isArray(parsed)) {
                    claimsArray = parsed;
                } else if (parsed.claims && Array.isArray(parsed.claims)) {
                    claimsArray = parsed.claims;
                } else if (parsed.fact_check_results && Array.isArray(parsed.fact_check_results)) {
                    claimsArray = parsed.fact_check_results;
                }

                if (claimsArray && claimsArray.length > 0 && claimsArray[0].claim) {
                    return claimsArray.map(c => {
                        return {
                            claim: c.claim,
                            result: {
                                verdict: c.verdict || (c.result && c.result.verdict) || 'UNKNOWN',
                                explanation: c.explanation || (c.result && c.result.explanation) || '',
                                confidence: c.confidence ?? c.result?.confidence ?? result.result.confidence,
                                sources: c.sources || (c.result && c.result.sources) || result.result.sources || []
                            }
                        };
                    });
                }
                return null;
            };

            try {
                return processParsedJson(JSON.parse(jsonStr));
            } catch (e) {
                let firstBrace = jsonStr.indexOf('{');
                let firstBracket = jsonStr.indexOf('[');
                let startIdx = -1;

                if (firstBrace !== -1 && firstBracket !== -1) startIdx = Math.min(firstBrace, firstBracket);
                else if (firstBrace !== -1) startIdx = firstBrace;
                else if (firstBracket !== -1) startIdx = firstBracket;

                if (startIdx !== -1) {
                    // Shrink from the right to find a valid JSON block
                    for (let endIdx = jsonStr.length - 1; endIdx >= startIdx; endIdx--) {
                        if (jsonStr[endIdx] === '}' || jsonStr[endIdx] === ']') {
                            let cleanJson = jsonStr.substring(startIdx, endIdx + 1);

                            try {
                                let result = processParsedJson(JSON.parse(cleanJson));
                                if (result) return result;
                            } catch (innerE) {
                                try {
                                    let fixedJson = cleanJson.replace(/\n/g, '\\n').replace(/\r/g, '\\r');
                                    let result = processParsedJson(JSON.parse(fixedJson));
                                    if (result) return result;
                                } catch (e3) {
                                    try {
                                        let fixedJson = cleanJson.replace(/,\s*([}\]])/g, '$1');
                                        let result = processParsedJson(JSON.parse(fixedJson));
                                        if (result) return result;
                                    } catch (e4) {
                                        // Continue trying shorter substrings
                                    }
                                }
                            }
                        }
                    }
                }
            }
        } catch (e) {
            console.error("Error extracting sub-claims", e);
        }
        return null;
    }

    claimTabLabel(item) {
        const text = String(item?.claim || '').trim().replace(/^\[image\]\s*/i, '').replace(/^(the|a|an)\s+/i, '');
        const words = text.split(/\s+/).map(word => word.replace(/[.,;:!?]+$/, ''));
        const pairs = words.slice(1).map((word, i) => words[i] + ' ' + word);
        // Prefer a compact name or a phrase repeated in an evidence title.
        const evidence = item?.result?.evidence;
        const titles = Array.isArray(evidence) ? evidence.map(s => s?.title || '').join('\n').toLowerCase() : '';
        const topic = pairs.find(pair => pair.length <= 16 && /^\p{Lu}\S* \p{Lu}/u.test(pair))
            || pairs.find(pair => pair.length <= 16 && titles.includes(pair.toLowerCase()));
        const lead = words[0].replace(/[’']s$/i, '');
        const label = topic || (pairs[0]?.length <= 18 && !/^(is|are|was|were|has|have|will|can)$/i.test(words[1]) ? pairs[0] : lead);
        return label.charAt(0).toUpperCase() + label.slice(1);
    }

    renderClaims(claims) {
        const ring = document.getElementById('verdictRing');
        if (!ring.childElementCount) {
            ring.innerHTML = `
                <defs><path id="ringLoop" d="${verdictLoop()}"/></defs>
                ${Array.from({ length: 17 }, (_, i) => `<use href="#ringLoop" transform="rotate(${i * 1.02})" stroke-width=".67" opacity=".76"/>`).join('')}
                <circle r="47" stroke-width=".8"/><circle r="44" stroke-width=".45"/>
            `;
        }

        // Keep all panels mounted so pending explanations can update inactive tabs.
        const panels = claims.map(item => this.createClaimElement(item));
        if (claims.length === 1) {
            this.resultsContainer.appendChild(panels[0]);
            return;
        }

        const list = document.createElement('div');
        list.className = 'claim-tabs';
        list.setAttribute('role', 'tablist');
        list.setAttribute('aria-label', 'Checked claims');
        const names = claims.map(item => this.claimTabLabel(item));
        const tabs = panels.map((panel, i) => {
            const tab = document.createElement('button');
            tab.type = 'button';
            tab.className = panel.dataset.tone || 'uncertain';
            tab.id = `claim-tab-${i}`;
            panel.id = `claim-panel-${i}`;
            tab.setAttribute('role', 'tab');
            tab.setAttribute('aria-controls', panel.id);
            panel.setAttribute('role', 'tabpanel');
            panel.setAttribute('aria-labelledby', tab.id);
            panel.tabIndex = 0;
            const status = panel.querySelector('.verdict-label')?.textContent || 'Could not verify';
            const name = names[i];
            const duplicate = names.some((n, j) => j !== i && n.slice(0, 15) === name.slice(0, 15));
            const label = !name ? `Claim ${i + 1}` : duplicate ? `${i + 1}. ${name}` : name;
            tab.title = `${status} · ${claims[i]?.claim || label}`;
            tab.setAttribute('aria-label', `${label}, ${status}`);
            const mark = tab.className;
            tab.innerHTML = `
                <svg viewBox="-36 -36 72 72" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="7" stroke-linecap="round" stroke-linejoin="round">
                    <circle r="29"/>
                    <use href="#mark-${mark}" transform="scale(${mark === 'partly' ? 1.55 : 0.8})"/>
                </svg>
                <span>${this.escapeHtml(label)}</span>
            `;
            tab.addEventListener('click', () => select(i));
            list.appendChild(tab);
            return tab;
        });
        function select(index) {
            tabs.forEach((tab, i) => {
                tab.setAttribute('aria-selected', String(i === index));
                tab.tabIndex = i === index ? 0 : -1;
                panels[i].hidden = i !== index;
            });
            if (list.scrollWidth > list.clientWidth) {
                const tab = tabs[index];
                list.scrollLeft = tab.offsetLeft - (list.clientWidth - tab.offsetWidth) / 2;
            }
        }
        list.addEventListener('keydown', event => {
            const index = tabs.indexOf(event.target);
            const next = {
                ArrowLeft: (index + tabs.length - 1) % tabs.length,
                ArrowRight: (index + 1) % tabs.length,
                Home: 0,
                End: tabs.length - 1,
            }[event.key];
            if (next === undefined) return;
            event.preventDefault();
            select(next);
            tabs[next].focus();
        });
        select(0);
        this.resultsContainer.append(list, ...panels);
    }

    createClaimElement(result) {
        const div = document.createElement('article');
        if (!result?.result) {
            div.className = 'analysis-error-card';
            div.textContent = 'This claim could not be checked.';
            return div;
        }

        const statusLabel = result.result.status_label || this.getStatusLabel(result.result.verdict);
        const tone = verdictTone(statusLabel);
        div.className = 'claim-result';
        div.dataset.tone = tone;
        div.dataset.claimKey = this.normalizeClaimKey(result.claim || '');

        // Format the explanation nicely instead of showing raw JSON
        let explanation = result.result.explanation || 'No explanation provided';
        let extractedSources = result.result.sources || [];
        const isPendingExplanation = Boolean(result.result.explanation_pending);

        const context = [
            result.result.sensitivity === 'high' && 'High sensitivity',
            result.result.is_time_sensitive && 'Time-sensitive',
            result.result.is_local && 'Local / regional',
        ].filter(Boolean).join(' · ');

        if (typeof explanation === 'string') {
            let trimmedExp = explanation.trim();
            if (trimmedExp.startsWith('{') || trimmedExp.startsWith('[')) {
                try {
                    let jsonStr = trimmedExp;
                    if (jsonStr.startsWith('json ')) {
                        jsonStr = jsonStr.substring(5);
                    }

                    let parsed = null;
                    try {
                        parsed = JSON.parse(jsonStr);
                    } catch (e) {
                        // Try to find valid JSON block by shrinking from the end
                        let startIdx = 0;
                        for (let endIdx = jsonStr.length - 1; endIdx >= startIdx; endIdx--) {
                            if (jsonStr[endIdx] === '}' || jsonStr[endIdx] === ']') {
                                try {
                                    parsed = JSON.parse(jsonStr.substring(startIdx, endIdx + 1));
                                    break; // Successfully parsed
                                } catch(e2) {}
                            }
                        }
                    }

                    if (parsed) {
                        if (parsed.explanation) {
                            explanation = parsed.explanation;
                        } else if (parsed.verdict) {
                            explanation = `Verdict: ${parsed.verdict}`;
                            if (parsed.confidence) {
                                explanation += ` (Confidence: ${parsed.confidence}%)`;
                            }
                        }

                        if (parsed.sources && Array.isArray(parsed.sources) && parsed.sources.length > 0) {
                            extractedSources = parsed.sources;
                        }
                    } else {
                        throw new Error("Could not parse JSON");
                    }
                } catch (e) {
                    // Do not aggressively strip brackets and braces if JSON parse fails.
                    // Instead, keep the raw explanation as is, but remove any wrapping markdown.
                    explanation = explanation
                        .replace(/^```(?:json)?\s*/i, '')
                        .replace(/\s*```$/i, '')
                        .trim();
                }
            }
        }

        const claim = String(result.claim || 'Unknown claim');
        const imageClaim = /^\[image\]\s*/i;
        const { confidence, evidence, evidence_profile: profile } = result.result;
        const rating = evidenceRating(profile?.quality);
        const score = confidence != null && String(confidence).trim() !== '' && Number.isFinite(Number(confidence))
            ? `<p class="confidence">${Number(confidence)}% confidence</p>` : '';
        div.innerHTML = `
            <section class="claim-statement">
                <span>${imageClaim.test(claim) ? 'Image claim' : 'The claim'}</span>
                <h3>${this.escapeHtml(claim.replace(imageClaim, ''))}</h3>
            </section>
            <section class="claim-finding ${tone}" aria-label="Verdict">
                <svg viewBox="-104 -104 208 208" class="verdict-seal" fill="none" stroke="currentColor" aria-hidden="true">
                    <use href="#verdictRing"/>
                    <use href="#mark-${tone}" stroke-linecap="round" stroke-linejoin="round" stroke-width="6"/>
                </svg>
                <h3 class="verdict-label">${this.escapeHtml(statusLabel)}</h3>
                ${score}
            </section>
            <section class="claim-report">
                <div>
                    <h3>What we found</h3>
                    <p aria-live="polite" class="explanation-text${isPendingExplanation ? ' progressive-explanation explanation-pending' : ''}">${this.escapeHtml(explanation)}</p>
                    ${context ? `<p class="claim-context">${context}</p>` : ''}
                </div>
                <div class="claim-sources">
                    <div class="source-heading"><h3>Sources</h3><span>${rating}</span></div>
                    <div class="source-list">${this.renderEvidence(evidence, extractedSources)}</div>
                </div>
            </section>
        `;

        const list = div.querySelector('.source-list');
        const count = list.querySelectorAll('details').length;
        if (count) {
            const toggle = document.createElement('button');
            toggle.className = 'source-toggle';
            toggle.type = 'button';
            toggle.setAttribute('aria-expanded', 'false');
            toggle.innerHTML = `
                ${count} ${count === 1 ? 'source' : 'sources'}
                <span>${rating}</span>
                <i class="fas fa-chevron-down" aria-hidden="true"></i>
            `;
            toggle.addEventListener('click', () => {
                toggle.setAttribute('aria-expanded', String(toggle.getAttribute('aria-expanded') !== 'true'));
            });
            list.before(toggle);
        }
        return div;
    }

    getStatusLabel(verdict) {
        const value = String(verdict || '').toLowerCase();
        if (value.includes('unverifiable')) return 'Unverifiable';
        if (value.includes('insufficient') || value.includes('unknown')) return 'Needs more evidence';
        if (value.includes('partial') || (value.includes('true') && value.includes('false'))) return 'Partly true';
        if (value.includes('false')) return 'Misleading';
        if (value.includes('true')) return 'Verified';
        return 'Needs more evidence';
    }

    escapeHtml(str) {
        if (str == null) return '';
        return String(str)
            .replaceAll('&', '&amp;')
            .replaceAll('<', '&lt;')
            .replaceAll('>', '&gt;')
            .replaceAll('"', '&quot;')
            .replaceAll("'", '&#039;');
    }

    renderEvidence(evidence, sources) {
        let items = Array.isArray(evidence) ? evidence.filter(item => this.isSafeHttpUrl(item?.url)) : [];
        if (!items.length && Array.isArray(sources)) {
            items = sources.filter(url => this.isSafeHttpUrl(url)).map(url => ({ url }));
        }
        if (!items.length) return '<p class="empty-result">No matching sources found.</p>';

        return items.slice(0, 6).map(item => {
            const host = item.host || new URL(item.url).hostname.replace(/^www\./, '');
            const meta = [item.tier, item.published_at].filter(Boolean).join(' · ');
            return `
                <details>
                    <summary>${this.escapeHtml(host)}<i class="fas fa-chevron-down" aria-hidden="true"></i></summary>
                    ${meta ? `<small>${this.escapeHtml(meta)}</small>` : ''}
                    <a href="${this.escapeAttribute(item.url)}" target="_blank" rel="noopener">${this.escapeHtml(item.title || item.url)} ↗</a>
                    ${item.snippet ? `<p>${this.escapeHtml(item.snippet)}</p>` : ''}
                    ${item.notes ? `<p>${this.escapeHtml(item.notes)}</p>` : ''}
                </details>
            `;
        }).join('');
    }

    buildReportText() {
        const data = this.lastResult;
        if (!data) return '';
        const lines = [];
        lines.push('Verity fact-check report');
        lines.push(`Generated: ${new Date((data.timestamp || Date.now() / 1000) * 1000).toLocaleString()}`);
        if (data.source_url) lines.push(`Source: ${data.source_url}`);
        if (data.source_title) lines.push(`Title: ${data.source_title}`);
        lines.push('');

        const results = Array.isArray(data.fact_check_results) ? data.fact_check_results : [];
        if (!results.length) {
            lines.push(data.analysis_error || data.image_analysis_error || 'No factual claims found.');
            return lines.join('\n');
        }

        results.forEach((item, index) => {
            const result = item.result || {};
            lines.push(`Claim ${index + 1}: ${item.claim || 'Unknown claim'}`);
            lines.push(`Status: ${result.status_label || this.getStatusLabel(result.verdict)} (${result.verdict || 'UNKNOWN'}, ${result.confidence ?? 'N/A'}%)`);
            lines.push(`Analysis: ${result.explanation || 'No explanation provided.'}`);
            const evidence = Array.isArray(result.evidence) ? result.evidence : [];
            const sources = evidence.length ? evidence.map(item => item.url) : (Array.isArray(result.sources) ? result.sources : []);
            if (sources.length) {
                lines.push('Sources:');
                sources.slice(0, 8).forEach(url => lines.push(`- ${url}`));
            }
            lines.push('');
        });
        return lines.join('\n').trim();
    }

    async copyReport() {
        const report = this.buildReportText();
        if (!report) return;
        try {
            await navigator.clipboard.writeText(report);
            this.flashReportButton(this.copyReportBtn, 'Copied');
        } catch (_) {
            const area = document.createElement('textarea');
            area.value = report;
            document.body.appendChild(area);
            area.select();
            document.execCommand('copy');
            area.remove();
            this.flashReportButton(this.copyReportBtn, 'Copied');
        }
    }

    async exportShareCard() {
        const data = this.lastResult;
        const results = data && Array.isArray(data.fact_check_results) ? data.fact_check_results : [];
        if (!results.length) return;

        try {
            const blob = await this.createShareCardBlob(data);
            const filename = `verity-card-${Date.now()}.png`;
            const file = new File([blob], filename, { type: 'image/png' });

            if (navigator.canShare && navigator.canShare({ files: [file] }) && navigator.share) {
                await navigator.share({
                    files: [file],
                    title: 'Verity fact-check card',
                    text: 'Fact-check summary from Verity',
                });
                this.flashReportButton(this.downloadReportBtn, 'Shared');
                return;
            }

            this.downloadBlob(blob, filename);
            this.flashReportButton(this.downloadReportBtn, 'Exported');
        } catch (error) {
            console.error('Share card export failed:', error);
            this.flashReportButton(this.downloadReportBtn, 'Retry');
        }
    }

    async downloadShareCard() {
        const data = this.lastResult;
        const results = data && Array.isArray(data.fact_check_results) ? data.fact_check_results : [];
        if (!results.length) return;

        try {
            const blob = await this.createShareCardBlob(data);
            this.downloadBlob(blob, `verity-card-${Date.now()}.png`);
            this.flashReportButton(this.downloadCardBtn, 'Saved');
        } catch (error) {
            console.error('Share card download failed:', error);
            this.flashReportButton(this.downloadCardBtn, 'Retry');
        }
    }

    async createShareCardBlob(data) {
        // Canvas paints immediately, so load the brand faces before measuring.
        await Promise.allSettled([
            document.fonts.load('500 72px ' + cardSerif),
            document.fonts.load('600 72px ' + cardSerif),
            document.fonts.load('600 72px ' + cardSans),
            document.fonts.load('500 36px ' + cardSans),
            document.fonts.load('400 36px ' + cardBody),
            document.fonts.load('500 36px ' + cardBody),
        ]);
        const canvas = this.createShareCardCanvas(data);
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png', 0.95));
        if (!blob) throw new Error('Unable to render share card.');
        return blob;
    }

    createShareCardCanvas(data) {
        const results = data.fact_check_results.flatMap(item => this.extractSubClaims(item) || [item]);
        const theme = getComputedStyle(document.documentElement);
        const claims = results.slice(0, 8).map(item => {
            const result = item.result || {};
            const status = result.status_label || this.getStatusLabel(result.verdict);
            const tone = verdictTone(status);
            const evidence = Array.isArray(result.evidence) ? result.evidence : [];
            const sources = Array.isArray(result.sources) ? result.sources : [];
            const score = result.confidence;
            return {
                claim: String(item.claim || '').trim().replace(/^\[image\]\s*/i, '') || 'Unknown claim',
                status, tone,
                paper: theme.getPropertyValue('--' + tone + '-paper').trim(),
                ink: theme.getPropertyValue('--' + tone + '-ink').trim(),
                image: /^\[image\]/i.test(item.claim),
                rating: evidenceRating(result.evidence_profile?.quality),
                confidence: score != null && String(score).trim() && Number.isFinite(Number(score))
                    ? Number(score) + '% confidence' : '',
                explanation: result.explanation_pending || !result.explanation
                    ? result.policy_note || 'No detailed explanation available.' : result.explanation,
                sources: (evidence.length ? evidence : sources).map(cardPublisher).filter(Boolean),
            };
        });
        return new ShareCard(claims).render(data.timestamp, results.length);
    }

    downloadBlob(blob, filename) {
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
    }

    flashReportButton(button, text) {
        if (!button) return;
        const label = button.querySelector('span');
        const icon = button.querySelector('i');
        const isIconOnly = !label || label.classList.contains('sr-only');

        if (label && !isIconOnly) {
            const previous = label.textContent;
            label.textContent = text;
            setTimeout(() => { label.textContent = previous; }, 1400);
        }

        if (icon) {
            const prevIconClass = icon.className;
            const isError = text.toLowerCase().includes('retry');
            icon.className = isError ? 'fas fa-triangle-exclamation' : 'fas fa-check';
            button.classList.add('flash-success');
            setTimeout(() => {
                icon.className = prevIconClass;
                button.classList.remove('flash-success');
            }, 1400);
        }
    }

    escapeAttribute(str) {
        return this.escapeHtml(str).replaceAll('"', '&quot;');
    }

    isSafeHttpUrl(url) {
        try {
            const parsed = new URL(url);
            return parsed.protocol === 'http:' || parsed.protocol === 'https:';
        } catch (_) {
            return false;
        }
    }

    humanizeSource(url, index) {
        try {
            const u = new URL(url);
            const host = u.hostname.replace(/^www\./, '');
            let path = u.pathname.replace(/\/$/, '');
            if (path.length > 28) path = path.slice(0, 25) + '…';
            return `${host}${path ? ' ' + path : ''}`;
        } catch (_) {
            return `Source ${index}`;
        }
    }

    getFriendlyErrorMessage(message) {
        if (!message) return "";
        const lowerMsg = message.toLowerCase();
        if (lowerMsg.includes('quota') || lowerMsg.includes('rate limit') || lowerMsg.includes('429') || lowerMsg.includes('too many requests')) {
            return "The system is currently experiencing high traffic and cannot process your request right now. Please wait a few moments and try again.";
        }
        if (lowerMsg.includes('api key') || lowerMsg.includes('unauthorized') || lowerMsg.includes('401')) {
            return "The system is experiencing configuration issues with the AI provider.";
        }
        if (lowerMsg.includes('failed to fetch') || lowerMsg.includes('load failed') || lowerMsg.includes('network error')) {
            return "Connection to the server was interrupted (often a temporary timeout). Please try again.";
        }
        if (lowerMsg.includes('timeout') || lowerMsg.includes('timed out')) {
            return "The check took too long and timed out. Please try again.";
        }
        if (message.length > 150) {
            return "An unexpected error occurred while analyzing the claim. Please try again or rephrase your prompt.";
        }
        return message;
    }

    showError(message) {
        const friendlyMessage = this.getFriendlyErrorMessage(message);
        this.updateResultsHeader('Check blocked', false);
        this.resultsContainer.innerHTML = `
            <div class="analysis-error-card" role="alert">
                <div class="explanation">
                    <i class="fas fa-exclamation-triangle"></i>
                    <strong>Error:</strong> ${this.escapeHtml(friendlyMessage)}
                </div>
            </div>
        `;
        this.resultsSection.classList.remove('hidden');
        this.mainScrollable.scrollTo({ top: 0, behavior: 'instant' });
    }
}


function evidenceRating(quality) {
    return ['strong', 'moderate', 'limited'].includes(quality)
        ? quality[0].toUpperCase() + quality.slice(1) + ' evidence' : '';
}

function verdictLoop() {
    const path = Array.from({ length: 721 }, (_, step) => {
        const angle = step * Math.PI / 360;
        const radius = 72 + 21 * Math.cos(12 * angle);
        return `${step ? 'L' : 'M'}${(radius * Math.cos(angle)).toFixed(2)} ${(radius * Math.sin(angle)).toFixed(2)}`;
    }).join('');
    return path + 'Z';
}

function verdictTone(status) {
    if (status === 'Verified') return 'verified';
    if (status === 'Partly true') return 'partly';
    if (status === 'Misleading') return 'misleading';
    return 'uncertain';
}

function fitCardText(ctx, text, width, height, family, weight, maxSize, minSize, leading = 1.2, balance = false) {
    const normalized = String(text ?? '').replace(/\s+/g, ' ').trim();
    const lo = Math.max(1, Math.floor(minSize));
    const hi = Math.max(lo, Math.floor(maxSize));
    const fontFor = (size) => `${weight} ${size}px ${family}`;
    const out = (size, lines) => ({ lines, size, lineHeight: size * leading, font: fontFor(size) });
    if (!normalized || width <= 0 || height <= 0 || leading <= 0) return out(lo, []);

    const seg = typeof Intl !== 'undefined' && Intl.Segmenter
        ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null;
    const split = (s) => seg ? Array.from(seg.segment(s), (p) => p.segment) : Array.from(s);
    const words = normalized.split(' ');
    const prevFont = ctx.font;

    try {
        const w = (s) => ctx.measureText(s).width;
        ctx.font = fontFor(lo);
        const splittable = new Set(words.filter((word) => w(word) > width));

        const wrap = (size, maxLines, force, limit = width) => {
            if (maxLines < 1) return null;
            ctx.font = fontFor(size);
            const lines = [];
            let line = '';
            for (const word of words) {
                const next = line ? `${line} ${word}` : word;
                if (w(next) <= limit) { line = next; continue; }
                if (line) {
                    lines.push(line); line = '';
                    if (lines.length >= maxLines) return null;
                }
                if (w(word) <= limit) { line = word; continue; }
                if (!force && !splittable.has(word)) return null;
                const parts = split(word);
                for (let i = 0; i < parts.length; ) {
                    let chunk = parts[i++];
                    if (!force && w(chunk) > width) return null;
                    while (i < parts.length && w(chunk + parts[i]) <= width) chunk += parts[i++];
                    if (i < parts.length) {
                        lines.push(chunk);
                        if (lines.length >= maxLines) return null;
                    } else line = chunk;
                }
            }
            if (line) lines.push(line);
            return lines;
        };

        let low = lo, high = hi, best = null;
        while (low <= high) {
            const mid = (low + high) >> 1;
            const lines = wrap(mid, Math.floor(height / (mid * leading)), false);
            if (lines) { best = { size: mid, lines }; low = mid + 1; }
            else high = mid - 1;
        }
        if (best) {
            // Balance the lines of a short explanation without changing its type size.
            if (balance && best.lines.length > 1 && !splittable.size) {
                let left = 0, right = width;
                while (right - left > 4) {
                    const mid = (left + right) / 2;
                    const lines = wrap(best.size, best.lines.length, false, mid);
                    if (lines) { best.lines = lines; right = mid; }
                    else left = mid;
                }
            }
            return out(best.size, best.lines);
        }

        const maxLines = Math.floor(height / (lo * leading));
        if (maxLines < 1) return out(lo, []);
        const all = wrap(lo, Infinity, true);
        if (all.length <= maxLines) return out(lo, all);

        const kept = all.slice(0, maxLines);
        const parts = split(kept[maxLines - 1]);
        const ending = normalized.startsWith('“') && normalized.endsWith('”') ? '…”' : '…';
        let a = 0, b = parts.length;
        while (a < b) {
            const mid = (a + b + 1) >> 1;
            if (w(parts.slice(0, mid).join('').trimEnd() + ending) <= width) a = mid;
            else b = mid - 1;
        }
        kept[maxLines - 1] = parts.slice(0, a).join('').trimEnd() + ending;
        return out(lo, kept);
    } finally { ctx.font = prevFont; }
}

// Share images use a fixed print layout, independent of the screen size and theme.
const cardSerif = '"Cormorant Garamond", Georgia, serif';
const cardSans = 'Outfit, Arial, sans-serif';
const cardBody = 'Inter, Arial, sans-serif';

// Use known publishers for bare URLs. Keep unfamiliar domains identifiable.
const cardPublishers = new Map([
    ['nasa.gov', 'NASA'], ['esa.int', 'ESA'], ['isro.gov.in', 'ISRO'],
    ['wikipedia.org', 'Wikipedia'], ['science.feedback.org', 'Science Feedback'],
    ['astronomy.com', 'Astronomy'], ['scientificamerican.com', 'Scientific American'],
    ['reuters.com', 'Reuters'], ['apnews.com', 'AP News'], ['bbc.com', 'BBC'],
    ['bbc.co.uk', 'BBC'], ['bbcearth.com', 'BBC Earth'],
    ['theguardian.com', 'The Guardian'], ['nytimes.com', 'The New York Times'],
]);

function cardPublisher(source) {
    const name = String(source?.publisher_name || '').trim();
    if (name) return name;
    let host = source?.host;
    if (!host) {
        try { host = new URL(source?.url || source).hostname; }
        catch { return ''; }
    }
    host = String(host).trim().toLowerCase().replace(/^www\./, '');
    for (const [domain, publisher] of cardPublishers) {
        if (host === domain || host.endsWith('.' + domain)) return publisher;
    }
    return host;
}

class ShareCard {
    constructor(claims) {
        this.canvas = document.createElement('canvas');
        this.canvas.width = 1200;
        this.canvas.height = 1600;
        this.ctx = this.canvas.getContext('2d');
        this.claims = claims;
        this.paper = '#f4f0e7';
        this.panel = '#1c1b18';
        this.sky = '#10100f';
        this.body = '#d5d1c9';
        this.muted = '#b1aca3';
        this.gold = '#e5bf7e';
    }

    render(timestamp, count) {
        const {ctx, claims, paper, muted} = this;
        const sources = [...new Set(claims.flatMap(item => item.sources))];
        ctx.fillStyle = this.sky;
        ctx.fillRect(0, 0, 1200, 1600);
        const bottom = sources.length ? this.drawSources(sources) : 1434;
        if (count === 1) {
            this.single(claims[0], bottom);
        } else {
            this.landscape(278, .55);
            this.collection(bottom);
        }
        this.wordmark();
        const shown = count > claims.length ? claims.length + ' OF ' : '';
        const heading = count === 1
            ? (claims[0].image ? 'IMAGE CHECK' : 'FACT CHECK')
            : shown + count + ' CLAIMS CHECKED';
        this.label(heading, 1130, 103, 'right');
        ctx.fillStyle = '#f4f0e738';
        if (count === 1) ctx.fillRect(70, 151, 1060, 2);
        ctx.fillRect(70, 1467, 1060, 2);
        const date = new Date((timestamp || Date.now() / 1000) * 1000);
        ctx.fillStyle = muted;
        ctx.font = '400 32px ' + cardBody;
        ctx.fillText(date.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' }), 70, 1545);
        ctx.textAlign = 'right';
        ctx.fillStyle = paper;
        ctx.font = '500 36px ' + cardSans;
        ctx.fillText('veritycheck.app', 1130, 1545);
        return this.canvas;
    }

    wordmark() {
        const {ctx, paper, gold} = this;
        ctx.save();
        ctx.translate(54, 32);
        ctx.scale(2.7, 2.7);
        const paths = document.querySelectorAll('.brand-logo-svg path');
        ctx.fillStyle = paper;
        ctx.fill(new Path2D(paths[0].getAttribute('d')));
        ctx.strokeStyle = gold;
        ctx.lineWidth = 2.8;
        ctx.lineCap = 'round';
        ctx.stroke(new Path2D(paths[1].getAttribute('d')));
        ctx.font = '600 26px ' + cardSerif;
        ctx.fillText('erity', 38, 31);
        ctx.restore();
    }

    label(text, x, y, align = 'left') {
        const {ctx} = this;
        ctx.save();
        ctx.fillStyle = this.gold;
        ctx.textAlign = align;
        ctx.font = '600 29px ' + cardSans;
        ctx.letterSpacing = '3.5px';
        ctx.fillText(text, x, y);
        ctx.restore();
    }

    text(value, x, y, width, height, family, weight, max, min, color, align = 'left', leading = 1.1) {
        if (!value) return;
        const {ctx} = this;
        const block = fitCardText(ctx, value, width, height, family, weight, max, min, leading, family === cardSerif || family === cardBody);
        this.drawLines(block, x, y, height, color, align);
    }

    drawLines({font, lines, lineHeight, size}, x, y, height, color, align = 'left') {
        const {ctx} = this;
        ctx.font = font;
        ctx.fillStyle = color;
        ctx.textAlign = align;
        const offset = (height - lines.length * lineHeight) / 2;
        const start = y + offset + lineHeight / 2 + size * .32;
        lines.forEach((line, i) => ctx.fillText(line, x, start + i * lineHeight));
        ctx.textAlign = 'left';
    }

    box(x, y, width, height) {
        const {ctx} = this;
        ctx.beginPath();
        ctx.roundRect(x, y, width, height, 32);
        ctx.fillStyle = this.panel;
        ctx.fill();
    }

    single(item, bottom) {
        const {ctx, paper} = this;
        const {status, claim, confidence, explanation} = item;
        const quote = /^[“"]/.test(claim) ? claim : '“' + claim + '”';
        // Short findings leave more space for the horizon and headline.
        const body = fitCardText(ctx, explanation, 1060, 304, cardBody, 400, 40, 34, 1.42, true);
        const bandHeight = 254;
        const findingOffset = bandHeight + 106;
        const band = bottom - Math.max(124, body.lines.length * body.lineHeight) - findingOffset;
        const headline = fitCardText(ctx, quote, 1060, 324, cardSerif, 600, 57, 43, 1.02);
        const desiredHeight = Math.max(186, headline.lines.length * headline.lineHeight);
        // Let long headlines take space from the horizon.
        const headlineTop = 210;
        const artworkHeight = Math.max(138, Math.min(216, band - headlineTop - desiredHeight));
        this.landscape(band, artworkHeight / 190);
        this.text(quote, 600, headlineTop, 1060, band - headlineTop - artworkHeight, cardSerif, 600, 154, 43, paper, 'center', 1.02);

        ctx.fillStyle = item.paper;
        ctx.fillRect(0, band, 1200, bandHeight);
        this.seal(item, 204, band + bandHeight / 2, 184);
        this.text(status, 350, band + (confidence ? 31 : 67), 780, 120,
            cardSans, 600, 106, 52, item.ink, 'left', 1.01);
        this.text(confidence, 356, band + 152, 740, 58, cardBody, 500, 40, 32, item.ink);

        const findings = band + findingOffset;
        this.label('WHAT WE FOUND', 70, findings - 27);
        this.text(item.rating, 1130, findings - 67, 498, 52, cardBody, 400, 31, 26, this.muted, 'right');
        this.drawLines(body, 70, findings, bottom - findings, this.body);
    }

    drawSources(sources) {
        // Reserve space from the footer up. Never split a publisher across lines.
        const {ctx} = this;
        let lines = [];
        for (let visible = Math.min(sources.length, 6); visible >= 0; visible--) {
            const rest = sources.length - visible;
            const names = sources.slice(0, visible);
            if (rest) names.push(visible ? '+' + rest + ' more' : rest + ' cited');
            for (let size = 35; size >= 31; size--) {
                ctx.font = '400 ' + size + 'px ' + cardBody;
                const row = names.join(' · ');
                if (ctx.measureText(row).width <= 1060) {
                    lines = [row];
                    break;
                }
                // Prefer a single line, then the most balanced two-line split.
                if (size > 31) continue;
                let best = 1060;
                for (let i = 1; i < names.length; i++) {
                    const pair = [names.slice(0, i).join(' · '), names.slice(i).join(' · ')];
                    const widest = Math.max(...pair.map(line => ctx.measureText(line).width));
                    if (widest <= best) {
                        best = widest;
                        lines = pair;
                    }
                }
            }
            if (lines.length) break;
        }
        const heading = 1358 - (lines.length - 1) * 45;
        const singular = sources.length === 1;
        this.label(singular ? 'SOURCE' : 'SOURCES', 70, heading);
        const ruleStart = singular ? 240 : 260;
        ctx.fillStyle = this.gold + '52';
        ctx.fillRect(ruleStart, heading - 11, 1130 - ruleStart, 2);
        ctx.fillStyle = this.muted;
        lines.forEach((line, i) => ctx.fillText(line, 70, heading + 57 + i * 45));
        return heading - 65;
    }

    collection(bottom) {
        const {claims} = this;
        const n = claims.length;
        const rows = n === 2 ? 2 : Math.ceil(n / 2);
        const height = (bottom - 303 - 20 * (rows - 1)) / rows;
        claims.forEach((item, i) => {
            const wide = n === 2 || (i === 0 && n % 2);
            const cell = n === 2 ? i * 2 : i + n % 2;
            const y = 303 + Math.floor(cell / 2) * (height + 20);
            const x = wide ? 48 : 48 + cell % 2 * 562;
            this.tile(item, x, y, wide ? 1104 : 542, height);
        });
    }

    tile(item, x, y, width, height) {
        const wide = width > 600;
        const detail = this.claims.length === 2 ? 172 : 0;
        const featured = wide && !detail;
        const pad = wide ? 44 : 32;
        const footer = Math.min(144, height * .39);
        const base = y + height - footer;
        this.box(x, y, width, height);
        const claim = featured && !/^[“"]/.test(item.claim) ? '“' + item.claim + '”' : item.claim;
        this.text(claim, featured ? x + width / 2 : x + pad, y + 14, width - 2 * pad, height - footer - detail - 26,
            cardSerif, featured ? 600 : 500, featured ? 132 : wide ? 72 : 64, 33, this.paper, featured ? 'center' : 'left', 1.06);
        if (detail) {
            this.text(item.explanation, x + pad, base - detail, width - 2 * pad, detail - 15,
                cardBody, 400, 35, 29, this.body, 'left', 1.26);
        }

        const diameter = Math.min(footer - 16, wide ? 108 : 94);
        const center = base + footer / 2 - 10;
        this.seal(item, x + pad + diameter / 2, center, diameter, true);
        const left = x + pad + diameter + 20;
        const labelWidth = x + width - left - pad;
        if (wide) {
            const confidenceWidth = item.confidence ? 340 : 0;
            this.text(item.status, left, center - 37, labelWidth - confidenceWidth, 74, cardSans, 600, 56, 32, item.paper);
            this.text(item.confidence, x + width - pad, center - 30, 320, 60, cardBody, 400, 34, 23, this.muted, 'right');
        } else {
            const line = item.confidence ? 34 : 0;
            const markHeight = Math.min(footer - line - 10, 56);
            const top = center - (markHeight + line) / 2;
            this.text(item.status, left, top, labelWidth, markHeight, cardSans, 600, 44, 24, item.paper, 'left', 1);
            this.text(item.confidence, left, top + markHeight, labelWidth, line, cardBody, 400, 28, 22, this.muted);
        }
    }

    seal(item, x, y, diameter, onDark = false) {
        const {ctx} = this;
        ctx.save();
        ctx.translate(x, y);
        ctx.scale(diameter / 186, diameter / 186);
        ctx.strokeStyle = onDark ? item.paper : item.ink;
        this.loop ??= new Path2D(verdictLoop());
        ctx.lineWidth = onDark ? 1.05 : .67;
        ctx.globalAlpha = .76;
        ctx.save();
        for (let i = 0; i < 17; i++) {
            ctx.stroke(this.loop);
            ctx.rotate(1.02 * Math.PI / 180);
        }
        ctx.restore();
        ctx.globalAlpha = 1;
        // Keep the symbol legible at the smaller sizes used on dark bento tiles.
        if (onDark) {
            ctx.fillStyle = item.paper;
            ctx.beginPath();
            ctx.arc(0, 0, 44, 0, Math.PI * 2);
            ctx.fill();
        }
        for (const radius of [44, 47]) {
            ctx.beginPath();
            ctx.arc(0, 0, radius, 0, Math.PI * 2);
            ctx.stroke();
        }
        ctx.fillStyle = ctx.strokeStyle = item.ink;
        if (onDark) ctx.scale(1.36, 1.36);
        this.mark(item);
        ctx.restore();
    }

    mark(item) {
        const {ctx} = this;
        const mark = document.getElementById('mark-' + item.tone);
        if (item.tone === 'partly') {
            ctx.lineWidth = 3;
            ctx.beginPath();
            ctx.arc(0, 0, 18, 0, 2 * Math.PI);
            ctx.stroke();
            ctx.fill(new Path2D(mark.querySelector('path').getAttribute('d')));
        } else {
            ctx.lineCap = ctx.lineJoin = 'round';
            ctx.lineWidth = 6;
            ctx.stroke(new Path2D(mark.getAttribute('d')));
        }
    }

    landscape(bottom, scale) {
        const {ctx, sky, gold} = this;
        ctx.save();
        ctx.beginPath();
        ctx.rect(0, 0, 1200, bottom);
        ctx.clip();
        ctx.translate(600, bottom);
        const center = -82 * scale;
        const glow = ctx.createRadialGradient(0, center, 0, 0, center, 360 * scale);
        glow.addColorStop(0, '#d699443b');
        glow.addColorStop(1, '#d6994400');
        ctx.fillStyle = glow;
        ctx.fillRect(-600, -bottom, 1200, bottom);
        // A narrow sunburst and a brushed gold disc sit behind both ridges.
        ctx.save();
        ctx.translate(0, center);
        ctx.scale(scale, scale);
        ctx.strokeStyle = gold;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        for (let i = 0; i < 64; i++) {
            ctx.moveTo(0, -70);
            ctx.lineTo(0, i % 4 === 0 ? -93 : -80);
            ctx.rotate(Math.PI / 32);
        }
        ctx.stroke();
        const sun = ctx.createLinearGradient(0, -62, 0, 28);
        sun.addColorStop(0, '#ffe4ab');
        sun.addColorStop(1, '#ca9148');
        ctx.fillStyle = sun;
        ctx.beginPath();
        ctx.arc(0, 0, 62, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();

        // Scale the slopes separately so the sun stays round in a shallow header.
        ctx.scale(1, scale);
        const slopes = [
            ['M-610 -128 C-344 -149 -103 -10 167 -89 S427 -145 610 -127', '#1f1c16', '#ac8a57'],
            ['M-610 -62 C-320 -151 -88 -83 69 -51 S391 -113 610 -73', sky, gold],
        ];
        for (const [path, fill, edge] of slopes) {
            ctx.fillStyle = fill;
            ctx.fill(new Path2D(path + ' V10 H-610 Z'));
            ctx.save();
            const contour = new Path2D(path);
            ctx.strokeStyle = edge;
            for (let i = 0; i < 6; i++) {
                ctx.globalAlpha = 1 - i * .16;
                ctx.lineWidth = i ? 1.4 : 2.2;
                ctx.stroke(contour);
                ctx.translate(0, 7 + i * 1.5);
            }
            ctx.restore();
        }
        ctx.restore();
    }
}

// --- MYSTICAL UI ENGINE ---
class MysticalEngine {
    constructor() {
        this.webglCanvas = document.getElementById('webgl-cloud');
        this.particleCanvas = document.getElementById('particleCanvas');
        this.textInput = document.getElementById('textInput');
        this.floatingPrompt = document.querySelector('.floating-prompt');
        this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

        if (!this.webglCanvas || !this.particleCanvas) return;

        this.initWebGLCloud();
        this.initParticleEngine();

        // Handle window resize
        window.addEventListener('resize', () => {
            this.resizeWebGL();
            this.resizeParticleCanvas();
        });
    }

    initWebGLCloud() {
        if (typeof THREE === 'undefined') return;

        try {
            this.scene = new THREE.Scene();
            this.camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
            this.renderer = new THREE.WebGLRenderer({ canvas: this.webglCanvas, alpha: true });
        } catch (e) {
            console.warn('WebGL not supported or disabled on device:', e);
            this.renderer = null;
            return;
        }

        const fragmentShader = `
            uniform float iTime;
            uniform vec2 iResolution;
            uniform float intensity;
            uniform float loadingState;
            uniform float burst;
            uniform float waveRadius;
            uniform vec3 uCol1;
            uniform vec3 uCol2;
            uniform vec3 uCol3;

            // Noise functions
            vec3 mod289(vec3 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
            vec2 mod289(vec2 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
            vec3 permute(vec3 x) { return mod289(((x*34.0)+1.0)*x); }
            float snoise(vec2 v) {
                const vec4 C = vec4(0.211324865405187, 0.366025403784439, -0.577350269189626, 0.024390243902439);
                vec2 i  = floor(v + dot(v, C.yy) );
                vec2 x0 = v -   i + dot(i, C.xx);
                vec2 i1; i1 = (x0.x > x0.y) ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
                vec4 x12 = x0.xyxy + C.xxzz;
                x12.xy -= i1;
                i = mod289(i);
                vec3 p = permute( permute( i.y + vec3(0.0, i1.y, 1.0 )) + i.x + vec3(0.0, i1.x, 1.0 ));
                vec3 m = max(0.5 - vec3(dot(x0,x0), dot(x12.xy,x12.xy), dot(x12.zw,x12.zw)), 0.0);
                m = m*m ; m = m*m ;
                vec3 x = 2.0 * fract(p * C.www) - 1.0;
                vec3 h = abs(x) - 0.5;
                vec3 ox = floor(x + 0.5);
                vec3 a0 = x - ox;
                m *= 1.79284291400159 - 0.85373472095314 * ( a0*a0 + h*h );
                vec3 g;
                g.x  = a0.x  * x0.x  + h.x  * x0.y;
                g.yz = a0.yz * x12.xz + h.yz * x12.yw;
                return 130.0 * dot(m, g);
            }

            float cloudNoise(vec2 p, float t) {
                float n1 = snoise(p * 1.5 + vec2(t, t * 0.5));
                float n2 = snoise(p * 3.0 - vec2(t * 1.2, t * 0.8));
                float n3 = snoise(p * 5.0 + vec2(t * 0.5, -t));
                return 0.5 + 0.25 * n1 + 0.125 * n2 + 0.0625 * n3;
            }

            vec3 cloudColor(float n, float strength) {
                vec3 color = mix(uCol1, uCol2, smoothstep(0.2, 0.8, n));
                return mix(color, uCol3, smoothstep(0.52, 1.0, n) * (0.48 + strength * 0.45));
            }

            void mainImage( out vec4 fragColor, in vec2 fragCoord ) {
                vec2 uv = fragCoord/iResolution.xy;
                vec2 centeredUv = uv - vec2(0.5, 0.5);
                centeredUv.x *= iResolution.x/iResolution.y;

                // Draw the existing wisps inward, then carry their texture outward.
                float gather = smoothstep(0.0, 0.12, burst);
                float drift = smoothstep(0.32, 0.9, burst);
                float scale = 1.0 - 0.15 * gather + waveRadius * 1.6;
                float rotAngle = iTime * 0.8; // Always rotate to prevent phase jumps
                mat2 rot = mat2(cos(rotAngle), -sin(rotAngle), sin(rotAngle), cos(rotAngle));

                // Keep the outgoing texture moving outward as the ambient layer returns.
                vec2 ruv = mix(uv, centeredUv * rot / scale + vec2(0.5), max(loadingState, gather));
                float t = iTime * 0.3;
                float n = cloudNoise(ruv, t);
                vec3 finalCol = cloudColor(n, intensity);
                float ambientMask = pow(1.0 - smoothstep(0.0, 0.8, uv.y), 1.5);

                // Loading mask: circular in the center
                float dist = length(centeredUv);
                float loadingMask = 1.0 - smoothstep(0.05, 0.35, dist / scale);
                loadingMask = pow(loadingMask, 1.2) * (n * 0.7 + 0.3);

                if (burst > 0.0) {
                    // Uneven, feathered crest with a clear wake behind it.
                    float wisp = snoise(ruv * 8.0 + vec2(t, -t));
                    float edge = dist - waveRadius + gather * (0.22 * (n - 0.5) + (0.062 + 0.06 * drift) * wisp);
                    float crest = 1.0 - smoothstep(0.0, 0.12 + 0.08 * n, abs(edge));
                    float density = clamp(0.22 + 0.64 * n + 0.34 * wisp, 0.0, 1.0);
                    float light = gather * crest * density * mix(1.0, density, drift);
                    loadingMask *= mix(1.0, smoothstep(-0.14, 0.05, edge), gather);
                    loadingMask = mix(loadingMask, 0.92, light);
                    finalCol = mix(finalCol, mix(uCol2, uCol3, n), light);
                }

                // Only sample both layers while they overlap. Thin wisps dissipate first.
                if (burst > 0.12 && loadingState < 1.0) {
                    float background = cloudNoise(uv, t);
                    float haze = ambientMask * (background * 0.5 + 0.5) * 0.8 * (1.0 - loadingState);
                    float mist = loadingMask * loadingState;
                    vec3 color = cloudColor(background, 0.2) * haze + finalCol * mist;
                    fragColor = vec4(color / max(haze + mist, 0.0001), haze + mist);
                } else {
                    float mask = mix(ambientMask * (n * 0.5 + 0.5), loadingMask, loadingState);
                    fragColor = vec4(finalCol, mask * mix(0.8, 1.0, loadingState));
                }
            }

            void main() {
                mainImage(gl_FragColor, gl_FragCoord.xy);
            }
        `;

        const initialTheme = document.documentElement.getAttribute('data-theme') || 'dark';
        const palette = this.getThemePalette(initialTheme);

        this.uniforms = {
            iTime: { value: 0 },
            iResolution: { value: new THREE.Vector2() },
            intensity: { value: 0.2 },
            loadingState: { value: 0.0 },
            burst: { value: 0 },
            waveRadius: { value: 0 },
            uCol1: { value: new THREE.Vector3(...palette.col1) },
            uCol2: { value: new THREE.Vector3(...palette.col2) },
            uCol3: { value: new THREE.Vector3(...palette.col3) }
        };

        const geometry = new THREE.PlaneGeometry(2, 2);
        const material = new THREE.ShaderMaterial({
            fragmentShader,
            uniforms: this.uniforms,
            transparent: true,
            depthWrite: false
        });

        const mesh = new THREE.Mesh(geometry, material);
        this.scene.add(mesh);

        this.resizeWebGL();

        this.clock = new THREE.Clock();
        this.animateWebGL();
    }

    resizeWebGL() {
        if (!this.renderer) return;
        // The cloud is all soft gradients. Shade a quarter as many pixels and
        // let CSS stretch the canvas, keeping the overlying text at full resolution.
        this.renderer.setSize(Math.ceil(window.innerWidth / 2), Math.ceil(window.innerHeight / 2), false);
        this.renderer.getDrawingBufferSize(this.uniforms.iResolution.value);
    }

    animateWebGL(now) {
        requestAnimationFrame(next => this.animateWebGL(next));
        // Update the mask and the shader before rendering the same frame.
        this.loadingTween?.(now);
        this.uniforms.iTime.value = this.reducedMotion.matches ? 0 : this.clock.getElapsedTime();
        this.renderer.render(this.scene, this.camera);
    }

    getThemePalette(theme) {
        if (theme === 'light') {
            // Archival limestone, brushed champagne, sunlit alabaster (for multiply blend over #f8f6f1)
            return {
                col1: [0.84, 0.78, 0.67],
                col2: [0.82, 0.69, 0.45],
                col3: [0.96, 0.90, 0.76]
            };
        }
        // Velvety midnight slate, burnished antique bronze, luminous champagne-ivory light
        return {
            col1: [0.11, 0.14, 0.19],
            col2: [0.50, 0.36, 0.16],
            col3: [0.95, 0.87, 0.68]
        };
    }

    setTheme(theme) {
        if (!this.uniforms || !this.uniforms.uCol1) return;
        const target = this.getThemePalette(theme);
        if (this.themeTween) {
            cancelAnimationFrame(this.themeTween);
            this.themeTween = null;
        }
        const lerpVec = (vec, arr, t) => {
            vec.x += (arr[0] - vec.x) * t;
            vec.y += (arr[1] - vec.y) * t;
            vec.z += (arr[2] - vec.z) * t;
        };
        const isClose = (vec, arr) => (
            Math.abs(vec.x - arr[0]) < 0.004 &&
            Math.abs(vec.y - arr[1]) < 0.004 &&
            Math.abs(vec.z - arr[2]) < 0.004
        );
        const step = () => {
            lerpVec(this.uniforms.uCol1.value, target.col1, 0.08);
            lerpVec(this.uniforms.uCol2.value, target.col2, 0.08);
            lerpVec(this.uniforms.uCol3.value, target.col3, 0.08);
            if (
                isClose(this.uniforms.uCol1.value, target.col1) &&
                isClose(this.uniforms.uCol2.value, target.col2) &&
                isClose(this.uniforms.uCol3.value, target.col3)
            ) {
                this.uniforms.uCol1.value.set(...target.col1);
                this.uniforms.uCol2.value.set(...target.col2);
                this.uniforms.uCol3.value.set(...target.col3);
                this.themeTween = null;
                return;
            }
            this.themeTween = requestAnimationFrame(step);
        };
        step();
    }

    // --- PARTICLE SHATTER EFFECT ---
    initParticleEngine() {
        this.ctx = this.particleCanvas.getContext('2d', { willReadFrequently: true });
        this.particles = [];
        this.resizeParticleCanvas();
    }

    resizeParticleCanvas() {
        this.particleCanvas.width = window.innerWidth;
        this.particleCanvas.height = window.innerHeight;
    }

    shatterText(textElement, onComplete) {
        const rect = textElement.getBoundingClientRect();
        const computed = window.getComputedStyle(textElement);

        // Save the color before we hide it
        const textColor = computed.color;

        if (this.floatingPrompt) {
            this.floatingPrompt.classList.add('shattering');
        }

        // Create a ghost div to hold the characters
        const ghost = document.createElement('div');
        this.inputGhost = ghost;
        document.body.appendChild(ghost);

        // Match styles precisely
        ghost.style.position = 'fixed';
        ghost.style.left = rect.left + 'px';
        ghost.style.top = rect.top + 'px';
        ghost.style.width = rect.width + 'px';
        ghost.style.height = rect.height + 'px';
        ghost.style.fontFamily = computed.fontFamily;
        ghost.style.fontSize = computed.fontSize;
        ghost.style.fontWeight = computed.fontWeight;
        ghost.style.lineHeight = computed.lineHeight;
        ghost.style.letterSpacing = computed.letterSpacing;
        ghost.style.padding = computed.padding;
        ghost.style.boxSizing = computed.boxSizing;
        ghost.style.whiteSpace = 'pre-wrap';
        ghost.style.wordWrap = 'break-word';
        ghost.style.color = textColor; // Use the saved visible color
        ghost.style.pointerEvents = 'none';
        ghost.style.zIndex = '1000';

        const text = textElement.value;
        textElement.style.color = 'transparent'; // hide real text

        // Wrap each character in a span
        const spans = [];
        for (let i = 0; i < text.length; i++) {
            const char = text[i];
            const span = document.createElement('span');
            span.innerHTML = char === ' ' ? '&nbsp;' : char;
            span.style.display = 'inline-block';
            span.style.transition = 'transform 1.8s cubic-bezier(0.4, 0, 0.2, 1), opacity 1.8s ease, filter 1.8s ease';
            ghost.appendChild(span);
            spans.push(span);
        }

        // Force reflow to calculate positions
        ghost.getBoundingClientRect();

        // Record starting absolute positions
        const positions = spans.map(span => {
            const r = span.getBoundingClientRect();
            return { left: r.left, top: r.top, width: r.width, height: r.height };
        });

        // Switch to fixed positioning for independent animation
        spans.forEach((span, i) => {
            span.style.position = 'fixed';
            span.style.left = positions[i].left + 'px';
            span.style.top = positions[i].top + 'px';
            span.style.margin = '0';
        });

        const cx = window.innerWidth / 2;
        const cy = window.innerHeight / 2;

        // Animate each character
        requestAnimationFrame(() => {
            requestAnimationFrame(() => {
                spans.forEach((span, i) => {
                    const dx = cx - positions[i].left - (positions[i].width / 2);
                    const dy = cy - positions[i].top - (positions[i].height / 2);

                    // Wave effect: slight delay based on index
                    const delay = i * 15;
                    span.style.transitionDelay = `${delay}ms`;

                    // Calm, magical scatter: translate to center, scale down slightly, slight rotation
                    const rX = (Math.random() - 0.5) * 40;
                    const rY = (Math.random() - 0.5) * 40;
                    const rRot = (Math.random() - 0.5) * 60;

                    span.style.transform = `translate(${dx + rX}px, ${dy + rY}px) scale(0.3) rotate(${rRot}deg)`;
                    span.style.opacity = '0';
                    span.style.filter = 'blur(3px)';
                });
            });
        });

        // Cleanup
        setTimeout(() => {
            ghost.remove();
        }, 2000 + text.length * 15);

        // Start API request immediately while shatter animation runs visually.
        if (onComplete) onComplete();
    }

    shatterImage(imageElement, onComplete) {
        if (!imageElement) {
            if (onComplete) onComplete();
            return;
        }

        const rect = imageElement.getBoundingClientRect();

        if (this.floatingPrompt) {
            this.floatingPrompt.classList.add('shattering');
        }

        // Hide entire image preview container smoothly
        const previewContainer = imageElement.closest('.image-preview');
        if (previewContainer) {
            previewContainer.style.transition = 'opacity 0.5s ease';
            previewContainer.style.opacity = '0';
        } else {
            imageElement.style.transition = 'opacity 0.5s ease';
            imageElement.style.opacity = '0';
        }

        const ghost = document.createElement('img');
        ghost.src = imageElement.src;
        this.inputGhost = ghost;
        document.body.appendChild(ghost);

        ghost.style.position = 'fixed';
        ghost.style.left = rect.left + 'px';
        ghost.style.top = rect.top + 'px';
        ghost.style.width = rect.width + 'px';
        ghost.style.height = rect.height + 'px';
        ghost.style.pointerEvents = 'none';
        ghost.style.zIndex = '1000';
        ghost.style.transition = 'transform 1.5s cubic-bezier(0.4, 0, 0.2, 1), opacity 1.5s ease, filter 1.5s ease';
        ghost.style.borderRadius = window.getComputedStyle(imageElement).borderRadius;
        ghost.style.objectFit = 'cover';

        // Force reflow
        ghost.getBoundingClientRect();

        const cx = window.innerWidth / 2;
        const cy = window.innerHeight / 2;

        requestAnimationFrame(() => {
            const dx = cx - rect.left - (rect.width / 2);
            const dy = cy - rect.top - (rect.height / 2);

            const rRot = (Math.random() - 0.5) * 60;
            ghost.style.transform = `translate(${dx}px, ${dy}px) scale(0.1) rotate(${rRot}deg)`;
            ghost.style.opacity = '0';
            ghost.style.filter = 'blur(10px)';
        });

        setTimeout(() => {
            ghost.remove();
        }, 1600);

        // Start API request immediately while image shatter animation runs visually.
        if (onComplete) onComplete();
    }

    animateParticles() {
        // Obsolete: canvas particle engine is replaced by DOM character animation
        return;
    }

    // --- CLOUD LOADING ANIMATION ---
    setLoadingState(target, report = null) {
        if (!this.uniforms) return;
        if (this.revealTarget) this.revealTarget.style.maskImage = '';
        this.revealTarget = report;

        // Measure the visible scroll viewport, even for multi-screen reports.
        const height = window.innerHeight;
        const centerY = report ? height / 2 - report.offsetTop : 0;
        const reach = report ? Math.hypot(report.offsetWidth / 2, Math.max(centerY, report.offsetHeight - centerY)) : 0;
        const feather = Math.min(150, reach * 0.38);
        const initial = this.uniforms.loadingState.value;
        const start = performance.now();
        const duration = report ? 1020 : 400;
        const ease = x => x * x * (3 - 2 * x);

        this.loadingTween = now => {
            const elapsed = Math.max(0, now - start);
            const t = this.reducedMotion.matches ? 1 : Math.min(1, elapsed / duration);
            let state = initial + (target - initial) * t;
            let radius = 0;
            if (report && t < 1) {
                // Ease into the burst, then spend the last part of the motion coasting.
                const release = Math.max(0, (t - 0.12) / 0.88);
                radius = (reach + feather) * (1 - (1 - release) ** 4 * (1 + 4 * release));
                report.style.maskImage = `radial-gradient(circle at 50% ${centerY}px,
                    black ${radius - feather}px, transparent ${radius}px)`;
                state = initial + (1 - initial) * ease(Math.min(1, t / 0.12));
                state *= 1 - ease(Math.max(0, (t - 0.38) / 0.62));
            }
            this.uniforms.loadingState.value = state;
            this.uniforms.intensity.value = 0.2 + 0.8 * state;
            this.uniforms.burst.value = report && t < 1 ? t : 0;
            this.uniforms.waveRadius.value = radius / height;
            if (t === 1) {
                if (report) report.style.maskImage = '';
                this.revealTarget = null;
                this.loadingTween = null;
            }
        };
        this.loadingTween(start);
    }

    startCloudLoading() {
        this.thoughtContainer = document.getElementById('thoughtBubbles');
        if (!this.thoughtContainer) return;

        // Transition main WebGL cloud loading state
        this.setLoadingState(1.0);

        // Thought bubble cycling
        this.bubbleMessages = [
            'Analyzing claims...',
            'Cross-referencing sources...',
            'Evaluating evidence...',
            'Verifying credibility...',
            'Checking global databases...',
            'Comparing perspectives...'
        ];
        this.bubblePositions = [
            { top: '5%', left: '55%', cls: 'pos-top-right' },
            { top: '25%', right: '2%', cls: 'pos-right' },
            { bottom: '20%', right: '5%', cls: 'pos-bottom-right' },
            { bottom: '5%', left: '10%', cls: 'pos-bottom-left' },
            { top: '30%', left: '2%', cls: 'pos-left' },
            { top: '2%', left: '10%', cls: 'pos-top-left' }
        ];
        this.bubbleIndex = 0;
        this.thoughtContainer.innerHTML = '';
        this._spawnBubble();
        this.bubbleInterval = setInterval(() => this._spawnBubble(), 2200);
    }

    _spawnBubble() {
        if (!this.thoughtContainer) return;
        // Fade previous bubbles
        const old = this.thoughtContainer.querySelectorAll('.thought-bubble:not(.fading)');
        old.forEach(b => { b.classList.add('fading'); setTimeout(() => b.remove(), 400); });

        const msg = this.bubbleMessages[this.bubbleIndex % this.bubbleMessages.length];
        const pos = this.bubblePositions[this.bubbleIndex % this.bubblePositions.length];
        this.bubbleIndex++;

        const bubble = document.createElement('div');
        bubble.className = `thought-bubble ${pos.cls}`;
        bubble.textContent = msg;
        if (pos.top) bubble.style.top = pos.top;
        if (pos.bottom) bubble.style.bottom = pos.bottom;
        if (pos.left) bubble.style.left = pos.left;
        if (pos.right) bubble.style.right = pos.right;
        this.thoughtContainer.appendChild(bubble);
    }

    disperseCloud(report) {
        clearInterval(this.bubbleInterval);
        this.thoughtContainer?.replaceChildren();

        // A cached response can arrive while letters are still flying across the page.
        const ghost = this.inputGhost;
        this.inputGhost = null;
        if (ghost?.isConnected) {
            ghost.animate([{ opacity: getComputedStyle(ghost).opacity }, { opacity: 0 }], 120)
                .onfinish = () => ghost.remove();
        }
        this.resetInput();
        this.setLoadingState(0, report);
    }

    resetInput() {
        if (this.floatingPrompt) {
            this.floatingPrompt.classList.remove('shattering');
        }
        this.textInput.style.color = '';
        document.getElementById('imagePreview').style.opacity = '';
        if (this.revealTarget) this.setLoadingState(0);
    }
}

const mysticalEngine = new MysticalEngine();
// ----------------------------

// Initialize the app when page loads
function initializeVerityApp() {
    window.verityApp = new FactCheckerApp();
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeVerityApp);
} else {
    initializeVerityApp();
}
