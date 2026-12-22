document.addEventListener('DOMContentLoaded', () => {
    // ---- Default Date Initialization ----
    function initDefaultDates() {
        const startDateEl = document.getElementById('start_date');
        const endDateEl = document.getElementById('end_date');
        const qStartEl = document.getElementById('q_start');
        const qEndEl = document.getElementById('q_end');

        if (startDateEl) startDateEl.value = "2026-05-01";
        if (endDateEl) endDateEl.value = "2068-12-31";
        if (qStartEl) qStartEl.value = "2025-01-01T00:00";
        if (qEndEl) qEndEl.value = "2068-12-31T23:59";
    }
    initDefaultDates();

    // ---- In-page confirm / toast (embedded webviews may auto-dismiss native dialogs) ----
    function uiToast(message, type = 'info', duration = 2800) {
        const container = document.getElementById('ui-toast-container');
        const text = String(message || '');
        if (!container) {
            console.log(text);
            return;
        }
        const el = document.createElement('div');
        el.className = `ui-toast ${type}`;
        el.textContent = text;
        container.appendChild(el);
        setTimeout(() => {
            el.style.opacity = '0';
            el.style.transition = 'opacity 0.18s ease';
            setTimeout(() => el.remove(), 200);
        }, duration);
    }

    function uiConfirm(options = {}) {
        if (typeof options === 'string') options = { message: options };
        const modal = document.getElementById('modal-ui-confirm');
        if (!modal) {
            return Promise.resolve(window.confirm(String(options.message || '')));
        }
        const titleEl = document.getElementById('ui-confirm-title');
        const msgEl = document.getElementById('ui-confirm-message');
        const okBtn = document.getElementById('ui-confirm-ok');
        const cancelBtn = document.getElementById('ui-confirm-cancel');
        const closeBtn = document.getElementById('ui-confirm-close');
        if (titleEl) titleEl.textContent = options.title || '请确认';
        if (msgEl) msgEl.textContent = options.message || '';
        if (okBtn) {
            okBtn.textContent = options.confirmText || '确认';
            okBtn.className = options.danger ? 'btn btn-danger' : 'btn btn-primary';
        }
        if (cancelBtn) cancelBtn.textContent = options.cancelText || '取消';
        modal.style.display = 'block';

        return new Promise((resolve) => {
            let settled = false;
            const cleanup = (result) => {
                if (settled) return;
                settled = true;
                modal.style.display = 'none';
                if (okBtn) okBtn.removeEventListener('click', onOk);
                if (cancelBtn) cancelBtn.removeEventListener('click', onCancel);
                if (closeBtn) closeBtn.removeEventListener('click', onCancel);
                modal.removeEventListener('click', onBackdrop);
                document.removeEventListener('keydown', onKeydown);
                resolve(result);
            };
            const onOk = () => cleanup(true);
            const onCancel = () => cleanup(false);
            const onBackdrop = (ev) => {
                if (ev.target === modal) cleanup(false);
            };
            const onKeydown = (ev) => {
                if (ev.key === 'Escape') cleanup(false);
            };
            if (okBtn) okBtn.addEventListener('click', onOk);
            if (cancelBtn) cancelBtn.addEventListener('click', onCancel);
            if (closeBtn) closeBtn.addEventListener('click', onCancel);
            modal.addEventListener('click', onBackdrop);
            document.addEventListener('keydown', onKeydown);
            setTimeout(() => {
                try { if (okBtn) okBtn.focus(); } catch (_) {}
            }, 0);
        });
    }

    // ---- Navigation Logic ----
    const navItems = document.querySelectorAll('.nav-item');
    const sections = document.querySelectorAll('.view-section');

    navItems.forEach(item => {
        item.addEventListener('click', (e) => {
            e.preventDefault();
            // Remove active classes
            navItems.forEach(nav => nav.classList.remove('active'));
            sections.forEach(sec => sec.classList.remove('active'));
            
            // Add active to clicked nav and corresponding section
            item.classList.add('active');
            const targetId = item.getAttribute('data-target');
            document.getElementById(targetId).classList.add('active');
        });
    });

    // ---- Platform Tiled Selection Logic ----
    function initPlatformSelector(containerId, hiddenInputId, isMulti = false) {
        const container = document.getElementById(containerId);
        const hiddenInput = document.getElementById(hiddenInputId);
        if (!container || !hiddenInput) return;

        const tiles = container.querySelectorAll('.platform-tile');
        tiles.forEach(tile => {
            tile.addEventListener('click', () => {
                const val = tile.getAttribute('data-value');
                
                // Dynamic check for topic mode in platform selector
                const runModeEl = document.getElementById('run_mode');
                const isTopicMode = (containerId === 'platform-selector' && runModeEl && runModeEl.value === 'topic');

                if (!isMulti && !isTopicMode) {
                    // Single select logic
                    tiles.forEach(t => t.classList.remove('active'));
                    tile.classList.add('active');
                    hiddenInput.value = val;
                } else if (isTopicMode) {
                    // Topic multi-select logic (toggle active)
                    tile.classList.toggle('active');
                    const activeTiles = container.querySelectorAll('.platform-tile.active');
                    if (activeTiles.length === 0) {
                        tile.classList.add('active'); // Keep at least one active
                        alert('在主题监测模式下，请至少选择一个目标平台！');
                        return;
                    }
                    const values = Array.from(activeTiles).map(t => t.getAttribute('data-value'));
                    hiddenInput.value = values.join(',');
                } else {
                    // Multi select logic with "all" support
                    if (val === 'all') {
                        // Select "all", deselect others
                        tiles.forEach(t => t.classList.remove('active'));
                        tile.classList.add('active');
                    } else {
                        // Select a specific platform, deselect "all"
                        const allTile = container.querySelector('[data-value="all"]');
                        if (allTile) allTile.classList.remove('active');
                        
                        tile.classList.toggle('active');
                        
                        // If nothing is selected, default back to "all"
                        const activeTiles = container.querySelectorAll('.platform-tile.active');
                        if (activeTiles.length === 0 && allTile) {
                            allTile.classList.add('active');
                        }
                    }
                    
                    // Update hidden input with comma separated values
                    const values = Array.from(container.querySelectorAll('.platform-tile.active'))
                                      .map(t => t.getAttribute('data-value'));
                    hiddenInput.value = values.join(',');
                }
            });
        });
    }

    initPlatformSelector('platform-selector', 'platform', false);
    initPlatformSelector('q-platform-selector', 'q_platform', true);

    // ---- Run Mode Selection Logic ----
    const runModeSelector = document.getElementById('run-mode-selector');
    const runModeInput = document.getElementById('run_mode');
    const topicMonitoringPanel = document.getElementById('topic-monitoring-panel');

    function switchRunMode(mode) {
        if (!runModeInput) return;
        runModeInput.value = mode;

        // Toggle selector active states
        const tiles = runModeSelector.querySelectorAll('.platform-tile');
        tiles.forEach(t => {
            if (t.getAttribute('data-value') === mode) {
                t.classList.add('active');
            } else {
                t.classList.remove('active');
            }
        });

        // Hide/Show fields
        const singleFields = document.querySelectorAll('.single-only-field');
        const topicFields = document.querySelectorAll('.topic-only-field');

        if (mode === 'single') {
            singleFields.forEach(f => f.style.display = 'block');
            topicFields.forEach(f => f.style.display = 'none');
            if (topicMonitoringPanel) topicMonitoringPanel.style.display = 'none';
            btnStart.textContent = '开始采集';
            
            // Reset platform selector to single active tile
            const platTiles = document.querySelectorAll('#platform-selector .platform-tile');
            platTiles.forEach(t => t.classList.remove('active'));
            const defaultTile = document.querySelector('#platform-selector .platform-tile[data-value="xhs"]') || platTiles[0];
            if (defaultTile) {
                defaultTile.classList.add('active');
                document.getElementById('platform').value = defaultTile.getAttribute('data-value');
            }
        } else {
            singleFields.forEach(f => f.style.display = 'none');
            topicFields.forEach(f => f.style.display = 'block');
            if (topicMonitoringPanel) topicMonitoringPanel.style.display = 'block';
            btnStart.textContent = '开始主题监测';

            // Fetch list & status
            pollTopicStatus();
        }
    }

    if (runModeSelector) {
        const tiles = runModeSelector.querySelectorAll('.platform-tile');
        tiles.forEach(tile => {
            tile.addEventListener('click', () => {
                const val = tile.getAttribute('data-value');
                switchRunMode(val);
            });
        });
    }

    // ---- Search Sort Selection Logic ----
    const sortSelector = document.getElementById('sort-selector');
    const searchSortInput = document.getElementById('search_sort_type');
    if (sortSelector && searchSortInput) {
        const tiles = sortSelector.querySelectorAll('.platform-tile');
        tiles.forEach(tile => {
            tile.addEventListener('click', () => {
                tile.classList.toggle('active');
                const activeTiles = sortSelector.querySelectorAll('.platform-tile.active');
                // Ensure at least one is selected
                if (activeTiles.length === 0) {
                    tile.classList.add('active'); // revert
                    alert('请至少选择一种搜索排序方式！');
                    return;
                }
                const values = Array.from(activeTiles).map(t => t.getAttribute('data-value'));
                searchSortInput.value = values.join(',');
            });
        });
    }

    // ---- Advanced Settings UI Toggle ----
    const crawlerTypeSelect = document.getElementById('crawler_type');
    const advancedSettings = document.getElementById('advanced-settings');
    
    function toggleAdvancedSettings() {
        if (crawlerTypeSelect.value === 'search') {
            advancedSettings.style.display = 'block';
        } else {
            advancedSettings.style.display = 'none';
        }
    }
    
    crawlerTypeSelect.addEventListener('change', toggleAdvancedSettings);
    toggleAdvancedSettings(); // Initial check

    // ---- Clear Database Logic ----
    const btnClearDb = document.getElementById('btn-clear-db');
    if (btnClearDb) {
        btnClearDb.addEventListener('click', async () => {
            if (!confirm('确定要清空数据吗？\n\n将删除已采集的笔记与评论数据；\n作者保险销售画像与帖子发帖时间缓存会永久保留。')) {
                return;
            }
            
            btnClearDb.disabled = true;
            btnClearDb.textContent = '⌛ 正在清除...';
            
            try {
                const response = await fetch('/api/data/clear_database', { method: 'POST' });
                const data = await response.json();
                
                if (response.ok) {
                    if (typeof selectedItems !== 'undefined') {
                        selectedItems.clear();
                        if (typeof updateSelectionCountUI === 'function') {
                            updateSelectionCountUI();
                        }
                    }
                    alert((data && data.message) ? data.message : '数据已清空（作者画像已保留）。');
                    // Refresh data table if currently in query view
                    if (document.getElementById('query').classList.contains('active')) {
                        document.getElementById('table-body').innerHTML = '<tr><td colspan="4" class="text-center">数据库已清空</td></tr>';
                    }
                } else {
                    alert('清除失败: ' + (data.detail || '未知错误'));
                }
            } catch (e) {
                alert('请求失败: ' + e.message);
            } finally {
                btnClearDb.disabled = false;
                btnClearDb.textContent = '🗑️ 清除数据库';
            }
        });
    }

    // ---- Hard Clear ALL Database Logic（真清除：含作者画像与发帖时间缓存）----
    const btnClearAllDb = document.getElementById('btn-clear-all-db');
    if (btnClearAllDb) {
        btnClearAllDb.addEventListener('click', async () => {
            if (!confirm('⚠️ 确定要彻底清除所有数据库吗？\n\n将删除所有表的全部数据，包括：\n· 已采集的笔记与评论\n· 作者保险销售画像与消费潜力\n· 帖子发帖时间缓存\n· 监控任务与流水记录\n\n此操作不可恢复！普通「清除数据库」会保留作者画像与时间缓存，本操作不会保留任何数据。')) {
                return;
            }
            if (!confirm('再次确认：真的要清空全部数据库（真清除）吗？')) {
                return;
            }
            btnClearAllDb.disabled = true;
            btnClearAllDb.textContent = '⌛ 正在彻底清除...';
            if (btnClearDb) btnClearDb.disabled = true;
            try {
                const response = await fetch('/api/data/clear_all_database', { method: 'POST' });
                const data = await response.json();
                if (response.ok) {
                    if (typeof selectedItems !== 'undefined') {
                        selectedItems.clear();
                        if (typeof updateSelectionCountUI === 'function') {
                            updateSelectionCountUI();
                        }
                    }
                    alert((data && data.message) ? data.message : '所有数据库已彻底清空。');
                    if (document.getElementById('query').classList.contains('active')) {
                        document.getElementById('table-body').innerHTML = '<tr><td colspan="4" class="text-center">数据库已彻底清空</td></tr>';
                    }
                } else {
                    alert('清除失败: ' + (data.detail || '未知错误'));
                }
            } catch (e) {
                alert('请求失败: ' + e.message);
            } finally {
                btnClearAllDb.disabled = false;
                btnClearAllDb.textContent = '💣 清除所有数据库（真清除）';
                if (btnClearDb) btnClearDb.disabled = false;
            }
        });
    }

    // ---- Date Initialization (Local Time) ----
    const now = new Date();
    const lastWeek = new Date();
    lastWeek.setDate(now.getDate() - 7);
    
    const formatDateLocal = (date) => {
        const y = date.getFullYear();
        const m = String(date.getMonth() + 1).padStart(2, '0');
        const d = String(date.getDate()).padStart(2, '0');
        return `${y}-${m}-${d}`;
    };

    const formatDateTimeLocal = (date) => {
        const y = date.getFullYear();
        const m = String(date.getMonth() + 1).padStart(2, '0');
        const d = String(date.getDate()).padStart(2, '0');
        const h = String(date.getHours()).padStart(2, '0');
        const min = String(date.getMinutes()).padStart(2, '0');
        return `${y}-${m}-${d}T${h}:${min}`;
    };

    // ---- Crawler Collection Logic ----
    const crawlerForm = document.getElementById('crawler-form');
    const btnStart = document.getElementById('btn-start');
    const btnStop = document.getElementById('btn-stop');
    const summaryCard = document.getElementById('task-summary');
    const summaryStart = document.getElementById('summary-start');
    const summaryEnd = document.getElementById('summary-end');
    const summaryCount = document.getElementById('summary-count');
    const statusText = document.getElementById('crawler-status');

    let lastStatus = 'idle';
    let isUpdatingStatus = false;

    async function updateStatus() {
        if (isUpdatingStatus) return;
        isUpdatingStatus = true;
        try {
            const response = await fetch('/api/crawler/status');
            const data = await response.json();
            
            statusText.textContent = getStatusLabel(data.status);
            statusText.className = `status-${data.status}`;
            
            // Handle Task Summary visibility
            const isStopping = btnStop && btnStop.dataset.stopping === 'true';
            if (data.status === 'running') {
                btnStart.disabled = true;
                if (!isStopping) btnStop.disabled = false;
                if (summaryCard) summaryCard.style.display = 'none';
            } else if (data.status === 'idle') {
                btnStart.disabled = false;
                if (!isStopping) btnStop.disabled = true;
                
                // If it just finished, show the summary
                if (lastStatus === 'running' || lastStatus === 'stopping') {
                    if (summaryCard && data.started_at && data.ended_at) {
                        summaryStart.textContent = formatIso(data.started_at);
                        summaryEnd.textContent = formatIso(data.ended_at);
                        summaryCount.textContent = data.total_collected || 0;
                        summaryCard.style.display = 'block';
                    }
                }
            } else {
                btnStart.disabled = false;
                if (!isStopping) btnStop.disabled = true;
            }
            
            lastStatus = data.status;
        } catch (e) {
            console.error('Failed to poll status:', e);
        } finally {
            isUpdatingStatus = false;
        }
    }

    function getStatusLabel(status) {
        const labels = {
            'idle': '空闲',
            'running': '正在采集...',
            'stopping': '正在停止...',
            'error': '发生错误'
        };
        return labels[status] || status;
    }

    function formatIso(isoStr) {
        if (!isoStr) return '-';
        const date = new Date(isoStr);
        const y = date.getFullYear();
        const m = String(date.getMonth() + 1).padStart(2, '0');
        const d = String(date.getDate()).padStart(2, '0');
        const h = String(date.getHours()).padStart(2, '0');
        const min = String(date.getMinutes()).padStart(2, '0');
        const s = String(date.getSeconds()).padStart(2, '0');
        return `${y}-${m}-${d} ${h}:${min}:${s}`;
    }

    // Poll status every 2 seconds
    setInterval(updateStatus, 2000);
    updateStatus();

    crawlerForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        
        const runMode = document.getElementById('run_mode').value;
        if (runMode === 'single') {
            const platform = document.getElementById('platform').value;
            const type = document.getElementById('crawler_type').value;
            const loginType = document.getElementById('login_type').value;
            const keywords = document.getElementById('keyword').value;
            const maxNotesCount = parseInt(document.getElementById('max_notes_count').value) || 20;
            const startDate = document.getElementById('start_date').value;
            const endDate = document.getElementById('end_date').value;
            const searchSortType = document.getElementById('search_sort_type') ? document.getElementById('search_sort_type').value : 'latest';

            const enableMaxTextLength = document.getElementById('enable_max_text_length') ? document.getElementById('enable_max_text_length').checked : false;
            const maxTextLengthVal = parseInt(document.getElementById('max_text_length_input') ? document.getElementById('max_text_length_input').value : 50) || 50;
            const maxTextLength = enableMaxTextLength ? maxTextLengthVal : 0;

            const mainMandatoryKwInput = document.getElementById('main_mandatory_keyword_input');
            const mainMandatoryKeyword = mainMandatoryKwInput ? mainMandatoryKwInput.value.trim() : '';

            const excludeKwInput = document.getElementById('exclude_keywords_input');
            const excludeKeywords = excludeKwInput ? excludeKwInput.value.trim() : '';

            btnStart.disabled = true;
            btnStop.disabled = false;

            try {
                const response = await fetch('/api/crawler/start', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({
                        platform: platform,
                        crawler_type: type,
                        login_type: loginType,
                        keywords: keywords,
                        max_notes_count: maxNotesCount,
                        start_date: startDate,
                        end_date: endDate,
                        search_sort_type: searchSortType,
                        enable_comments: document.getElementById('enable_comments') ? document.getElementById('enable_comments').checked : true,
                        enable_sub_comments: document.getElementById('enable_sub_comments') ? document.getElementById('enable_sub_comments').checked : false,
                        weibo_exclude_verified_users: document.getElementById('weibo_exclude_verified_users') ? document.getElementById('weibo_exclude_verified_users').checked : true,
                        max_text_length: maxTextLength,
                        main_mandatory_keyword: mainMandatoryKeyword,
                        exclude_keywords: excludeKeywords,
                        enable_peer_filter: document.getElementById('enable_peer_filter') ? document.getElementById('enable_peer_filter').checked : true,
                        peer_filter_action: document.getElementById('peer_filter_action') ? document.getElementById('peer_filter_action').value : 'tag',
                        real_user_keywords: document.getElementById('real_user_keywords_input') ? document.getElementById('real_user_keywords_input').value.trim() : '',
                        peer_author_keywords: document.getElementById('peer_author_keywords_input') ? document.getElementById('peer_author_keywords_input').value.trim() : '',
                        peer_title_keywords: document.getElementById('peer_title_keywords_input') ? document.getElementById('peer_title_keywords_input').value.trim() : '',
                        peer_text_keywords: document.getElementById('peer_text_keywords_input') ? document.getElementById('peer_text_keywords_input').value.trim() : '',
                        peer_emoji_threshold: document.getElementById('peer_emoji_threshold_input') ? parseInt(document.getElementById('peer_emoji_threshold_input').value) || 3 : 3,
                        enable_author_fusion: document.getElementById('enable_author_fusion') ? document.getElementById('enable_author_fusion').checked : false
                    })
                });

                const data = await response.json();
                
                if (!response.ok) {
                    alert('启动失败: ' + (data.detail || '未知错误'));
                    btnStart.disabled = false;
                    btnStop.disabled = true;
                }
            } catch (error) {
                alert('请求错误: ' + error.message);
                btnStart.disabled = false;
                btnStop.disabled = true;
            }
        } else {
            // Topic Mode start logic
            const title = document.getElementById('topic_title').value.trim();
            const keywordsRaw = document.getElementById('topic_keywords').value.trim();
            const platformStr = document.getElementById('platform').value;
            const checkedPlatforms = platformStr.split(',').map(p => p.trim()).filter(p => p);
            
            if (!title) { alert('请输入主题名称！'); return; }
            if (checkedPlatforms.length === 0) { alert('请至少选择一个目标平台！'); return; }
            if (!keywordsRaw) { alert('请输入至少一个关键词！'); return; }
            
            const keywords = keywordsRaw.split(/[,，]/).map(kw => kw.trim()).filter(kw => kw);
            
            const maxNotesCount = document.getElementById('max_notes_count').value;
            const startDate = document.getElementById('start_date').value;
            const endDate = document.getElementById('end_date').value;
            const enableMaxTextLengthTopic = document.getElementById('enable_max_text_length') ? document.getElementById('enable_max_text_length').checked : false;
            const maxTextLengthValTopic = parseInt(document.getElementById('max_text_length_input') ? document.getElementById('max_text_length_input').value : 50) || 50;
            const maxTextLengthTopic = enableMaxTextLengthTopic ? maxTextLengthValTopic : 0;
            const mainMandatoryKwInputTopic = document.getElementById('main_mandatory_keyword_input');
            const mainMandatoryKeywordTopic = mainMandatoryKwInputTopic ? mainMandatoryKwInputTopic.value.trim() : '';
            const excludeKwInputTopic = document.getElementById('exclude_keywords_input');
            const excludeKeywordsTopic = excludeKwInputTopic ? excludeKwInputTopic.value.trim() : '';
            
            btnStart.disabled = true;
            btnStop.disabled = false;
            
            try {
                const response = await fetch('/api/topic/start', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        title: title,
                        platforms: checkedPlatforms,
                        keywords: keywords,
                        crawler_type: 'search',
                        max_notes_count: maxNotesCount ? parseInt(maxNotesCount) : 20,
                        start_date: startDate || "",
                        end_date: endDate || "",
                        weibo_exclude_verified_users: document.getElementById('weibo_exclude_verified_users') ? document.getElementById('weibo_exclude_verified_users').checked : true,
                        max_text_length: maxTextLengthTopic,
                        main_mandatory_keyword: mainMandatoryKeywordTopic,
                        exclude_keywords: excludeKeywordsTopic,
                        enable_peer_filter: document.getElementById('enable_peer_filter') ? document.getElementById('enable_peer_filter').checked : true,
                        peer_filter_action: document.getElementById('peer_filter_action') ? document.getElementById('peer_filter_action').value : 'tag',
                        real_user_keywords: document.getElementById('real_user_keywords_input') ? document.getElementById('real_user_keywords_input').value.trim() : '',
                        peer_author_keywords: document.getElementById('peer_author_keywords_input') ? document.getElementById('peer_author_keywords_input').value.trim() : '',
                        peer_title_keywords: document.getElementById('peer_title_keywords_input') ? document.getElementById('peer_title_keywords_input').value.trim() : '',
                        peer_text_keywords: document.getElementById('peer_text_keywords_input') ? document.getElementById('peer_text_keywords_input').value.trim() : '',
                        peer_emoji_threshold: document.getElementById('peer_emoji_threshold_input') ? parseInt(document.getElementById('peer_emoji_threshold_input').value) || 3 : 3,
                        search_sort_type: document.getElementById('search_sort_type') ? document.getElementById('search_sort_type').value : 'latest',
                        enable_comments: document.getElementById('enable_comments') ? document.getElementById('enable_comments').checked : true,
                        enable_sub_comments: document.getElementById('enable_sub_comments') ? document.getElementById('enable_sub_comments').checked : false
                    })
                });
                
                const data = await response.json();
                if (response.ok) {
                    currentActiveTopicId = data.topic_id;
                    await pollTopicStatus();
                    alert('主题串行监测队列已成功启动！请查看下方实时监测进度。');
                } else {
                    alert('启动失败: ' + (data.detail || '未知错误'));
                    btnStart.disabled = false;
                    btnStop.disabled = true;
                }
            } catch (err) {
                alert('启动发生网络错误: ' + err.message);
                btnStart.disabled = false;
                btnStop.disabled = true;
            }
        }
    });

    btnStop.addEventListener('click', async (e) => {
        if (e) {
            e.preventDefault();
            e.stopPropagation();
        }
        if (btnStop.dataset.stopping === 'true') return;
        btnStop.dataset.stopping = 'true';
        btnStop.disabled = true;
        const originalText = btnStop.textContent;
        btnStop.textContent = '⏳ 正在停止...';

        const runMode = document.getElementById('run_mode').value;
        if (runMode === 'topic' || currentActiveTopicId !== null) {
            try {
                const response = await fetch('/api/topic/stop', { method: 'POST' });
                const data = await response.json();
                if (response.ok) {
                    btnStart.disabled = false;
                    btnStop.disabled = true;
                    currentActiveTopicId = null;
                } else {
                    alert('停止失败: ' + (data.detail || '未知错误'));
                    btnStop.disabled = false;
                }
            } catch (e) {
                alert('停止操作出错: ' + e.message);
                btnStop.disabled = false;
            } finally {
                btnStop.dataset.stopping = 'false';
                btnStop.textContent = originalText;
                await updateStatus();
            }
            return;
        }

        try {
            const response = await fetch('/api/crawler/stop', { method: 'POST' });
            const data = await response.json();
            
            // Reset UI anyway
            btnStart.disabled = false;
            btnStop.disabled = true;
        } catch (e) {
            alert('停止请求失败: ' + e.message);
            btnStart.disabled = false;
            btnStop.disabled = true;
        } finally {
            btnStop.dataset.stopping = 'false';
            btnStop.textContent = originalText;
            await updateStatus();
        }
    });

    // ---- Clear Login State (XHS) ----
    const btnClearLogin = document.getElementById('btn-clear-login');
    if (btnClearLogin) {
        btnClearLogin.addEventListener('click', async () => {
            if (!confirm('确定要清除小红书的登录态与 Cookie 缓存吗？\n清除后需重新登录或重新过扫码/验证。')) {
                return;
            }
            btnClearLogin.disabled = true;
            const originalText = btnClearLogin.innerText;
            btnClearLogin.innerText = '🧹 清除中...';
            try {
                const response = await fetch('/api/crawler/clear_login_state?platform=xhs', {
                    method: 'POST'
                });
                const data = await response.json();
                if (response.ok) {
                    alert('🎉 ' + (data.message || '小红书登录态与 Cookie 缓存已成功重置！'));
                } else {
                    alert('清除失败: ' + (data.detail || '未知错误'));
                }
            } catch (err) {
                alert('清除网络错误: ' + err.message);
            } finally {
                btnClearLogin.disabled = false;
                btnClearLogin.innerText = originalText;
            }
        });
    }

    // ---- Data Query Logic ----
    const queryForm = document.getElementById('query-form');
    const tableHeadRow = document.getElementById('table-head-row');
    const tableBody = document.getElementById('table-body');
    const paginationInfo = document.getElementById('pagination-info');

    const formatTs = (ts) => {
        if (!ts) return '-';
        const date = new Date(ts);
        const y = date.getFullYear();
        const m = String(date.getMonth() + 1).padStart(2, '0');
        const d = String(date.getDate()).padStart(2, '0');
        const h = String(date.getHours()).padStart(2, '0');
        const min = String(date.getMinutes()).padStart(2, '0');
        const s = String(date.getSeconds()).padStart(2, '0');
        return `${y}-${m}-${d} ${h}:${min}:${s}`;
    };

    // 消费潜力：分数渐变（保守口径，-1 表示证据不足/未评估，不显示 0）
    const affluenceColor = (score) => {
        const s = Number(score);
        if (!isFinite(s) || s < 0) return null;
        if (s >= 80) return { bg: '#fee2e2', fg: '#b91c1c', label: '高' };
        if (s >= 60) return { bg: '#ffedd5', fg: '#c2410c', label: '较高' };
        if (s >= 40) return { bg: '#fef9c3', fg: '#a16207', label: '中' };
        return { bg: '#f1f5f9', fg: '#475569', label: '低' };
    };

    const affluenceFormat = (val, row) => {
        const s = Number(val);
        const style = affluenceColor(s);
        const reason = row && row.affluence_reason ? escapeHtml(String(row.affluence_reason)) : '';
        if (!style) {
            return `<span style="color:#94a3b8;font-size:0.78rem;cursor:help;" title="${reason || '证据不足，未评分'}">—</span>`;
        }
        return `<span class="badge" style="background:${style.bg};color:${style.fg};padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:700;white-space:nowrap;cursor:help;display:inline-block;" title="${reason}">${s} · ${style.label}</span>`;
    };

    const affluenceReasonFormat = (val) => {
        const t = String(val || '').trim();
        if (!t) return '<span style="color:#cbd5e1;">-</span>';
        const short = t.length > 24 ? `${t.slice(0, 24)}…` : t;
        return `<div style="min-width:130px;max-width:220px;white-space:normal;word-break:break-word;font-size:0.76rem;color:#334155;cursor:help;" title="${escapeHtml(t)}">${escapeHtml(short)}</div>`;
    };

    // 评论内容：优先用结构化的评论明细渲染，并给每位真买家标出消费潜力
    const commentsCellFormat = (val, row) => {
        const detail = row && Array.isArray(row.comments_detail) ? row.comments_detail : [];
        if (!detail.length) {
            return val ? escapeHtml(String(val)).replace(/\n/g, '<br>') : '-';
        }
        const shown = detail.slice(0, 10).map((c, idx) => {
            const style = affluenceColor(c.affluence_score);
            const badge = style
                ? `<span title="${escapeHtml(String(c.affluence_reason || ''))}" style="margin-left:4px;background:${style.bg};color:${style.fg};padding:0 6px;border-radius:8px;font-size:0.7rem;font-weight:700;">${Number(c.affluence_score)}</span>`
                : '';
            let cts = Number(c.create_time) || 0;
            if (cts > 0 && cts < 100000000000) cts *= 1000;
            const topGap = idx > 0 ? 'margin-top:6px;padding-top:6px;border-top:1px dashed #cbd5e1;' : '';
            return `<div style="${topGap}line-height:1.4;">`
                + `<div style="font-size:0.74rem;color:#0369a1;margin-bottom:2px;">`
                + `<strong style="color:#0f172a;">👤 ${escapeHtml(String(c.nickname || '匿名用户'))}</strong> `
                + `<span style="background:#f1f5f9;color:#475569;padding:0 5px;border-radius:3px;">📍${escapeHtml(String(c.ip_location || '未知'))}</span> `
                + `<span style="color:#94a3b8;">${cts ? escapeHtml(formatTs(cts)) : ''}</span>${badge}`
                + `</div>`
                + `<div style="font-size:0.78rem;color:#1e293b;word-break:break-word;">${escapeHtml(String(c.content || ''))}</div>`
                + `</div>`;
        }).join('');
        const more = detail.length > 10
            ? `<div style="margin-top:4px;color:#94a3b8;font-size:0.72rem;">仅显示最新 10 条</div>`
            : '';
        return shown + more;
    };

    const qualityFormat = (val, row) => {
        const reason = row.quality_reason ? escapeHtml(String(row.quality_reason)) : '';
        if (val === 'real_user') {
            return `<span class="badge" style="background:#dcfce7;color:#15803d;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:600;white-space:nowrap;cursor:help;display:inline-block;" title="${reason}">🎯 真实发声</span>`;
        } else if (val === 'peer_marketing') {
            return `<span class="badge" style="background:#fee2e2;color:#b91c1c;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:600;white-space:nowrap;cursor:help;display:inline-block;" title="${reason}">📢 同行营销</span>`;
        } else {
            return `<span class="badge" style="background:#f1f5f9;color:#64748b;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:500;white-space:nowrap;cursor:help;display:inline-block;" title="${reason}">普通内容</span>`;
        }
    };

    const realVoiceFormat = (val, row) => {
        const flag = (val === null || val === undefined || val === '') ? -1 : Number(val);
        const loc = row.real_user_voice_location ? String(row.real_user_voice_location).trim() : '';
        const aiReason = row.ai_tag_reason ? escapeHtml(String(row.ai_tag_reason)) : '';
        const creatorIsSales = Number(row.creator_is_insurance_sales) === 1;
        if (flag === 1) {
            let displayLoc = loc;
            if (creatorIsSales) {
                if (loc.includes('评论')) {
                    displayLoc = '评论区';
                } else {
                    return `<span class="badge" style="background:#fee2e2;color:#b91c1c;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:600;white-space:nowrap;display:inline-block;" title="博主已标记为保险销售，主帖视为商业引流">否</span>`;
                }
            }
            const label = displayLoc ? `是 (${escapeHtml(displayLoc)})` : '是';
            const isCommentOnly = displayLoc === '评论区';
            const bg = isCommentOnly ? '#e0f2fe' : '#dcfce7';
            const fg = isCommentOnly ? '#0369a1' : '#15803d';
            const icon = isCommentOnly ? '💬' : '🎯';
            return `<span class="badge" style="background:${bg};color:${fg};padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:600;white-space:nowrap;cursor:help;display:inline-block;" title="${aiReason}">${icon} ${label}</span>`;
        } else if (flag === 0) {
            return `<span class="badge" style="background:#f1f5f9;color:#64748b;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:500;white-space:nowrap;cursor:help;display:inline-block;" title="${aiReason}">否</span>`;
        }
        return `<span style="color:#94a3b8;">-</span>`;
    };

    const insuranceSalesFormat = (val, row) => {
        const flag = (val === null || val === undefined || val === '') ? -1 : Number(val);
        const insReason = row.creator_insurance_reason ? escapeHtml(String(row.creator_insurance_reason)) : '';
        const platformEl = document.getElementById('q_platform');
        const platform = String(
            row.platform_type || (platformEl ? platformEl.value : '') || 'xhs'
        ).toLowerCase();
        const canMark = !!row.user_id && platform === 'xhs';
        const uidAttr = escapeHtml(String(row.user_id || ''));
        const nickAttr = escapeHtml(String(row.nickname || ''));
        const markBtn = (action, label, title, bg, border, fg) => canMark
            ? `<button type="button" class="creator-mark-btn" data-uid="${uidAttr}" data-nickname="${nickAttr}"`
              + ` data-platform="${platform}" data-action="${action}" title="${title}"`
              + ` style="margin-left:6px;padding:2px 6px;border-radius:8px;border:1px solid ${border};`
              + `background:${bg};color:${fg};font-size:0.72rem;font-weight:600;cursor:pointer;white-space:nowrap;">${label}</button>`
            : '';
        if (flag === 1) {
            return `<span class="badge" style="background:#fee2e2;color:#b91c1c;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:700;white-space:nowrap;cursor:help;display:inline-block;" title="${insReason}">🚨 是</span>`
                + markBtn('unmark', '撤销标记', '撤销“作者是保险销售”标记（人工修补）', '#fff', '#fecaca', '#b91c1c');
        } else if (flag === 0) {
            return `<span class="badge" style="background:#f0fdf4;color:#15803d;padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:500;white-space:nowrap;cursor:help;display:inline-block;" title="${insReason}">🟢 否</span>`
                + markBtn('mark', '标为销售', '人工标记该作者为保险销售（后期修补）', '#fff7ed', '#fdba74', '#c2410c');
        }
        return `<span style="color:#94a3b8;font-size:0.78rem;" title="${insReason}">未核查</span>`
            + markBtn('mark', '标为销售', '人工标记该作者为保险销售（后期修补）', '#fff7ed', '#fdba74', '#c2410c');
    };

    const INSURANCE_TYPE_STYLE_MAP = {
        '健康险': { bg: '#d1fae5', fg: '#065f46', icon: '💚' },
        '意外险': { bg: '#ffedd5', fg: '#c2410c', icon: '🛡️' },
        '医疗险': { bg: '#dcfce7', fg: '#15803d', icon: '🏥' },
        '寿险': { bg: '#ede9fe', fg: '#5b21b6', icon: '☂️' },
        '投资保险': { bg: '#fef3c7', fg: '#b45309', icon: '💰' },
        '宠物险': { bg: '#fce7f3', fg: '#9d174d', icon: '🐾' },
        '财产险': { bg: '#e0f2fe', fg: '#0369a1', icon: '🏠' },
        '车险': { bg: '#dbeafe', fg: '#1e40af', icon: '🚗' },
        '非保险': { bg: '#f1f5f9', fg: '#64748b', icon: '' },
        '未明确': { bg: '#f1f5f9', fg: '#64748b', icon: '' },
    };

    const insuranceTypeFormat = (val, row) => {
        if (!row || Number(row.has_real_user_voice) !== 1) {
            return `<span style="color:#94a3b8;">-</span>`;
        }
        if (Number(row.creator_is_insurance_sales) === 1
            && !String(row.real_user_voice_location || '').includes('评论')) {
            return `<span style="color:#94a3b8;">-</span>`;
        }
        const raw = (val === null || val === undefined) ? '' : String(val).trim();
        if (!raw || raw === '-') return `<span style="color:#94a3b8;">-</span>`;
        const parts = raw.split(/[、,\/]+/).map(s => s.trim()).filter(Boolean);
        return parts.map(part => {
            const st = INSURANCE_TYPE_STYLE_MAP[part] || { bg: '#eff6ff', fg: '#1d4ed8', icon: '🏷️' };
            const prefix = st.icon ? `${st.icon} ` : '';
            return `<span class="badge" style="background:${st.bg};color:${st.fg};padding:3px 8px;border-radius:12px;font-size:0.78rem;font-weight:600;white-space:nowrap;display:inline-block;margin:1px 2px;">${prefix}${escapeHtml(part)}</span>`;
        }).join('');
    };

    const realVoiceTimesFormat = (val) => {
        const raw = (val || '').trim();
        if (!raw) return `<span style="color:#94a3b8;">-</span>`;
        const lines = raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
        if (!lines.length) return `<span style="color:#94a3b8;">-</span>`;
        return lines.map((ln, idx) => (
            idx === 0
                ? `<div style="color:#dc2626;font-weight:700;font-size:0.78rem;white-space:nowrap;">🕒 ${escapeHtml(ln)}</div>`
                : `<div style="color:#dc2626;font-weight:700;font-size:0.76rem;margin-top:2px;white-space:nowrap;">${escapeHtml(ln)}</div>`
        )).join('');
    };

    const realVoiceCommentsFormat = (val) => {
        if (!val) return `<span style="color:#94a3b8;">-</span>`;
        let list = [];
        if (Array.isArray(val)) {
            list = val;
        } else if (typeof val === 'string') {
            const txt = val.trim();
            if (!txt || txt === '-') return `<span style="color:#94a3b8;">-</span>`;
            try {
                const parsed = JSON.parse(txt);
                if (Array.isArray(parsed)) list = parsed;
            } catch (e) {
                return `<div style="font-size:0.78rem;color:#334155;">${escapeHtml(txt)}</div>`;
            }
        }
        if (!list.length) return `<span style="color:#94a3b8;">-</span>`;
        return list.map((c, idx) => {
            const u = escapeHtml(c.username || '匿名用户');
            const ip = escapeHtml(c.ip_location || '未知');
            const tm = escapeHtml(c.time || '未知时间');
            const body = escapeHtml(c.content || '');
            const topGap = idx > 0 ? 'margin-top:6px;padding-top:6px;border-top:1px dashed #cbd5e1;' : '';
            return `<div style="${topGap}line-height:1.4;">`
                + `<div style="font-size:0.74rem;color:#0369a1;margin-bottom:2px;">`
                + `<strong style="color:#0f172a;">👤 ${u}</strong> `
                + `<span style="background:#f1f5f9;color:#475569;padding:0 5px;border-radius:3px;">📍${ip}</span> `
                + `<span style="color:#dc2626;font-weight:700;">${tm}</span>`
                + `</div>`
                + `<div style="font-size:0.78rem;color:#1e293b;word-break:break-word;">${body}</div>`
                + `</div>`;
        }).join('');
    };

    // Field mapping for different platforms
    const tableMappings = {
        'xhs': [
            { key: '_checkbox', label: '<input type="checkbox" id="check-all-results">' },
            { key: '_idx', label: '序号' },
            { key: 'source_keyword', label: '关键词' },
            { key: 'title', label: '内容' },
            { key: 'comments', label: '评论内容', format: commentsCellFormat },
            { key: 'nickname', label: '作者' },
            { key: 'display_gender', label: '性别' },
            { key: 'display_fans', label: '粉丝量' },
            { key: 'display_ip', label: 'IP属地' },
            { key: 'create_time', label: '发布时间', format: (val) => formatTs(val) },
            { key: 'display_task_time', label: '任务执行时间', format: (val, row) => val || formatTs(row.last_modify_ts) },
            { key: 'liked_count', label: '点赞' },
            { key: 'quality_tag', label: '数据属性', format: qualityFormat },
            { key: 'has_real_user_voice', label: '真实用户声音', format: realVoiceFormat },
            { key: 'insurance_type', label: '保险类型', format: insuranceTypeFormat },
            { key: 'affluence_score', label: '消费潜力', format: affluenceFormat },
            { key: 'affluence_reason', label: '判断原因', format: affluenceReasonFormat },
            { key: 'real_user_voice_times', label: '真实客户发声时间', format: realVoiceTimesFormat },
            { key: 'real_user_voice_comments', label: '真实客户评论内容', format: realVoiceCommentsFormat },
            { key: 'creator_is_insurance_sales', label: '博主是否保险销售', format: insuranceSalesFormat },
            { key: 'note_url', label: '链接', isUrl: true },
            { key: 'display_export_time', label: '上次导出时间' }
        ],
        'dy': [
            { key: '_checkbox', label: '<input type="checkbox" id="check-all-results">' },
            { key: '_idx', label: '序号' },
            { key: 'source_keyword', label: '关键词' },
            { key: 'title', label: '内容' },
            { key: 'comments', label: '评论内容', format: commentsCellFormat },
            { key: 'nickname', label: '作者' },
            { key: 'display_gender', label: '性别' },
            { key: 'display_fans', label: '粉丝量' },
            { key: 'display_ip', label: 'IP属地' },
            { key: 'create_time', label: '发布时间', format: (val) => formatTs(val) },
            { key: 'display_task_time', label: '任务执行时间', format: (val, row) => val || formatTs(row.last_modify_ts) },
            { key: 'liked_count', label: '点赞' },
            { key: 'quality_tag', label: '数据属性', format: qualityFormat },
            { key: 'has_real_user_voice', label: '真实用户声音', format: realVoiceFormat },
            { key: 'insurance_type', label: '保险类型', format: insuranceTypeFormat },
            { key: 'affluence_score', label: '消费潜力', format: affluenceFormat },
            { key: 'affluence_reason', label: '判断原因', format: affluenceReasonFormat },
            { key: 'real_user_voice_times', label: '真实客户发声时间', format: realVoiceTimesFormat },
            { key: 'real_user_voice_comments', label: '真实客户评论内容', format: realVoiceCommentsFormat },
            { key: 'creator_is_insurance_sales', label: '博主是否保险销售', format: insuranceSalesFormat },
            { key: 'aweme_url', label: '链接', isUrl: true },
            { key: 'display_export_time', label: '上次导出时间' }
        ],
        'wb': [
            { key: '_checkbox', label: '<input type="checkbox" id="check-all-results">' },
            { key: '_idx', label: '序号' },
            { key: 'source_keyword', label: '关键词' },
            { key: 'content', label: '内容', format: (val) => (val||'').substring(0, 30) + '...' },
            { key: 'comments', label: '评论内容', format: commentsCellFormat },
            { key: 'nickname', label: '作者' },
            { key: 'display_gender', label: '性别' },
            { key: 'display_fans', label: '粉丝数' },
            { key: 'display_ip', label: 'IP属地' },
            { key: 'create_time', label: '发布时间', format: (val) => formatTs(val) },
            { key: 'display_task_time', label: '任务执行时间', format: (val, row) => val || formatTs(row.last_modify_ts) },
            { key: 'liked_count', label: '点赞' },
            { key: 'quality_tag', label: '数据属性', format: qualityFormat },
            { key: 'has_real_user_voice', label: '真实用户声音', format: realVoiceFormat },
            { key: 'insurance_type', label: '保险类型', format: insuranceTypeFormat },
            { key: 'affluence_score', label: '消费潜力', format: affluenceFormat },
            { key: 'affluence_reason', label: '判断原因', format: affluenceReasonFormat },
            { key: 'real_user_voice_times', label: '真实客户发声时间', format: realVoiceTimesFormat },
            { key: 'real_user_voice_comments', label: '真实客户评论内容', format: realVoiceCommentsFormat },
            { key: 'creator_is_insurance_sales', label: '博主是否保险销售', format: insuranceSalesFormat },
            { key: 'note_url', label: '链接', isUrl: true },
            { key: 'display_export_time', label: '上次导出时间' }
        ],
        'mixed': [
            { key: '_checkbox', label: '<input type="checkbox" id="check-all-results">' },
            { key: '_idx', label: '序号' },
            { key: 'platform_type', label: '平台', format: (val) => {
                const map = {'xhs':'小红书','wb':'微博','dy':'抖音','bili':'B站','ks':'快手','zhihu':'知乎'};
                return map[val] || val;
            }},
            { key: 'source_keyword', label: '关键词' },
            { key: 'title', label: '内容/标题', format: (val, row) => (val || row.content || row.desc || '').substring(0, 20) + '...' },
            { key: 'comments', label: '评论内容', format: commentsCellFormat },
            { key: 'nickname', label: '作者' },
            { key: 'display_gender', label: '性别' },
            { key: 'display_fans', label: '粉丝量' },
            { key: 'display_ip', label: 'IP属地' },
            { key: 'create_time', label: '发布时间', format: (val) => formatTs(val) },
            { key: 'display_task_time', label: '任务执行时间', format: (val, row) => val || formatTs(row.last_modify_ts) },
            { key: 'liked_count', label: '互动' },
            { key: 'quality_tag', label: '数据属性', format: qualityFormat },
            { key: 'has_real_user_voice', label: '真实用户声音', format: realVoiceFormat },
            { key: 'insurance_type', label: '保险类型', format: insuranceTypeFormat },
            { key: 'affluence_score', label: '消费潜力', format: affluenceFormat },
            { key: 'affluence_reason', label: '判断原因', format: affluenceReasonFormat },
            { key: 'real_user_voice_times', label: '真实客户发声时间', format: realVoiceTimesFormat },
            { key: 'real_user_voice_comments', label: '真实客户评论内容', format: realVoiceCommentsFormat },
            { key: 'creator_is_insurance_sales', label: '博主是否保险销售', format: insuranceSalesFormat },
            { key: 'note_url', label: '链接', isUrl: true },
            { key: 'display_export_time', label: '上次导出时间' }
        ]
    };
    
    // Default mapping if not explicitly defined
    const defaultMapping = tableMappings['mixed'];

    let currentQueryPage = 1;
    const itemsPerPage = 50;
    let currentQueryResult = [];

    // Cross-page selection state
    const selectedItems = new Map();

    function getItemKey(item) {
        if (!item) return '';
        const p = item.platform_type || '';
        const nid = item.note_id || '';
        return `${p}_${nid}`;
    }

    function updateSelectionCountUI() {
        const selectionCountEl = document.getElementById('selection-count');
        const deleteSelectedBtn = document.getElementById('btn-delete-selected');
        const count = selectedItems.size;
        if (selectionCountEl) {
            if (count > 0) {
                selectionCountEl.textContent = `已选择 ${count} 条数据`;
                selectionCountEl.style.display = 'inline-block';
            } else {
                selectionCountEl.style.display = 'none';
            }
        }
        if (deleteSelectedBtn) {
            deleteSelectedBtn.textContent = count > 0 ? `🗑️ 删除选中 (${count})` : '🗑️ 删除选中数据';
        }
    }

    function updateHeaderCheckboxState() {
        const checkAllResults = document.getElementById('check-all-results');
        if (!checkAllResults) return;
        const rowCbs = document.querySelectorAll('.row-checkbox');
        if (rowCbs.length === 0) {
            checkAllResults.checked = false;
            return;
        }
        let allChecked = true;
        rowCbs.forEach(cb => {
            if (!cb.checked) allChecked = false;
        });
        checkAllResults.checked = allChecked;
    }

    async function fetchAllMatchingItems() {
        const platform = document.getElementById('q_platform').value;
        const keyword = document.getElementById('q_keyword').value;
        const startTime = document.getElementById('q_start').value;
        const endTime = document.getElementById('q_end').value;
        const orderBy = document.getElementById('q_order_by') ? document.getElementById('q_order_by').value : 'real_voice_desc';
        const qualityTag = document.getElementById('q_quality_tag') ? document.getElementById('q_quality_tag').value : 'all';

        const url = new URL(window.location.origin + '/api/data/sqlite_query');
        url.searchParams.append('platform', platform);
        url.searchParams.append('page', 1);
        url.searchParams.append('limit', 5000);
        if (keyword) url.searchParams.append('keyword', keyword);
        if (startTime) url.searchParams.append('start_time', new Date(startTime).getTime());
        if (endTime) url.searchParams.append('end_time', new Date(endTime).getTime());
        if (orderBy) url.searchParams.append('order_by', orderBy);
        if (qualityTag && qualityTag !== 'all') url.searchParams.append('quality_tag', qualityTag);

        const response = await fetch(url);
        const resData = await response.json();
        return resData.data || [];
    }

    async function performSearch(page = 1) {
        currentQueryPage = page;
        const platform = document.getElementById('q_platform').value;
        const keyword = document.getElementById('q_keyword').value;
        const startTime = document.getElementById('q_start').value;
        const endTime = document.getElementById('q_end').value;
        const orderBy = document.getElementById('q_order_by') ? document.getElementById('q_order_by').value : 'real_voice_desc';
        const qualityTag = document.getElementById('q_quality_tag') ? document.getElementById('q_quality_tag').value : 'all';

        // Construct query URL
        const url = new URL(window.location.origin + '/api/data/sqlite_query');
        url.searchParams.append('platform', platform);
        url.searchParams.append('page', page);
        url.searchParams.append('limit', itemsPerPage);
        if (keyword) url.searchParams.append('keyword', keyword);
        if (startTime) url.searchParams.append('start_time', new Date(startTime).getTime());
        if (endTime) url.searchParams.append('end_time', new Date(endTime).getTime());
        if (orderBy) url.searchParams.append('order_by', orderBy);
        if (qualityTag && qualityTag !== 'all') url.searchParams.append('quality_tag', qualityTag);
        if (orderBy) url.searchParams.append('order_by', orderBy);

        try {
            tableBody.innerHTML = '<tr><td colspan="17" class="text-center">正在汇总各平台数据...</td></tr>';
            console.log('Query URL:', url.toString());
            const response = await fetch(url);
            const resData = await response.json();
            console.log('Query Response:', resData);

            if (!response.ok || resData.error) {
                tableBody.innerHTML = `<tr><td colspan="17" class="text-center log-level-error">${resData.error || '查询失败'}</td></tr>`;
                return;
            }

            const data = resData.data;
            currentQueryResult = data;
            const total = resData.total;
            paginationInfo.textContent = `共 ${total} 条结果`;

            if (!data || data.length === 0) {
                tableBody.innerHTML = '<tr><td colspan="17" class="text-center">没有查到相关数据</td></tr>';
                document.getElementById('prev-page').disabled = true;
                document.getElementById('next-page').disabled = true;
                return;
            }

            // Update pagination UI
            const totalPages = Math.ceil(total / itemsPerPage);
            document.getElementById('current-page-display').textContent = `第 ${currentQueryPage} / ${totalPages || 1} 页`;
            document.getElementById('prev-page').disabled = currentQueryPage <= 1;
            document.getElementById('next-page').disabled = currentQueryPage >= totalPages;

            // Determine which mapping to use
            let mappingKey = platform;
            if (platform.includes(',') || platform === 'all') {
                mappingKey = 'mixed';
            }
            const columns = tableMappings[mappingKey] || defaultMapping;
            tableHeadRow.innerHTML = columns.map(col => `<th>${col.label}</th>`).join('');

            // Render table body
            tableBody.innerHTML = data.map((row, rowIndex) => {
                const cells = columns.map(col => {
                    if (col.key === '_checkbox') {
                        const key = getItemKey(row);
                        const isChecked = selectedItems.has(key) ? 'checked' : '';
                        return `<td class="text-center"><input type="checkbox" class="row-checkbox" data-index="${rowIndex}" ${isChecked}></td>`;
                    }
                    if (col.key === '_idx') {
                        return `<td>${(currentQueryPage - 1) * itemsPerPage + rowIndex + 1}</td>`;
                    }
                    let val = (row[col.key] !== undefined && row[col.key] !== null) ? row[col.key] : '';
                    if (col.format) val = col.format(val, row);
                    if (col.isUrl) {
                        const link = row.note_url || row.aweme_url || row.video_url || '#';
                        return `<td><a href="${link}" target="_blank">查看</a></td>`;
                    }
                    return `<td>${val}</td>`;
                }).join('');
                return `<tr>${cells}</tr>`;
            }).join('');

            // Bind individual row checkboxes
            document.querySelectorAll('.row-checkbox').forEach(cb => {
                cb.addEventListener('change', (e) => {
                    const idx = parseInt(cb.getAttribute('data-index'));
                    const item = currentQueryResult[idx];
                    if (item) {
                        const key = getItemKey(item);
                        if (e.target.checked) {
                            selectedItems.set(key, item);
                        } else {
                            selectedItems.delete(key);
                        }
                        updateSelectionCountUI();
                        updateHeaderCheckboxState();
                    }
                });
            });

            // Bind select-all checkbox change in the header
            const checkAllResults = document.getElementById('check-all-results');
            if (checkAllResults) {
                checkAllResults.addEventListener('change', (e) => {
                    const isChecked = e.target.checked;
                    document.querySelectorAll('.row-checkbox').forEach(cb => {
                        cb.checked = isChecked;
                        const idx = parseInt(cb.getAttribute('data-index'));
                        const item = currentQueryResult[idx];
                        if (item) {
                            const key = getItemKey(item);
                            if (isChecked) {
                                selectedItems.set(key, item);
                            } else {
                                selectedItems.delete(key);
                            }
                        }
                    });
                    updateSelectionCountUI();
                });
            }
            updateHeaderCheckboxState();

        } catch (error) {
            tableBody.innerHTML = `<tr><td colspan="15" class="text-center log-level-error">网络错误: ${error.message}</td></tr>`;
        }
    }

    // 人工标记 / 撤销「作者是保险销售」（查询页后期修补入口）
    document.addEventListener('click', async (e) => {
        const btn = e.target && e.target.closest ? e.target.closest('.creator-mark-btn') : null;
        if (!btn) return;
        e.preventDefault();
        e.stopPropagation();
        if (btn.dataset.busy === '1') return;
        const uid = btn.getAttribute('data-uid') || '';
        const nickname = btn.getAttribute('data-nickname') || '';
        const platform = btn.getAttribute('data-platform') || 'xhs';
        const action = btn.getAttribute('data-action') || 'mark';
        if (!uid) {
            uiToast('该记录缺少作者 ID，无法标记', 'error');
            return;
        }
        const who = nickname || uid;
        const confirmMsg = action === 'mark'
            ? `确认将「${who}」标记为保险销售？\n该作者名下所有笔记会同步改为同行营销。`
            : `确认撤销「${who}」的保险销售标记？\n该作者名下由其导致的同行营销标记会还原为普通内容。`;
        btn.dataset.busy = '1';
        const confirmed = await uiConfirm({
            title: action === 'mark' ? '标记为保险销售' : '撤销保险销售标记',
            message: confirmMsg,
            confirmText: action === 'mark' ? '确认标记' : '确认撤销',
            danger: action === 'mark'
        });
        if (!confirmed) {
            btn.dataset.busy = '';
            return;
        }

        const oldText = btn.textContent;
        btn.disabled = true;
        btn.textContent = '处理中...';
        try {
            const resp = await fetch(window.location.origin + '/api/data/mark_creator_sales', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ platform, user_id: uid, nickname, action })
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || data.success === false) {
                throw new Error(data.detail || data.msg || '标记失败');
            }
            uiToast(data.msg || '操作成功', 'success');
            await performSearch(currentQueryPage);
        } catch (err) {
            uiToast('操作失败: ' + err.message, 'error');
            btn.disabled = false;
            btn.textContent = oldText;
            btn.dataset.busy = '';
        }
    });

    queryForm.addEventListener('submit', (e) => {
        e.preventDefault();
        selectedItems.clear(); // Clear selection on new query
        updateSelectionCountUI();
        performSearch(1);
    });

    const orderByEl = document.getElementById('q_order_by');
    if (orderByEl) {
        orderByEl.addEventListener('change', () => {
            performSearch(1);
        });
    }

    // ---- Toolbar Checkbox & Export Handlers ----
    document.getElementById('btn-select-all').addEventListener('click', async () => {
        const btn = document.getElementById('btn-select-all');
        const originalText = btn.textContent;
        try {
            btn.disabled = true;
            btn.textContent = '⌛ 正在全选...';
            const allItems = await fetchAllMatchingItems();
            selectedItems.clear();
            allItems.forEach(item => {
                selectedItems.set(getItemKey(item), item);
            });
            // Update page checkboxes
            document.querySelectorAll('.row-checkbox').forEach(cb => cb.checked = true);
            const checkAll = document.getElementById('check-all-results');
            if (checkAll) checkAll.checked = true;
            updateSelectionCountUI();
        } catch (e) {
            alert('全选获取数据失败: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.textContent = originalText;
        }
    });

    document.getElementById('btn-select-none').addEventListener('click', () => {
        selectedItems.clear();
        document.querySelectorAll('.row-checkbox').forEach(cb => cb.checked = false);
        const checkAll = document.getElementById('check-all-results');
        if (checkAll) checkAll.checked = false;
        updateSelectionCountUI();
    });

    document.getElementById('btn-select-unexported').addEventListener('click', async () => {
        const btn = document.getElementById('btn-select-unexported');
        const originalText = btn.textContent;
        try {
            btn.disabled = true;
            btn.textContent = '⌛ 正在加载...';
            const allItems = await fetchAllMatchingItems();
            selectedItems.clear();
            allItems.forEach(item => {
                if (!item.last_export_time || item.last_export_time === '-') {
                    selectedItems.set(getItemKey(item), item);
                }
            });
            // Update page checkboxes
            document.querySelectorAll('.row-checkbox').forEach(cb => {
                const idx = parseInt(cb.getAttribute('data-index'));
                const item = currentQueryResult[idx];
                if (item && selectedItems.has(getItemKey(item))) {
                    cb.checked = true;
                } else {
                    cb.checked = false;
                }
            });
            updateHeaderCheckboxState();
            updateSelectionCountUI();
        } catch (e) {
            alert('获取未导出数据失败: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.textContent = originalText;
        }
    });

    const btnSelectRealUsers = document.getElementById('btn-select-real-users');
    if (btnSelectRealUsers) {
        btnSelectRealUsers.addEventListener('click', async () => {
            const originalText = btnSelectRealUsers.textContent;
            try {
                btnSelectRealUsers.disabled = true;
                btnSelectRealUsers.textContent = '⌛ 正在筛选...';
                const allItems = await fetchAllMatchingItems();
                selectedItems.clear();
                let realCount = 0;
                allItems.forEach(item => {
                    if (item.quality_tag === 'real_user') {
                        selectedItems.set(getItemKey(item), item);
                        realCount++;
                    }
                });
                // Update page checkboxes
                document.querySelectorAll('.row-checkbox').forEach(cb => {
                    const idx = parseInt(cb.getAttribute('data-index'));
                    const item = currentQueryResult[idx];
                    if (item && selectedItems.has(getItemKey(item))) {
                        cb.checked = true;
                    } else {
                        cb.checked = false;
                    }
                });
                updateHeaderCheckboxState();
                updateSelectionCountUI();
                if (realCount === 0) {
                    alert('当前查询结果中没有被判定为【真实用户发声】的数据。');
                }
            } catch (e) {
                alert('筛选真实用户数据失败: ' + e.message);
            } finally {
                btnSelectRealUsers.disabled = false;
                btnSelectRealUsers.textContent = originalText;
            }
        });
    }

    // 批量人工标记：把已勾选记录的作者统一标记为保险销售（后期修补）
    const btnMarkCreators = document.getElementById('btn-mark-creators');
    if (btnMarkCreators) {
        btnMarkCreators.addEventListener('click', async () => {
            const items = Array.from(selectedItems.values());
            if (!items.length) {
                alert('请先勾选要标记的记录（目前支持小红书作者）');
                return;
            }
            const authors = new Map();
            let skipped = 0;
            items.forEach((it) => {
                const plat = String(it.platform_type || '').toLowerCase();
                const uid = String(it.user_id || '').trim();
                if ((plat && plat !== 'xhs') || !uid) {
                    skipped += 1;
                    return;
                }
                if (!authors.has(uid)) authors.set(uid, it.nickname || '');
            });
            if (!authors.size) {
                alert('所选记录里没有可标记的小红书作者');
                return;
            }
            const names = Array.from(authors.values()).slice(0, 5).join('、');
            const more = authors.size > 5 ? ' 等' : '';
            const batchConfirmed = await uiConfirm({
                title: '批量标记为保险销售',
                message: `确认将以下 ${authors.size} 位作者标记为保险销售？\n${names}${more}\n\n其名下笔记会同步归为同行营销。`,
                confirmText: '确认标记',
                danger: true
            });
            if (!batchConfirmed) {
                return;
            }

            const originalText = btnMarkCreators.innerHTML;
            btnMarkCreators.disabled = true;
            btnMarkCreators.textContent = '⌛ 标记中...';
            let ok = 0;
            let fail = 0;
            try {
                for (const [uid, nick] of authors) {
                    try {
                        const resp = await fetch('/api/data/mark_creator_sales', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ platform: 'xhs', user_id: uid, nickname: nick, action: 'mark' })
                        });
                        const res = await resp.json().catch(() => ({}));
                        if (resp.ok && res.success !== false) ok += 1;
                        else fail += 1;
                    } catch (e) {
                        fail += 1;
                    }
                }
                uiToast(`标记完成：成功 ${ok} 位作者${fail ? `，失败 ${fail} 位` : ''}${skipped ? `，跳过 ${skipped} 条非小红书/无作者记录` : ''}`, fail ? 'error' : 'success');
                selectedItems.clear();
                updateSelectionCountUI();
                await performSearch(currentQueryPage);
            } finally {
                btnMarkCreators.disabled = false;
                btnMarkCreators.innerHTML = originalText;
            }
        });
    }

    const btnDeleteSelected = document.getElementById('btn-delete-selected');
    if (btnDeleteSelected) {
        btnDeleteSelected.addEventListener('click', async () => {
            if (selectedItems.size === 0) {
                alert('请先勾选要删除的数据！');
                return;
            }
            const count = selectedItems.size;
            if (!confirm(`确定要从数据库中永久删除已勾选的 ${count} 条数据（含关联评论）吗？此操作不可撤销。`)) {
                return;
            }

            const selectedPayload = Array.from(selectedItems.values()).map((it) => ({
                platform_type: it.platform_type || '',
                note_id: it.note_id || ''
            }));
            const originalText = btnDeleteSelected.innerHTML;

            try {
                btnDeleteSelected.disabled = true;
                btnDeleteSelected.textContent = '⌛ 正在删除...';

                const response = await fetch('/api/data/delete_items', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ items: selectedPayload })
                });
                const res = await response.json();

                if (!response.ok || !res.success) {
                    alert('删除失败: ' + (res.detail || res.error || '未知错误'));
                    return;
                }

                selectedItems.clear();
                updateSelectionCountUI();
                alert(res.message || `成功删除 ${res.deleted_notes_count || count} 条记录！`);

                const remainingOnPage = Math.max(0, (currentQueryResult || []).length - (res.deleted_notes_count || 0));
                const nextPageToLoad = (remainingOnPage === 0 && currentQueryPage > 1) ? currentQueryPage - 1 : currentQueryPage;
                await performSearch(nextPageToLoad);
            } catch (e) {
                alert('删除发生网络错误: ' + e.message);
            } finally {
                btnDeleteSelected.disabled = false;
                updateSelectionCountUI();
                if (btnDeleteSelected.textContent === '⌛ 正在删除...') {
                    btnDeleteSelected.innerHTML = originalText;
                }
            }
        });
    }

    document.getElementById('btn-export-excel').addEventListener('click', async () => {
        if (selectedItems.size === 0) {
            alert('请先勾选要导出的数据！');
            return;
        }
        
        const selectedList = Array.from(selectedItems.values());
        const btn = document.getElementById('btn-export-excel');
        const originalText = btn.innerHTML;
        
        try {
            btn.disabled = true;
            btn.innerHTML = '⏳ 正在导出...';
            
            const response = await fetch('/api/data/export_data', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ items: selectedList })
            });
            
            const res = await response.json();
            
            if (!response.ok || res.error || !res.success) {
                alert('导出失败: ' + (res.detail || res.error || '未知错误'));
                return;
            }
            
            // Trigger download
            const link = document.createElement('a');
            link.href = res.url;
            link.download = res.filename;
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            
            alert('数据导出成功，Excel 文件已开始下载！');
            
            // Clear selection since they have been exported
            selectedItems.clear();
            updateSelectionCountUI();
            
            // Refresh search to update the "上次导出时间" column!
            await performSearch(currentQueryPage);
            
        } catch (e) {
            alert('导出发生网络错误: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    });

    document.getElementById('prev-page').addEventListener('click', () => {
        if (currentQueryPage > 1) {
            performSearch(currentQueryPage - 1);
        }
    });

    document.getElementById('next-page').addEventListener('click', () => {
        performSearch(currentQueryPage + 1);
    });

    // ---- History Logic ----
    const historyBody = document.getElementById('history-body');
    const modalDetail = document.getElementById('modal-task-detail');
    const closeDetail = document.getElementById('close-detail');
    let historyTasks = []; // Cache to store tasks
    
    async function fetchHistory() {
        try {
            historyBody.innerHTML = '<tr><td colspan="6" class="text-center">加载中...</td></tr>';
            const res = await fetch('/api/data/collection_history');
            const data = await res.json();
            
            if (!res.ok || data.error) {
                historyBody.innerHTML = `<tr><td colspan="6" class="text-center log-level-error">${data.error || '获取失败'}</td></tr>`;
                return;
            }
            
            if (!data.data || data.data.length === 0) {
                historyBody.innerHTML = '<tr><td colspan="6" class="text-center">暂无采集历史记录</td></tr>';
                return;
            }
            
            historyTasks = data.data; // Update cache
            
            historyBody.innerHTML = data.data.map((item, index) => {
                const keyword = item.keyword || '-';
                const firstLine = (item.logs || '').split('\n')[0];
                const statsMatch = firstLine.match(/New: (\d+), Updated: (\d+), Duplicates: (\d+)/);
                const ipMatch = (item.logs || '').match(/IP: ([^|\n]+)/);
                let statsHtml = '';
                if (statsMatch) {
                    const [_, n, u, d] = statsMatch;
                    if (parseInt(n) > 0) statsHtml += `<span class="badge badge-success">新:${n}</span> `;
                    if (parseInt(u) > 0) statsHtml += `<span class="badge badge-warning">更:${u}</span> `;
                    if (parseInt(d) > 0) statsHtml += `<span class="badge badge-secondary">重:${d}</span> `;
                }
                if (ipMatch) {
                    statsHtml += `<span class="badge" title="出口IP" style="background:#f0f9ff;color:#0284c7;border:1px solid #bae6fd;font-size:0.75rem;padding:2px 5px;border-radius:4px;margin-top:2px;display:inline-block;">🌐 ${ipMatch[1].trim()}</span>`;
                }
                
                return `
                <tr>
                    <td>${item.platform.toUpperCase()}</td>
                    <td>${item.crawler_type}</td>
                    <td><span title="${keyword.replace(/"/g, '&quot;')}">${keyword.substring(0, 20)}${keyword.length > 20 ? '...' : ''}</span></td>
                    <td>${item.start_time}</td>
                    <td>
                        <span class="status-badge status-${item.status}">${item.status}</span>
                        <div style="margin-top:4px">${statsHtml}</div>
                    </td>
                    <td style="white-space: nowrap;">
                        <button class="btn-detail" data-index="${index}">详情</button>
                        <button class="btn-delete-task" data-task-id="${item.id}" data-index="${index}">删除</button>
                    </td>
                </tr>
                `;
            }).join('');
        } catch (e) {
            historyBody.innerHTML = `<tr><td colspan="6" class="text-center log-level-error">网络错误: ${e.message}</td></tr>`;
        }
    }

    // Modal Logic
    async function openTaskDetail(item) {
        document.getElementById('detail-platform').innerText = (item.platform || '').toUpperCase();
        document.getElementById('detail-keyword').innerText = item.keyword || '-';
        document.getElementById('detail-count').innerText = item.total_count || 0;
        document.getElementById('detail-time').innerText = `${item.start_time || '-'} ~ ${item.end_time || '-'}`;
        
        const ipMatch = (item.logs || '').match(/IP: ([^|\n]+)/);
        const detailIpEl = document.getElementById('detail-ip');
        if (detailIpEl) {
            detailIpEl.innerText = ipMatch ? ipMatch[1].trim() : '-';
        }
        
        const resultsBody = document.getElementById('detail-results-body');
        resultsBody.innerHTML = '<tr><td colspan="10" class="text-center">正在加载抓取成果...</td></tr>';
        
        modalDetail.style.display = 'block';
        
        // Fetch Results
        try {
            const res = await fetch(`/api/data/task_results/${item.id}`);
            const data = await res.json();
            if (data.data && data.data.length > 0) {
                resultsBody.innerHTML = data.data.map(row => {
                    const safeLink = row.link && row.link !== '#' ? row.link : '';
                    const titleHtml = safeLink
                        ? `<a href="${esc(safeLink)}" target="_blank" rel="noopener noreferrer" title="点击跳转原帖" style="color:#2563eb;text-decoration:none;border-bottom:1px dashed #93c5fd;cursor:pointer;">${esc(row.content)}</a>`
                        : esc(row.content);
                    return `
                    <tr>
                        <td>${row.index}</td>
                        <td title="${esc(row.content)}">${titleHtml}</td>
                        <td>${esc(row.nickname)}</td>
                        <td>${row.gender}</td>
                        <td>${row.fans}</td>
                        <td>${row.ip}</td>
                        <td>${row.create_time || '-'}</td>
                        <td>${row.stats}</td>
                        <td>${(row.comments || '-').replace(/\n/g, '<br>')}</td>
                        <td>${safeLink ? `<a href="${esc(safeLink)}" target="_blank" rel="noopener noreferrer" class="link-btn">打开</a>` : '-'}</td>
                    </tr>
                `;}).join('');
            } else {
                resultsBody.innerHTML = '<tr><td colspan="10" class="text-center">该任务未捕获到新成果（可能数据已存在或不在时间范围内）</td></tr>';
            }
        } catch (e) {
            resultsBody.innerHTML = `<tr><td colspan="10" class="text-center log-level-error">加载结果失败: ${e.message}</td></tr>`;
        }
    }

    // Delegate click events for history body
    historyBody.addEventListener('click', async (e) => {
        if (e.target.classList.contains('btn-detail')) {
            const index = e.target.getAttribute('data-index');
            const item = historyTasks[index];
            if (item) openTaskDetail(item);
        } else if (e.target.classList.contains('btn-delete-task')) {
            const taskId = e.target.getAttribute('data-task-id');
            const index = e.target.getAttribute('data-index');
            const item = historyTasks[index] || {};
            const plat = (item.platform || '').toUpperCase();
            const kw = item.keyword || '无关键词';

            const confirmed = confirm(`⚠️ 确认删除采集记录？\n\n任务编号: #${taskId}\n平台: ${plat}\n关键词: ${kw}\n时间: ${item.start_time || '-'}\n\n该操作将精准清理本次采集的相关数据与日志文件，且不可恢复！`);
            if (!confirmed) return;

            const btn = e.target;
            btn.disabled = true;
            btn.innerText = '删除中...';

            try {
                const res = await fetch(`/api/data/collection_history/${taskId}`, {
                    method: 'DELETE'
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    alert(data.message || '删除成功');
                    await fetchHistory();
                } else {
                    alert('删除失败: ' + (data.detail || data.error || '未知错误'));
                    btn.disabled = false;
                    btn.innerText = '删除';
                }
            } catch (err) {
                alert('网络错误: ' + err.message);
                btn.disabled = false;
                btn.innerText = '删除';
            }
        }
    });

    closeDetail.onclick = () => modalDetail.style.display = 'none';
    window.onclick = (event) => {
        if (event.target == modalDetail) modalDetail.style.display = 'none';
    }

    // ==========================================
    // ============ 主题监测模块 (Topic) ============
    // ==========================================
    const btnAnalyzeTopic = document.getElementById('btn-analyze-topic');
    const topicStatusBadge = document.getElementById('topic-status-badge');
    const topicProgressBarContainer = document.getElementById('topic-progress-bar-container');
    const topicProgressBar = document.getElementById('topic-progress-bar');
    const topicProgressText = document.getElementById('topic-progress-text');
    const topicSubtasksBody = document.getElementById('topic-subtasks-body');

    let currentActiveTopicId = null;

    // 1. AI 智能拓词
    if (btnAnalyzeTopic) {
        btnAnalyzeTopic.addEventListener('click', async () => {
            const title = document.getElementById('topic_title').value.trim();
            if (!title) {
                alert('请先输入监测主题名称！');
                return;
            }
            btnAnalyzeTopic.disabled = true;
            btnAnalyzeTopic.innerHTML = '✨ 智能拓展中...';
            try {
                const response = await fetch('/api/topic/analyze', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ title: title })
                });
                const data = await response.json();
                if (response.ok && data.keywords) {
                    document.getElementById('topic_keywords').value = data.keywords.join(', ');
                } else {
                    alert('拓词失败: ' + (data.detail || '未知错误'));
                }
            } catch (e) {
                alert('拓词发生网络错误: ' + e.message);
            } finally {
                btnAnalyzeTopic.disabled = false;
                btnAnalyzeTopic.innerHTML = '✨ AI 智能拓词';
            }
        });
    }



    // 3. 展现单个主题任务子任务明细
    async function showTopicDetail(topicId) {
        try {
            const response = await fetch(`/api/topic/detail/${topicId}`);
            const data = await response.json();
            if (!response.ok) {
                alert('获取主题详情失败: ' + (data.detail || '网络错误'));
                return;
            }
            
            // Map status maps
            const statusMap = {
                'pending': '⏳ 等待中', 'running': '🔄 进行中', 
                'completed': '✅ 成功', 'failed': '❌ 失败'
            };

            const sortLabelMap = { 'latest': '最新', 'general': '综合', 'popular': '热门' };
            // Render right subtasks body
            topicSubtasksBody.innerHTML = data.subtasks.map((s, idx) => {
                const statusLabel = statusMap[s.status] || s.status;
                const runStatusClass = s.status === 'running' ? 'status-running' : `status-${s.status}`;
                const sortLabel = sortLabelMap[s.search_sort_type] || s.search_sort_type || '最新';
                return `
                    <tr>
                        <td>${idx + 1}</td>
                        <td><span class="badge badge-secondary">${s.platform.toUpperCase()}</span></td>
                        <td><span class="badge" style="background:#eef2ff; color:#4f46e5; border:1px solid #c7d2fe; padding:2px 6px; border-radius:4px; font-size:0.8rem;">${sortLabel}</span></td>
                        <td>${s.keyword}</td>
                        <td><span class="status-badge ${runStatusClass}">${statusLabel}</span></td>
                        <td>${s.collected_count}</td>
                    </tr>
                `;
            }).join('');

            // Render status header on top right
            const overallStatusMap = {
                'pending': '等待中', 'running': '正在监测...', 
                'completed': '任务完成', 'error': '发生错误', 'stopped': '已停止'
            };
            topicStatusBadge.textContent = overallStatusMap[data.topic.status] || data.topic.status;
            topicStatusBadge.className = `status-badge status-${data.topic.status}`;

            // Progress bar calculation
            const total = data.subtasks.length;
            const completed = data.subtasks.filter(s => s.status === 'completed' || s.status === 'failed').length;
            const percent = total > 0 ? Math.round((completed / total) * 100) : 0;
            
            topicProgressBarContainer.style.display = 'block';
            topicProgressBar.style.width = `${percent}%`;
            topicProgressText.textContent = `已完成 ${completed} / ${total} 轮 (${percent}%)`;

        } catch (e) {
            console.error('加载监测明细出错:', e);
        }
    }

    // 4. 轮询当前运行的主题任务进度
    let isPollingTopicStatus = false;
    async function pollTopicStatus() {
        if (isPollingTopicStatus) return;
        isPollingTopicStatus = true;
        try {
            const response = await fetch('/api/topic/status');
            const data = await response.json();
            
            if (response.ok && data.active) {
                currentActiveTopicId = data.topic_id;
                
                // Auto-switch view to topic mode if running
                const runMode = document.getElementById('run_mode').value;
                if (runMode !== 'topic') {
                    switchRunMode('topic');
                }
                
                btnStart.disabled = true;
                btnStop.disabled = false;
                
                // Load details
                await showTopicDetail(currentActiveTopicId);
            } else {
                // No active task running
                if (currentActiveTopicId !== null) {
                    currentActiveTopicId = null;
                    
                    const runMode = document.getElementById('run_mode').value;
                    if (runMode === 'topic') {
                        btnStart.disabled = false;
                        btnStop.disabled = true;
                    }
                }
            }
        } catch (e) {
            console.error('轮询主题状态出错:', e);
        } finally {
            isPollingTopicStatus = false;
        }
    }
    
    // Background polling
    setInterval(pollTopicStatus, 3000);
    pollTopicStatus();

    // Load history when clicking history nav
    document.querySelector('[data-target="history"]').addEventListener('click', fetchHistory);

    // ==========================================
    // Filter Records (过滤记录查询) Logic
    // ==========================================
    let filterCurrentPage = 1;
    const filterPageSize = 20;
    let filterTotalRecords = 0;

    const platformLabels = {
        'xhs': '📕 小红书',
        'xiaohongshu': '📕 小红书',
        'wb': '👁️ 微博',
        'weibo': '👁️ 微博',
        'dy': '🎵 抖音',
        'douyin': '🎵 抖音',
        'bili': '📺 B站',
        'bilibili': '📺 B站',
        'ks': '🎬 快手',
        'kuaishou': '🎬 快手',
        'tieba': '💬 贴吧',
        'zhihu': '💡 知乎'
    };

    function getFilterTypeBadge(type) {
        switch (type) {
            case 'verified_user':
                return '<span class="filter-badge badge-verified">👑 大V认证</span>';
            case 'text_length':
                return '<span class="filter-badge badge-length">📏 字数超限</span>';
            case 'exclude_keyword':
                return '<span class="filter-badge badge-exclude">🚫 命中排除词</span>';
            case 'mandatory_keyword':
                return '<span class="filter-badge badge-mandatory">🔑 缺失必含词</span>';
            default:
                return `<span class="filter-badge" style="background:#f1f5f9; color:#475569;">${type || '其他'}</span>`;
        }
    }

    async function loadFilterTasks() {
        const selectEl = document.getElementById('filter-task-select');
        if (!selectEl) return;

        const currentVal = selectEl.value;
        try {
            const resp = await fetch('/api/data/filter_tasks');
            const data = await resp.json();
            const tasks = data.tasks || [];

            selectEl.innerHTML = '<option value="">🔄 全部任务 (所有采集批次)</option>';
            tasks.forEach(t => {
                const opt = document.createElement('option');
                opt.value = t.task_id;
                const pName = platformLabels[t.platform] || t.platform || '未知平台';
                const timeStr = t.start_time ? ` | ${t.start_time}` : '';
                const kwStr = t.keyword ? ` [${t.keyword}]` : '';
                opt.textContent = `任务 #${t.task_id} | ${pName}${kwStr}${timeStr} (已过滤 ${t.filter_count} 条)`;
                selectEl.appendChild(opt);
            });

            if (currentVal) {
                selectEl.value = currentVal;
            }
        } catch (err) {
            console.error('加载过滤任务列表失败:', err);
        }
    }

    async function loadFilterRecords(page = 1) {
        filterCurrentPage = page;
        const tbody = document.getElementById('filter-table-body');
        if (!tbody) return;

        tbody.innerHTML = '<tr><td colspan="9" class="text-center">正在加载过滤记录...</td></tr>';

        const taskId = document.getElementById('filter-task-select') ? document.getElementById('filter-task-select').value : '';
        const platform = document.getElementById('filter-platform-select') ? document.getElementById('filter-platform-select').value : 'all';
        const filterType = document.getElementById('filter-type-select') ? document.getElementById('filter-type-select').value : 'all';
        const searchKw = document.getElementById('filter-search-input') ? document.getElementById('filter-search-input').value.trim() : '';

        const params = new URLSearchParams({
            page: page,
            page_size: filterPageSize
        });

        if (taskId) params.append('task_id', taskId);
        if (platform && platform !== 'all') params.append('platform', platform);
        if (filterType && filterType !== 'all') params.append('filter_type', filterType);
        if (searchKw) params.append('keyword', searchKw);

        try {
            const resp = await fetch(`/api/data/filter_records?${params.toString()}`);
            const data = await resp.json();

            if (!resp.ok) {
                tbody.innerHTML = `<tr><td colspan="9" class="text-center" style="color:red;">加载失败: ${data.detail || '未知错误'}</td></tr>`;
                return;
            }

            const items = data.items || [];
            filterTotalRecords = data.total || 0;
            const stats = data.stats || {};

            // Update stats bar
            document.getElementById('stat-total').textContent = `总计: ${filterTotalRecords} 条`;
            document.getElementById('stat-verified').textContent = `👑 大V: ${stats.verified_user || 0} 条`;
            document.getElementById('stat-length').textContent = `📏 字数: ${stats.text_length || 0} 条`;
            document.getElementById('stat-exclude').textContent = `🚫 排除词: ${stats.exclude_keyword || 0} 条`;
            document.getElementById('stat-mandatory').textContent = `🔑 缺失必含词: ${stats.mandatory_keyword || 0} 条`;

            if (items.length === 0) {
                tbody.innerHTML = '<tr><td colspan="9" class="text-center">暂无符合条件的过滤记录</td></tr>';
            } else {
                tbody.innerHTML = '';
                const startIdx = (page - 1) * filterPageSize;

                items.forEach((item, idx) => {
                    const tr = document.createElement('tr');
                    const pName = platformLabels[item.platform] || item.platform || '未知';
                    const taskLabel = item.task_id ? `任务 #${item.task_id}` : '未分配任务';
                    const titleText = item.title ? `<div style="font-weight:600; color:#1e293b; margin-bottom:3px;">${escapeHtml(item.title)}</div>` : '';
                    const contentSnippet = item.content ? `<div style="color:#64748b; font-size:0.85rem; line-height:1.4;">${escapeHtml(item.content.length > 80 ? item.content.slice(0, 80) + '...' : item.content)}</div>` : '<span style="color:#94a3b8;">无正文</span>';
                    const urlLink = item.note_url ? `<a href="${item.note_url}" target="_blank" class="btn btn-secondary-outline btn-sm" style="padding:2px 6px; font-size:0.8rem; text-decoration:none;">🔗 查看</a>` : '-';
                    const nick = item.nickname || item.user_id || '-';

                    tr.innerHTML = `
                        <td>${startIdx + idx + 1}</td>
                        <td>
                            <div style="font-weight:600; font-size:0.85rem; color:#475569;">${taskLabel}</div>
                            <div style="font-size:0.82rem; color:#64748b;">${pName}</div>
                        </td>
                        <td>${getFilterTypeBadge(item.filter_type)}</td>
                        <td>
                            <div class="filter-reason-box">${escapeHtml(item.filter_reason || '-')}</div>
                        </td>
                        <td>
                            <span style="font-weight:500; color:#334155;">${escapeHtml(nick)}</span>
                        </td>
                        <td>
                            ${titleText}
                            ${contentSnippet}
                        </td>
                        <td style="font-size:0.82rem; color:#64748b; white-space:nowrap;">${item.create_time || '-'}</td>
                        <td style="font-size:0.82rem; color:#64748b; white-space:nowrap;">${item.filter_time || '-'}</td>
                        <td class="text-center">${urlLink}</td>
                    `;
                    tbody.appendChild(tr);
                });
            }

            // Update pagination
            const totalPages = Math.ceil(filterTotalRecords / filterPageSize) || 1;
            document.getElementById('filter-pagination-info').textContent = `显示第 ${(page - 1) * filterPageSize + 1} - ${Math.min(page * filterPageSize, filterTotalRecords)} 条，共 ${filterTotalRecords} 条记录`;
            document.getElementById('filter-current-page-display').textContent = `第 ${page} / ${totalPages} 页`;
            document.getElementById('filter-prev-page').disabled = page <= 1;
            document.getElementById('filter-next-page').disabled = page >= totalPages;

        } catch (err) {
            console.error('查询过滤记录出错:', err);
            tbody.innerHTML = `<tr><td colspan="9" class="text-center" style="color:red;">网络错误: ${err.message}</td></tr>`;
        }
    }

    function escapeHtml(str) {
        if (!str) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    // Filter controls event listeners
    const filtersNav = document.querySelector('[data-target="filters"]');
    if (filtersNav) {
        filtersNav.addEventListener('click', () => {
            loadFilterTasks();
            loadFilterRecords(1);
        });
    }

    const btnFilterQuery = document.getElementById('btn-filter-query');
    if (btnFilterQuery) btnFilterQuery.addEventListener('click', () => loadFilterRecords(1));

    const btnFilterRefresh = document.getElementById('btn-filter-refresh');
    if (btnFilterRefresh) {
        btnFilterRefresh.addEventListener('click', async () => {
            await loadFilterTasks();
            await loadFilterRecords(filterCurrentPage);
        });
    }

    const taskSelect = document.getElementById('filter-task-select');
    if (taskSelect) taskSelect.addEventListener('change', () => loadFilterRecords(1));

    const platformSelect = document.getElementById('filter-platform-select');
    if (platformSelect) platformSelect.addEventListener('change', () => loadFilterRecords(1));

    const typeSelect = document.getElementById('filter-type-select');
    if (typeSelect) typeSelect.addEventListener('change', () => loadFilterRecords(1));

    const searchInput = document.getElementById('filter-search-input');
    if (searchInput) {
        searchInput.addEventListener('keyup', (e) => {
            if (e.key === 'Enter') loadFilterRecords(1);
        });
    }

    const filterPrevPage = document.getElementById('filter-prev-page');
    if (filterPrevPage) {
        filterPrevPage.addEventListener('click', () => {
            if (filterCurrentPage > 1) loadFilterRecords(filterCurrentPage - 1);
        });
    }

    const filterNextPage = document.getElementById('filter-next-page');
    if (filterNextPage) {
        filterNextPage.addEventListener('click', () => {
            loadFilterRecords(filterCurrentPage + 1);
        });
    }

    const btnFilterClear = document.getElementById('btn-filter-clear');
    if (btnFilterClear) {
        btnFilterClear.addEventListener('click', async () => {
            const taskId = document.getElementById('filter-task-select').value;
            const msg = taskId ? `确定要清空任务 #${taskId} 的所有过滤记录吗？` : '确定要清空全部任务的所有过滤记录吗？此操作不可逆！';
            if (!confirm(msg)) return;

            try {
                const url = taskId ? `/api/data/filter_records/clear?task_id=${taskId}` : '/api/data/filter_records/clear';
                const resp = await fetch(url, { method: 'POST' });
                const data = await resp.json();
                if (resp.ok) {
                    alert(`已成功清除 ${data.deleted_count} 条过滤记录！`);
                    await loadFilterTasks();
                    await loadFilterRecords(1);
                } else {
                    alert('清空失败: ' + (data.detail || '未知错误'));
                }
            } catch (e) {
                alert('请求发生错误: ' + e.message);
            }
        });
    }

    // ---- Reset & Clear Rule Inputs Logic ----
    const defaultRules = {
        real_user_keywords: "广告勿扰, 推销勿来, 广告勿来, 拒绝推销, 中介勿扰, 业务员勿扰, 广告勿进, 求推荐, 真诚发问, 帮忙看看, 大家看看, 纠结, 现身说法, 说下感受, 正颌手术, 肠胃镜, 拼团还差人, 有人拼",
        peer_author_keywords: "保险, 规划, 顾问, 经纪, 诊所, 学堂, 带病体, 团队, 产险, 寿险, 代理, 说保, 话保, 话bx, 财富管理, 大童, 小雨伞, 银保众联, PA, ℡, 微信号",
        peer_title_keywords: "全网最细, 一张图, 一图, 保姆级, 最全, 避坑, 深度解读, 深度解析, 横向对比, 盘点, 别乱买, 建议等等, 幸亏没买, 后背一凉, 办卡送, 送宠物险, 送险, 福瑞版, 她享保, 好孕安康, 慢病百万医",
        peer_text_keywords: "评论区留言办卡, 私信我, 找我, 滴滴我, 快来联系, 出单, 家庭单多人多折, 除五类严重既往症, 万内赔付, 保险行业信息差, 保险同业, 做父母的，求的就是一份踏实安心, 趁早规划.*被拒保, 清凉一夏平安伴, 贵州学平险, 免健告百万医疗",
        peer_emoji_threshold: 3
    };

    const btnResetRules = document.getElementById('btn-reset-rules');
    if (btnResetRules) {
        btnResetRules.addEventListener('click', () => {
            if (!confirm('确定将所有过滤规则词恢复为系统预设推荐值吗？')) return;
            const elReal = document.getElementById('real_user_keywords_input');
            const elAuthor = document.getElementById('peer_author_keywords_input');
            const elTitle = document.getElementById('peer_title_keywords_input');
            const elText = document.getElementById('peer_text_keywords_input');
            const elEmoji = document.getElementById('peer_emoji_threshold_input');
            if (elReal) elReal.value = defaultRules.real_user_keywords;
            if (elAuthor) elAuthor.value = defaultRules.peer_author_keywords;
            if (elTitle) elTitle.value = defaultRules.peer_title_keywords;
            if (elText) elText.value = defaultRules.peer_text_keywords;
            if (elEmoji) elEmoji.value = defaultRules.peer_emoji_threshold;
        });
    }

    const btnClearRules = document.getElementById('btn-clear-rules');
    if (btnClearRules) {
        btnClearRules.addEventListener('click', () => {
            if (!confirm('确定要清空所有输入框的过滤规则词吗？')) return;
            const elReal = document.getElementById('real_user_keywords_input');
            const elAuthor = document.getElementById('peer_author_keywords_input');
            const elTitle = document.getElementById('peer_title_keywords_input');
            const elText = document.getElementById('peer_text_keywords_input');
            if (elReal) elReal.value = '';
            if (elAuthor) elAuthor.value = '';
            if (elTitle) elTitle.value = '';
            if (elText) elText.value = '';
        });
    }

    // ==========================================
    // ---- 📡 实时监控与 126 邮件推送前端交互 ----
    // ==========================================
    const btnTestEmail = document.getElementById('btn-test-email');
    const btnTestEmailTop = document.getElementById('btn-monitor-test-email-top');
    const monitorEmailConfigBox = document.getElementById('monitor-email-config-box');
    const monitorTestEmailResult = document.getElementById('monitor-test-email-result');
    const monitorForm = document.getElementById('monitor-form');
    const btnStartMonitor = document.getElementById('btn-start-monitor');
    const btnStopMonitor = document.getElementById('btn-stop-monitor');
    const btnResumeMonitor = document.getElementById('btn-resume-monitor');
    const btnRefreshMonitorLogs = document.getElementById('btn-refresh-monitor-logs');
    const monitorNav = document.querySelector('[data-target="monitor"]');

    let monitorPollTimer = null;
    let isTestingEmail = false;

    // ---- 备用轮巡发件箱池动态行组件 ----
    const senderPoolRowsEl = document.getElementById('monitor-sender-pool-rows');
    const senderPoolHiddenEl = document.getElementById('monitor_sender_pool');
    const senderPoolBadgeEl = document.getElementById('sender-pool-count-badge');
    const btnAddSenderRow = document.getElementById('btn-add-sender-row');
    const btnToggleBulkPaste = document.getElementById('btn-toggle-bulk-sender-paste');
    const senderBulkBoxEl = document.getElementById('monitor-sender-bulk-box');
    const senderBulkInputEl = document.getElementById('monitor_sender_pool_bulk');
    const btnApplyBulkSender = document.getElementById('btn-apply-bulk-sender');
    const btnCancelBulkSender = document.getElementById('btn-cancel-bulk-sender');
    const SENDER_POOL_STORAGE_KEY = 'mc_monitor_sender_pool_v1';

    function parseSenderPoolLines(rawText) {
        return String(rawText || '')
            .split(/[\r\n;；]+/)
            .map(s => s.trim())
            .filter(Boolean)
            .map((line) => {
                const m = line.match(/^([^\s,:|｜]+@[^\s,:|｜]+)[\s,:|｜]+(.+)$/);
                if (m) return { email: m[1].trim(), auth: m[2].trim() };
                if (line.includes('@')) return { email: line, auth: '' };
                return null;
            })
            .filter(Boolean);
    }

    function refreshSenderPoolLabelsAndSync() {
        if (!senderPoolRowsEl) return;
        const rows = Array.from(senderPoolRowsEl.querySelectorAll('.sender-pool-row'));
        const validPairs = [];
        const savedPairs = [];
        rows.forEach((row, idx) => {
            const lbl = row.querySelector('.sender-pool-row-label');
            if (lbl) lbl.textContent = `备用 ${idx + 1}`;
            const emailInput = row.querySelector('.sender-pool-email-input');
            const authInput = row.querySelector('.sender-pool-auth-input');
            const emailVal = (emailInput.value || '').trim();
            const authVal = (authInput.value || '').trim();
            if (emailVal && authVal) {
                validPairs.push(`${emailVal},${authVal}`);
                savedPairs.push(`${emailVal},${authVal}`);
                authInput.style.borderColor = '';
            } else if (emailVal) {
                savedPairs.push(emailVal);
                authInput.style.borderColor = '#f59e0b';
            } else {
                authInput.style.borderColor = '';
            }
        });
        if (senderPoolHiddenEl) senderPoolHiddenEl.value = validPairs.join('\n');
        try {
            localStorage.setItem(SENDER_POOL_STORAGE_KEY, savedPairs.join('\n'));
        } catch (e) {}
        if (senderPoolBadgeEl) {
            if (validPairs.length > 0) {
                senderPoolBadgeEl.textContent = `主邮箱 + ${validPairs.length} 个备用（共 ${validPairs.length + 1} 个轮巡）`;
                senderPoolBadgeEl.style.background = '#dcfce7';
                senderPoolBadgeEl.style.color = '#15803d';
            } else {
                senderPoolBadgeEl.textContent = '当前仅 1 个主邮箱';
                senderPoolBadgeEl.style.background = '#eff6ff';
                senderPoolBadgeEl.style.color = '#2563eb';
            }
        }
    }

    function createSenderPoolRow(email = '', auth = '') {
        if (!senderPoolRowsEl) return;
        const row = document.createElement('div');
        row.className = 'sender-pool-row';
        row.innerHTML = `
            <span class="sender-pool-row-label">备用</span>
            <input type="text" class="sender-pool-email-input" placeholder="备用发件邮箱（如 backup@126.com / @163.com）" value="${escapeHtml(email)}" autocomplete="off">
            <div class="sender-pool-auth-wrap">
                <input type="password" class="sender-pool-auth-input" placeholder="对应邮箱 SMTP 专用授权码" value="${escapeHtml(auth)}" autocomplete="new-password">
                <button type="button" class="sender-pool-eye-btn" title="显示/隐藏授权码">👁️</button>
            </div>
            <button type="button" class="sender-pool-remove-btn">🗑️ 删除</button>
        `;
        const emailInput = row.querySelector('.sender-pool-email-input');
        const authInput = row.querySelector('.sender-pool-auth-input');
        const eyeBtn = row.querySelector('.sender-pool-eye-btn');
        const removeBtn = row.querySelector('.sender-pool-remove-btn');

        emailInput.addEventListener('input', refreshSenderPoolLabelsAndSync);
        authInput.addEventListener('input', refreshSenderPoolLabelsAndSync);
        eyeBtn.addEventListener('click', () => {
            const show = authInput.type === 'password';
            authInput.type = show ? 'text' : 'password';
            eyeBtn.textContent = show ? '🙈' : '👁️';
        });
        removeBtn.addEventListener('click', () => {
            row.remove();
            if (senderPoolRowsEl.querySelectorAll('.sender-pool-row').length === 0) {
                createSenderPoolRow('', '');
            }
            refreshSenderPoolLabelsAndSync();
        });
        senderPoolRowsEl.appendChild(row);
        refreshSenderPoolLabelsAndSync();
    }

    if (senderPoolRowsEl) {
        let restored = [];
        try {
            restored = parseSenderPoolLines(localStorage.getItem(SENDER_POOL_STORAGE_KEY) || '');
        } catch (e) {}
        if (restored.length > 0) {
            restored.forEach(item => createSenderPoolRow(item.email, item.auth));
        } else {
            createSenderPoolRow('', '');
        }
    }
    if (btnAddSenderRow) {
        btnAddSenderRow.addEventListener('click', () => createSenderPoolRow('', ''));
    }
    if (btnToggleBulkPaste && senderBulkBoxEl) {
        btnToggleBulkPaste.addEventListener('click', () => {
            const visible = senderBulkBoxEl.style.display !== 'none';
            senderBulkBoxEl.style.display = visible ? 'none' : 'block';
            if (!visible && senderBulkInputEl && senderPoolHiddenEl) {
                senderBulkInputEl.value = senderPoolHiddenEl.value;
            }
        });
    }
    if (btnCancelBulkSender && senderBulkBoxEl) {
        btnCancelBulkSender.addEventListener('click', () => {
            senderBulkBoxEl.style.display = 'none';
        });
    }
    if (btnApplyBulkSender && senderBulkInputEl && senderPoolRowsEl) {
        btnApplyBulkSender.addEventListener('click', () => {
            const parsed = parseSenderPoolLines(senderBulkInputEl.value);
            senderPoolRowsEl.innerHTML = '';
            if (parsed.length > 0) {
                parsed.forEach(item => createSenderPoolRow(item.email, item.auth));
            } else {
                createSenderPoolRow('', '');
            }
            refreshSenderPoolLabelsAndSync();
            if (senderBulkBoxEl) senderBulkBoxEl.style.display = 'none';
        });
    }

    // ---- 分类收件箱与关键词映射动态行组件 ----
    const superReceiverInputEl = document.getElementById('monitor_receiver_emails');
    const classifiedExcludeInputEl = document.getElementById('monitor_classified_exclude_keywords');
    const receiverRulesRowsEl = document.getElementById('monitor-receiver-rules-rows');
    const receiverRulesBadgeEl = document.getElementById('receiver-rules-count-badge');
    const btnAddReceiverRow = document.getElementById('btn-add-receiver-row');
    const btnSaveReceiverConfig = document.getElementById('btn-save-receiver-config');
    const receiverSaveStatusEl = document.getElementById('monitor-receiver-save-status');
    const SUPER_RECEIVER_STORAGE_KEY = 'mc_monitor_super_receiver_emails_v1';
    const CLASSIFIED_EXCLUDE_STORAGE_KEY = 'mc_monitor_classified_exclude_keywords_v1';
    const RECEIVER_RULES_STORAGE_KEY = 'mc_monitor_receiver_rules_v1';
    let receiverUserDirty = false;

    function showReceiverSaveStatus(type, text) {
        if (!receiverSaveStatusEl) return;
        const palette = {
            ok: { bg: '#f0fdf4', border: '#bbf7d0', color: '#15803d' },
            warn: { bg: '#fffbeb', border: '#fde68a', color: '#b45309' },
            error: { bg: '#fef2f2', border: '#fecaca', color: '#b91c1c' },
        };
        const p = palette[type] || palette.ok;
        receiverSaveStatusEl.style.display = 'block';
        receiverSaveStatusEl.innerHTML = `<div style="padding: 6px 10px; border-radius: 6px; background: ${p.bg}; border: 1px solid ${p.border}; color: ${p.color}; font-weight: 600;">${escapeHtml(text)}</div>`;
    }

    function collectReceiverRulesPayload(includeEmpty = false) {
        if (!receiverRulesRowsEl) return [];
        const rows = Array.from(receiverRulesRowsEl.querySelectorAll('.receiver-rule-row'));
        const list = [];
        rows.forEach((row, idx) => {
            const emailVal = ((row.querySelector('.receiver-rule-email-input') || {}).value || '').trim();
            const kwVal = ((row.querySelector('.receiver-rule-keywords-input') || {}).value || '').trim();
            const exclVal = ((row.querySelector('.receiver-rule-exclude-input') || {}).value || '').trim();
            if (!includeEmpty && !emailVal) return;
            list.push({
                name: `收件箱${idx + 1}`,
                email: emailVal,
                keywords: kwVal,
                exclude_keywords: exclVal,
            });
        });
        return list;
    }

    function refreshReceiverRulesLabelsAndSync() {
        if (!receiverRulesRowsEl) return;
        const rows = Array.from(receiverRulesRowsEl.querySelectorAll('.receiver-rule-row'));
        let activeCount = 0;
        let kwBoundCount = 0;
        let exclBoundCount = 0;
        const storageRows = [];
        rows.forEach((row, idx) => {
            const lbl = row.querySelector('.receiver-rule-row-label');
            if (lbl) lbl.textContent = `收件箱 ${idx + 1}`;
            const emailInput = row.querySelector('.receiver-rule-email-input');
            const kwInput = row.querySelector('.receiver-rule-keywords-input');
            const exclInput = row.querySelector('.receiver-rule-exclude-input');
            const emailVal = ((emailInput && emailInput.value) || '').trim();
            const kwVal = ((kwInput && kwInput.value) || '').trim();
            const exclVal = ((exclInput && exclInput.value) || '').trim();
            storageRows.push({
                name: `收件箱${idx + 1}`,
                email: emailVal,
                keywords: kwVal,
                exclude_keywords: exclVal,
            });
            if (emailVal) {
                activeCount += 1;
                if (kwVal) kwBoundCount += 1;
                if (exclVal) exclBoundCount += 1;
            }
        });
        try {
            if (superReceiverInputEl) {
                localStorage.setItem(SUPER_RECEIVER_STORAGE_KEY, (superReceiverInputEl.value || '').trim());
            }
            if (classifiedExcludeInputEl) {
                localStorage.setItem(CLASSIFIED_EXCLUDE_STORAGE_KEY, (classifiedExcludeInputEl.value || '').trim());
            }
            localStorage.setItem(RECEIVER_RULES_STORAGE_KEY, JSON.stringify(storageRows));
        } catch (e) {}

        if (receiverRulesBadgeEl) {
            if (activeCount > 0) {
                const exclNote = exclBoundCount > 0 ? ` · 含单独排除 ${exclBoundCount} 个` : '';
                receiverRulesBadgeEl.textContent = `已配置 ${activeCount} 个分类收件箱（指定关键词 ${kwBoundCount} 个${exclNote}）`;
                receiverRulesBadgeEl.style.background = '#dcfce7';
                receiverRulesBadgeEl.style.color = '#15803d';
            } else {
                receiverRulesBadgeEl.textContent = `当前 ${rows.length} 个槽位（未填邮箱不参与分流）`;
                receiverRulesBadgeEl.style.background = '#e0f2fe';
                receiverRulesBadgeEl.style.color = '#0369a1';
            }
        }
    }

    function createReceiverRuleRow(email = '', keywords = '', excludeKeywords = '', skipSync = false) {
        if (!receiverRulesRowsEl) return;
        const row = document.createElement('div');
        row.className = 'receiver-rule-row';
        row.innerHTML = `
            <span class="receiver-rule-row-label">收件箱</span>
            <input type="text" class="receiver-rule-email-input" placeholder="收件邮箱地址（如 box1@126.com）" value="${escapeHtml(email)}" autocomplete="off">
            <input type="text" class="receiver-rule-keywords-input" placeholder="所属关键词（如 健康险,医疗险；留空全收）" value="${escapeHtml(keywords)}" autocomplete="off">
            <input type="text" class="receiver-rule-exclude-input" placeholder="排除关键词（内容含此词不发，英文逗号）" value="${escapeHtml(excludeKeywords)}" autocomplete="off">
            <button type="button" class="sender-pool-remove-btn receiver-rule-remove-btn">🗑️ 删除</button>
        `;
        const emailInput = row.querySelector('.receiver-rule-email-input');
        const kwInput = row.querySelector('.receiver-rule-keywords-input');
        const exclInput = row.querySelector('.receiver-rule-exclude-input');
        const removeBtn = row.querySelector('.receiver-rule-remove-btn');

        const onEdit = () => {
            receiverUserDirty = true;
            refreshReceiverRulesLabelsAndSync();
        };
        emailInput.addEventListener('input', onEdit);
        kwInput.addEventListener('input', onEdit);
        exclInput.addEventListener('input', onEdit);
        removeBtn.addEventListener('click', () => {
            receiverUserDirty = true;
            row.remove();
            if (receiverRulesRowsEl.querySelectorAll('.receiver-rule-row').length === 0) {
                createReceiverRuleRow('', '', '', true);
            }
            refreshReceiverRulesLabelsAndSync();
        });
        receiverRulesRowsEl.appendChild(row);
        if (!skipSync) {
            refreshReceiverRulesLabelsAndSync();
        }
    }

    function renderReceiverRuleRows(rules) {
        if (!receiverRulesRowsEl) return;
        receiverRulesRowsEl.innerHTML = '';
        const list = Array.isArray(rules) ? rules : [];
        if (list.length > 0) {
            list.forEach((item) => {
                createReceiverRuleRow(
                    (item && item.email) || '',
                    (item && item.keywords) || '',
                    (item && item.exclude_keywords) || '',
                    true
                );
            });
            while (receiverRulesRowsEl.querySelectorAll('.receiver-rule-row').length < 2) {
                createReceiverRuleRow('', '', '', true);
            }
        } else {
            createReceiverRuleRow('', '', '', true);
            createReceiverRuleRow('', '', '', true);
        }
        refreshReceiverRulesLabelsAndSync();
    }

    async function persistReceiverConfigToServer(showFeedback = true) {
        const superVal = ((superReceiverInputEl && superReceiverInputEl.value) || '').trim();
        const classifiedExclVal = ((classifiedExcludeInputEl && classifiedExcludeInputEl.value) || '').trim();
        const rulesPayload = collectReceiverRulesPayload(false);
        refreshReceiverRulesLabelsAndSync();
        try {
            const resp = await fetch('/api/monitor/receiver_config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    super_receiver_emails: superVal,
                    classified_exclude_keywords: classifiedExclVal,
                    receiver_rules: rulesPayload,
                }),
            });
            const data = await resp.json();
            if (resp.ok && data && data.success) {
                if (showFeedback) {
                    showReceiverSaveStatus('ok', `✅ ${data.msg || '已保存收件箱与关键词映射'}（${data.updated_at || ''}）`);
                }
                return true;
            }
            if (showFeedback) {
                showReceiverSaveStatus('error', `❌ 保存失败：${(data && (data.detail || data.msg)) || '未知错误'}`);
            }
        } catch (err) {
            if (showFeedback) {
                showReceiverSaveStatus('error', `❌ 保存请求异常：${err.message || '网络错误'}`);
            }
        }
        return false;
    }

    if (superReceiverInputEl) {
        superReceiverInputEl.addEventListener('input', () => {
            receiverUserDirty = true;
            refreshReceiverRulesLabelsAndSync();
        });
    }
    if (classifiedExcludeInputEl) {
        classifiedExcludeInputEl.addEventListener('input', () => {
            receiverUserDirty = true;
            refreshReceiverRulesLabelsAndSync();
        });
    }

    if (receiverRulesRowsEl) {
        let restoredLocalRules = [];
        try {
            const savedSuper = localStorage.getItem(SUPER_RECEIVER_STORAGE_KEY);
            if (savedSuper !== null && superReceiverInputEl) {
                superReceiverInputEl.value = savedSuper;
            }
            const savedClassifiedExcl = localStorage.getItem(CLASSIFIED_EXCLUDE_STORAGE_KEY);
            if (savedClassifiedExcl !== null && classifiedExcludeInputEl) {
                classifiedExcludeInputEl.value = savedClassifiedExcl;
            }
            const rawRulesJson = localStorage.getItem(RECEIVER_RULES_STORAGE_KEY);
            if (rawRulesJson) {
                const parsed = JSON.parse(rawRulesJson);
                if (Array.isArray(parsed)) restoredLocalRules = parsed;
            }
        } catch (e) {}
        renderReceiverRuleRows(restoredLocalRules);

        const hasNonEmptyLocalRules = Array.isArray(restoredLocalRules)
            && restoredLocalRules.some((r) => r && ((r.email || '').trim() || (r.keywords || '').trim() || (r.exclude_keywords || '').trim()));
        fetch('/api/monitor/receiver_config')
            .then(r => (r.ok ? r.json() : null))
            .then((cfg) => {
                if (!cfg || receiverUserDirty) return;
                const shouldApplyDefault = cfg.source === 'default' && !hasNonEmptyLocalRules;
                if (cfg.source === 'file' || cfg.source === 'db' || shouldApplyDefault) {
                    if (superReceiverInputEl && typeof cfg.super_receiver_emails === 'string') {
                        superReceiverInputEl.value = cfg.super_receiver_emails;
                    }
                    if (classifiedExcludeInputEl && typeof cfg.classified_exclude_keywords === 'string') {
                        classifiedExcludeInputEl.value = cfg.classified_exclude_keywords;
                    }
                    renderReceiverRuleRows(Array.isArray(cfg.receiver_rules) ? cfg.receiver_rules : []);
                }
            })
            .catch(() => {});
    }

    if (btnAddReceiverRow) {
        btnAddReceiverRow.addEventListener('click', () => {
            receiverUserDirty = true;
            createReceiverRuleRow('', '', '');
        });
    }
    if (btnSaveReceiverConfig) {
        btnSaveReceiverConfig.addEventListener('click', async () => {
            btnSaveReceiverConfig.disabled = true;
            const prevText = btnSaveReceiverConfig.textContent;
            btnSaveReceiverConfig.textContent = '⏳ 保存中...';
            try {
                await persistReceiverConfigToServer(true);
            } finally {
                btnSaveReceiverConfig.disabled = false;
                btnSaveReceiverConfig.textContent = prevText;
            }
        });
    }

    function renderTestEmailResult(type, title, detailHtml) {
        if (!monitorTestEmailResult) return;
        const themes = {
            loading: { bg: '#eff6ff', border: '#bfdbfe', color: '#1d4ed8' },
            success: { bg: '#f0fdf4', border: '#bbf7d0', color: '#15803d' },
            warn: { bg: '#fffbeb', border: '#fde68a', color: '#b45309' },
            error: { bg: '#fef2f2', border: '#fecaca', color: '#b91c1c' },
        };
        const t = themes[type] || themes.loading;
        monitorTestEmailResult.style.display = 'block';
        monitorTestEmailResult.innerHTML = `
            <div style="background: ${t.bg}; border: 1px solid ${t.border}; color: ${t.color}; border-radius: 8px; padding: 12px 14px; font-size: 0.86rem; line-height: 1.55;">
                <div style="font-weight: 700; margin-bottom: 4px;">${title}</div>
                <div style="color: #334155;">${detailHtml}</div>
            </div>
        `;
    }

    async function triggerTestEmail(scrollToBox = false) {
        if (isTestingEmail) return;
        if (scrollToBox && monitorEmailConfigBox) {
            monitorEmailConfigBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
        refreshSenderPoolLabelsAndSync();

        const sender = ((document.getElementById('monitor_sender_email') || {}).value || '').trim();
        const auth = ((document.getElementById('monitor_auth_code') || {}).value || '').trim();
        const senderPool = ((document.getElementById('monitor_sender_pool') || {}).value || '').trim();
        const receiver = ((document.getElementById('monitor_receiver_emails') || {}).value || '').trim();
        const receiverRules = collectReceiverRulesPayload(false);
        const keywords = ((document.getElementById('monitor_keywords') || {}).value || '').trim();

        if (!sender || !auth || (!receiver && receiverRules.length === 0)) {
            renderTestEmailResult(
                'error',
                '⚠️ 无法发起测试发信',
                '请先完整填写 <strong>主发件邮箱</strong>、<strong>邮箱授权密码 (SMTP专用码)</strong> 以及 <strong>超级收件箱</strong> 或至少一个 <strong>分类收件箱</strong>。'
            );
            return;
        }

        const testReceiverDisplay = receiver || receiverRules.map(r => r.email).join(', ');
        isTestingEmail = true;
        if (btnTestEmail) {
            btnTestEmail.disabled = true;
            btnTestEmail.textContent = '⏳ 正在测试发信...';
        }
        if (btnTestEmailTop) {
            btnTestEmailTop.disabled = true;
            btnTestEmailTop.textContent = '⏳ 发信中...';
        }

        renderTestEmailResult(
            'loading',
            '⏳ 正在使用全部已填发件邮箱逐一实发测试邮件...',
            `将从主发件箱与全部备用发件箱向 <code>${escapeHtml(testReceiverDisplay)}</code> 各自发送测试邮件（含正文汇总表格与 Excel 附件），请稍候。`
        );

        try {
            const resp = await fetch('/api/monitor/test_email', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    sender_email: sender,
                    auth_code: auth,
                    sender_pool: senderPool,
                    receiver_emails: receiver,
                    receiver_rules: receiverRules,
                    keywords: keywords,
                    include_sample_report: true
                })
            });
            const data = await resp.json();
            const checks = Array.isArray(data.pool_checks) ? data.pool_checks : [];
            const poolListHtml = checks.length > 1
                ? `<div style="margin-top:8px; display:flex; flex-direction:column; gap:4px; font-size:0.83rem;">`
                  + checks.map((c, idx) => (
                      `<div>${c.success ? '🟢 成功实发' : '🔴 发送失败'} [#${idx + 1}] <code>${escapeHtml(c.sender_email || '')}</code>`
                      + `${c.success ? '' : ` — <span style="color:#b91c1c;">${escapeHtml(c.msg || '')}</span>`}</div>`
                  )).join('')
                  + `</div>`
                : '';

            if (resp.ok && data.success) {
                const sourceText = data.sample_source === 'db' ? '数据库真实笔记' : '内置测试样例';
                const attText = data.attachment_filename
                    ? `📎 Excel 附件：<code>${escapeHtml(data.attachment_filename)}</code>`
                    : '未生成附件';
                const headline = checks.length > 1
                    ? `✅ 全部 ${checks.length} 个发件邮箱测试发送成功！请前往目标收件箱查收`
                    : '✅ 测试发信成功！请前往收件箱查收（含正文表格 + Excel 附件）';
                renderTestEmailResult(
                    'success',
                    headline,
                    `<div>发件账号：<code>${escapeHtml(checks.length > 1 ? checks.map(c => c.sender_email).join(', ') : (data.sender_email || sender))}</code> → 收件人：<code>${escapeHtml((data.receivers || [receiver]).join(', '))}</code></div>
                     <div>邮件内容：已附带 <strong>${escapeHtml(String(data.sample_count || 0))} 条${sourceText}</strong> 汇总表格 · ${attText} · 时间：${escapeHtml(data.test_time || '')}</div>${poolListHtml}`
                );
            } else if (resp.ok && data.partial_success) {
                renderTestEmailResult(
                    'warn',
                    `⚠️ 部分发件邮箱发送成功（${data.succeeded_count || 0}/${checks.length} 成功）`,
                    `<div>请重点排查下方标记 🔴 的失败邮箱及其授权码配置：</div>${poolListHtml}`
                );
            } else {
                const errMsg = data.detail || data.msg || '未知错误';
                const is550 = errMsg.includes('550') || errMsg.includes('身份验证') || errMsg.includes('无权登陆');
                const hintHtml = is550
                    ? `<div style="margin-top: 6px; padding-top: 6px; border-top: 1px dashed #fca5a5; color: #7f1d1d;">
                        💡 <strong>排查指引：</strong>邮箱返回登录/鉴权拒绝。请登录网页端 → 设置 → <strong>POP3/SMTP/IMAP</strong>，确认“开启 IMAP/SMTP 服务”为开启状态，并重新点击“新增授权密码”生成新的专用授权码填入上方输入框（注意：不能填写网页登录密码）。
                       </div>`
                    : '';
                renderTestEmailResult(
                    'error',
                    '❌ 测试发信失败',
                    `<div>${escapeHtml(errMsg)}</div>${poolListHtml}${hintHtml}`
                );
            }
        } catch (e) {
            renderTestEmailResult(
                'error',
                '❌ 测试发信请求异常',
                `${escapeHtml(e.message || '网络请求失败')}`
            );
        } finally {
            isTestingEmail = false;
            if (btnTestEmail) {
                btnTestEmail.disabled = false;
                btnTestEmail.textContent = '📨 发送测试邮件 (含表格+Excel附件)';
            }
            if (btnTestEmailTop) {
                btnTestEmailTop.disabled = false;
                btnTestEmailTop.textContent = '📨 测试发信';
            }
        }
    }

    // 1. 发送测试邮件（支持卡片按钮与顶部快捷按钮）
    if (btnTestEmail) {
        btnTestEmail.addEventListener('click', () => triggerTestEmail(false));
    }
    if (btnTestEmailTop) {
        btnTestEmailTop.addEventListener('click', () => triggerTestEmail(true));
    }

    // ---- 实时监控搜索排序方式标签多选切换 ----
    const monitorSortTiles = document.querySelectorAll('#monitor-sort-selector .platform-tile');
    const monitorSortInput = document.getElementById('monitor_search_sort_type');
    if (monitorSortTiles && monitorSortInput) {
        monitorSortTiles.forEach(tile => {
            tile.addEventListener('click', () => {
                tile.classList.toggle('active');
                const selected = Array.from(monitorSortTiles)
                    .filter(t => t.classList.contains('active'))
                    .map(t => t.dataset.value);
                monitorSortInput.value = selected.length > 0 ? selected.join(',') : 'latest';
            });
        });
    }

    // ---- 实时监控规则重置与清空 ----
    const btnMonitorResetRules = document.getElementById('btn-monitor-reset-rules');
    if (btnMonitorResetRules) {
        btnMonitorResetRules.addEventListener('click', () => {
            if (!confirm('确定将监控过滤规则词恢复为系统预设推荐值吗？')) return;
            const elReal = document.getElementById('monitor_real_user_keywords_input');
            const elAuthor = document.getElementById('monitor_peer_author_keywords_input');
            const elTitle = document.getElementById('monitor_peer_title_keywords_input');
            const elText = document.getElementById('monitor_peer_text_keywords_input');
            const elEmoji = document.getElementById('monitor_peer_emoji_threshold_input');
            if (elReal) elReal.value = defaultRules.real_user_keywords;
            if (elAuthor) elAuthor.value = defaultRules.peer_author_keywords;
            if (elTitle) elTitle.value = defaultRules.peer_title_keywords;
            if (elText) elText.value = defaultRules.peer_text_keywords;
            if (elEmoji) elEmoji.value = defaultRules.peer_emoji_threshold;
        });
    }

    const btnMonitorClearRules = document.getElementById('btn-monitor-clear-rules');
    if (btnMonitorClearRules) {
        btnMonitorClearRules.addEventListener('click', () => {
            if (!confirm('确定要清空监控过滤规则词吗？')) return;
            const elReal = document.getElementById('monitor_real_user_keywords_input');
            const elAuthor = document.getElementById('monitor_peer_author_keywords_input');
            const elTitle = document.getElementById('monitor_peer_title_keywords_input');
            const elText = document.getElementById('monitor_peer_text_keywords_input');
            if (elReal) elReal.value = '';
            if (elAuthor) elAuthor.value = '';
            if (elTitle) elTitle.value = '';
            if (elText) elText.value = '';
        });
    }

    // 2. 启动监控任务与负载防爆提示
    const monitorMaxNotesInput = document.getElementById('monitor_max_notes_count');
    const monitorStartDateInput = document.getElementById('monitor_start_date');
    const monitorEndDateInput = document.getElementById('monitor_end_date');
    const _todayNow = new Date();
    const _todayStr = `${_todayNow.getFullYear()}-${String(_todayNow.getMonth() + 1).padStart(2, '0')}-${String(_todayNow.getDate()).padStart(2, '0')}`;
    if (monitorStartDateInput && !monitorStartDateInput.value) monitorStartDateInput.value = _todayStr;
    if (monitorEndDateInput && !monitorEndDateInput.value) monitorEndDateInput.value = _todayStr;

    const monitorEmailModeIntervalRadio = document.getElementById('monitor_email_mode_interval');
    const monitorEmailModeCountRadio = document.getElementById('monitor_email_mode_count');
    const monitorEmailModeScheduledRadio = document.getElementById('monitor_email_mode_scheduled');
    const monitorEmailModeIntervalOption = document.querySelector('label[for="monitor_email_mode_interval"]');
    const monitorEmailModeCountOption = document.querySelector('label[for="monitor_email_mode_count"]');
    const monitorEmailModeScheduledOption = document.querySelector('label[for="monitor_email_mode_scheduled"]');
    const monitorEmailIntervalPanel = document.getElementById('monitor-email-interval-panel');
    const monitorEmailCountPanel = document.getElementById('monitor-email-count-panel');
    const monitorEmailScheduledPanel = document.getElementById('monitor-email-scheduled-panel');
    const monitorScheduleChipsEl = document.getElementById('monitor-schedule-chips');
    const monitorScheduleTimePicker = document.getElementById('monitor_schedule_time_picker');
    const btnAddScheduleTime = document.getElementById('btn-add-schedule-time');
    const btnResetScheduleTimes = document.getElementById('btn-reset-schedule-times');
    const monitorEmailScheduleTimesInput = document.getElementById('monitor_email_schedule_times');
    const DEFAULT_SCHEDULE_TIMES = ['10:00', '14:00', '16:00'];
    let monitorScheduleTimes = DEFAULT_SCHEDULE_TIMES.slice();
    const monitorAiEvalBatchInput = document.getElementById('monitor_ai_eval_batch_size');
    const monitorRealVoiceThresholdInput = document.getElementById('monitor_email_real_voice_threshold');
    const monitorEmailMaxWaitInput = document.getElementById('monitor_email_max_wait_minutes');
    const monitorEmailFirstDelayInput = document.getElementById('monitor_email_first_delay');
    const monitorEmailFirstPresetSelect = document.getElementById('monitor_email_first_preset');
    const monitorEmailIntervalInput = document.getElementById('monitor_email_interval_input');
    const monitorEmailIntervalSelect = document.getElementById('monitor_email_interval');
    const monitorEmailSchedulePreview = document.getElementById('monitor-email-schedule-preview');
    const monitorEnableCommentsCb = document.getElementById('monitor_enable_comments');
    const monitorEnableSubCommentsCb = document.getElementById('monitor_enable_sub_comments');
    const monitorEnableAiTagCb = document.getElementById('monitor_enable_ai_tag');
    const monitorEnableInsuranceCheckCb = document.getElementById('monitor_enable_insurance_sales_check');
    const monitorOnlyRealVoiceCb = document.getElementById('monitor_only_send_real_user_voice');
    const monitorAiModelSelect = document.getElementById('monitor_ai_model');
    const monitorAiApiKeyInput = document.getElementById('monitor_ai_api_key');
    const monitorCustomAiModelInput = document.getElementById('monitor_custom_ai_model');
    const btnRefreshAiModels = document.getElementById('btn-refresh-ai-models');
    const btnToggleFallback = document.getElementById('btn-toggle-fallback-models');
    const fallbackBox = document.getElementById('monitor_fallback_models_box');
    const fallbackList = document.getElementById('monitor_fallback_models_list');
    const fallbackCountEl = document.getElementById('fallback-count');
    const fallbackToggleLabel = document.getElementById('fallback-toggle-label');
    const monitorLoadWarningEl = document.getElementById('monitor-load-warning');
    // 已勾选的备用模型（按勾选顺序），用于失败自动切换
    let selectedFallbackModels = [];
    // 用户手动取消勾选的模型：刷新列表时保持取消，不被「默认全选」重新加回
    const userDeselectedFallbacks = new Set();
    let allAiModels = [];

    function formatMinutesReadable(mins) {
        const m = Math.max(1, parseInt(mins, 10) || 1);
        if (m >= 60 && m % 60 === 0) return `${m / 60} 小时(${m}分钟)`;
        return `${m} 分钟`;
    }

    function getSelectedEmailDispatchMode() {
        if (monitorEmailModeScheduledRadio && monitorEmailModeScheduledRadio.checked) return 'scheduled';
        if (monitorEmailModeIntervalRadio && monitorEmailModeIntervalRadio.checked) return 'interval';
        return 'count';
    }

    function getNvidiaNimApiKey() {
        return (monitorAiApiKeyInput ? monitorAiApiKeyInput.value : '').trim();
    }

    function normalizeScheduleTimeValue(raw) {
        const m = String(raw || '').trim().match(/^(\d{1,2})[:：](\d{1,2})$/);
        if (!m) return '';
        const hh = parseInt(m[1], 10);
        const mm = parseInt(m[2], 10);
        if (!(hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59)) return '';
        return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
    }

    function getMonitorScheduleTimes() {
        return monitorScheduleTimes.slice();
    }

    function syncScheduleTimesUI() {
        const times = monitorScheduleTimes.slice();
        if (monitorEmailScheduleTimesInput) {
            monitorEmailScheduleTimesInput.value = times.join(',');
        }
        if (monitorScheduleChipsEl) {
            if (times.length === 0) {
                monitorScheduleChipsEl.innerHTML = '<span class="schedule-empty">尚未配置推送时刻，请至少添加一个</span>';
            } else {
                monitorScheduleChipsEl.innerHTML = times.map((t) => (
                    `<span class="schedule-chip" data-time="${escapeHtml(t)}">${escapeHtml(t)}`
                    + `<button type="button" class="schedule-chip-remove" data-remove-time="${escapeHtml(t)}" aria-label="删除 ${escapeHtml(t)} 时刻" title="删除该时刻">×</button></span>`
                )).join('');
            }
        }
        updateEmailSchedulePreview();
    }

    function setMonitorScheduleTimes(times) {
        const seen = new Set();
        const clean = [];
        (times || []).forEach((raw) => {
            const v = normalizeScheduleTimeValue(raw);
            if (v && !seen.has(v)) {
                seen.add(v);
                clean.push(v);
            }
        });
        clean.sort();
        monitorScheduleTimes = clean;
        syncScheduleTimesUI();
    }

    function addMonitorScheduleTime(raw) {
        const v = normalizeScheduleTimeValue(raw);
        if (!v) {
            alert('请输入有效的时刻（格式 HH:MM，例如 10:00）。');
            return;
        }
        if (monitorScheduleTimes.includes(v)) {
            updateEmailSchedulePreview();
            return;
        }
        setMonitorScheduleTimes([...monitorScheduleTimes, v]);
    }

    function syncEmailDispatchModeUI() {
        const mode = getSelectedEmailDispatchMode();
        if (monitorEmailIntervalPanel) {
            monitorEmailIntervalPanel.style.display = mode === 'interval' ? 'flex' : 'none';
        }
        if (monitorEmailCountPanel) {
            monitorEmailCountPanel.style.display = mode === 'count' ? 'flex' : 'none';
        }
        if (monitorEmailScheduledPanel) {
            monitorEmailScheduledPanel.style.display = mode === 'scheduled' ? 'flex' : 'none';
        }
        if (monitorEmailModeIntervalOption) {
            monitorEmailModeIntervalOption.classList.toggle('active', mode === 'interval');
        }
        if (monitorEmailModeCountOption) {
            monitorEmailModeCountOption.classList.toggle('active', mode === 'count');
        }
        if (monitorEmailModeScheduledOption) {
            monitorEmailModeScheduledOption.classList.toggle('active', mode === 'scheduled');
        }
        updateEmailSchedulePreview();
    }

    function updateEmailSchedulePreview() {
        if (!monitorEmailSchedulePreview) return;
        const mode = getSelectedEmailDispatchMode();
        monitorEmailSchedulePreview.classList.toggle('schedule-preview-count', mode === 'count');
        monitorEmailSchedulePreview.classList.toggle('schedule-preview-scheduled', mode === 'scheduled');
        if (mode === 'count') {
            const mVal = Math.max(1, parseInt((monitorAiEvalBatchInput || {}).value || '10', 10) || 10);
            const nVal = Math.max(1, parseInt((monitorRealVoiceThresholdInput || {}).value || '5', 10) || 5);
            const maxWaitVal = Math.max(1, parseInt((monitorEmailMaxWaitInput || {}).value || '15', 10) || 15);
            monitorEmailSchedulePreview.style.color = '#15803d';
            monitorEmailSchedulePreview.textContent = `🎯 策略：每爬满 ${mVal} 条新帖触发一批模型判真，累计 ${nVal} 条真实信息立即发信；最长等待 ${formatMinutesReadable(maxWaitVal)} 兜底`;
            return;
        }
        if (mode === 'scheduled') {
            monitorEmailSchedulePreview.style.color = '#b45309';
            const timesText = monitorScheduleTimes.length ? monitorScheduleTimes.join(' / ') : '未配置（请至少添加一个时刻）';
            monitorEmailSchedulePreview.textContent = `🕒 策略：每天在 ${timesText} 定时汇总推送；其余时间仅抓取入库并提前完成 AI 打标`;
            return;
        }
        monitorEmailSchedulePreview.style.color = '#0369a1';
        const firstVal = Math.max(1, parseInt((monitorEmailFirstDelayInput || {}).value || '10', 10) || 10);
        const repeatVal = Math.max(1, parseInt((monitorEmailIntervalInput || {}).value || (monitorEmailIntervalSelect || {}).value || '60', 10) || 60);
        monitorEmailSchedulePreview.textContent = `⏳ 策略：启动 ${formatMinutesReadable(firstVal)} 后首次检查发信，之后每 ${formatMinutesReadable(repeatVal)} 检查一次`;
    }

    function bindEmailSchedulePair(numInput, presetSelect, defaultMinutes = '60') {
        if (!numInput && !presetSelect) return;
        if (presetSelect) {
            presetSelect.addEventListener('change', () => {
                if (presetSelect.value === 'custom') {
                    if (numInput) {
                        numInput.focus();
                        numInput.select();
                    }
                } else if (numInput) {
                    numInput.value = presetSelect.value;
                }
                updateEmailSchedulePreview();
            });
        }
        if (numInput) {
            const syncFromInput = () => {
                const rawVal = String(numInput.value || '').trim();
                if (presetSelect) {
                    const hasOpt = Array.from(presetSelect.options).some(o => o.value === rawVal);
                    presetSelect.value = hasOpt ? rawVal : 'custom';
                }
                updateEmailSchedulePreview();
            };
            numInput.addEventListener('input', syncFromInput);
            numInput.addEventListener('change', () => {
                const parsed = parseInt(numInput.value, 10);
                if (!parsed || parsed < 1) numInput.value = defaultMinutes;
                syncFromInput();
            });
        }
    }

    bindEmailSchedulePair(monitorEmailFirstDelayInput, monitorEmailFirstPresetSelect, '10');
    bindEmailSchedulePair(monitorEmailIntervalInput, monitorEmailIntervalSelect, '60');
    [monitorEmailModeIntervalRadio, monitorEmailModeCountRadio, monitorEmailModeScheduledRadio].forEach((r) => {
        if (r) r.addEventListener('change', () => {
            syncEmailDispatchModeUI();
            updateMonitorLoadWarning();
        });
    });
    if (monitorScheduleChipsEl) {
        monitorScheduleChipsEl.addEventListener('click', (e) => {
            const btn = e.target.closest('[data-remove-time]');
            if (!btn) return;
            const target = btn.getAttribute('data-remove-time');
            setMonitorScheduleTimes(monitorScheduleTimes.filter((t) => t !== target));
            updateMonitorLoadWarning();
        });
    }
    if (btnAddScheduleTime) {
        btnAddScheduleTime.addEventListener('click', () => {
            addMonitorScheduleTime(monitorScheduleTimePicker ? monitorScheduleTimePicker.value : '');
            updateMonitorLoadWarning();
        });
    }
    if (monitorScheduleTimePicker) {
        monitorScheduleTimePicker.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                addMonitorScheduleTime(monitorScheduleTimePicker.value);
            }
        });
    }
    if (btnResetScheduleTimes) {
        btnResetScheduleTimes.addEventListener('click', () => {
            setMonitorScheduleTimes(DEFAULT_SCHEDULE_TIMES);
            updateMonitorLoadWarning();
        });
    }
    syncScheduleTimesUI();
    [monitorAiEvalBatchInput, monitorRealVoiceThresholdInput, monitorEmailMaxWaitInput].forEach((el) => {
        if (!el) return;
        el.addEventListener('input', () => {
            updateEmailSchedulePreview();
            updateMonitorLoadWarning();
        });
        el.addEventListener('change', () => {
            const parsed = parseInt(el.value, 10);
            if (!parsed || parsed < 1) {
                el.value = el === monitorAiEvalBatchInput ? '10' : (el === monitorRealVoiceThresholdInput ? '5' : '15');
            }
            updateEmailSchedulePreview();
            updateMonitorLoadWarning();
        });
    });
    syncEmailDispatchModeUI();

    // Progressive switch fallback for browsers without native HTML <input type="checkbox" switch>
    [monitorEnableAiTagCb, monitorEnableInsuranceCheckCb, monitorOnlyRealVoiceCb].forEach((cb) => {
        if (cb && !('switch' in HTMLInputElement.prototype)) {
            cb.setAttribute('role', 'switch');
            cb.classList.add('switch-fallback');
        }
    });

    function getSelectedAiModel() {
        const selectedVal = monitorAiModelSelect ? monitorAiModelSelect.value : '';
        if (!selectedVal) return '';  // 列表未加载/加载失败，不返回硬编码的未安装模型
        if (selectedVal === 'custom') {
            return ((monitorCustomAiModelInput || {}).value || '').trim();
        }
        return selectedVal.trim();
    }

    // 完整候选列表：首选模型 + 勾选的备用模型（去重，首选始终第一）
    function getSelectedAiModels() {
        const primary = getSelectedAiModel();
        const out = primary ? [primary] : [];
        selectedFallbackModels.forEach((m) => {
            if (m && m !== primary && !out.includes(m)) out.push(m);
        });
        return out;
    }

    function updateFallbackCount() {
        if (fallbackCountEl) fallbackCountEl.textContent = `(${selectedFallbackModels.length})`;
    }

    function renderFallbackCheckboxes() {
        if (!fallbackList) return;
        fallbackList.innerHTML = '';
        const primary = getSelectedAiModel();
        const candidates = allAiModels.filter((m) => m.name !== primary && m.name !== 'custom');
        updateFallbackCount();
        if (!candidates.length) {
            fallbackList.innerHTML = '<span class="fallback-models-status">暂无其他可用模型</span>';
            return;
        }
        candidates.forEach((m) => {
            const label = document.createElement('label');
            label.className = 'fallback-model-option';
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = selectedFallbackModels.includes(m.name);
            cb.dataset.modelName = m.name;
            const txt = document.createElement('span');
            txt.textContent = m.label || m.name;
            cb.addEventListener('change', () => {
                if (cb.checked) {
                    userDeselectedFallbacks.delete(m.name);
                    if (!selectedFallbackModels.includes(m.name)) selectedFallbackModels.push(m.name);
                } else {
                    userDeselectedFallbacks.add(m.name);
                    selectedFallbackModels = selectedFallbackModels.filter((x) => x !== m.name);
                }
                updateFallbackCount();
            });
            label.appendChild(cb);
            label.appendChild(txt);
            fallbackList.appendChild(label);
        });
        updateFallbackCount();
    }

    // 默认全选：把当前候选（除首选）全部设为备选，尊重用户手动取消过的项
    function selectAllFallbackCandidates() {
        const primary = getSelectedAiModel();
        const candidates = allAiModels
            .map((m) => m.name)
            .filter((n) => n && n !== 'custom' && n !== primary && !userDeselectedFallbacks.has(n));
        selectedFallbackModels = candidates.slice();
        renderFallbackCheckboxes();
    }

    // 设置备用模型（用于加载已保存配置回显）
    function setFallbackModels(names) {
        selectedFallbackModels = (names || []).filter((n) => n && n !== getSelectedAiModel());
        renderFallbackCheckboxes();
    }

    if (monitorAiModelSelect && monitorCustomAiModelInput) {
        monitorAiModelSelect.addEventListener('change', () => {
            monitorCustomAiModelInput.style.display = monitorAiModelSelect.value === 'custom' ? 'inline-block' : 'none';
        });
    }

    async function loadAvailableAiModels(showStatus = false) {
        if (!monitorAiModelSelect) return;
        // showStatus=true 表示用户主动点"刷新列表"，保留其当前选择；
        // 首次自动加载则用后端 default_model（跟随 .env 配置）。
        const prevValue = showStatus ? (monitorAiModelSelect.value || '') : '';
        if (btnRefreshAiModels && showStatus) {
            btnRefreshAiModels.disabled = true;
            btnRefreshAiModels.textContent = '⏳ 检测中...';
        }
        try {
            const resp = await fetch('/api/monitor/ai_models', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ api_key: getNvidiaNimApiKey() }),
            });
            if (!resp.ok) throw new Error(`模型列表请求失败: ${resp.status}`);
            const data = await resp.json();
            const models = data.models || [];
            allAiModels = models.slice();
            if (models.length > 0) {
                monitorAiModelSelect.innerHTML = '';
                // 按 group 分组，组顺序跟随后端返回（主后端组排前面）
                const groupLabels = {
                    remote: '☁️ NVIDIA NIM 云端模型 (关闭思考)',
                    local:  '🖥️ 本地 Ollama 模型 (think=false)',
                };
                const seenGroups = [];
                models.forEach((m) => {
                    const g = m.group || 'local';
                    if (!seenGroups.includes(g)) seenGroups.push(g);
                });
                seenGroups.forEach((g) => {
                    const inGroup = models.filter((m) => (m.group || 'local') === g);
                    if (!inGroup.length) return;
                    const og = document.createElement('optgroup');
                    og.label = groupLabels[g] || g;
                    inGroup.forEach((m) => {
                        const opt = document.createElement('option');
                        opt.value = m.name;
                        let suffix = '';
                        if (g === 'local') {
                            suffix = data.ollama_reachable
                                ? (m.installed ? ' · 已安装' : ' · 需先 pull')
                                : ' · Ollama 未运行';
                        }
                        opt.textContent = `${m.label || m.name}${suffix}`;
                        og.appendChild(opt);
                    });
                    monitorAiModelSelect.appendChild(og);
                });
                // 兜底：没有 group 字段的模型直接平铺
                models.filter((m) => !m.group).forEach((m) => {
                    const opt = document.createElement('option');
                    opt.value = m.name;
                    opt.textContent = m.label || m.name;
                    monitorAiModelSelect.appendChild(opt);
                });
                const customOpt = document.createElement('option');
                customOpt.value = 'custom';
                customOpt.textContent = '✏️ 自定义模型名...';
                monitorAiModelSelect.appendChild(customOpt);

                const hasPrev = Array.from(monitorAiModelSelect.options).some(o => o.value === prevValue);
                const hasDefault = data.default_model && Array.from(monitorAiModelSelect.options).some(o => o.value === data.default_model);
                // 无历史配置时优先选实测最稳的推荐模型（550B），其次 default_model
                const recommended = (models.find(m => m.recommended) || {}).name;
                const fallbackModel = hasDefault ? data.default_model
                    : (recommended || 'qwen3.5:2b-q4_K_M');
                monitorAiModelSelect.value = hasPrev ? prevValue : fallbackModel;
                if (monitorCustomAiModelInput) {
                    monitorCustomAiModelInput.style.display = monitorAiModelSelect.value === 'custom' ? 'inline-block' : 'none';
                }
                // 默认选中所有备选模型：除首选外的全部候选都作为失败自动切换的兜底。
                // 用户可在列表里手动取消勾选；手动刷新列表(showStatus=true)时保留现有选择。
                const primaryNow = getSelectedAiModel();
                const allFallbackNames = models
                    .map((m) => m.name)
                    .filter((n) => n && n !== 'custom' && n !== primaryNow);
                if (showStatus) {
                    // 刷新列表：补进新出现的模型，但尊重用户手动取消过的勾选
                    allFallbackNames.forEach((n) => {
                        if (!userDeselectedFallbacks.has(n) && !selectedFallbackModels.includes(n)) {
                            selectedFallbackModels.push(n);
                        }
                    });
                } else {
                    selectedFallbackModels = allFallbackNames.filter((n) => !userDeselectedFallbacks.has(n));
                }
                renderFallbackCheckboxes();
                updateMonitorLoadWarning();
            } else {
                monitorAiModelSelect.innerHTML = '<option value="">暂无可用模型，请点刷新</option>';
                renderFallbackCheckboxes();
            }
        } catch (err) {
            if (fallbackList && !allAiModels.length) {
                fallbackList.innerHTML = '<span class="fallback-models-status">备选模型加载失败，请点刷新列表重试</span>';
            }
            console.warn('Load available AI models failed:', err);
            if (monitorAiModelSelect && monitorAiModelSelect.options.length === 1) {
                monitorAiModelSelect.options[0].textContent = '❌ 模型列表加载失败，请点刷新';
            }
        } finally {
            if (btnRefreshAiModels) {
                btnRefreshAiModels.disabled = false;
                btnRefreshAiModels.textContent = '🔄 刷新列表';
            }
        }
    }

    if (btnRefreshAiModels) {
        btnRefreshAiModels.addEventListener('click', () => loadAvailableAiModels(true));
    }
    if (btnToggleFallback && fallbackBox) {
        btnToggleFallback.addEventListener('click', () => {
            const show = fallbackBox.style.display === 'none';
            fallbackBox.style.display = show ? 'block' : 'none';
            btnToggleFallback.setAttribute('aria-expanded', String(show));
            if (fallbackToggleLabel) fallbackToggleLabel.textContent = show ? '收起备选模型' : '展开备选模型';
            if (show) renderFallbackCheckboxes();
        });
    }
    if (monitorAiModelSelect) {
        monitorAiModelSelect.addEventListener('change', () => {
            monitorCustomAiModelInput.style.display = monitorAiModelSelect.value === 'custom' ? 'inline-block' : 'none';
            // 换首选后，其余候选默认全选为备选（尊重手动取消项）
            selectAllFallbackCandidates();
        });
    }
    if (monitorCustomAiModelInput) {
        monitorCustomAiModelInput.addEventListener('input', () => renderFallbackCheckboxes());
    }
    loadAvailableAiModels(false);

    function updateMonitorLoadWarning() {
        if (!monitorLoadWarningEl) return;
        const depth = parseInt((monitorMaxNotesInput || {}).value || '200', 10) || 200;
        const commentsOn = Boolean(monitorEnableCommentsCb && monitorEnableCommentsCb.checked);
        const subCommentsOn = Boolean(monitorEnableSubCommentsCb && monitorEnableSubCommentsCb.checked);
        const aiTagOn = Boolean(monitorEnableAiTagCb && monitorEnableAiTagCb.checked);
        const insuranceCheckOn = Boolean(monitorEnableInsuranceCheckCb && monitorEnableInsuranceCheckCb.checked);
        const onlyRealVoiceOn = Boolean(monitorOnlyRealVoiceCb && monitorOnlyRealVoiceCb.checked);
        const aiModelName = getSelectedAiModel();
        // 云端模型（含 / 命名空间）不占本地内存；本地模型按 tag 估算
        const isCloudModel = aiModelName.includes('/');
        const memTip = isCloudModel
            ? '云端模型，不占用本地内存'
            : (/0\.[68]b|1b/i.test(aiModelName)
                ? '超低内存模式（约 1GB 左右）'
                : (/2b|1\.7b|1\.5b/i.test(aiModelName) ? '约 1.5~1.9GB 内存' : '会占用较高本地内存'));
        const warnings = [];
        if (depth > 40) {
            warnings.push(`单轮深度设为 <strong>${depth}</strong>：将严格按您设定的 <strong>${depth} 篇</strong> 上限执行（已自动启用已入库去重、宽幅随机真人停顿防风控；如频触发滑块可适当调小深度）。`);
        }
        if (commentsOn || subCommentsOn) {
            warnings.push('已开启评论抓取：将完整按配置抓取评论，并自动跳过 0 评论帖以减少无效接口请求。');
        }
        if (aiTagOn || insuranceCheckOn) {
            const activeModes = [];
            if (aiTagOn) activeModes.push('帖子真实用户打标');
            if (insuranceCheckOn) activeModes.push('作者保险销售画像');
            warnings.push(`🤖 已开启本地模型能力（${activeModes.join(' + ')}｜模型: <code>${escapeHtml(aiModelName)}</code>，强制关闭思考 <code>think=false</code>）：线性串行执行，${memTip}，日志会实时输出可用内存与 Swap 交换情况。`);
        }
        if (insuranceCheckOn) {
            warnings.push('🕵️ 作者保险销售打标已启用「作者缓存 + 显性直判 + 非硬广才抓主页约20条列表」防风控机制。');
        }
        if (onlyRealVoiceOn) {
            warnings.push('🎯 已开启【只发含有真实声音的帖子】：仅向邮箱推送含有真实用户声音的线索贴，其余帖子仅入库留档不发信。');
        }
        if (getSelectedEmailDispatchMode() === 'count') {
            const mVal = Math.max(1, parseInt((monitorAiEvalBatchInput || {}).value || '10', 10) || 10);
            const nVal = Math.max(1, parseInt((monitorRealVoiceThresholdInput || {}).value || '5', 10) || 5);
            const maxWaitVal = Math.max(1, parseInt((monitorEmailMaxWaitInput || {}).value || '15', 10) || 15);
            warnings.push(`⏱️ 已开启【按条数触发发信】：每爬满 ${mVal} 条新帖判真、累计 ${nVal} 条真实信息即发，最长 ${maxWaitVal} 分钟兜底发信${aiTagOn ? '' : '（当前未开AI帖子打标，将按规则 real_user 计数）'}。`);
        }
        if (getSelectedEmailDispatchMode() === 'scheduled') {
            const schedTimes = getMonitorScheduleTimes();
            warnings.push(`🕒 已开启【指定时刻发信】：每天在 ${schedTimes.length ? schedTimes.join(' / ') : '未配置'} 定时汇总推送，其余时间仅抓取入库并提前打标。`);
        }
        if (warnings.length > 0) {
            monitorLoadWarningEl.style.display = 'block';
            monitorLoadWarningEl.innerHTML = `🛡️ <strong>运行负载与防风控提示：</strong>${warnings.join(' ')}`;
        } else {
            monitorLoadWarningEl.style.display = 'none';
            monitorLoadWarningEl.innerHTML = '';
        }
    }

    [monitorMaxNotesInput, monitorEnableCommentsCb, monitorEnableSubCommentsCb, monitorEnableAiTagCb, monitorEnableInsuranceCheckCb, monitorOnlyRealVoiceCb, monitorAiModelSelect, monitorCustomAiModelInput].forEach((el) => {
        if (el) el.addEventListener('change', updateMonitorLoadWarning);
        if (el && el.tagName === 'INPUT' && (el.type === 'number' || el.type === 'text')) el.addEventListener('input', updateMonitorLoadWarning);
    });
    updateMonitorLoadWarning();

    if (monitorForm) {
        monitorForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const keywords = document.getElementById('monitor_keywords').value.trim();
            const interval = parseInt(document.getElementById('monitor_interval').value) || 60;
            const dispatchMode = getSelectedEmailDispatchMode();
            const emailScheduleTimes = getMonitorScheduleTimes();
            const emailFirstDelay = Math.max(1, parseInt((monitorEmailFirstDelayInput || {}).value || (monitorEmailFirstPresetSelect || {}).value || '10', 10) || 10);
            const emailInterval = Math.max(1, parseInt((monitorEmailIntervalInput || {}).value || (monitorEmailIntervalSelect || {}).value || '60', 10) || 60);
            const aiEvalBatchSize = Math.max(1, parseInt((monitorAiEvalBatchInput || {}).value || '10', 10) || 10);
            const emailRealVoiceThreshold = Math.max(1, parseInt((monitorRealVoiceThresholdInput || {}).value || '5', 10) || 5);
            const emailMaxWaitMinutes = Math.max(1, parseInt((monitorEmailMaxWaitInput || {}).value || '15', 10) || 15);
            const maxNotes = parseInt(document.getElementById('monitor_max_notes_count').value) || 200;
            const startDate = document.getElementById('monitor_start_date').value;
            const endDate = document.getElementById('monitor_end_date').value;

            const searchSortType = (document.getElementById('monitor_search_sort_type') || {}).value || 'latest';
            const enableComments = document.getElementById('monitor_enable_comments') ? document.getElementById('monitor_enable_comments').checked : true;
            const enableSubComments = document.getElementById('monitor_enable_sub_comments') ? document.getElementById('monitor_enable_sub_comments').checked : true;

            const enablePeerFilter = document.getElementById('monitor_enable_peer_filter') ? document.getElementById('monitor_enable_peer_filter').checked : true;
            const peerFilterAction = (document.getElementById('monitor_peer_filter_action') || {}).value || 'tag';
            const excludeVerifiedUsers = document.getElementById('monitor_exclude_verified_users') ? document.getElementById('monitor_exclude_verified_users').checked : true;

            const realUserKeywords = (document.getElementById('monitor_real_user_keywords_input') || {}).value || '';
            const peerAuthorKeywords = (document.getElementById('monitor_peer_author_keywords_input') || {}).value || '';
            const peerTitleKeywords = (document.getElementById('monitor_peer_title_keywords_input') || {}).value || '';
            const peerTextKeywords = (document.getElementById('monitor_peer_text_keywords_input') || {}).value || '';
            const peerEmojiThreshold = parseInt((document.getElementById('monitor_peer_emoji_threshold_input') || {}).value) || 3;

            const enableMaxTextLength = document.getElementById('monitor_enable_max_text_length') ? document.getElementById('monitor_enable_max_text_length').checked : false;
            const maxTextLength = enableMaxTextLength ? (parseInt((document.getElementById('monitor_max_text_length_input') || {}).value) || 1000) : 0;
            const mainMandatoryKeyword = (document.getElementById('monitor_main_mandatory_keyword_input') || {}).value || '';
            const excludeKeywords = (document.getElementById('monitor_exclude_keywords_input') || {}).value || '';

            const enableAiTag = Boolean(monitorEnableAiTagCb && monitorEnableAiTagCb.checked);
            const enableInsuranceSalesCheck = Boolean(monitorEnableInsuranceCheckCb && monitorEnableInsuranceCheckCb.checked);
            const onlySendRealUserVoice = monitorOnlyRealVoiceCb ? Boolean(monitorOnlyRealVoiceCb.checked) : true;
            const aiModel = getSelectedAiModel();
            if ((enableAiTag || enableInsuranceSalesCheck) && !aiModel) {
                alert('模型列表尚未加载成功，请点击「🔄 刷新列表」后再启动（或关闭 AI 打标开关）。');
                return;
            }

            const sender = document.getElementById('monitor_sender_email').value.trim();
            const auth = document.getElementById('monitor_auth_code').value.trim();
            const senderPool = ((document.getElementById('monitor_sender_pool') || {}).value || '').trim();
            const receiver = document.getElementById('monitor_receiver_emails').value.trim();
            const classifiedExcludeKeywords = ((document.getElementById('monitor_classified_exclude_keywords') || {}).value || '').trim();
            const receiverRules = collectReceiverRulesPayload(false);
            refreshReceiverRulesLabelsAndSync();

            if (!keywords) {
                alert('请输入监控关键词！');
                return;
            }
            if (dispatchMode === 'scheduled' && emailScheduleTimes.length === 0) {
                alert('指定时刻发信模式请至少配置一个推送时刻（如 10:00）！');
                return;
            }
            if (!receiver && receiverRules.length === 0) {
                alert('请至少填写超级收件箱或一个分类收件箱地址！');
                return;
            }

            btnStartMonitor.disabled = true;
            btnStartMonitor.textContent = '⏳ 正在启动...';

            try {
                const resp = await fetch('/api/monitor/start', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        title: `小红书监控: ${keywords}`,
                        keywords: keywords,
                        interval_minutes: interval,
                        email_dispatch_mode: dispatchMode,
                        email_first_delay_minutes: emailFirstDelay,
                        email_interval_minutes: emailInterval,
                        email_schedule_times: emailScheduleTimes,
                        ai_eval_batch_size: aiEvalBatchSize,
                        email_real_voice_threshold: emailRealVoiceThreshold,
                        email_max_wait_minutes: emailMaxWaitMinutes,
                        max_notes_count: maxNotes,
                        start_date: startDate,
                        end_date: endDate,
                        search_sort_type: searchSortType,
                        enable_comments: enableComments,
                        enable_sub_comments: enableSubComments,
                        enable_peer_filter: enablePeerFilter,
                        peer_filter_action: peerFilterAction,
                        exclude_verified_users: excludeVerifiedUsers,
                        real_user_keywords: realUserKeywords,
                        peer_author_keywords: peerAuthorKeywords,
                        peer_title_keywords: peerTitleKeywords,
                        peer_text_keywords: peerTextKeywords,
                        peer_emoji_threshold: peerEmojiThreshold,
                        max_text_length: maxTextLength,
                        main_mandatory_keyword: mainMandatoryKeyword,
                        exclude_keywords: excludeKeywords,
                        enable_ai_tag: enableAiTag,
                        enable_insurance_sales_check: enableInsuranceSalesCheck,
                        only_send_real_user_voice: onlySendRealUserVoice,
                        ai_model: aiModel,
                        ai_models: getSelectedAiModels(),
                        ai_api_key: getNvidiaNimApiKey(),
                        sender_email: sender,
                        auth_code: auth,
                        sender_pool: senderPool,
                        receiver_emails: receiver,
                        classified_exclude_keywords: classifiedExcludeKeywords,
                        receiver_rules: receiverRules
                    })
                });
                const data = await resp.json();
                if (resp.ok && data.success) {
                    alert('🚀 实时监控任务已成功启动！系统将持续按设定规则与防营销策略进行巡检。');
                    await pollMonitorStatus();
                } else {
                    alert('启动失败: ' + (data.detail || data.msg || '未知错误'));
                    btnStartMonitor.disabled = false;
                }
            } catch (e) {
                alert('请求异常: ' + e.message);
                btnStartMonitor.disabled = false;
            } finally {
                btnStartMonitor.textContent = '🚀 启动持续监控';
            }
        });
    }

    // 3. 停止监控
    if (btnStopMonitor) {
        btnStopMonitor.addEventListener('click', async (e) => {
            if (e) {
                e.preventDefault();
                e.stopPropagation();
            }
            if (btnStopMonitor.dataset.stopping === 'true') return;

            btnStopMonitor.dataset.stopping = 'true';
            btnStopMonitor.disabled = true;
            btnStopMonitor.textContent = '⏳ 正在停止...';

            try {
                const resp = await fetch('/api/monitor/stop', { method: 'POST' });
                const data = await resp.json();
                if (resp.ok && data.success) {
                    await pollMonitorStatus();
                } else {
                    alert('停止失败: ' + (data.detail || data.msg || '未知原因'));
                }
            } catch (err) {
                alert('停止请求异常: ' + err.message);
            } finally {
                btnStopMonitor.dataset.stopping = 'false';
                btnStopMonitor.textContent = '⏹️ 停止监控';
                await pollMonitorStatus();
            }
        });
    }

    // 4. 扫码后恢复监控
    if (btnResumeMonitor) {
        btnResumeMonitor.addEventListener('click', async () => {
            try {
                const resp = await fetch('/api/monitor/resume', { method: 'POST' });
                const data = await resp.json();
                alert(data.msg || '监控已恢复');
                await pollMonitorStatus();
            } catch (e) {
                alert('恢复失败: ' + e.message);
            }
        });
    }

    // 5. 刷新巡检记录
    if (btnRefreshMonitorLogs) {
        btnRefreshMonitorLogs.addEventListener('click', () => loadMonitorRecords());
    }

    // 6. 状态轮询与看板渲染
    let isPollingMonitorStatus = false;
    async function pollMonitorStatus() {
        if (isPollingMonitorStatus) return;
        isPollingMonitorStatus = true;
        try {
            const resp = await fetch('/api/monitor/status');
            if (!resp.ok) return;
            const data = await resp.json();

            const badge = document.getElementById('monitor-status-badge');
            const statStatus = document.getElementById('stat-monitor-status');
            const statTotalRuns = document.getElementById('stat-total-runs');
            const statNotesFound = document.getElementById('stat-notes-found');
            const statEmailsSent = document.getElementById('stat-emails-sent');
            const statNextRun = document.getElementById('stat-next-run');
            const authAlert = document.getElementById('monitor-auth-alert');

            if (statTotalRuns) statTotalRuns.textContent = `${data.total_runs || 0} 次`;
            if (statNotesFound) statNotesFound.textContent = `${data.total_notes_found || 0} 篇`;
            updateDerivationSourceHint(data);
            const poolStat = data.sender_pool_status || {};
            if (statEmailsSent) {
                const poolDesc = (poolStat.total || 0) > 1
                    ? ` (池 ${poolStat.healthy ?? 0}/${poolStat.total} 可用)`
                    : '';
                statEmailsSent.textContent = `${data.total_emails_sent || 0} 封${poolDesc}`;
            }
            if (statNextRun) {
                if (data.is_running) {
                    const cfg = data.config || {};
                    const crawlNext = data.next_crawl_time ? `爬虫: ${data.next_crawl_time}` : '';
                    if (cfg.email_dispatch_mode === 'count') {
                        const realCnt = data.pending_real_voice_count ?? 0;
                        const realTh = cfg.email_real_voice_threshold || 5;
                        const unEvalCnt = data.pending_unevaluated_count ?? 0;
                        const evalM = cfg.ai_eval_batch_size || 10;
                        const progLine = `真实: ${realCnt}/${realTh} 条 · 待AI: ${unEvalCnt}/${evalM} 条`;
                        const emailNext = data.next_run_time ? `兜底: ${data.next_run_time}` : '兜底: 计算中...';
                        statNextRun.innerHTML = crawlNext
                            ? `${escapeHtml(progLine)}<br>${escapeHtml(emailNext)}<br>${escapeHtml(crawlNext)}`
                            : `${escapeHtml(progLine)}<br>${escapeHtml(emailNext)}`;
                    } else if (cfg.email_dispatch_mode === 'scheduled') {
                        const emailNext = data.next_run_time ? `下次定时: ${data.next_run_time}` : '下次定时: 计算中...';
                        statNextRun.innerHTML = crawlNext ? `${escapeHtml(emailNext)}<br>${escapeHtml(crawlNext)}` : escapeHtml(emailNext);
                    } else {
                        const emailNext = data.next_run_time ? `发信: ${data.next_run_time}` : '发信: 计算中...';
                        statNextRun.innerHTML = crawlNext ? `${escapeHtml(emailNext)}<br>${escapeHtml(crawlNext)}` : escapeHtml(emailNext);
                    }
                } else {
                    statNextRun.textContent = '-';
                }
            }

            const isStopping = btnStopMonitor && btnStopMonitor.dataset.stopping === 'true';

            if (data.status === 'running') {
                const cfg = data.config || {};
                let crawlingDesc;
                if (cfg.email_dispatch_mode === 'count') {
                    const realCnt = data.pending_real_voice_count ?? 0;
                    const realTh = cfg.email_real_voice_threshold || 5;
                    crawlingDesc = data.is_crawling
                        ? `🟢 抓取中 · 真实 ${realCnt}/${realTh}条`
                        : `🟢 待命中 · 真实 ${realCnt}/${realTh}条`;
                } else if (cfg.email_dispatch_mode === 'scheduled') {
                    const times = Array.isArray(cfg.email_schedule_times) && cfg.email_schedule_times.length
                        ? cfg.email_schedule_times.join('/')
                        : '10:00/14:00/16:00';
                    crawlingDesc = data.is_crawling
                        ? (data.batch_count > 0 ? `🟢 抓取中 · 第${data.batch_count}批已发` : '🟢 后台抓取中...')
                        : `🟢 等待定时发信 (${times})`;
                } else {
                    crawlingDesc = data.is_crawling ? (data.batch_count > 0 ? `🟢 抓取中 · 第${data.batch_count}批已发` : '🟢 后台抓取中...') : '🟢 等待发信周期';
                }
                if (badge) { badge.style.background = '#dcfce7'; badge.style.color = '#15803d'; badge.textContent = crawlingDesc; }
                if (statStatus) { statStatus.textContent = crawlingDesc; statStatus.style.color = '#15803d'; }
                if (btnStartMonitor) btnStartMonitor.disabled = true;
                if (btnStopMonitor && !isStopping) btnStopMonitor.disabled = false;
                if (authAlert) authAlert.style.display = 'none';
                if (btnResumeMonitor) btnResumeMonitor.style.display = 'none';
            } else if (data.status === 'waiting') {
                if (badge) { badge.style.background = '#fef9c3'; badge.style.color = '#a16207'; badge.textContent = '🟡 等待下次巡检'; }
                if (statStatus) { statStatus.textContent = '🟡 等待巡检中'; statStatus.style.color = '#a16207'; }
                if (btnStartMonitor) btnStartMonitor.disabled = true;
                if (btnStopMonitor && !isStopping) btnStopMonitor.disabled = false;
                if (authAlert) authAlert.style.display = 'none';
                if (btnResumeMonitor) btnResumeMonitor.style.display = 'none';
            } else if (data.status === 'cooling_down') {
                const coolText = data.error_message ? `🛡️ ${data.error_message}` : '🛡️ 频控冷却保护中·稍后自动重试';
                if (badge) { badge.style.background = '#fed7aa'; badge.style.color = '#c2410c'; badge.textContent = coolText; }
                if (statStatus) { statStatus.textContent = '🛡️ 频控冷却保护中'; statStatus.style.color = '#c2410c'; }
                if (btnStartMonitor) btnStartMonitor.disabled = true;
                if (btnStopMonitor && !isStopping) btnStopMonitor.disabled = false;
                if (authAlert) authAlert.style.display = 'none';
                if (btnResumeMonitor) {
                    btnResumeMonitor.style.display = 'inline-block';
                    btnResumeMonitor.textContent = '⚡ 立即重试';
                }
            } else if (data.status === 'auth_expired') {
                const errMsg = data.error_message || '';
                const isRiskTrip = (
                    errMsg.includes('风控熔断')
                    || errMsg.includes('滑块')
                    || errMsg.includes('Cookie 上下文')
                    || errMsg.includes('Verifytype')
                );
                if (badge) {
                    badge.style.background = '#fee2e2';
                    badge.style.color = '#b91c1c';
                    badge.textContent = isRiskTrip ? '🚨 发现滑块/风控·已立即暂停' : '🔴 登录态失效·待扫码';
                }
                if (statStatus) {
                    statStatus.textContent = isRiskTrip ? '🚨 滑块/风控已暂停' : '🔴 登录态失效';
                    statStatus.style.color = '#b91c1c';
                }
                if (btnStartMonitor) btnStartMonitor.disabled = true;
                if (btnStopMonitor && !isStopping) btnStopMonitor.disabled = false;
                if (authAlert) {
                    authAlert.style.display = 'block';
                    const alertTitle = document.getElementById('monitor-auth-alert-title');
                    const alertDesc = document.getElementById('monitor-auth-alert-desc');
                    if (isRiskTrip) {
                        if (alertTitle) alertTitle.textContent = '🚨 发现滑块 / 安全验证 / 上下文异常：监控已立即暂停并发送邮件！';
                        if (alertDesc) alertDesc.textContent = `${errMsg} 请前往调试 Chrome 打开 xiaohongshu.com/explore 手动完成滑块/刷新恢复后，点击下方【🔄 处理完毕，点击恢复运行】。`;
                    } else {
                        if (alertTitle) alertTitle.textContent = '🚨 紧急提醒：小红书登录态已失效！';
                        if (alertDesc) alertDesc.textContent = '系统已自动暂停巡检发信以保护账号。已发送告警邮件至您的 126 邮箱。请前往【采集中心】或 Chrome 调试窗口重新扫码登录，完成后点击下方【🔄 扫码后点击此处唤醒继续】。';
                    }
                }
                if (btnResumeMonitor) {
                    btnResumeMonitor.style.display = 'inline-block';
                    btnResumeMonitor.textContent = isRiskTrip ? '🔄 处理完毕，点击恢复运行' : '🔄 扫码后点击此处唤醒继续';
                }
            } else {
                if (badge) { badge.style.background = '#e2e8f0'; badge.style.color = '#475569'; badge.textContent = '⚪ 已停止'; }
                if (statStatus) { statStatus.textContent = '⚪ 未启动'; statStatus.style.color = '#64748b'; }
                if (btnStartMonitor) btnStartMonitor.disabled = false;
                if (btnStopMonitor && !isStopping) btnStopMonitor.disabled = true;
                if (authAlert) authAlert.style.display = 'none';
                if (btnResumeMonitor) btnResumeMonitor.style.display = 'none';
            }

            // 渲染捕获的最新笔记流
            const notesContainer = document.getElementById('monitor-recent-notes-container');
            const recentCountBadge = document.getElementById('recent-notes-count');
            if (notesContainer && data.recent_notes) {
                if (recentCountBadge) recentCountBadge.textContent = `${data.recent_notes.length} 篇`;
                if (data.recent_notes.length === 0) {
                    notesContainer.innerHTML = '<div style="text-align: center; color: #94a3b8; padding: 40px 0;">暂未捕获到新增发布的笔记，启动监控后此处将实时滚动呈现。</div>';
                } else {
                    let html = '';
                    data.recent_notes.forEach((n, idx) => {
                        let qualityBadge = '';
                        if (n.quality_tag === 'real_user') {
                            qualityBadge = '<span style="font-size: 0.72rem; background: #dcfce7; color: #15803d; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;">🎯真实发声</span>';
                        } else if (n.quality_tag === 'peer_marketing') {
                            qualityBadge = '<span style="font-size: 0.72rem; background: #fef3c7; color: #b45309; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;">📢疑似营销</span>';
                        }

                        let voiceBadge = '';
                        if (n.has_real_user_voice === 1) {
                            const loc = n.real_user_voice_location ? String(n.real_user_voice_location).trim() : '';
                            const vIcon = loc === '评论区' ? '💬' : '🎯';
                            const vBg = loc === '评论区' ? '#e0f2fe' : '#dcfce7';
                            const vFg = loc === '评论区' ? '#0369a1' : '#15803d';
                            const vLabel = loc ? `真实声音·${escapeHtml(loc)}` : '含真实声音';
                            voiceBadge = `<span style="font-size: 0.72rem; background: ${vBg}; color: ${vFg}; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;" title="${escapeHtml(n.ai_tag_reason || '')}">${vIcon}${vLabel}</span>`;
                        } else if (n.has_real_user_voice === 0) {
                            voiceBadge = `<span style="font-size: 0.72rem; background: #f1f5f9; color: #64748b; padding: 1px 6px; border-radius: 4px; margin-right: 6px;" title="${escapeHtml(n.ai_tag_reason || '')}">无真实声音</span>`;
                        }

                        let insBadge = '';
                        if (n.creator_is_insurance_sales === 1) {
                            insBadge = `<span style="font-size: 0.72rem; background: #fee2e2; color: #b91c1c; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 700;" title="${escapeHtml(n.creator_insurance_reason || '')}">🚨保险销售</span>`;
                        } else if (n.creator_is_insurance_sales === 0) {
                            insBadge = `<span style="font-size: 0.72rem; background: #f0fdf4; color: #15803d; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;" title="${escapeHtml(n.creator_insurance_reason || '')}">🟢非保险销售</span>`;
                        }

                        let insTypeBadge = '';
                        const rawInsType = (n.has_real_user_voice === 1) ? (n.insurance_type || '').trim() : '';
                        if (rawInsType && rawInsType !== '-') {
                            const tParts = rawInsType.split(/[、,\/]+/).map(s => s.trim()).filter(Boolean);
                            insTypeBadge = tParts.map(tp => {
                                const st = INSURANCE_TYPE_STYLE_MAP[tp] || { bg: '#eff6ff', fg: '#1d4ed8', icon: '🏷️' };
                                const prefix = st.icon ? `${st.icon}` : '';
                                return `<span style="font-size: 0.72rem; background: ${st.bg}; color: ${st.fg}; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;">${prefix}${escapeHtml(tp)}</span>`;
                            }).join('');
                        }

                        let voiceTimesHtml = '';
                        if (n.real_user_voice_times && String(n.real_user_voice_times).trim()) {
                            voiceTimesHtml = `<div style="font-size: 0.76rem; color: #dc2626; font-weight: 700; background: #fef2f2; border-left: 3px solid #dc2626; padding: 4px 8px; border-radius: 4px; margin-bottom: 6px; line-height: 1.4;">🕒 真实客户发声时间:<br>${realVoiceTimesFormat(n.real_user_voice_times)}</div>`;
                        }

                        let voiceCommentsHtml = '';
                        if (n.real_user_voice_comments && String(n.real_user_voice_comments).trim() && String(n.real_user_voice_comments).trim() !== '[]') {
                            voiceCommentsHtml = `<div style="font-size: 0.76rem; color: #0369a1; background: #f0f9ff; border-left: 3px solid #0284c7; padding: 5px 8px; border-radius: 4px; margin-bottom: 6px; line-height: 1.4;">💬 真实客户评论:<div style="margin-top:4px;">${realVoiceCommentsFormat(n.real_user_voice_comments)}</div></div>`;
                        }

                        html += `
                        <div style="padding: 12px 14px; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; box-shadow: 0 1px 2px rgba(0,0,0,0.02);">
                            <div style="display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 4px;">
                                <a href="${n.note_url || '#'}" target="_blank" style="font-weight: 600; color: #1e293b; text-decoration: none; font-size: 0.92rem; line-height: 1.4;">
                                    ${idx + 1}. ${qualityBadge}${voiceBadge}${insTypeBadge}${insBadge}${escapeHtml(n.title || '无标题')}
                                </a>
                                <span style="font-size: 0.78rem; color: #ea580c; background: #fff7ed; padding: 1px 6px; border-radius: 4px; white-space: nowrap; margin-left: 6px;">
                                    👍 ${n.liked_count || '0'}
                                </span>
                            </div>
                            ${voiceTimesHtml}
                            ${voiceCommentsHtml}
                            <div style="font-size: 0.82rem; color: #64748b; line-height: 1.4; margin-bottom: 6px;">
                                ${(n.desc || '').slice(0, 90)}${(n.desc || '').length > 90 ? '...' : ''}
                            </div>
                            <div style="font-size: 0.76rem; color: #94a3b8; display: flex; justify-content: space-between;">
                                <span>👤 ${n.nickname || '匿名'} (${n.ip_location || '未知'})</span>
                                <a href="${n.note_url || '#'}" target="_blank" style="color: #2563eb; text-decoration: none;">查看原帖 ➔</a>
                            </div>
                        </div>`;
                    });
                    notesContainer.innerHTML = html;
                }
            }

            // 加载巡检日志流水
            await loadMonitorRecords();
        } catch (e) {
            console.error('Error polling monitor status:', e);
        } finally {
            isPollingMonitorStatus = false;
        }
    }

    async function loadMonitorRecords() {
        const body = document.getElementById('monitor-logs-body');
        if (!body) return;
        try {
            const resp = await fetch('/api/monitor/records?limit=15');
            if (!resp.ok) return;
            const records = await resp.json();
            if (!records || records.length === 0) {
                body.innerHTML = '<tr><td colspan="4" class="text-center" style="color: #94a3b8; padding: 30px;">暂无巡检记录</td></tr>';
                return;
            }
            let rows = '';
            records.forEach(r => {
                let batchTag = '';
                if (r.batch_type === 'chunk_ongoing') {
                    batchTag = '<span style="font-size: 0.74rem; background: #e0f2fe; color: #0284c7; padding: 1px 6px; border-radius: 4px; margin-right: 6px;">⏳进行中分段</span>';
                } else if (r.batch_type === 'count_threshold') {
                    batchTag = '<span style="font-size: 0.74rem; background: #dcfce7; color: #15803d; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;">🎯满N条触发</span>';
                } else if (r.batch_type === 'max_wait_fallback') {
                    batchTag = '<span style="font-size: 0.74rem; background: #fef3c7; color: #b45309; padding: 1px 6px; border-radius: 4px; margin-right: 6px; font-weight: 600;">⏰兜底到期发信</span>';
                } else if (r.batch_type === 'chunk_completed') {
                    batchTag = '<span style="font-size: 0.74rem; background: #dcfce7; color: #15803d; padding: 1px 6px; border-radius: 4px; margin-right: 6px;">✅完成汇总</span>';
                } else if (r.batch_type === 'auth_expired') {
                    batchTag = '<span style="font-size: 0.74rem; background: #fee2e2; color: #b91c1c; padding: 1px 6px; border-radius: 4px; margin-right: 6px;">🚨登录失效</span>';
                } else if (r.batch_type === 'cooling_down') {
                    batchTag = '<span style="font-size: 0.74rem; background: #fed7aa; color: #c2410c; padding: 1px 6px; border-radius: 4px; margin-right: 6px;">🛡️风控冷却</span>';
                }

                const emailTag = r.email_sent ? '<span style="color: #16a34a; font-weight: 600;">已发送 ✉️</span>' : '<span style="color: #94a3b8;">静默未发</span>';
                const statusTag = r.status === 'auth_expired' ? '<span style="color: #dc2626; font-weight: 700;">🚨 登录失效</span>' : r.message;
                rows += `
                <tr>
                    <td style="color: #64748b; font-size: 0.82rem;">${r.run_time}</td>
                    <td style="font-weight: 600; color: ${r.notes_count > 0 ? '#16a34a' : '#64748b'};">${r.notes_count} 篇</td>
                    <td>${emailTag}</td>
                    <td style="color: #334155; font-size: 0.82rem;">${batchTag}${statusTag}</td>
                </tr>`;
            });
            body.innerHTML = rows;
        } catch (e) {
            console.error('Error loading monitor records:', e);
        }
    }

    // ---- 一键运行环境体检 (网络/分流IP、CDP浏览器、真实爬虫全链路发包探活、基础设施) ----
    async function runEnvCheck(triggerBtn, targetPanel, mode = 'monitor') {
        if (!targetPanel) return;
        const originalText = triggerBtn ? triggerBtn.textContent : '🩺 检测当前环境';
        if (triggerBtn) {
            triggerBtn.disabled = true;
            triggerBtn.textContent = '⏳ 真实探活中...';
        }
        const rawKw = mode === 'crawler'
            ? ((document.getElementById('keyword') || {}).value || '').trim()
            : ((document.getElementById('monitor_keywords') || {}).value || '').trim();
        const rawSort = mode === 'crawler'
            ? ((document.getElementById('search_sort_type') || {}).value || 'latest').trim()
            : ((document.getElementById('monitor_search_sort_type') || {}).value || 'latest').trim();
        const probeKeywords = rawKw || '猫咪';
        const senderEmailVal = ((document.getElementById('monitor_sender_email') || {}).value || '').trim();
        const authCodeVal = ((document.getElementById('monitor_auth_code') || {}).value || '').trim();

        targetPanel.style.display = 'block';
        targetPanel.innerHTML = `
            <div style="padding: 14px 16px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; color: #475569; font-size: 0.9rem;">
                ⏳ 正在按真实爬虫配置发起全链路探活（网络分流、CDP 浏览器、小红书 selfinfo → 搜索“${escapeHtml(probeKeywords)}” → 详情 /v1/feed 真实请求、SMTP 鉴权），请稍候 2~5 秒...
            </div>
        `;

        try {
            const resp = await fetch('/api/monitor/check_env', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    probe_detail: true,
                    keywords: probeKeywords,
                    search_sort_type: rawSort || 'latest',
                    sender_email: senderEmailVal,
                    auth_code: authCodeVal
                })
            });
            const data = await resp.json();
            if (!resp.ok || !data.success) {
                throw new Error(data.detail || data.msg || '环境检测接口返回失败');
            }

            const overallTheme = data.overall === 'ok'
                ? { bg: '#f0fdf4', border: '#86efac', color: '#166534' }
                : (data.overall === 'warn'
                    ? { bg: '#fffbeb', border: '#fcd34d', color: '#92400e' }
                    : { bg: '#fef2f2', border: '#fca5a5', color: '#991b1b' });

            const itemsHtml = (data.checks || []).map(item => {
                const st = item.status === 'ok'
                    ? { icon: '🟢', border: '#22c55e', bg: '#ffffff', tagColor: '#15803d', tagText: '正常' }
                    : (item.status === 'warn'
                        ? { icon: '🟡', border: '#f59e0b', bg: '#ffffff', tagColor: '#b45309', tagText: '注意' }
                        : { icon: '🔴', border: '#ef4444', bg: '#ffffff', tagColor: '#b91c1c', tagText: '异常' });
                return `
                    <div style="padding: 10px 12px; background: ${st.bg}; border: 1px solid #e2e8f0; border-left: 4px solid ${st.border}; border-radius: 6px;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
                            <span style="font-weight: 700; font-size: 0.9rem; color: #0f172a;">${st.icon} ${escapeHtml(item.title || '')}</span>
                            <span style="font-size: 0.78rem; font-weight: 700; color: ${st.tagColor};">${st.tagText}</span>
                        </div>
                        <div style="font-size: 0.86rem; font-weight: 600; color: #1e293b; margin-bottom: 3px;">${escapeHtml(item.summary || '')}</div>
                        <div style="font-size: 0.8rem; color: #64748b; margin-bottom: 4px; word-break: break-all;">${escapeHtml(item.detail || '')}</div>
                        <div style="font-size: 0.82rem; color: ${st.tagColor}; line-height: 1.4;">💡 建议：${escapeHtml(item.advice || '')}</div>
                    </div>
                `;
            }).join('');

            targetPanel.innerHTML = `
                <div style="padding: 14px 16px; background: ${overallTheme.bg}; border: 1px solid ${overallTheme.border}; border-radius: 8px;">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 10px; flex-wrap: wrap;">
                        <div style="font-weight: 700; font-size: 0.95rem; color: ${overallTheme.color};">${escapeHtml(data.overall_label || '')}</div>
                        <div style="display: flex; align-items: center; gap: 10px; font-size: 0.8rem; color: #64748b;">
                            <span>耗时 ${escapeHtml(String(data.duration_sec || 0))}s · ${escapeHtml(data.checked_at || '')}</span>
                            <button type="button" class="env-check-close-btn" style="border: none; background: transparent; cursor: pointer; font-size: 0.95rem; color: #64748b; padding: 0 4px;" title="收起报告">✕</button>
                        </div>
                    </div>
                    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 10px;">
                        ${itemsHtml}
                    </div>
                </div>
            `;
            const closeBtn = targetPanel.querySelector('.env-check-close-btn');
            if (closeBtn) {
                closeBtn.addEventListener('click', () => {
                    targetPanel.style.display = 'none';
                });
            }
        } catch (err) {
            targetPanel.innerHTML = `
                <div style="padding: 12px 14px; background: #fef2f2; border: 1px solid #fecaca; border-radius: 8px; color: #991b1b; font-size: 0.88rem;">
                    ❌ 环境检测请求失败：${escapeHtml(err.message || '未知错误')}
                </div>
            `;
        } finally {
            if (triggerBtn) {
                triggerBtn.disabled = false;
                triggerBtn.textContent = originalText;
            }
        }
    }

    const btnMonitorCheckEnv = document.getElementById('btn-monitor-check-env');
    const monitorEnvPanel = document.getElementById('monitor-env-check-panel');
    if (btnMonitorCheckEnv && monitorEnvPanel) {
        btnMonitorCheckEnv.addEventListener('click', () => runEnvCheck(btnMonitorCheckEnv, monitorEnvPanel, 'monitor'));
    }

    const btnCrawlerCheckEnv = document.getElementById('btn-crawler-check-env');
    const crawlerEnvPanel = document.getElementById('crawler-env-check-panel');
    if (btnCrawlerCheckEnv && crawlerEnvPanel) {
        btnCrawlerCheckEnv.addEventListener('click', () => runEnvCheck(btnCrawlerCheckEnv, crawlerEnvPanel, 'crawler'));
    }

    // 导航点击时立即刷新一次
    if (monitorNav) {
        monitorNav.addEventListener('click', () => {
            pollMonitorStatus();
            loadSalesKeywordsConfig();
            loadReviewQueue();
        });
    }

    // 默认定时轮询监控状态 (每 5 秒)
    setInterval(() => {
        const monitorSec = document.getElementById('monitor');
        if (monitorSec && monitorSec.classList.contains('active')) {
            pollMonitorStatus();
        }
    }, 5000);

    // ==================== 保险销售识别词表 ====================
    const hardKwEl = document.getElementById('monitor-hard-keywords');
    const weakKwEl = document.getElementById('monitor-weak-keywords');
    const salesKwStatusEl = document.getElementById('monitor-sales-kw-status');
    const salesKwPathBadgeEl = document.getElementById('sales-kw-path-badge');
    const hardKwCountEl = document.getElementById('hard-kw-count');
    const weakKwCountEl = document.getElementById('weak-kw-count');
    const btnSaveSalesKw = document.getElementById('btn-save-sales-kw');
    const btnRefreshSalesKw = document.getElementById('btn-refresh-sales-kw');

    function showSalesKwStatus(type, text) {
        if (!salesKwStatusEl) return;
        const palette = {
            ok: { bg: '#f0fdf4', border: '#bbf7d0', color: '#15803d' },
            warn: { bg: '#fffbeb', border: '#fde68a', color: '#b45309' },
            error: { bg: '#fef2f2', border: '#fecaca', color: '#b91c1c' },
            info: { bg: '#eff6ff', border: '#bfdbfe', color: '#1d4ed8' },
        };
        const p = palette[type] || palette.info;
        salesKwStatusEl.style.display = 'block';
        salesKwStatusEl.innerHTML = `<div style="padding: 8px 12px; border-radius: 6px; background: ${p.bg}; border: 1px solid ${p.border}; color: ${p.color}; font-weight: 600; font-size: 0.85rem;">${escapeHtml(text)}</div>`;
    }

    function splitKeywordInput(raw) {
        return String(raw || '')
            .split(/[,，\n\r]+/)
            .map((s) => s.trim())
            .filter(Boolean);
    }

    function updateKwCounts() {
        const hardN = splitKeywordInput(hardKwEl ? hardKwEl.value : '').length;
        const weakN = splitKeywordInput(weakKwEl ? weakKwEl.value : '').length;
        if (hardKwCountEl) hardKwCountEl.textContent = String(hardN);
        if (weakKwCountEl) weakKwCountEl.textContent = String(weakN);
    }

    async function loadSalesKeywordsConfig(showFeedback = false) {
        try {
            const resp = await fetch('/api/monitor/sales_keywords_config');
            const data = await resp.json();
            if (!resp.ok || !data) throw new Error('bad response');
            if (hardKwEl && Array.isArray(data.hard_keywords)) hardKwEl.value = data.hard_keywords.join('\n');
            if (weakKwEl && Array.isArray(data.weak_keywords)) weakKwEl.value = data.weak_keywords.join('\n');
            updateKwCounts();
            if (salesKwPathBadgeEl) {
                const fname = data.config_filename || 'insurance_sales_keywords.json';
                const updated = data.updated_at ? ` · ${data.updated_at}` : '';
                salesKwPathBadgeEl.textContent = `${fname}${updated}`;
                if (data.config_file) salesKwPathBadgeEl.title = data.config_file;
            }
            if (showFeedback) showSalesKwStatus('ok', '✅ 已重新加载词表');
        } catch (err) {
            if (showFeedback) showSalesKwStatus('error', `❌ 加载词表失败：${err.message || '网络错误'}`);
        }
    }

    async function saveSalesKeywordsConfig() {
        if (!btnSaveSalesKw) return;
        btnSaveSalesKw.disabled = true;
        const prevText = btnSaveSalesKw.textContent;
        btnSaveSalesKw.textContent = '⏳ 保存中...';
        try {
            const resp = await fetch('/api/monitor/sales_keywords_config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    hard_keywords: splitKeywordInput(hardKwEl ? hardKwEl.value : ''),
                    weak_keywords: splitKeywordInput(weakKwEl ? weakKwEl.value : ''),
                }),
            });
            const data = await resp.json().catch(() => ({}));
            if (resp.ok && data && data.success) {
                showSalesKwStatus('ok', `✅ ${data.msg || '词表已保存'}（${data.updated_at || ''}）`);
                if (hardKwEl) hardKwEl.value = (data.hard_keywords || []).join('\n');
                if (weakKwEl) weakKwEl.value = (data.weak_keywords || []).join('\n');
                updateKwCounts();
                if (salesKwPathBadgeEl && data.updated_at) {
                    salesKwPathBadgeEl.textContent = `${data.config_filename || 'insurance_sales_keywords.json'} · ${data.updated_at}`;
                }
            } else {
                showSalesKwStatus('error', `❌ 保存失败：${(data && (data.detail || data.msg)) || '未知错误'}`);
            }
        } catch (err) {
            showSalesKwStatus('error', `❌ 保存请求异常：${err.message || '网络错误'}`);
        } finally {
            btnSaveSalesKw.disabled = false;
            btnSaveSalesKw.textContent = prevText;
        }
    }

    if (btnSaveSalesKw) btnSaveSalesKw.addEventListener('click', saveSalesKeywordsConfig);
    if (btnRefreshSalesKw) {
        btnRefreshSalesKw.addEventListener('click', () => loadSalesKeywordsConfig(true));
    }
    if (hardKwEl) hardKwEl.addEventListener('input', updateKwCounts);
    if (weakKwEl) weakKwEl.addEventListener('input', updateKwCounts);

    // ==================== 门控误伤复核池 ====================
    const reviewQueueListEl = document.getElementById('review-queue-list');
    const reviewQueueCountEl = document.getElementById('review-queue-count');
    const reviewFilterStatusEl = document.getElementById('review-filter-status');
    const btnRefreshReviewQueue = document.getElementById('btn-refresh-review-queue');
    let reviewItemsCache = [];

    function fmtTs(ms) {
        const n = Number(ms || 0);
        if (!n) return '-';
        const d = new Date(n);
        const pad = (x) => String(x).padStart(2, '0');
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }

    function reviewStatusMeta(status) {
        if (status === 'approved') return { text: '已通过', bg: '#f0fdf4', color: '#15803d', border: '#bbf7d0' };
        if (status === 'rejected') return { text: '已驳回', bg: '#fef2f2', color: '#b91c1c', border: '#fecaca' };
        return { text: '待处理', bg: '#fffbeb', color: '#b45309', border: '#fde68a' };
    }

    function renderReviewItem(item) {
        const meta = reviewStatusMeta(item.status);
        const signal = item.buyer_signal ? `<span class="badge" style="background:#fef2f2;color:#b91c1c;">求购信号：${escapeHtml(item.buyer_signal)}</span>` : '';
        const kw = item.source_keyword ? `<span class="badge" style="background:#f1f5f9;color:#475569;">命中词：${escapeHtml(item.source_keyword)}</span>` : '';
        const pending = item.status === 'pending';
        const actionRow = pending
            ? `<div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap;align-items:center;">
                 <input type="text" class="review-note-input" placeholder="复核备注（可选）" style="flex:1;min-width:160px;font-size:0.8rem;padding:5px 8px;border:1px solid #e2e8f0;border-radius:6px;" />
                 <button class="btn btn-primary btn-sm review-approve-btn" style="font-size:0.8rem;padding:4px 12px;">✔ 通过（恢复非销售并重打标）</button>
                 <button class="btn btn-secondary-outline btn-sm review-reject-btn" style="font-size:0.8rem;padding:4px 12px;">✖ 驳回</button>
               </div>`
            : `<div style="margin-top:8px;font-size:0.8rem;color:#64748b;">复核时间：${fmtTs(item.reviewed_ts)}${item.review_note ? ` · 备注：${escapeHtml(item.review_note)}` : ''}</div>`;
        return `<div class="review-item" data-note-id="${escapeHtml(item.note_id)}" style="border:1px solid #e2e8f0;border-radius:8px;padding:12px;background:#fff;">
            <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start;">
                <div style="font-weight:600;font-size:0.9rem;color:#1e293b;line-height:1.4;">${escapeHtml(item.title || '(无标题)')}</div>
                <span class="badge" style="background:${meta.bg};color:${meta.color};border:1px solid ${meta.border};white-space:nowrap;">${meta.text}</span>
            </div>
            <div style="margin-top:6px;font-size:0.8rem;color:#64748b;">作者：${escapeHtml(item.nickname || item.user_id || '-')} · 发现：${fmtTs(item.detected_ts)}</div>
            ${item.desc ? `<div style="margin-top:6px;font-size:0.82rem;color:#475569;line-height:1.5;max-height:90px;overflow-y:auto;">${escapeHtml(item.desc)}</div>` : ''}
            <div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;">${signal}${kw}</div>
            ${item.author_reason ? `<div style="margin-top:6px;font-size:0.78rem;color:#94a3b8;">判定依据：${escapeHtml(item.author_reason)}</div>` : ''}
            ${actionRow}
        </div>`;
    }

    function renderReviewQueue(items) {
        if (!reviewQueueListEl) return;
        if (!Array.isArray(items) || items.length === 0) {
            reviewQueueListEl.innerHTML = '<div style="text-align:center;color:#94a3b8;padding:30px 0;">暂无记录</div>';
        } else {
            reviewQueueListEl.innerHTML = items.map(renderReviewItem).join('');
        }
        const pendingN = items.filter((it) => it.status === 'pending').length;
        if (reviewQueueCountEl) reviewQueueCountEl.textContent = `${pendingN} 条待处理`;
    }

    async function loadReviewQueue(showFeedback = false) {
        const status = (reviewFilterStatusEl && reviewFilterStatusEl.value) || 'pending';
        try {
            const resp = await fetch(`/api/monitor/review_queue?status=${encodeURIComponent(status)}&limit=200`);
            const data = await resp.json();
            if (!resp.ok || !data) throw new Error('bad response');
            reviewItemsCache = Array.isArray(data.items) ? data.items : [];
            renderReviewQueue(reviewItemsCache);
            if (showFeedback) {
                // 轻提示即可，不打断列表
                if (reviewQueueCountEl) reviewQueueCountEl.textContent = `${reviewItemsCache.filter((it) => it.status === 'pending').length} 条待处理`;
            }
        } catch (err) {
            if (reviewQueueListEl) {
                reviewQueueListEl.innerHTML = `<div style="text-align:center;color:#b91c1c;padding:30px 0;">加载失败：${escapeHtml(err.message || '网络错误')}</div>`;
            }
        }
    }

    async function reviewItemAction(noteId, action) {
        const itemEl = reviewQueueListEl && reviewQueueListEl.querySelector(`.review-item[data-note-id="${CSS.escape(noteId)}"]`);
        const noteInput = itemEl && itemEl.querySelector('.review-note-input');
        const payload = JSON.stringify({ review_note: ((noteInput && noteInput.value) || '').trim() });
        const btns = itemEl ? Array.from(itemEl.querySelectorAll('button')) : [];
        btns.forEach((b) => { b.disabled = true; });
        try {
            const resp = await fetch(`/api/monitor/review_queue/${encodeURIComponent(noteId)}/${action}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: payload,
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !(data && data.success)) {
                throw new Error((data && (data.detail || data.msg)) || `HTTP ${resp.status}`);
            }
            // 直接从列表移除，避免状态筛选下的残留
            reviewItemsCache = reviewItemsCache.filter((it) => it.note_id !== noteId);
            renderReviewQueue(reviewItemsCache);
            if (reviewQueueListEl && !itemEl) await loadReviewQueue(false);
        } catch (err) {
            alert(`操作失败：${err.message || '网络错误'}`);
        } finally {
            btns.forEach((b) => { b.disabled = false; });
        }
    }

    if (reviewQueueListEl) {
        reviewQueueListEl.addEventListener('click', (ev) => {
            const approveBtn = ev.target.closest('.review-approve-btn');
            const rejectBtn = ev.target.closest('.review-reject-btn');
            if (!approveBtn && !rejectBtn) return;
            const itemEl = ev.target.closest('.review-item');
            const noteId = itemEl && itemEl.getAttribute('data-note-id');
            if (!noteId) return;
            reviewItemAction(noteId, approveBtn ? 'approve' : 'reject');
        });
    }
    if (btnRefreshReviewQueue) {
        btnRefreshReviewQueue.addEventListener('click', () => loadReviewQueue(true));
    }
    if (reviewFilterStatusEl) {
        reviewFilterStatusEl.addEventListener('change', () => loadReviewQueue(false));
    }

    // ==================== 输入历史下拉（记住填过的值） ====================
    // 把用户填过的值持久化到 localStorage，聚焦输入框时以浮层下拉列出，
    // 点击即回填，支持单条删除。刻意排除密码类字段（monitor_auth_code）。
    function initInputHistory() {
        const HISTORY_PREFIX = 'mc_input_history_v1:';
        const HISTORY_LIMIT = 15;
        const TARGET_IDS = [
            'monitor_sender_email',
            'monitor_receiver_emails',
            'monitor_classified_exclude_keywords',
            'monitor_main_mandatory_keyword_input',
            'monitor_exclude_keywords_input',
            'monitor_sender_pool_bulk',
            'keyword',
            'monitor_keywords',
            'topic_title',
            'q_keyword',
        ];

        const storeKey = (id) => HISTORY_PREFIX + id;

        function loadHistory(id) {
            try {
                const raw = localStorage.getItem(storeKey(id));
                const arr = raw ? JSON.parse(raw) : [];
                return Array.isArray(arr) ? arr.filter((v) => typeof v === 'string' && v.trim()) : [];
            } catch (e) {
                return [];
            }
        }

        function saveHistory(id, value) {
            const v = String(value || '').trim();
            if (!v) return;
            const list = loadHistory(id).filter((x) => x !== v);
            list.unshift(v);
            try {
                localStorage.setItem(storeKey(id), JSON.stringify(list.slice(0, HISTORY_LIMIT)));
            } catch (e) {
                /* 隐私模式 / 配额满：静默降级，不影响主流程 */
            }
        }

        function removeHistoryItem(id, value) {
            const list = loadHistory(id).filter((x) => x !== value);
            try {
                localStorage.setItem(storeKey(id), JSON.stringify(list));
            } catch (e) {}
        }

        let panel = null;
        let activeInput = null;

        function ensurePanel() {
            if (panel) return panel;
            panel = document.createElement('div');
            panel.id = 'input-history-panel';
            panel.style.cssText = [
                'position: fixed',
                'z-index: 100000',
                'display: none',
                'max-height: 264px',
                'overflow-y: auto',
                'background: #fff',
                'border: 1px solid #cbd5e1',
                'border-radius: 8px',
                'box-shadow: 0 8px 24px rgba(15,23,42,0.14)',
                'padding: 4px',
                'font-size: 0.86rem',
                'color: #1e293b',
            ].join(';');
            document.body.appendChild(panel);
            return panel;
        }

        function positionPanel(input) {
            const r = input.getBoundingClientRect();
            const p = ensurePanel();
            p.style.left = `${Math.round(r.left)}px`;
            p.style.width = `${Math.max(220, Math.round(r.width))}px`;
            const spaceBelow = window.innerHeight - r.bottom;
            if (spaceBelow < 220 && r.top > 240) {
                p.style.top = '';
                p.style.bottom = `${Math.round(window.innerHeight - r.top + 4)}px`;
            } else {
                p.style.bottom = '';
                p.style.top = `${Math.round(r.bottom + 4)}px`;
            }
        }

        function hidePanel() {
            if (panel) panel.style.display = 'none';
            activeInput = null;
        }

        // applyFilter=false 时展示全部历史（聚焦场景）；true 时按当前输入过滤（打字场景）
        function renderPanel(input, applyFilter = true) {
            const typed = String(input.value || '').trim();
            const lower = typed.toLowerCase();
            const all = loadHistory(input.id);
            const items = applyFilter && lower
                ? all.filter((v) => v.toLowerCase().includes(lower) && v !== typed)
                : all.filter((v) => v !== typed);
            if (!items.length) {
                hidePanel();
                return;
            }

            const p = ensurePanel();
            p.innerHTML = '';

            const header = document.createElement('div');
            header.textContent = `最近填写 (${items.length})`;
            header.style.cssText = 'padding: 4px 8px 6px; font-size: 0.72rem; color: #94a3b8; border-bottom: 1px solid #f1f5f9; margin-bottom: 2px;';
            p.appendChild(header);

            items.forEach((value) => {
                const row = document.createElement('div');
                row.style.cssText = 'display:flex;align-items:center;gap:6px;padding:6px 8px;border-radius:6px;cursor:pointer;';
                row.addEventListener('mouseenter', () => { row.style.background = '#f1f5f9'; });
                row.addEventListener('mouseleave', () => { row.style.background = 'transparent'; });

                const text = document.createElement('span');
                text.textContent = value;
                text.title = value;
                text.style.cssText = 'flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;';
                row.appendChild(text);

                const del = document.createElement('span');
                del.textContent = '✕';
                del.title = '从历史中删除';
                del.style.cssText = 'flex:none;color:#cbd5e1;padding:0 4px;font-size:0.78rem;';
                del.addEventListener('mouseenter', () => { del.style.color = '#ef4444'; });
                del.addEventListener('mouseleave', () => { del.style.color = '#cbd5e1'; });
                del.addEventListener('mousedown', (ev) => {
                    ev.preventDefault();
                    ev.stopPropagation();
                    removeHistoryItem(input.id, value);
                    renderPanel(input, false);
                });
                row.appendChild(del);

                row.addEventListener('mousedown', (ev) => {
                    ev.preventDefault();
                    input.value = value;
                    input.dispatchEvent(new Event('input', { bubbles: true }));
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                    hidePanel();
                    input.focus();
                });

                p.appendChild(row);
            });

            positionPanel(input);
            p.style.display = 'block';
            activeInput = input;
        }

        TARGET_IDS.forEach((id) => {
            const input = document.getElementById(id);
            if (!input) return;

            saveHistory(id, input.value);
            input.setAttribute('autocomplete', 'off');

            input.addEventListener('focus', () => {
                // 聚焦时展示全部历史，不按当前值过滤（否则已有值的输入框永远看不到候选）
                if (loadHistory(id).length) renderPanel(input, false);
            });
            input.addEventListener('input', () => {
                if (activeInput === input) renderPanel(input, true);
            });
            input.addEventListener('change', () => saveHistory(id, input.value));
            input.addEventListener('blur', () => {
                saveHistory(id, input.value);
                setTimeout(() => {
                    if (activeInput === input) hidePanel();
                }, 120);
            });
            input.addEventListener('keydown', (ev) => {
                if (ev.key === 'Escape') hidePanel();
            });
        });

        document.addEventListener('mousedown', (ev) => {
            if (!panel || panel.style.display === 'none') return;
            if (panel.contains(ev.target)) return;
            if (activeInput && activeInput === ev.target) return;
            hidePanel();
        });
        window.addEventListener('resize', () => {
            if (activeInput) positionPanel(activeInput);
        });
        // 滚动时不关闭面板，而是跟随输入框重新定位（面板用 fixed 定位，不跟随会漂移）
        document.addEventListener(
            'scroll',
            (ev) => {
                if (!panel || panel.style.display === 'none' || !activeInput) return;
                if (panel.contains(ev.target)) return;
                const r = activeInput.getBoundingClientRect();
                if (r.bottom < 0 || r.top > window.innerHeight || r.width === 0) {
                    hidePanel(); // 输入框已滚出视口
                    return;
                }
                positionPanel(activeInput);
            },
            true,
        );
    }

    // 首屏进入监控页时拉取一次
    loadSalesKeywordsConfig(false);
    loadReviewQueue(false);

    // 输入历史：填过的邮箱/关键词自动变成下拉候选
    initInputHistory();

    // 关键词派生预览：编辑主词时实时展示会额外搜索的派生词
    initKeywordDerivationPreview();
});

    function updateDerivationSourceHint(statusData) {
        const hint = document.getElementById('derivation_source_hint');
        if (!hint) return;
        const d = statusData || {};
        // AI 派生原始推理链（reasoning_content）：有内容才展示，避免初次登录空白误报
        const thinkBox = document.getElementById('derivation_thinking_box');
        const thinkText = document.getElementById('derivation_thinking_text');
        const thinkModel = document.getElementById('derivation_thinking_model');
        const reasoning = (d.keyword_derivation_reasoning || '').trim();
        if (thinkBox && thinkText) {
            if (reasoning) {
                thinkText.textContent = reasoning;
                if (thinkModel) {
                    const m = (d.keyword_derivation_reasoning_model || '').replace(/^nvidia\//, '');
                    thinkModel.textContent = m ? `· ${m}` : '';
                }
                thinkBox.style.display = '';
            } else {
                thinkBox.style.display = 'none';
            }
        }
        const src = d.keyword_derivation_source;
        const running = !!d.is_running;
        // 未跑过任何一轮：显示预告，不误报「模型不可用」
        if (!src || src === 'none') {
            const previewMap = d.keyword_derivation_map || {};
            const hasPreview = Object.values(previewMap).some(v => Array.isArray(v) && v.length);
            hint.textContent = hasPreview
                ? '○ 启动监控后，每轮将用 AI 实时生成派生词（下方为预计词表）'
                : '';
            hint.style.color = '#94a3b8';
            return;
        }
        const scope = running ? '本轮' : '最近一轮';
        if (src === 'ai') {
            hint.textContent = `● ${scope}派生词由 AI 实时生成`;
            hint.style.color = '#4338ca';
        } else {
            hint.textContent = `● ${scope}派生词来自静态词表（模型不可用，已自动降级）`;
            hint.style.color = '#94a3b8';
        }
    }

    function initKeywordDerivationPreview() {
        const input = document.getElementById('monitor_keywords');
        const preview = document.getElementById('keyword_derivation_preview');
        if (!input || !preview) return;
        const hint = document.createElement('div');
        hint.id = 'derivation_source_hint';
        hint.style.cssText = 'font-size:0.74rem;margin-bottom:2px;';
        preview.parentNode.insertBefore(hint, preview);
        let timer = null;
        let seq = 0;
        const render = (map) => {
            const pairs = Object.entries(map || {}).filter(([, terms]) => Array.isArray(terms) && terms.length);
            if (!pairs.length) {
                preview.innerHTML = '<span style="color:#94a3b8;">当前无派生词（派生关闭或无匹配同义词）</span>';
                return;
            }
            const total = pairs.reduce((s, [, terms]) => s + terms.length, 0);
            const parts = pairs.map(([primary, terms]) =>
                `<span style="display:inline-block;margin:2px 10px 2px 0;"><b style="color:#334155;">${escapeHtml(primary)}</b> <span style="color:#94a3b8;">→</span> ${terms.map(t => `<span style="background:#eef2ff;color:#4338ca;padding:1px 6px;border-radius:4px;margin-left:3px;">${escapeHtml(t)}</span>`).join('')}</span>`
            ).join('');
            preview.innerHTML = `<div style="color:#64748b;">🔎 派生 ${total} 个搜索词一起检索（命中会标注归因主词）：</div><div style="margin-top:2px;">${parts}</div>`;
        };
        const fetchPreview = async () => {
            const my = ++seq;
            try {
                const kw = (input.value || '').trim();
                const resp = await fetch('/api/monitor/keyword_derivation?keywords=' + encodeURIComponent(kw));
                if (!resp.ok) return;
                const data = await resp.json();
                if (my !== seq) return;
                render(data.map || {});
            } catch (e) { /* 预览失败不打断输入 */ }
        };
        input.addEventListener('input', () => {
            clearTimeout(timer);
            timer = setTimeout(fetchPreview, 300);
        });
        fetchPreview();
    }
