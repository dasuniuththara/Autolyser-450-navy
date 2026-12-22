/**
 * Navy Hospital - Dialab Autolyser 450 Integration Bridge
 * Frontend SPA Application Logic with RS-232 Serial COM Port & TCP/IP Network Support
 */

class App {
  constructor() {
    this.activeTab = 'dashboard';
    this.pollInterval = null;
    this.mappings = [];
    this.results = [];
    this.comPorts = [];
    this.adminToken = sessionStorage.getItem('al450_admin_token') || '';
    this.adminUnlocked = false;
    this.init();
  }

  init() {
    this.refreshAuthStatus();
    this.refreshAll();
    this.startPolling();
    this.setupWorklistInput();
  }

  authHeaders(extra = {}) {
    const h = { ...extra };
    if (this.adminToken) h['X-Admin-Token'] = this.adminToken;
    return h;
  }

  async adminFetch(url, options = {}) {
    const opts = { ...options, headers: this.authHeaders(options.headers || {}) };
    const res = await fetch(url, opts);
    if (res.status === 401) {
      this.adminToken = '';
      this.adminUnlocked = false;
      sessionStorage.removeItem('al450_admin_token');
      this.updateAdminBadge();
      this.openAdminUnlockModal();
      this.showToast('Admin PIN required to change settings', 'error');
    }
    return res;
  }

  async refreshAuthStatus() {
    try {
      const res = await fetch('/api/auth/status', { headers: this.authHeaders() });
      if (!res.ok) return;
      const data = await res.json();
      this.adminUnlocked = !!data.unlocked;
      if (!this.adminUnlocked && this.adminToken) {
        this.adminToken = '';
        sessionStorage.removeItem('al450_admin_token');
      }
      this.updateAdminBadge(data.lock_enabled);
    } catch (e) {
      console.error('Auth status check failed:', e);
    }
  }

  updateAdminBadge(lockEnabled = true) {
    const btn = document.getElementById('header-admin-btn');
    const badge = document.getElementById('settings-admin-badge');
    if (!lockEnabled) {
      if (btn) {
        btn.innerHTML = '🔓 Admin Open';
        btn.className = 'btn btn-success btn-sm';
      }
      if (badge) {
        badge.textContent = '🔓 Lock Disabled';
        badge.className = 'badge badge-completed';
      }
      return;
    }
    if (this.adminUnlocked) {
      if (btn) {
        btn.innerHTML = '🔓 Admin Unlocked';
        btn.className = 'btn btn-success btn-sm';
        btn.title = 'Click to lock administrator settings';
      }
      if (badge) {
        badge.textContent = '🔓 Unlocked';
        badge.className = 'badge badge-completed';
      }
    } else {
      if (btn) {
        btn.innerHTML = '🔒 Admin Locked';
        btn.className = 'btn btn-secondary btn-sm';
        btn.title = 'Click to unlock administrator settings with PIN';
      }
      if (badge) {
        badge.textContent = '🔒 Locked';
        badge.className = 'badge badge-low';
      }
    }
  }

  handleAdminHeaderClick() {
    if (this.adminUnlocked) {
      this.lockAdmin();
    } else {
      this.openAdminUnlockModal();
    }
  }

  openAdminUnlockModal() {
    const modal = document.getElementById('admin-unlock-modal');
    const inp = document.getElementById('admin-unlock-pin');
    if (modal) modal.style.display = 'flex';
    if (inp) {
      inp.value = '';
      setTimeout(() => inp.focus(), 50);
    }
  }

  closeAdminUnlockModal() {
    const modal = document.getElementById('admin-unlock-modal');
    if (modal) modal.style.display = 'none';
  }

  async submitAdminUnlock(event) {
    event.preventDefault();
    const pin = (document.getElementById('admin-unlock-pin')?.value || '').trim();
    if (!pin) return;
    try {
      const res = await fetch('/api/auth/unlock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin })
      });
      const data = await res.json();
      if (res.ok && data.token) {
        this.adminToken = data.token;
        this.adminUnlocked = true;
        sessionStorage.setItem('al450_admin_token', data.token);
        this.updateAdminBadge(true);
        this.closeAdminUnlockModal();
        this.showToast('Administrator session unlocked (30 min)', 'success');
      } else {
        this.showToast(data.error || 'Invalid Admin PIN', 'error');
      }
    } catch (e) {
      this.showToast('Network error verifying Admin PIN', 'error');
    }
  }

  async lockAdmin() {
    try {
      await fetch('/api/auth/lock', { method: 'POST', headers: this.authHeaders() });
    } catch (e) {}
    this.adminToken = '';
    this.adminUnlocked = false;
    sessionStorage.removeItem('al450_admin_token');
    this.updateAdminBadge(true);
    this.showToast('Administrator session locked', 'info');
  }

  async changeAdminPin(event) {
    event.preventDefault();
    const curPin = (document.getElementById('sec-current-pin')?.value || '').trim();
    const newPin = (document.getElementById('sec-new-pin')?.value || '').trim();
    const confPin = (document.getElementById('sec-confirm-pin')?.value || '').trim();
    if (newPin !== confPin) {
      this.showToast('New PIN and confirmation do not match', 'error');
      return;
    }
    try {
      const res = await this.adminFetch('/api/auth/change-pin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_pin: curPin, new_pin: newPin })
      });
      const data = await res.json();
      if (res.ok && data.success) {
        if (data.token) {
          this.adminToken = data.token;
          this.adminUnlocked = true;
          sessionStorage.setItem('al450_admin_token', data.token);
          this.updateAdminBadge(true);
        }
        document.getElementById('admin-pin-form')?.reset();
        this.showToast(data.message || 'Admin PIN updated cleanly!', 'success');
      } else if (res.status !== 401) {
        this.showToast(data.error || 'Failed to update Admin PIN', 'error');
      }
    } catch (e) {
      this.showToast('Network error updating Admin PIN', 'error');
    }
  }

  setupWorklistInput() {
    setTimeout(() => {
      const inp = document.getElementById('worklist-search-input');
      if (inp) {
        inp.addEventListener('keyup', (e) => {
          if (e.key === 'Enter') this.queryWorklistManual();
        });
      }
    }, 500);
  }

  startPolling() {
    if (this.pollInterval) clearInterval(this.pollInterval);
    this.pollInterval = setInterval(() => {
      this.loadStatus();
      if (this.activeTab === 'dashboard') {
        this.loadLiveResults();
        this.loadLogs();
      }
      if (this.activeTab === 'validation') this.loadValidationOrders(true);
      if (this.activeTab === 'worklist') this.loadWorklistHistory();
      if (this.activeTab === 'results') this.loadAllResults();
      if (this.activeTab === 'astm') this.loadAstmTraffic();
      if (this.activeTab === 'connectivity') this.loadConnectivityLogs();
      if (this.activeTab === 'settings') this.loadLogs();
    }, 2000);
  }

  switchTab(tabId) {
    this.activeTab = tabId;
    document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.style.display = 'none');

    const targetContent = document.getElementById(`tab-${tabId}`);
    if (targetContent) targetContent.style.display = 'block';

    const activeBtn = Array.from(document.querySelectorAll('.tab-btn')).find(btn => 
      btn.getAttribute('onclick')?.includes(tabId)
    );
    if (activeBtn) activeBtn.classList.add('active');

    if (tabId === 'dashboard') {
      this.loadLiveResults();
      this.loadLogs();
    }
    if (tabId === 'validation') {
      this.loadValidationOrders();
    }
    if (tabId === 'worklist') {
      this.loadWorklistHistory();
      this.loadLocalWorklistOrders();
      this.loadAllConfig();
    }
    if (tabId === 'results') this.loadAllResults();
    if (tabId === 'mappings') this.loadMappings();
    if (tabId === 'astm') this.loadAstmTraffic();
    if (tabId === 'connectivity') this.loadConnectivityLogs();
    if (tabId === 'settings') {
      this.loadLogs();
      this.loadAllConfig();
      this.scanComPorts();
    }
  }


  async refreshAll() {
    await this.loadStatus();
    await this.loadLiveResults();
    await this.loadLogs();
    await this.loadMappings();
    this.showToast('Data refreshed successfully', 'info');
  }

  async loadStatus() {
    try {
      const res = await fetch('/api/status');
      if (!res.ok) return;
      const data = await res.json();

      document.getElementById('kpi-samples').textContent = data.stats.total_samples || 0;
      document.getElementById('kpi-completed').textContent = data.stats.updated_tests ?? data.stats.completed_tests ?? 0;
      document.getElementById('kpi-linearity').textContent = data.stats.linearity_alerts || 0;
      document.getElementById('kpi-unmapped').textContent = data.stats.unmapped_errors || 0;
      document.getElementById('kpi-packets').textContent = data.stats.total_packets || 0;

      if (data.tcp_port) {
        const hostStr = data.tcp_host || '0.0.0.0';
        const isTcpActive = data.tcp_enabled !== false;
        document.getElementById('header-tcp-port').textContent = isTcpActive ? `${hostStr}:${data.tcp_port}` : 'Disabled';
        const dashTcpBadge = document.getElementById('dash-tcp-badge');
        if (dashTcpBadge) {
          dashTcpBadge.textContent = isTcpActive ? `Listening (${hostStr}:${data.tcp_port})` : 'Disabled';
          dashTcpBadge.className = isTcpActive ? 'badge badge-completed' : 'badge badge-low';
        }
      }
      if (data.serial_port) {
        document.getElementById('header-serial-port').textContent = data.serial_enabled ? data.serial_port : 'Disabled';
        document.getElementById('header-serial-baud').textContent = data.serial_baudrate || 9600;
        const dashComBadge = document.getElementById('dash-com-badge');
        if (dashComBadge) {
          dashComBadge.textContent = `${data.serial_enabled ? 'Active' : 'Disabled'} (${data.serial_port} @ ${data.serial_baudrate || 9600})`;
          dashComBadge.className = data.serial_enabled ? 'badge badge-normal' : 'badge badge-low';
        }
      }

      // Sync Quick Interface Mode dropdown & Highlight Active Mode Card
      const isSerial = !!data.serial_enabled;
      const isTcp = data.tcp_enabled !== false;

      const cardDual = document.getElementById('mode-card-dual');
      const cardSerial = document.getElementById('mode-card-serial');
      const cardTcp = document.getElementById('mode-card-tcp');

      if (cardDual) cardDual.classList.toggle('active', isSerial && isTcp);
      if (cardSerial) cardSerial.classList.toggle('active', isSerial && !isTcp);
      if (cardTcp) cardTcp.classList.toggle('active', !isSerial && isTcp);

      const quickModeSelect = document.getElementById('quick-interface-mode');
      if (quickModeSelect) {
        if (isSerial && isTcp) quickModeSelect.value = 'DUAL';
        else if (isSerial && !isTcp) quickModeSelect.value = 'SERIAL';
        else if (!isSerial && isTcp) quickModeSelect.value = 'TCP';
      }


      if (data.protocol_mode) {
        const pmEl = document.getElementById('header-protocol-mode');
        if (pmEl) pmEl.textContent = data.protocol_mode;
      }

      if (data.db_status) {
        document.getElementById('header-db-status').textContent = `MySQL: ${data.db_status}`;
        const dashDbBadge = document.getElementById('dash-db-badge');
        if (dashDbBadge) {
          dashDbBadge.textContent = data.db_status;
          dashDbBadge.className = data.db_connected ? 'badge badge-normal' : 'badge badge-low';
        }
      }
    } catch (e) {
      console.error('Status fetch error:', e);
    }
  }

  async setInterfaceMode(mode) {
    try {
      const res = await this.adminFetch('/api/config/interface-mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: mode })
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || `Interface mode updated to ${mode}`, 'success');
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Failed to update interface mode', 'error');
      }
    } catch (e) {
      this.showToast('Network error setting interface mode', 'error');
    }
  }

  async toggleInterface(target, action = 'toggle') {
    try {
      const res = await this.adminFetch('/api/interface/toggle', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target: target, action: action })
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || `Interface ${target} updated`, 'success');
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Failed to toggle interface', 'error');
      }
    } catch (e) {
      this.showToast('Network error toggling interface', 'error');
    }
  }

  async testDbConnection() {
    try {
      const payload = {
        host: (document.getElementById('db-host')?.value || '').trim(),
        port: parseInt(document.getElementById('db-port')?.value) || 3306,
        user: (document.getElementById('db-user')?.value || '').trim(),
        password: document.getElementById('db-pass')?.value || '',
        database: (document.getElementById('db-name')?.value || '').trim()
      };
      this.showToast(`Testing HHIMS Database connection on ${payload.host}:${payload.port}...`, 'info');
      const res = await fetch('/api/db/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (data.connected) {
        this.showToast(`Connected to HHIMS! Version: ${data.db_version} (${data.latency_ms} ms)`, 'success');
      } else {
        this.showToast(`DB Connection Failed: ${data.message || data.error}`, 'error');
      }
      this.loadStatus();
    } catch (e) {
      this.showToast('Network error testing database connection', 'error');
    }
  }

  async loadPresetMappings() {
    if (!confirm('Load all 23 official Navy Hospital Dialab Autolyser 450 test code mappings?')) return;
    try {
      const res = await this.adminFetch('/api/mappings/presets', { method: 'POST' });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Preset mappings loaded successfully', 'success');
        this.loadMappings();
      } else {
        this.showToast(data.error || 'Failed to load preset mappings', 'error');
      }
    } catch (e) {
      this.showToast('Network error loading preset mappings', 'error');
    }
  }

  async syncPendingNow() {
    try {
      this.showToast('Pushing pending analyzer results to Navy HHIMS...', 'info');
      const res = await fetch('/api/sync', { method: 'POST' });
      const data = await res.json();
      if (res.ok && (data.synced_count || 0) > 0) {
        this.showToast(data.message || `Synced ${data.synced_count} result(s) to HHIMS`, 'success');
      } else {
        this.showToast(data.message || 'No pending results pushed', data.failed_count ? 'warning' : 'info');
      }
      this.loadLiveResults();
      this.loadAllResults();
      this.loadStatus();
    } catch (e) {
      this.showToast('Error running HHIMS push', 'error');
    }
  }

  async pushSingleResult(resultId) {
    try {
      this.showToast(`Pushing result #${resultId} to Navy HHIMS...`, 'info');
      const res = await fetch(`/api/results/${resultId}/push`, { method: 'POST' });
      const data = await res.json();
      this.showToast(data.message || (data.success ? 'Pushed to HHIMS' : 'Push failed'), data.success ? 'success' : 'error');
      this.loadLiveResults();
      this.loadAllResults();
    } catch (e) {
      this.showToast(`Network error pushing result #${resultId}`, 'error');
    }
  }





  async loadLiveResults() {
    try {
      const res = await fetch('/api/results?limit=10');
      if (!res.ok) return;
      const data = await res.json();
      this.renderTable('live-results-tbody', data, true);
    } catch (e) {
      console.error('Live results error:', e);
    }
  }

  async loadAllResults() {
    try {
      const search = document.getElementById('results-search')?.value || '';
      const filter = document.getElementById('results-filter-status')?.value || 'ALL';
      const res = await fetch(`/api/results?limit=100&search=${encodeURIComponent(search)}&status=${encodeURIComponent(filter)}`);
      if (!res.ok) return;
      const data = await res.json();
      this.results = data;
      this.renderTable('all-results-tbody', data, false);
    } catch (e) {
      console.error('All results error:', e);
    }
  }

  filterResults() {
    this.loadAllResults();
  }

  renderTable(tbodyId, rows, isLive = false) {
    const tbody = document.getElementById(tbodyId);
    if (!tbody) return;

    if (!rows || rows.length === 0) {
      tbody.innerHTML = `<tr><td colspan="${isLive ? 9 : 12}" style="text-align: center; color: var(--text-muted); padding: 2rem;">No specimen records found.</td></tr>`;
      return;
    }

    tbody.innerHTML = rows.map(r => {
      const barcode = r.lab_order_id || r.barcode || '';
      const hin = r.hin || r.patient_hin || 'N/A';
      const processedVal = r.test_value || r.processed_value || '';
      const flag = r.machine_flag || r.linearity_flag || 'NORMAL';

      let badgeClass = 'badge-normal';
      let linText = flag;
      if (flag === 'LOW' || flag === 'Low Linearity') {
        badgeClass = 'badge-low';
        linText = '< LOW';
      } else if (flag === 'HIGH' || flag === 'High Linearity') {
        badgeClass = 'badge-high';
        linText = '> HIGH';
      } else if (r.status === 'QUARANTINED' || flag === 'ANALYZER_ERROR') {
        badgeClass = 'badge-high';
        linText = 'QUARANTINED';
      } else if (r.status === 'UNMAPPED' || r.status === 'REFUSED' || (r.error_message && r.error_message.includes('Unmapped'))) {
        badgeClass = 'badge-unmapped';
        linText = r.status === 'REFUSED' ? 'REFUSED' : 'UNMAPPED';
      }

      const timeStr = r.received_at ? r.received_at.split('T')[0] + ' ' + (r.received_at.split('T')[1] || '').substring(0, 8) : '';

      const statusCls = r.status === 'PENDING'
        ? 'badge-low'
        : (r.status === 'QUARANTINED' || r.status === 'REFUSED' || r.status === 'UNMAPPED'
          ? 'badge-high'
          : 'badge-completed');
      const canPush = !r.hhims_synced && r.status !== 'QUARANTINED' && r.status !== 'UNMAPPED';

      if (isLive) {
        return `
          <tr>
            <td><strong style="color: var(--accent-blue);">${this.escape(barcode)}</strong></td>
            <td><code>${this.escape(hin)}</code></td>
            <td><span class="badge" style="background:#1e293b;">${this.escape(r.machine_code)}</span></td>
            <td><code>${this.escape(r.lab_id || '-')}</code></td>
            <td><span style="color:var(--text-muted);">${this.escape(r.raw_value)}</span></td>
            <td><strong style="color:var(--text-primary);">${this.escape(processedVal)}</strong> ${this.escape(r.unit || '')}</td>
            <td><span class="badge ${badgeClass}">${this.escape(linText)}</span></td>
            <td><span class="badge ${statusCls}">${this.escape(r.status)}</span></td>
            <td style="font-size:0.75rem; color:var(--text-secondary);">${timeStr}</td>
          </tr>
        `;
      } else {
        return `
          <tr>
            <td>#${r.id}</td>
            <td><strong style="color: var(--accent-blue);">${this.escape(barcode)}</strong></td>
            <td><code>${this.escape(hin)}</code><br><small style="color:var(--text-muted);">${this.escape(r.patient_name || '')}</small></td>
            <td><span class="badge" style="background:#1e293b;">${this.escape(r.machine_code)}</span></td>
            <td>${this.escape(r.test_name || r.machine_code)}</td>
            <td><code>${this.escape(r.lab_id || '-')}</code></td>
            <td>${this.escape(r.raw_value)}</td>
            <td><strong>${this.escape(processedVal)}</strong> ${this.escape(r.unit || '')}</td>
            <td><span class="badge ${badgeClass}">${this.escape(linText)}</span></td>
            <td><span class="badge ${statusCls}">${this.escape(r.status)}</span></td>
            <td style="font-size:0.75rem; color:var(--text-secondary);">${timeStr}</td>
            <td style="display:flex; gap:0.35rem;">
              ${canPush ? `<button class="btn btn-success btn-sm" onclick="app.pushSingleResult(${r.id})" title="Push directly to Navy HHIMS">📤 Push</button>` : ''}
              <button class="btn btn-secondary btn-sm" onclick="app.showDetailModal(${r.id})">🔍 Details</button>
            </td>
          </tr>
        `;
      }
    }).join('');
  }

  async loadMappings() {
    try {
      const res = await fetch('/api/mappings');
      if (!res.ok) return;
      this.mappings = await res.json();

      const tbody = document.getElementById('mappings-tbody');
      if (!tbody) return;

      if (this.mappings.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align: center; color: var(--text-muted); padding: 2rem;">No mappings configured in database.</td></tr>';
        return;
      }

      tbody.innerHTML = this.mappings.map(m => `
        <tr>
          <td><strong style="color: var(--accent-cyan); font-family: var(--font-mono);">${this.escape(m.machine_code)}</strong></td>
          <td><code>${this.escape(m.lab_id)}</code></td>
          <td>${this.escape(m.test_name || '-')}</td>
          <td>${m.no_decimals}</td>
          <td>${m.linearity_low ?? 'None'} – ${m.linearity_high ?? 'None'}</td>
          <td>${this.escape(m.unit || '-')}</td>
          <td><span class="badge ${m.allow_order === 0 ? 'badge-low' : 'badge-completed'}">${m.allow_order === 0 ? 'Calc Only' : 'Order = 1'}</span></td>
          <td>
            <button class="btn btn-secondary btn-sm" onclick="app.editMapping(${m.id})">✏️ Edit</button>
            <button class="btn btn-danger btn-sm" onclick="app.deleteMapping(${m.id})">🗑️</button>
          </td>
        </tr>
      `).join('');
    } catch (e) {
      console.error('Mappings fetch error:', e);
    }
  }

  openMappingModal(mapping = null) {
    const modal = document.getElementById('mapping-modal');
    const title = document.getElementById('modal-title');
    document.getElementById('mapping-form').reset();

    if (mapping) {
      title.textContent = 'Edit Test Mapping';
      document.getElementById('map-id').value = mapping.id;
      document.getElementById('map-code').value = mapping.machine_code;
      document.getElementById('map-labid').value = mapping.lab_id;
      document.getElementById('map-name').value = mapping.test_name || '';
      document.getElementById('map-decimals').value = mapping.no_decimals;
      document.getElementById('map-low').value = mapping.linearity_low ?? '';
      document.getElementById('map-high').value = mapping.linearity_high ?? '';
      document.getElementById('map-unit').value = mapping.unit || '';
      const allowEl = document.getElementById('map-allow-order');
      if (allowEl) allowEl.checked = mapping.allow_order !== 0;
    } else {
      title.textContent = 'Add New Test Mapping';
      document.getElementById('map-id').value = '';
      const allowEl = document.getElementById('map-allow-order');
      if (allowEl) allowEl.checked = true;
    }

    modal.style.display = 'flex';
  }

  closeMappingModal() {
    document.getElementById('mapping-modal').style.display = 'none';
  }

  editMapping(id) {
    const m = this.mappings.find(item => item.id === id);
    if (m) this.openMappingModal(m);
  }

  async saveMapping(event) {
    event.preventDefault();
    const allowEl = document.getElementById('map-allow-order');
    const payload = {
      machine_code: document.getElementById('map-code').value.trim().toUpperCase(),
      lab_id: document.getElementById('map-labid').value.trim(),
      test_name: document.getElementById('map-name').value.trim(),
      no_decimals: parseInt(document.getElementById('map-decimals').value) || 0,
      linearity_low: document.getElementById('map-low').value ? parseFloat(document.getElementById('map-low').value) : null,
      linearity_high: document.getElementById('map-high').value ? parseFloat(document.getElementById('map-high').value) : null,
      unit: document.getElementById('map-unit').value.trim(),
      allow_order: (!allowEl || allowEl.checked) ? 1 : 0
    };

    try {
      const res = await this.adminFetch('/api/mappings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast('Mapping rule saved successfully', 'success');
        this.closeMappingModal();
        this.loadMappings();
      } else {
        this.showToast(data.error || 'Failed to save mapping', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving mapping', 'error');
    }
  }

  async deleteMapping(id) {
    if (!confirm('Are you sure you want to delete this mapping rule?')) return;
    try {
      const res = await this.adminFetch(`/api/mappings/${id}`, { method: 'DELETE' });
      if (res.ok) {
        this.showToast('Mapping deleted', 'info');
        this.loadMappings();
      }
    } catch (e) {
      this.showToast('Error deleting mapping', 'error');
    }
  }

  async loadAstmTraffic() {
    try {
      const res = await fetch('/api/astm-traffic?limit=50');
      if (!res.ok) return;
      const traffic = await res.json();

      const tbody = document.getElementById('astm-traffic-tbody');
      if (!tbody) return;

      if (traffic.length === 0) {
        tbody.innerHTML = '<tr><td colspan="8" style="text-align: center; color: var(--text-muted); padding: 2rem;">No ASTM low-level packets logged yet.</td></tr>';
        return;
      }

      tbody.innerHTML = traffic.map(item => `
        <tr>
          <td><span class="badge ${item.direction === 'IN' ? 'badge-low' : 'badge-normal'}">${item.direction}</span></td>
          <td><strong>${item.event_type}</strong></td>
          <td>${item.frame_number ? '#' + item.frame_number : '-'}</td>
          <td><code style="font-size:0.75rem; color: #a5f3fc;">${this.escape(item.raw_content)}</code></td>
          <td><span style="font-family:var(--font-mono); font-size:0.7rem; color:var(--text-muted);">${(item.raw_hex || '').substring(0, 24)}...</span></td>
          <td><span class="badge badge-normal">${item.checksum_status}</span></td>
          <td style="font-size:0.75rem;">${item.client_ip || '127.0.0.1'}</td>
          <td style="font-size:0.75rem; color:var(--text-secondary);">${item.timestamp}</td>
        </tr>
      `).join('');
    } catch (e) {
      console.error('ASTM traffic fetch error:', e);
    }
  }

  async loadConnectivityLogs() {
    try {
      const channelFilter = document.getElementById('conn-channel-filter')?.value || 'ALL';
      const res = await fetch(`/api/connectivity-logs?limit=100&channel=${channelFilter}`);
      if (!res.ok) return;
      const logs = await res.json();

      const tbody = document.getElementById('connectivity-logs-tbody');
      if (!tbody) return;

      if (!logs || logs.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 2rem;">No connectivity events logged yet.</td></tr>';
        return;
      }

      tbody.innerHTML = logs.map(item => {
        let badgeClass = 'badge-normal';
        if (item.status === 'SUCCESS' || item.status === 'ONLINE' || item.status === 'CONNECTED' || item.status === 'LISTENING') badgeClass = 'badge-completed';
        else if (item.status === 'WARNING' || item.status === 'OFFLINE' || item.status === 'WAITING_PORT') badgeClass = 'badge-low';
        else if (item.status === 'ERROR') badgeClass = 'badge-high';

        let channelBadge = 'badge-normal';
        if (item.channel === 'SERIAL') channelBadge = 'badge-normal';
        else if (item.channel === 'TCP') channelBadge = 'badge-normal';
        else if (item.channel === 'DATABASE') channelBadge = 'badge-low';

        return `
          <tr>
            <td style="font-size:0.75rem; color:var(--text-secondary); white-space:nowrap;">${item.timestamp}</td>
            <td><span class="badge ${channelBadge}">${item.channel}</span></td>
            <td><strong>${item.event_type}</strong></td>
            <td><span class="badge ${badgeClass}">${item.status}</span></td>
            <td><code style="font-size:0.75rem; color:var(--accent-cyan);">${this.escape(item.client_info || '-')}</code></td>
            <td style="font-weight:500;">${this.escape(item.message)}</td>
            <td style="font-size:0.75rem; color:var(--text-secondary);">${this.escape(item.details || '-')}</td>
          </tr>
        `;
      }).join('');
    } catch (e) {
      console.error('Connectivity logs fetch error:', e);
    }
  }

  async clearConnectivityLogs() {
    if (!confirm('Are you sure you want to clear all connectivity log history?')) return;
    try {
      const res = await this.adminFetch('/api/connectivity-logs/clear', { method: 'POST' });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Connectivity logs cleared successfully', 'success');
        this.loadConnectivityLogs();
      } else {
        this.showToast(data.error || 'Failed to clear connectivity logs', 'error');
      }
    } catch (e) {
      this.showToast('Network error clearing connectivity logs', 'error');
    }
  }



  async loadAllConfig() {
    try {
      const res = await fetch('/api/config/all');
      if (!res.ok) return;
      const data = await res.json();

      // Populate Analyzer Machine ID
      if (data.analyzer && data.analyzer.machine_id) {
        const hdrMid = document.getElementById('header-machine-id');
        if (hdrMid) hdrMid.textContent = data.analyzer.machine_id;
        const wlBadge = document.getElementById('wl-machine-badge');
        if (wlBadge) wlBadge.textContent = `Machine: ${data.analyzer.machine_id}`;
      }

      // Populate Serial
      if (data.serial) {
        const s = data.serial;
        const enabledEl = document.getElementById('serial-enabled');
        const portEl = document.getElementById('serial-port-name');
        const baudEl = document.getElementById('serial-baudrate');
        const byteEl = document.getElementById('serial-bytesize');
        const parEl = document.getElementById('serial-parity');
        const stopEl = document.getElementById('serial-stopbits');

        if (enabledEl) enabledEl.checked = !!s.enabled;
        if (portEl) portEl.value = s.port || 'COM2';
        if (baudEl) baudEl.value = s.baudrate || 9600;
        if (byteEl) byteEl.value = s.bytesize || 8;
        if (parEl) parEl.value = s.parity || 'N';
        if (stopEl) stopEl.value = s.stopbits || 1;
      }

      // Populate Network
      if (data.network) {
        const n = data.network;
        const roleEl = document.getElementById('net-tcp-role');
        const hostEl = document.getElementById('net-host');
        const portEl = document.getElementById('net-port');
        const remHostEl = document.getElementById('net-remote-host');
        const remPortEl = document.getElementById('net-remote-port');
        const timeoutEl = document.getElementById('net-timeout');
        const hsEl = document.getElementById('net-handshake');

        if (roleEl) roleEl.value = n.tcp_role || 'SERVER';
        if (hostEl) hostEl.value = n.host || '0.0.0.0';
        if (remHostEl) remHostEl.value = n.remote_host || '';
        if (remPortEl) remPortEl.value = n.remote_port || 5000;
        const qHostEl = document.getElementById('quick-tcp-host');
        if (qHostEl) qHostEl.value = n.host || '0.0.0.0';
        const qPortEl = document.getElementById('quick-tcp-port');
        if (qPortEl) qPortEl.value = n.port || 5001;
        if (portEl) portEl.value = n.port || 5001;
        if (timeoutEl) timeoutEl.value = n.timeout || 30;
        if (hsEl) hsEl.value = n.handshake_timeout || 2.0;
      }

      // Populate Database
      if (data.database) {
        const d = data.database;
        const dHostEl = document.getElementById('db-host');
        const dPortEl = document.getElementById('db-port');
        const dUserEl = document.getElementById('db-user');
        const dPassEl = document.getElementById('db-pass');
        const dNameEl = document.getElementById('db-name');

        if (dHostEl) dHostEl.value = d.host || '10.40.3.52';
        if (dPortEl) dPortEl.value = d.port || 3306;
        if (dUserEl) dUserEl.value = d.user || 'lab_analyzer';
        if (dNameEl) dNameEl.value = d.database || 'hhims_navy_new';
        if (dPassEl) {
          if (d.has_password) {
            dPassEl.placeholder = '•••••••• (Saved — leave blank to keep)';
          } else {
            dPassEl.placeholder = '(Empty if none)';
          }
        }
      }

      // Populate Host Query Settings
      if (data.host_query) {
        const hq = data.host_query;
        const hqEnabled = document.getElementById('hq-enabled');
        const hqFrameMode = document.getElementById('hq-frame-mode');
        const hqNoOrder = document.getElementById('hq-no-order-mode');
        const hqSpec = document.getElementById('hq-specimen-type');
        const hqAction = document.getElementById('hq-action-code');
        const hqReport = document.getElementById('hq-report-type');
        const hqExcl = document.getElementById('hq-exclude-completed');
        const hqLocal = document.getElementById('hq-local-fallback');
        if (hqEnabled) hqEnabled.checked = !!hq.enabled;
        if (hqFrameMode) hqFrameMode.value = hq.frame_mode || 'AUTO';
        if (hqNoOrder) hqNoOrder.value = hq.no_order_mode || 'L_I';
        if (hqSpec) hqSpec.value = hq.default_specimen_type || 'SERUM';
        if (hqAction) hqAction.value = hq.action_code || 'N';
        if (hqReport) hqReport.value = hq.report_type || 'Q';
        if (hqExcl) hqExcl.checked = !!hq.exclude_completed_items;
        if (hqLocal) hqLocal.checked = hq.use_local_fallback_orders !== false;
      }
      if (data.variable_serial) {
        const vs = data.variable_serial;
        const elMode = document.getElementById('vs-protocol-mode');
        const elInt = document.getElementById('vs-poll-interval');
        const elPat = document.getElementById('vs-patient-len');
        const elCode = document.getElementById('vs-code-len');
        const elVal = document.getElementById('vs-val-len');
        const elCs = document.getElementById('vs-cs-len');
        const elEn = document.getElementById('vs-poll-enabled');
        if (elMode) elMode.value = vs.protocol_mode || 'VARIABLE_SERIAL';
        if (elInt) elInt.value = vs.poll_interval_seconds ?? 5;
        if (elPat) elPat.value = vs.patient_code_len ?? 15;
        if (elCode) elCode.value = vs.test_code_len ?? 4;
        if (elVal) elVal.value = vs.result_value_len ?? 7;
        if (elCs) elCs.value = vs.checksum_len ?? 3;
        if (elEn) elEn.checked = vs.poll_enabled !== false;
      }
    } catch (e) {
      console.error('Failed to load all config:', e);
    }
  }

  async scanComPorts() {
    try {
      const select = document.getElementById('serial-detected-ports');
      const quickSelect = document.getElementById('quick-com-port');
      if (select) select.innerHTML = '<option value="">Scanning COM ports...</option>';

      const res = await fetch('/api/comports');
      if (!res.ok) return;
      const data = await res.json();
      this.comPorts = data.ports || [];

      if (select) {
        if (this.comPorts.length === 0) {
          select.innerHTML = '<option value="">-- No physical COM ports detected (Type manually below) --</option>';
        } else {
          select.innerHTML = '<option value="">-- Select detected COM port --</option>' + 
            this.comPorts.map(p => `<option value="${p.port}">${p.port} - ${p.description}</option>`).join('');
        }
      }

      if (quickSelect && this.comPorts.length > 0) {
        quickSelect.innerHTML = this.comPorts.map(p => `<option value="${p.port}">${p.port} (${p.description})</option>`).join('');
      }
      this.showToast(`Found ${this.comPorts.length} COM ports`, 'info');
    } catch (e) {
      console.error('COM port scan error:', e);
    }
  }

  async saveQuickInterfaceConfig() {
    const comPort = document.getElementById('quick-com-port')?.value || 'COM1';
    const comBaud = parseInt(document.getElementById('quick-com-baud')?.value) || 9600;
    const tcpHost = document.getElementById('quick-tcp-host')?.value || '0.0.0.0';
    const tcpPort = parseInt(document.getElementById('quick-tcp-port')?.value) || 5001;

    this.showToast('Applying COM Port & TCP Listener settings...', 'info');

    try {
      // 1. Update Serial Configuration
      const sRes = await this.adminFetch('/api/config/serial', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          enabled: true,
          port: comPort,
          baudrate: comBaud,
          bytesize: 8,
          parity: 'N',
          stopbits: 1
        })
      });
      if (!sRes.ok) return;

      // 2. Update Network Configuration
      const nRes = await this.adminFetch('/api/config/network', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          enabled: true,
          host: tcpHost,
          port: tcpPort
        })
      });
      if (!nRes.ok) return;

      this.showToast(`Active Listeners Updated! Serial: ${comPort} @ ${comBaud} | TCP: ${tcpHost}:${tcpPort}`, 'success');
      this.loadStatus();
    } catch (e) {
      this.showToast(`Failed to update interface settings: ${e.message}`, 'error');
    }
  }

  onSelectDetectedPort() {
    const select = document.getElementById('serial-detected-ports');
    const portInput = document.getElementById('serial-port-name');
    if (select && select.value && portInput) {
      portInput.value = select.value;
    }
  }

  async saveSerialSettings(event) {
    event.preventDefault();
    const payload = {
      enabled: document.getElementById('serial-enabled').checked,
      port: document.getElementById('serial-port-name').value.trim().toUpperCase(),
      baudrate: parseInt(document.getElementById('serial-baudrate').value) || 9600,
      bytesize: parseInt(document.getElementById('serial-bytesize').value) || 8,
      parity: document.getElementById('serial-parity').value,
      stopbits: parseFloat(document.getElementById('serial-stopbits').value) || 1
    };

    this.showToast('Saving Serial COM port settings...', 'info');
    try {
      const res = await this.adminFetch('/api/config/serial', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Serial configuration saved!', 'success');
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Failed to save serial settings', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving serial config', 'error');
    }
  }

  async saveNetworkSettings(event) {
    event.preventDefault();
    const payload = {
      tcp_role: document.getElementById('net-tcp-role')?.value || 'SERVER',
      host: document.getElementById('net-host').value.trim(),
      port: parseInt(document.getElementById('net-port').value) || 5001,
      remote_host: (document.getElementById('net-remote-host')?.value || '').trim(),
      remote_port: parseInt(document.getElementById('net-remote-port')?.value) || 5000,
      timeout: parseInt(document.getElementById('net-timeout').value) || 30,
      handshake_timeout: parseFloat(document.getElementById('net-handshake').value) || 2.0
    };

    this.showToast('Saving TCP/IP network settings...', 'info');
    try {
      const res = await this.adminFetch('/api/config/network', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'TCP/IP network configuration saved!', 'success');
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Failed to save network settings', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving TCP/IP config', 'error');
    }
  }

  async saveDatabaseSettings(event) {
    event.preventDefault();
    const payload = {
      host: document.getElementById('db-host').value.trim(),
      port: parseInt(document.getElementById('db-port').value) || 3306,
      user: document.getElementById('db-user').value.trim(),
      password: document.getElementById('db-pass').value,
      database: document.getElementById('db-name').value.trim()
    };

    this.showToast('Testing and saving database connection...', 'info');
    try {
      const res = await this.adminFetch('/api/config/database', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Database settings saved!', data.connected ? 'success' : 'info');
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Failed to save database settings', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving database config', 'error');
    }
  }

  async triggerSimulation(type) {
    this.showToast(`Dispatching ${type} simulation stream to bridge...`, 'info');
    try {
      const res = await fetch('/api/simulate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ preset: type, channel: 'tcp' })
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast('Simulator finished! Sample processed and updated in HHIMS', 'success');
        this.refreshAll();
      } else {
        this.showToast(data.error || 'Simulation failed', 'error');
      }
    } catch (e) {
      this.showToast('Failed to trigger simulator', 'error');
    }
  }

  applyNavyDbPreset(host, dbName) {
    const hEl = document.getElementById('db-host');
    const pEl = document.getElementById('db-port');
    const uEl = document.getElementById('db-user');
    const nEl = document.getElementById('db-name');
    if (hEl) hEl.value = host;
    if (pEl) pEl.value = '3306';
    if (uEl) uEl.value = 'lab_analyzer';
    if (nEl) nEl.value = dbName;
    this.showToast(`Loaded Navy HHIMS preset (${host} / ${dbName}) — click Save Database Settings to persist.`, 'info');
  }

  async simulateVariableSerial() {
    const barcode = document.getElementById('sim-barcode')?.value.trim() || '261500';
    this.showToast(`Sending Variable Serial (STX/EOT Mod-256) frame for '${barcode}'...`, 'info');
    try {
      const res = await fetch('/api/simulate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ protocol: 'variable_serial', barcode: barcode })
      });
      const data = await res.json();
      if (res.ok && data.success) {
        this.showToast(data.message || 'Variable Serial transmission processed!', 'success');
        this.switchTab('dashboard');
        this.refreshAll();
      } else {
        this.showToast(data.error || data.message || 'Variable Serial simulation failed', 'error');
      }
    } catch (e) {
      this.showToast('Variable Serial simulation network error', 'error');
    }
  }

  async triggerVariablePoll(cmd) {
    const out = document.getElementById('var-poll-output');
    if (out) out.textContent = `Polling analyzer with command '${cmd}'...`;
    try {
      const res = await fetch('/api/variable-serial/poll', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ command: cmd })
      });
      const data = await res.json();
      if (out) out.textContent = `[${data.status || res.status}] ${data.message || ''}`;
      this.showToast(data.message || `Poll '${cmd}' completed`, data.success ? 'success' : 'info');
      if (data.status === 'INGESTED') this.refreshAll();
    } catch (e) {
      if (out) out.textContent = `Poll error: ${e.message}`;
      this.showToast('Poll request failed', 'error');
    }
  }

  async saveVariableSerialSettings(event) {
    event.preventDefault();
    const payload = {
      protocol_mode: document.getElementById('vs-protocol-mode')?.value || 'VARIABLE_SERIAL',
      poll_enabled: !!document.getElementById('vs-poll-enabled')?.checked,
      poll_interval_seconds: parseInt(document.getElementById('vs-poll-interval')?.value) || 5,
      patient_code_len: parseInt(document.getElementById('vs-patient-len')?.value) || 15,
      test_code_len: parseInt(document.getElementById('vs-code-len')?.value) || 4,
      result_value_len: parseInt(document.getElementById('vs-val-len')?.value) || 7,
      checksum_len: parseInt(document.getElementById('vs-cs-len')?.value) ?? 3
    };
    this.showToast('Saving Variable Serial protocol settings...', 'info');
    try {
      const res = await this.adminFetch('/api/config/variable-serial', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Variable Serial settings saved!', 'success');
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Failed to save Variable Serial settings', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving Variable Serial config', 'error');
    }
  }

  async handleCustomSim(event) {
    event.preventDefault();
    const channel = document.getElementById('sim-channel')?.value || 'tcp';
    const payload = {
      preset: 'custom',
      channel: channel,
      barcode: document.getElementById('sim-barcode').value.trim(),
      patient_hin: document.getElementById('sim-hin').value.trim(),
      patient_name: document.getElementById('sim-name').value.trim(),
      tests: [
        { code: 'GLU', value: document.getElementById('sim-gpsl').value.trim() },
        { code: 'GPT', value: document.getElementById('sim-alsl').value.trim() },
        { code: 'CREE', value: document.getElementById('sim-crsl').value.trim() }
      ]
    };

    this.showToast(`Transmitting ASTM data to bridge over ${channel.toUpperCase()}...`, 'info');
    try {
      const res = await fetch('/api/simulate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(`Sample received via ${channel.toUpperCase()} and committed to HHIMS!`, 'success');
        this.switchTab('dashboard');
        this.refreshAll();
      } else {
        this.showToast(data.error || 'Transmission failed', 'error');
      }
    } catch (e) {
      this.showToast('Transmission error', 'error');
    }
  }

  async loadLogs() {
    try {
      const res = await fetch('/api/logs');
      if (!res.ok) return;
      const data = await res.json();
      
      const formatted = (data.logs || []).map(line => this.formatLogLine(line)).join('<br>');

      const dashContainer = document.getElementById('dashboard-logs-container');
      if (dashContainer) {
        dashContainer.innerHTML = formatted;
        dashContainer.scrollTop = dashContainer.scrollHeight;
      }

      const settingsContainer = document.getElementById('logs-container');
      if (settingsContainer) {
        settingsContainer.innerHTML = formatted;
        settingsContainer.scrollTop = settingsContainer.scrollHeight;
      }
    } catch (e) {
      console.error('Logs fetch error:', e);
    }
  }

  formatLogLine(line) {
    let esc = this.escape(line);
    if (esc.includes('[ERROR')) {
      return `<span style="color: var(--accent-rose); font-weight: 600;">${esc}</span>`;
    }
    if (esc.includes('[WARNING')) {
      return `<span style="color: var(--accent-amber); font-weight: 600;">${esc}</span>`;
    }
    if (esc.includes('[INFO')) {
      esc = esc.replace(/\[INFO\s*\]/g, '<span style="color: var(--accent-blue); font-weight: 600;">[INFO]</span>');
    }
    if (esc.includes('[SERIAL]')) {
      esc = esc.replace(/\[SERIAL\]/g, '<span style="color: var(--accent-purple); font-weight: 600;">[SERIAL]</span>');
    }
    if (esc.includes('[TCP]')) {
      esc = esc.replace(/\[TCP\]/g, '<span style="color: var(--accent-emerald); font-weight: 600;">[TCP]</span>');
    }
    return esc;
  }


  showDetailModal(resultId) {
    const r = this.results.find(item => item.id === resultId);
    if (!r) return;
    alert(`Specimen Barcode: ${r.barcode}\nPatient HIN: ${r.patient_hin}\nTest: ${r.test_name} (${r.machine_code})\nHHIMS LABID: ${r.lab_id}\nRaw Value: ${r.raw_value}\nProcessed Value: ${r.processed_value} ${r.unit}\nLinearity Flag: ${r.linearity_flag}\nStatus: ${r.status}`);
  }

  exportResultsCSV() {
    if (!this.results || this.results.length === 0) {
      this.showToast('No results to export', 'error');
      return;
    }
    const headers = ['ID', 'Barcode', 'Patient_HIN', 'Machine_Code', 'HHIMS_LABID', 'Raw_Value', 'Processed_Value', 'Unit', 'Linearity_Flag', 'Status', 'Received_At'];
    const rows = this.results.map(r => [
      r.id,
      `"${r.barcode}"`,
      `"${r.patient_hin || ''}"`,
      `"${r.machine_code}"`,
      `"${r.lab_id || ''}"`,
      `"${r.raw_value}"`,
      `"${r.processed_value}"`,
      `"${r.unit || ''}"`,
      `"${r.linearity_flag}"`,
      `"${r.status}"`,
      `"${r.received_at}"`
    ]);

    const csvContent = 'data:text/csv;charset=utf-8,' + [headers.join(','), ...rows.map(e => e.join(','))].join('\n');
    const encodedUri = encodeURI(csvContent);
    const link = document.createElement('a');
    link.setAttribute('href', encodedUri);
    link.setAttribute('download', `autolyser450_navy_results_${new Date().toISOString().slice(0, 10)}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  }

  // ==========================================
  // Live Bidirectional Worklist Logic
  // ==========================================

  getTestDisplayName(code) {
    const testNames = {
      'ALB': 'Serum Albumin',
      'ALPI': 'Alkaline Phosphatase (ALP)',
      'AMYI': 'Serum Amylase',
      'BIDD': 'Direct Bilirubin',
      'BILT': 'Total Bilirubin',
      'CAAS': 'Serum Calcium',
      'CHO': 'Total Cholesterol',
      'CK': 'Creatine Kinase (CK)',
      'CREE': 'Serum Creatinine',
      'CRP': 'C-Reactive Protein (CRP)',
      'CRPN': 'CRP (Alternate)',
      'GGT': 'Gamma-GT (GGT)',
      'GLU': 'Blood Glucose (FBS/RBS/PPBS)',
      'GOT': 'AST (SGOT)',
      'GPT': 'ALT (SGPT)',
      'HDL': 'HDL Cholesterol',
      'PHO': 'Serum Phosphorus',
      'PT': 'Total Protein',
      'TRI': 'Triglycerides',
      'UAT': 'Serum Uric Acid',
      'URE': 'Blood Urea',
      'LDLC': 'LDL Cholesterol (Calculated)',
      'TCR': 'Total Chol / HDL Ratio'
    };
    return testNames[code.toUpperCase()] || code.toUpperCase();
  }

  queryWorklistManual() {
    const inp = document.getElementById('worklist-search-input');
    const val = inp ? inp.value.trim() : '';
    if (!val) {
      this.showToast('Please enter a Specimen / Barcode ID', 'error');
      return;
    }
    this.executeWorklistQuery(val);
  }

  quickQueryWorklist(sampleId) {
    const inp = document.getElementById('worklist-search-input');
    if (inp) inp.value = sampleId;
    this.executeWorklistQuery(sampleId);
  }

  async executeWorklistQuery(sampleId) {
    const cleanId = String(sampleId || '').trim();
    if (!cleanId) return;

    const resCard = document.getElementById('worklist-result-card');
    const badgeEl = document.getElementById('wl-res-badge');
    const sampleIdEl = document.getElementById('wl-res-sampleid');
    const testsCont = document.getElementById('wl-res-tests-container');

    if (resCard) resCard.style.display = 'block';
    if (sampleIdEl) sampleIdEl.textContent = cleanId;
    if (badgeEl) badgeEl.innerHTML = '<span class="badge badge-low">Querying HHIMS...</span>';
    if (testsCont) testsCont.innerHTML = '<span style="color: var(--text-muted); font-size: 0.85rem;">Searching database...</span>';

    try {
      const res = await fetch(`/api/worklist/query?sample_id=${encodeURIComponent(cleanId)}`);
      const data = await res.json();
      this.renderWorklistResult(cleanId, data, false);
    } catch (e) {
      if (badgeEl) badgeEl.innerHTML = '<span class="badge badge-high">QUERY ERROR</span>';
      this.showToast(`Error querying worklist: ${e.message}`, 'error');
    }
  }

  async simulateBarcodeScan() {
    const inp = document.getElementById('worklist-search-input');
    const cleanId = inp ? inp.value.trim() : '';
    if (!cleanId) {
      this.showToast('Please enter a Specimen / Barcode ID to simulate scan', 'error');
      return;
    }

    const resCard = document.getElementById('worklist-result-card');
    const badgeEl = document.getElementById('wl-res-badge');
    const sampleIdEl = document.getElementById('wl-res-sampleid');
    const testsCont = document.getElementById('wl-res-tests-container');

    if (resCard) resCard.style.display = 'block';
    if (sampleIdEl) sampleIdEl.textContent = cleanId;
    if (badgeEl) badgeEl.innerHTML = '<span class="badge badge-low">Sending ASTM Q|...</span>';
    if (testsCont) testsCont.innerHTML = '<span style="color: var(--text-muted); font-size: 0.85rem;">Waiting for Autolyser 450 LIS2-A Order Download...</span>';

    try {
      const res = await fetch('/api/worklist/simulate-scan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sample_id: cleanId })
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        if (badgeEl) badgeEl.innerHTML = '<span class="badge badge-high">ASTM SCAN FAILED</span>';
        this.showToast(data.error || 'ASTM Host Query simulation failed', 'error');
        return;
      }

      this.renderWorklistResult(cleanId, {
        found: (data.ticked_tests || []).length > 0,
        hin: data.hin,
        patient_name: data.patient_name,
        patient_dob: data.patient_dob,
        patient_sex: data.patient_sex,
        priority: data.priority,
        specimen_type: data.specimen_type,
        test_codes: data.ticked_tests || [],
        lab_ids: [],
        unmapped_lab_ids: [],
        source: 'LIVE ASTM TCP',
        astm_frames: data.frames_received || [],
        checksum_ok: data.checksum_ok,
        roundtrip_ms: data.roundtrip_ms,
        terminator_code: data.terminator_code
      }, true);

      this.loadWorklistHistory();
    } catch (e) {
      if (badgeEl) badgeEl.innerHTML = '<span class="badge badge-high">SCAN ERROR</span>';
      this.showToast(`Error simulating barcode scan: ${e.message}`, 'error');
    }
  }

  renderWorklistResult(cleanId, data, isLiveAstm = false) {
    const badgeEl = document.getElementById('wl-res-badge');
    const sourceBadgeEl = document.getElementById('wl-res-source-badge');
    const simBadgeEl = document.getElementById('wl-res-sim-badge');
    const hinEl = document.getElementById('wl-res-hin');
    const nameEl = document.getElementById('wl-res-name');
    const demoEl = document.getElementById('wl-res-demographics');
    const unmappedEl = document.getElementById('wl-res-unmapped-warning');
    const testsCont = document.getElementById('wl-res-tests-container');
    const rawFramesEl = document.getElementById('wl-res-raw-frames');

    const testCodes = data.test_codes || [];
    const unmapped = data.unmapped_lab_ids || [];

    if (sourceBadgeEl) {
      sourceBadgeEl.style.display = 'inline-block';
      sourceBadgeEl.textContent = data.source || 'HHIMS';
    }
    if (simBadgeEl) {
      if (isLiveAstm) {
        simBadgeEl.style.display = 'inline-block';
        simBadgeEl.className = data.checksum_ok ? 'badge badge-completed' : 'badge badge-high';
        simBadgeEl.textContent = `${data.checksum_ok ? 'CHECKSUM OK' : 'CHECKSUM ERR'} (${data.roundtrip_ms || 0} ms • L|1|${data.terminator_code || 'N'})`;
      } else {
        simBadgeEl.style.display = 'none';
      }
    }

    if (unmappedEl) {
      if (unmapped.length > 0) {
        unmappedEl.style.display = 'block';
        unmappedEl.innerHTML = `⚠️ <strong>Unmapped HHIMS LABID(s):</strong> <code>${this.escape(unmapped.join(', '))}</code> — Add these in <strong>Test Mappings</strong> so Autolyser 450 can auto-tick them.`;
      } else {
        unmappedEl.style.display = 'none';
      }
    }

    const demoText = `${data.patient_dob || 'DOB --'} • Sex: ${data.patient_sex || 'U'} • Prio: ${data.priority || 'R'} (${data.specimen_type || 'SERUM'})`;
    if (demoEl) demoEl.textContent = demoText;

    if (testCodes.length > 0) {
      if (badgeEl) badgeEl.innerHTML = `<span class="badge badge-completed">${isLiveAstm ? 'AUTO-TICKED' : 'MATCHED'} (${testCodes.length} TESTS)</span>`;
      if (hinEl) hinEl.textContent = data.hin || 'Not Specified';
      if (nameEl) nameEl.textContent = data.patient_name || 'Patient';

      if (testsCont) {
        testsCont.innerHTML = testCodes.map((code, idx) => {
          const displayName = this.getTestDisplayName(code);
          const labId = (data.lab_ids && data.lab_ids[idx]) ? data.lab_ids[idx] : '';
          return `
            <div style="background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.45); border-radius: 0.5rem; padding: 0.45rem 0.75rem; display: flex; align-items: center; gap: 0.55rem;">
              <span style="color: #34d399; font-size: 1rem; font-weight: 700;">☑</span>
              <span style="font-weight: 700; color: #38bdf8; font-family: var(--font-mono); font-size: 0.95rem;">${this.escape(code)}</span>
              <span style="font-size: 0.8rem; color: #f8fafc;">${this.escape(displayName)}</span>
              ${labId ? `<span style="font-size: 0.7rem; color: var(--text-muted); background: rgba(0,0,0,0.3); padding: 0.15rem 0.35rem; border-radius: 0.25rem;">LABID: ${this.escape(labId)}</span>` : ''}
            </div>
          `;
        }).join('');
      }

      if (rawFramesEl && data.astm_frames) {
        rawFramesEl.innerHTML = data.astm_frames.map(f => `<div style="color: #38bdf8; margin-bottom: 0.2rem;">${this.escape(f)}</div>`).join('');
      }
      this.showToast(`${isLiveAstm ? 'Autolyser 450 auto-ticked' : 'Found'} ${testCodes.length} tests for ${cleanId}`, 'success');
    } else {
      if (badgeEl) badgeEl.innerHTML = '<span class="badge badge-high">NO ORDER FOUND</span>';
      if (hinEl) hinEl.textContent = data.hin || '--';
      if (nameEl) nameEl.textContent = data.patient_name || '--';
      if (testsCont) {
        testsCont.innerHTML = `
          <div style="color: var(--accent-amber); font-size: 0.85rem; padding: 0.5rem; background: rgba(245, 158, 11, 0.1); border-radius: 0.375rem; border: 1px solid rgba(245, 158, 11, 0.25);">
            ⚠️ No auto-tickable tests found for <strong>${this.escape(cleanId)}</strong>. Analyzer receives <code>L|1|${this.escape(data.terminator_code || 'I')}</code>.
          </div>
        `;
      }
      if (rawFramesEl && data.astm_frames) {
        rawFramesEl.innerHTML = data.astm_frames.map(f => `<div style="color: var(--text-muted); margin-bottom: 0.2rem;">${this.escape(f)}</div>`).join('');
      }
      this.showToast(`No pending tests found for ${cleanId}`, 'info');
    }
  }

  async loadWorklistHistory() {
    try {
      const res = await fetch('/api/worklist/history?limit=30');
      if (!res.ok) return;
      const history = await res.json();

      const tbody = document.getElementById('worklist-history-tbody');
      if (!tbody) return;

      if (!history || history.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 1.5rem;">Awaiting Host Queries from Dialab Autolyser 450...</td></tr>';
        return;
      }

      tbody.innerHTML = history.map(item => {
        const st = (item.status || '').toUpperCase();
        const badgeClass = (st === 'MATCHED' || st === 'SUCCESS') ? 'badge-completed' : ((st === 'ERROR' || st === 'UNMAPPED_TESTS') ? 'badge-high' : 'badge-low');
        const testsText = item.test_codes || item.message || '-';
        return `
          <tr>
            <td style="font-family: var(--font-mono); font-size: 0.72rem; color: var(--text-muted); white-space: nowrap;">${this.escape(item.timestamp)}</td>
            <td><span class="badge badge-normal" style="font-size: 0.68rem;">${this.escape(item.channel || 'TCP')}</span></td>
            <td><strong style="font-family: var(--font-mono); color: var(--accent-cyan);">${this.escape(item.sample_id || '-')}</strong></td>
            <td style="font-family: var(--font-mono); font-size: 0.75rem; color: #f8fafc;">${this.escape(testsText)}</td>
            <td><span style="font-size: 0.72rem; color: var(--text-secondary);">${this.escape(item.source || 'HHIMS')}</span></td>
            <td><span class="badge ${badgeClass}" style="font-size: 0.68rem;">${this.escape(st || item.event_type)}</span></td>
            <td style="font-size: 0.72rem; color: var(--text-muted); white-space: nowrap;">${item.response_ms ? `${item.response_ms} ms` : '-'} ${item.ack_status ? `(${this.escape(item.ack_status)})` : ''}</td>
          </tr>
        `;
      }).join('');
    } catch (e) {
      console.warn('Failed loading worklist history:', e);
    }
  }

  async loadLocalWorklistOrders() {
    try {
      const res = await fetch('/api/worklist/local-orders');
      if (!res.ok) return;
      const orders = await res.json();
      const tbody = document.getElementById('local-orders-tbody');
      if (!tbody) return;
      if (!orders || orders.length === 0) {
        tbody.innerHTML = '<tr><td colspan="4" style="text-align: center; color: var(--text-muted); padding: 1rem;">No local bench-test orders configured.</td></tr>';
        return;
      }
      tbody.innerHTML = orders.map(o => `
        <tr>
          <td><a href="#" onclick="app.quickQueryWorklist('${this.escape(o.sample_id)}'); return false;" style="color: var(--accent-cyan); font-family: var(--font-mono); font-weight: 700;">${this.escape(o.sample_id)}</a></td>
          <td><code style="color: #34d399;">${this.escape(o.test_codes)}</code></td>
          <td style="font-size: 0.74rem; color: var(--text-secondary);">${this.escape(o.hin || '-')} ${this.escape(o.patient_name || '')}</td>
          <td><button class="btn btn-danger btn-sm" onclick="app.deleteLocalWorklistOrder('${this.escape(o.sample_id)}')">🗑️</button></td>
        </tr>
      `).join('');
    } catch (e) {
      console.warn('Failed loading local worklist orders:', e);
    }
  }

  async saveLocalWorklistOrder(event) {
    event.preventDefault();
    const payload = {
      sample_id: document.getElementById('lo-sample-id').value.trim().toUpperCase(),
      test_codes: document.getElementById('lo-test-codes').value.trim().toUpperCase(),
      hin: document.getElementById('lo-hin').value.trim(),
      patient_name: document.getElementById('lo-name').value.trim()
    };
    try {
      const res = await fetch('/api/worklist/local-orders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Local order saved', 'success');
        document.getElementById('local-order-form').reset();
        this.loadLocalWorklistOrders();
      } else {
        this.showToast(data.error || 'Failed to save local order', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving local order', 'error');
    }
  }

  async deleteLocalWorklistOrder(sampleId) {
    try {
      const res = await fetch(`/api/worklist/local-orders/${encodeURIComponent(sampleId)}`, { method: 'DELETE' });
      if (res.ok) {
        this.showToast(`Removed local order ${sampleId}`, 'info');
        this.loadLocalWorklistOrders();
      }
    } catch (e) {
      this.showToast('Failed deleting local order', 'error');
    }
  }

  async saveHostQuerySettings(event) {
    event.preventDefault();
    const payload = {
      enabled: document.getElementById('hq-enabled').checked,
      frame_mode: document.getElementById('hq-frame-mode').value,
      no_order_mode: document.getElementById('hq-no-order-mode').value,
      default_specimen_type: document.getElementById('hq-specimen-type').value.trim().toUpperCase() || 'SERUM',
      action_code: document.getElementById('hq-action-code').value,
      report_type: document.getElementById('hq-report-type').value,
      exclude_completed_items: document.getElementById('hq-exclude-completed').checked,
      use_local_fallback_orders: document.getElementById('hq-local-fallback').checked
    };
    try {
      const res = await this.adminFetch('/api/config/host-query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        this.showToast(data.message || 'Host Query settings saved!', 'success');
      } else {
        this.showToast(data.error || 'Failed to save Host Query settings', 'error');
      }
    } catch (e) {
      this.showToast('Network error saving Host Query settings', 'error');
    }
  }

  // =========================================================================
  // Navy HHIMS 3.5 — Biochemistry Preview & MLT Validation Queue
  // =========================================================================

  setValidationFilter(filterName) {
    this._valFilter = filterName || 'ALL';
    document.querySelectorAll('.val-filter-btn').forEach(btn => {
      const f = btn.getAttribute('data-filter');
      btn.className = (f === this._valFilter) ? 'btn btn-sm btn-primary val-filter-btn' : 'btn btn-sm btn-secondary val-filter-btn';
    });
    this.loadValidationOrders();
  }

  async loadValidationOrders(silent = false) {
    try {
      const b = (document.getElementById('val-search-barcode')?.value || '').trim();
      const h = (document.getElementById('val-search-hin')?.value || '').trim();
      const n = (document.getElementById('val-search-name')?.value || '').trim();
      const search = b || h || n;
      const statusFilter = this._valFilter || 'ALL';
      const qs = new URLSearchParams({ search, status: statusFilter, limit: '100' });
      const res = await fetch(`/api/validation/orders?${qs.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      this._requireMltValidation = !!data.require_mlt_validation;

      const modePill = document.getElementById('val-mode-pill');
      if (modePill) {
        if (this._requireMltValidation) {
          modePill.textContent = '✅ MLT Preview & Validate Mode (Active)';
          modePill.className = 'badge badge-completed';
        } else {
          modePill.textContent = '⚡ Instant Auto-Push Mode (No Hold)';
          modePill.className = 'badge badge-normal';
        }
      }

      const c = data.counts || {};
      const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
      setTxt('val-cnt-all', c.total || 0);
      setTxt('val-cnt-interfaced', c.interfaced || 0);
      setTxt('val-cnt-validated', c.validated || 0);
      setTxt('val-cnt-pending', c.pending || 0);
      setTxt('val-cnt-alerts', c.alerts || 0);

      const navBadge = document.getElementById('nav-val-badge');
      if (navBadge) {
        const pendingVal = c.interfaced || 0;
        navBadge.textContent = pendingVal;
        navBadge.style.display = pendingVal > 0 ? 'inline-block' : 'none';
      }

      const tbody = document.getElementById('validation-orders-tbody');
      if (!tbody) return;
      const orders = data.orders || [];
      if (orders.length === 0) {
        tbody.innerHTML = '<tr><td colspan="10" style="text-align: center; color: var(--text-muted); padding: 2rem;">No analyzer orders match this filter yet.</td></tr>';
        return;
      }

      tbody.innerHTML = orders.map(o => {
        const st = (o.order_status || 'PENDING').toUpperCase();
        let stBadge = '<span class="badge badge-low">PENDING</span>';
        if (st === 'DONE' || st === 'VALIDATED') {
          stBadge = '<span class="badge badge-completed">DONE</span>';
        } else if (st === 'INTERFACED') {
          stBadge = '<span class="badge" style="background: rgba(245,158,11,0.18); color: #fbbf24; border: 1px solid rgba(245,158,11,0.4);">INTERFACED</span>';
        } else if (st === 'ALERT') {
          stBadge = '<span class="badge badge-high">ALERT</span>';
        }
        const codesPreview = (o.test_codes || []).slice(0, 6).join(', ') + ((o.test_codes || []).length > 6 ? '…' : '');
        const oidEsc = this.escape(o.lab_order_id);
        return `
          <tr>
            <td><strong style="font-family: var(--font-mono); color: var(--accent-cyan);">${oidEsc}</strong></td>
            <td style="font-size: 0.78rem; color: var(--text-secondary); white-space: nowrap;">${this.escape(o.order_date || '-')}</td>
            <td style="font-family: var(--font-mono); font-size: 0.82rem;">${this.escape(o.hin || '-')}</td>
            <td><strong>${this.escape(o.patient_name || 'Pending HHIMS Lookup')}</strong></td>
            <td style="font-family: var(--font-mono); font-size: 0.76rem; color: var(--text-secondary);">${this.escape(codesPreview || '-')}</td>
            <td><span class="badge badge-normal">${o.total_tests}</span></td>
            <td><span class="badge" style="background: rgba(245,158,11,0.16); color: #fbbf24;">${o.interfaced_count}</span></td>
            <td><span class="badge badge-completed">${o.validated_count}</span></td>
            <td>${stBadge}</td>
            <td>
              <button class="btn btn-sm ${st === 'INTERFACED' ? 'btn-success' : 'btn-primary'}" onclick="app.openValidationPreview('${oidEsc}')">
                ${st === 'DONE' ? '👁️ View / Re-Print' : '👁️ Preview & Validate'}
              </button>
            </td>
          </tr>
        `;
      }).join('');
    } catch (e) {
      if (!silent) console.warn('Failed loading validation orders:', e);
    }
  }

  async toggleValidationMode() {
    const nextMode = !this._requireMltValidation;
    try {
      const res = await this.adminFetch('/api/config/validation-mode', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ require_mlt_validation: nextMode })
      });
      const data = await res.json();
      if (res.ok && data.success) {
        this.showToast(data.message || 'Validation mode updated!', 'success');
        this.loadValidationOrders();
      } else if (res.status !== 401) {
        this.showToast(data.error || 'Failed to switch validation mode', 'error');
      }
    } catch (e) {
      this.showToast('Network error switching validation mode', 'error');
    }
  }

  async openValidationPreview(sampleId) {
    try {
      const res = await fetch(`/api/validation/order?sample_id=${encodeURIComponent(sampleId)}`);
      const data = await res.json();
      if (!res.ok) {
        this.showToast(data.error || 'Could not load order preview', 'error');
        return;
      }
      this._currentValidationOrder = data;

      document.getElementById('vp-barcode').textContent = data.lab_order_id || '-';
      document.getElementById('vp-hin').textContent = data.hin || '--';
      document.getElementById('vp-name').textContent = data.patient_name || '--';
      document.getElementById('vp-meta').textContent = `${data.patient_dob || '--'} • Sex: ${data.patient_sex || 'U'} • ${data.order_date || ''}`;

      const mltNameEl = document.getElementById('vp-mlt-name');
      const mltCommentEl = document.getElementById('vp-mlt-comment');
      if (mltNameEl) mltNameEl.value = data.validated_by || localStorage.getItem('duworks_mlt_name') || 'MLT';
      if (mltCommentEl) mltCommentEl.value = data.mlt_comment || '';

      const banner = document.getElementById('vp-validated-banner');
      if (banner) {
        if (data.validated_at) {
          banner.style.display = 'block';
          banner.textContent = `✅ Previously validated by ${data.validated_by || 'MLT'} at ${data.validated_at}. You may re-validate or print preview anytime.`;
        } else {
          banner.style.display = 'none';
        }
      }

      const tbody = document.getElementById('vp-items-tbody');
      tbody.innerHTML = (data.items || []).map(it => {
        const st = (it.status || '').toUpperCase();
        const isRefused = (st === 'REFUSED' || st === 'QUARANTINED');
        const flag = (it.machine_flag || 'NORMAL').toUpperCase();
        const flagClass = (flag === 'NORMAL' || flag === 'N') ? 'badge-normal' : 'badge-high';
        const stClass = (st === 'VALIDATED' || st === 'UPDATED') ? 'badge-completed' : (isRefused ? 'badge-high' : 'badge-low');
        return `
          <tr data-res-id="${it.id}">
            <td><input type="checkbox" class="vp-row-chk" value="${it.id}" ${isRefused ? '' : 'checked'}></td>
            <td><strong style="font-family: var(--font-mono); color: var(--accent-cyan);">${this.escape(it.machine_code)}</strong></td>
            <td>${this.escape(it.test_name || it.machine_code)}</td>
            <td><input type="text" class="form-input vp-labid" value="${this.escape(it.lab_id || '')}" style="width: 72px; padding: 0.22rem 0.4rem; font-family: var(--font-mono); font-size: 0.8rem;"></td>
            <td style="font-family: var(--font-mono); color: var(--text-muted);">${this.escape(it.raw_value || '')}</td>
            <td><input type="text" class="form-input vp-val" value="${this.escape(it.test_value || '')}" style="width: 96px; padding: 0.25rem 0.45rem; font-family: var(--font-mono); font-weight: 700; color: #34d399;"></td>
            <td><input type="text" class="form-input vp-unit" value="${this.escape(it.unit || '')}" style="width: 74px; padding: 0.22rem 0.4rem; font-size: 0.8rem;"></td>
            <td><input type="text" class="form-input vp-ref" value="${this.escape(it.reference_range || '')}" style="width: 100px; padding: 0.22rem 0.4rem; font-size: 0.8rem;"></td>
            <td><span class="badge ${flagClass}" style="font-size: 0.72rem;">${this.escape(it.machine_flag || 'NORMAL')}</span></td>
            <td><span class="badge ${stClass}" style="font-size: 0.72rem;">${this.escape(it.status || '')}</span></td>
          </tr>
        `;
      }).join('');

      document.getElementById('validation-preview-modal').style.display = 'flex';
    } catch (e) {
      this.showToast('Error loading order preview', 'error');
    }
  }

  closeValidationModal() {
    const m = document.getElementById('validation-preview-modal');
    if (m) m.style.display = 'none';
  }

  async confirmValidateOrder() {
    const order = this._currentValidationOrder;
    if (!order) return;

    const mltName = (document.getElementById('vp-mlt-name')?.value || 'MLT').trim();
    const mltComment = (document.getElementById('vp-mlt-comment')?.value || '').trim();
    try { localStorage.setItem('duworks_mlt_name', mltName); } catch (e) {}

    const rows = Array.from(document.querySelectorAll('#vp-items-tbody tr'));
    const editedItems = [];
    const selectedIds = [];
    rows.forEach(tr => {
      const id = parseInt(tr.getAttribute('data-res-id'), 10);
      const chk = tr.querySelector('.vp-row-chk');
      if (chk && chk.checked) selectedIds.push(id);
      editedItems.push({
        id,
        lab_id: (tr.querySelector('.vp-labid')?.value || '').trim(),
        test_value: (tr.querySelector('.vp-val')?.value || '').trim(),
        unit: (tr.querySelector('.vp-unit')?.value || '').trim(),
        reference_range: (tr.querySelector('.vp-ref')?.value || '').trim(),
      });
    });

    if (selectedIds.length === 0) {
      this.showToast('Please select at least one valid test row to validate.', 'warning');
      return;
    }

    const btn = document.getElementById('btn-confirm-validate');
    if (btn) { btn.disabled = true; btn.textContent = '⏳ Pushing to Navy HHIMS...'; }
    try {
      const res = await fetch('/api/validation/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          lab_order_id: order.lab_order_id,
          validated_by: mltName,
          mlt_comment: mltComment,
          items: editedItems,
          selected_ids: selectedIds,
        })
      });
      const data = await res.json();
      if (res.ok && data.success) {
        this.showToast(data.message || 'Validated & pushed to Navy HHIMS!', 'success');
        this.closeValidationModal();
        this.loadValidationOrders();
        this.loadStatus();
      } else {
        this.showToast(data.error || 'Validation push failed', 'error');
      }
    } catch (e) {
      this.showToast('Network error during validation push', 'error');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '✅ Validate & Push to Navy HHIMS'; }
    }
  }

  printValidationReport() {
    const order = this._currentValidationOrder;
    if (!order) return;
    const rowsHtml = Array.from(document.querySelectorAll('#vp-items-tbody tr')).map(tr => {
      const cells = tr.querySelectorAll('td');
      const code = cells[1]?.textContent || '';
      const name = cells[2]?.textContent || '';
      const val = tr.querySelector('.vp-val')?.value || '';
      const unit = tr.querySelector('.vp-unit')?.value || '';
      const ref = tr.querySelector('.vp-ref')?.value || '';
      const flag = cells[8]?.textContent || '';
      return `<tr><td>${this.escape(name)} (${this.escape(code)})</td><td style="font-weight:700;">${this.escape(val)}</td><td>${this.escape(unit)}</td><td>${this.escape(ref)}</td><td>${this.escape(flag)}</td></tr>`;
    }).join('');
    const mltName = (document.getElementById('vp-mlt-name')?.value || 'MLT').trim();
    const mltComment = (document.getElementById('vp-mlt-comment')?.value || '').trim();
    const w = window.open('', '_blank', 'width=820,height=720');
    if (!w) { this.showToast('Pop-up blocked — allow pop-ups to print preview', 'warning'); return; }
    w.document.write(`<!DOCTYPE html><html><head><title>Biochemistry Report - ${this.escape(order.lab_order_id)}</title>
      <style>body{font-family:Segoe UI,Arial,sans-serif;padding:24px;color:#111}h2{margin:0 0 4px}table{width:100%;border-collapse:collapse;margin-top:14px}th,td{border:1px solid #cbd5e1;padding:7px 10px;text-align:left;font-size:13px}th{background:#f1f5f9}.meta{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:12px;padding:10px;background:#f8fafc;border:1px solid #cbd5e1;font-size:13px}.foot{margin-top:24px;display:flex;justify-content:space-between;font-size:12px;color:#475569}</style>
      </head><body>
      <h2>Navy General Hospital — Biochemistry Laboratory Report Preview</h2>
      <div style="font-size:12px;color:#475569;">Analyzer: ${this.escape(order.machine_name || order.machine_id)} • DU Works HHIMS Bridge</div>
      <div class="meta">
        <div><strong>Barcode / Order ID:</strong> ${this.escape(order.lab_order_id)}</div>
        <div><strong>PHN / BHT:</strong> ${this.escape(order.hin || '-')}</div>
        <div><strong>Patient Name:</strong> ${this.escape(order.patient_name || '-')}</div>
        <div><strong>DOB / Sex:</strong> ${this.escape(order.patient_dob || '-')} / ${this.escape(order.patient_sex || 'U')}</div>
      </div>
      <table><thead><tr><th>Test Parameter</th><th>Result</th><th>Unit</th><th>Reference Range</th><th>Flag</th></tr></thead><tbody>${rowsHtml}</tbody></table>
      ${mltComment ? `<p style="margin-top:14px;font-size:13px;"><strong>MLT Comment:</strong> ${this.escape(mltComment)}</p>` : ''}
      <div class="foot"><div>Validated By: <strong>${this.escape(mltName)}</strong></div><div>Printed: ${new Date().toLocaleString()}</div></div>
      <script>window.onload=function(){window.print();};</script></body></html>`);
    w.document.close();
  }

  // =========================================================================
  // Live Navy HHIMS LABID Catalog Inspector (Test Mappings helper)
  // =========================================================================

  async inspectHhimsLabTests() {
    const panel = document.getElementById('hhims-labids-panel');
    const meta = document.getElementById('hhims-labids-meta');
    const tbody = document.getElementById('hhims-labids-tbody');
    if (panel) panel.style.display = 'block';
    if (meta) meta.textContent = 'Querying live Navy HHIMS (hhims_navy_new)...';
    if (tbody) tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:1rem;">Loading live Navy HHIMS LABIDs...</td></tr>';
    try {
      const res = await fetch('/api/hhims/lab-tests');
      const data = await res.json();
      this._hhimsLabTests = data.tests || [];
      if (meta) meta.textContent = data.message || `Found ${this._hhimsLabTests.length} entries`;
      this.renderHhimsLabTests(this._hhimsLabTests);
    } catch (e) {
      if (meta) meta.textContent = 'Error querying Navy HHIMS.';
      if (tbody) tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; color:#f87171;">Could not fetch HHIMS test list.</td></tr>';
    }
  }

  filterHhimsLabTests() {
    const term = (document.getElementById('hhims-labids-filter')?.value || '').trim().toLowerCase();
    const list = this._hhimsLabTests || [];
    const filtered = term ? list.filter(t => (`${t.lab_id} ${t.test_name} ${t.sample_order}`).toLowerCase().includes(term)) : list;
    this.renderHhimsLabTests(filtered);
  }

  renderHhimsLabTests(list) {
    const tbody = document.getElementById('hhims-labids-tbody');
    if (!tbody) return;
    if (!list || list.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; color:var(--text-muted); padding:1rem;">No HHIMS LABIDs found (check Navy HHIMS connection).</td></tr>';
      return;
    }
    tbody.innerHTML = list.map(t => `
      <tr>
        <td><strong style="font-family:var(--font-mono); color:var(--accent-cyan);">${this.escape(t.lab_id)}</strong></td>
        <td>${this.escape(t.test_name)}</td>
        <td>${this.escape(t.unit || '-')}</td>
        <td style="font-family:var(--font-mono); font-size:0.76rem; color:var(--text-muted);">${this.escape(t.sample_order || '-')}</td>
        <td><button class="btn btn-sm btn-success" onclick="app.prefillMappingFromHhims('${this.escape(t.lab_id)}', '${this.escape(t.test_name)}', '${this.escape(t.unit || '')}')">➕ Map</button></td>
      </tr>
    `).join('');
  }

  prefillMappingFromHhims(labId, testName, unit) {
    this.openMappingModal();
    const lidEl = document.getElementById('map-lab-id');
    const nameEl = document.getElementById('map-test-name');
    const unitEl = document.getElementById('map-unit');
    if (lidEl) lidEl.value = labId || '';
    if (nameEl && testName && !testName.startsWith('Recent HHIMS')) nameEl.value = testName;
    if (unitEl && unit) unitEl.value = unit;
  }

  showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    toast.className = 'toast';
    
    let icon = 'ℹ️';
    if (type === 'success') icon = '✅';
    if (type === 'error') icon = '🛑';

    toast.innerHTML = `<span>${icon}</span><span>${this.escape(message)}</span>`;
    container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = '0';
      setTimeout(() => toast.remove(), 300);
    }, 3500);
  }

  escape(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }
}

const app = new App();
