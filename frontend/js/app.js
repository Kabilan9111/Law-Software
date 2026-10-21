/**
 * LexFlow Legal Tech Suite — Frontend Application Controller
 * Handles 5-step Splitter pipeline, Review verification, Link generation, and Vault management.
 */

// Global State
const state = {
  currentTab: 'splitter',
  currentStep: 'A', // 'A', 'B', 'C', 'D', 'E'
  activeJobId: null,
  activeJob: null,
  detectedCases: [],
  selectedFile: null,
  pollingTimer: null,
  vaultSearch: '',
  allDocuments: [],
  systemHealth: null
};

// --- DOM Ready Initialization ---
document.addEventListener('DOMContentLoaded', () => {
  initNavigation();
  initUploadDropzone();
  initReviewEvents();
  fetchHealth();
});

// --- Toast System ---
function showToast(message, type = 'info') {
  const container = document.getElementById('toastContainer');
  if (!container) return;

  const toast = document.createElement('div');
  toast.className = 'toast';
  toast.innerHTML = `
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <circle cx="12" cy="12" r="10"></circle>
      <line x1="12" y1="8" x2="12" y2="12"></line>
      <line x1="12" y1="16" x2="12.01" y2="16"></line>
    </svg>
    <span>${message}</span>
  `;
  container.appendChild(toast);

  setTimeout(() => {
    toast.style.opacity = '0';
    toast.style.transform = 'translateY(10px)';
    setTimeout(() => toast.remove(), 250);
  }, 3500);
}

// --- Navigation ---
function initNavigation() {
  const navItems = document.querySelectorAll('.nav-item');
  navItems.forEach(item => {
    item.addEventListener('click', (e) => {
      e.preventDefault();
      const tab = item.getAttribute('data-tab');
      switchTab(tab);
    });
  });
}

function switchTab(tab) {
  state.currentTab = tab;
  document.querySelectorAll('.nav-item').forEach(el => {
    el.classList.toggle('active', el.getAttribute('data-tab') === tab);
  });

  document.querySelectorAll('.tab-content').forEach(section => {
    section.style.display = section.id === `tab-${tab}` ? 'block' : 'none';
  });

  if (tab === 'vault') {
    loadVaultDocuments();
  } else if (tab === 'jobs') {
    loadJobsHistory();
  } else if (tab === 'audit') {
    loadAuditTrail();
  }
}

// --- System Health & Diagnostics ---
async function fetchHealth() {
  try {
    const res = await fetch('/api/health');
    const data = await res.json();
    state.systemHealth = data;
    const tessEl = document.getElementById('sidebarOcrStatus');
    if (tessEl) {
      tessEl.textContent = data.tesseract_available ? 'OCR Engine: Ready' : 'OCR: Simulation Mode';
      tessEl.style.color = data.tesseract_available ? '#10B981' : '#F59E0B';
    }
  } catch (err) {
    console.error('Health check failed', err);
  }
}

// --- Stepper Navigation ---
function setStep(step) {
  state.currentStep = step;
  const steps = ['A', 'B', 'C', 'D', 'E'];
  const currentIndex = steps.indexOf(step);

  document.querySelectorAll('.stepper-item').forEach((item, idx) => {
    item.classList.remove('active', 'completed');
    if (idx < currentIndex) {
      item.classList.add('completed');
    } else if (idx === currentIndex) {
      item.classList.add('active');
    }
  });

  // Toggle section visibility
  ['A', 'B', 'C', 'D', 'E'].forEach(s => {
    const el = document.getElementById(`step-section-${s}`);
    if (el) el.style.display = s === step ? 'block' : 'none';
  });
}

// ==========================================================================
// Step A: Upload & PDF Drag-and-Drop
// ==========================================================================

function initUploadDropzone() {
  const dropzone = document.getElementById('pdfDropzone');
  const fileInput = document.getElementById('pdfFileInput');
  const browseBtn = document.getElementById('browseFileBtn');
  const startScanBtn = document.getElementById('startScanBtn');
  const fileSelectedBox = document.getElementById('fileSelectedBox');
  const selectedFileName = document.getElementById('selectedFileName');
  const selectedFileSize = document.getElementById('selectedFileSize');
  const settingsToggle = document.getElementById('toggleSettingsBtn');

  if (settingsToggle) {
    settingsToggle.addEventListener('click', () => {
      document.getElementById('settingsDrawer').classList.toggle('open');
    });
  }

  browseBtn.addEventListener('click', () => fileInput.click());
  dropzone.addEventListener('click', (e) => {
    if (e.target !== browseBtn) fileInput.click();
  });

  dropzone.addEventListener('dragover', (e) => {
    e.preventDefault();
    dropzone.classList.add('dragover');
  });

  dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));

  dropzone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    if (e.dataTransfer.files.length) {
      handleFileSelected(e.dataTransfer.files[0]);
    }
  });

  fileInput.addEventListener('change', () => {
    if (fileInput.files.length) {
      handleFileSelected(fileInput.files[0]);
    }
  });

  function handleFileSelected(file) {
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      showToast('Please select a valid PDF file (.pdf).', 'danger');
      return;
    }
    state.selectedFile = file;
    selectedFileName.textContent = file.name;
    selectedFileSize.textContent = formatBytes(file.size);
    fileSelectedBox.style.display = 'flex';
    startScanBtn.disabled = false;
  }

  startScanBtn.addEventListener('click', () => uploadAndStartScan());
}

async function uploadAndStartScan() {
  if (!state.selectedFile) return;

  const startScanBtn = document.getElementById('startScanBtn');
  startScanBtn.disabled = true;
  startScanBtn.textContent = 'Uploading document...';

  const formData = new FormData();
  formData.append('file', state.selectedFile);

  const customPattern = document.getElementById('customPatternInput')?.value?.trim();
  if (customPattern) {
    formData.append('custom_pattern', customPattern);
  }

  try {
    const res = await fetch('/api/pdf-jobs', {
      method: 'POST',
      body: formData
    });

    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Upload failed');
    }

    const job = await res.json();
    state.activeJobId = job.id;
    state.activeJob = job;

    showToast(`PDF uploaded successfully (${job.total_pages} pages). Deep scan initiated.`, 'success');

    // Switch to Step B (Scanning)
    setStep('B');
    startJobPolling(job.id);

  } catch (error) {
    showToast(error.message, 'danger');
    startScanBtn.disabled = false;
    startScanBtn.textContent = 'Scan & Detect Case Boundaries';
  }
}

// ==========================================================================
// Step B: Scan Polling
// ==========================================================================

function startJobPolling(jobId) {
  if (state.pollingTimer) clearInterval(state.pollingTimer);

  state.pollingTimer = setInterval(async () => {
    try {
      const res = await fetch(`/api/pdf-jobs/${jobId}`);
      if (!res.ok) return;

      const job = await res.json();
      state.activeJob = job;

      // Update Step B UI
      const progressBar = document.getElementById('scanProgressBar');
      const stageText = document.getElementById('scanCurrentStage');
      const progressPct = document.getElementById('scanPercentText');

      if (progressBar) progressBar.style.width = `${job.progress_percent}%`;
      if (stageText) stageText.textContent = job.current_stage || 'Processing...';
      if (progressPct) progressPct.textContent = `${job.progress_percent}%`;

      // Check transitions
      if (job.status === 'needs_review' || job.status === 'ready_to_split') {
        clearInterval(state.pollingTimer);
        state.detectedCases = job.cases || [];
        renderReviewTable(job);
        setStep('C');
      } else if (job.status === 'completed') {
        clearInterval(state.pollingTimer);
        loadSplitLinks(job.id);
        setStep('E');
      } else if (job.status === 'failed') {
        clearInterval(state.pollingTimer);
        showToast(job.error_message || 'Processing encountered an error.', 'danger');
        alert(`Job processing failed: ${job.error_message}`);
      }
    } catch (err) {
      console.error('Polling error', err);
    }
  }, 1000);
}

// ==========================================================================
// Step C: Review Table & Inspector
// ==========================================================================

function initReviewEvents() {
  const confirmBtn = document.getElementById('confirmAndSplitBtn');
  const recalculateBtn = document.getElementById('recalculateBtn');

  if (recalculateBtn) {
    recalculateBtn.addEventListener('click', async () => {
      if (!state.activeJobId) return;
      try {
        const res = await fetch(`/api/pdf-jobs/${state.activeJobId}/recalculate`, { method: 'POST' });
        if (!res.ok) throw new Error('Recalculation failed');
        const updatedCases = await res.json();
        state.detectedCases = updatedCases;
        renderReviewTable(state.activeJob);
        showToast('Page ranges recalculated successfully.', 'success');
      } catch (e) {
        showToast(e.message, 'danger');
      }
    });
  }

  if (confirmBtn) {
    confirmBtn.addEventListener('click', async () => {
      if (!state.activeJobId) return;
      try {
        confirmBtn.disabled = true;
        confirmBtn.textContent = 'Verifying boundaries...';

        // 1. Confirm boundaries on API
        const confRes = await fetch(`/api/pdf-jobs/${state.activeJobId}/confirm`, { method: 'POST' });
        if (!confRes.ok) {
          const err = await confRes.json();
          throw new Error(err.detail || 'Confirmation failed');
        }

        // 2. Trigger splitting
        const splitRes = await fetch(`/api/pdf-jobs/${state.activeJobId}/split`, { method: 'POST' });
        if (!splitRes.ok) {
          const err = await splitRes.json();
          throw new Error(err.detail || 'Splitting initiation failed');
        }

        showToast('Boundaries confirmed! Generating individual PDF files...', 'success');
        setStep('D');
        startSplittingPolling(state.activeJobId);

      } catch (err) {
        showToast(err.message, 'danger');
        confirmBtn.disabled = false;
        confirmBtn.textContent = 'Confirm and Split All Cases';
      }
    });
  }

  // Modal events
  const closeInspectorBtn = document.getElementById('closeInspectorBtn');
  if (closeInspectorBtn) {
    closeInspectorBtn.addEventListener('click', closeInspectorModal);
  }
}

function renderReviewTable(job) {
  const tbody = document.getElementById('casesReviewTableBody');
  const countBadge = document.getElementById('reviewCaseCount');
  const totalPagesBadge = document.getElementById('reviewTotalPages');
  const warningsBadge = document.getElementById('reviewWarningsCount');

  if (!tbody) return;
  tbody.innerHTML = '';

  const cases = state.detectedCases;
  if (countBadge) countBadge.textContent = `${cases.length} Cases Detected`;
  if (totalPagesBadge) totalPagesBadge.textContent = `${job.total_pages} Total Pages`;

  let totalWarnings = 0;

  cases.forEach((c, idx) => {
    const hasWarnings = c.warnings && c.warnings.length > 0;
    if (hasWarnings) totalWarnings += c.warnings.length;

    const tr = document.createElement('tr');
    tr.id = `case-row-${c.id}`;

    // Confidence badge
    let badgeClass = 'badge-confident';
    let statusText = c.confidence_status;
    if (c.confidence_status.includes('UNCERTAIN') || c.confidence_status === 'BODY_MATCH') {
      badgeClass = 'badge-warning';
    } else if (c.confidence_status === 'DUPLICATE_NUMBER') {
      badgeClass = 'badge-danger';
    } else if (c.confidence_status === 'MANUALLY_EDITED') {
      badgeClass = 'badge-info';
      statusText = 'MANUAL EDIT';
    }

    const warningHtml = hasWarnings
      ? c.warnings.map(w => `<span class="warning-pill">&#9888; ${w}</span>`).join('')
      : '';

    tr.innerHTML = `
      <td>
        <span class="ref-code">${escapeHtml(c.case_reference)}</span>
      </td>
      <td>
        <strong>${c.sequence_number}</strong>
      </td>
      <td>
        <input type="number" class="form-input case-start-input" data-case-id="${c.id}" value="${c.start_page}" min="1" max="${job.total_pages}" style="width: 75px;">
      </td>
      <td>
        <span class="text-secondary">${c.end_page}</span>
      </td>
      <td>
        <span class="badge" style="background:#F1F5F9; color:#334155;">${c.total_pages} pp.</span>
      </td>
      <td>
        <span class="badge ${badgeClass}">${statusText}</span>
        ${warningHtml}
      </td>
      <td>
        <div style="display:flex; gap:6px;">
          <button class="btn btn-secondary btn-sm" onclick="inspectPage(${c.start_page})">
            Inspect Page ${c.start_page}
          </button>
          <button class="btn btn-outline-burgundy btn-sm" onclick="openEditCaseModal('${c.id}')">
            Edit
          </button>
        </div>
      </td>
    `;
    tbody.appendChild(tr);
  });

  if (warningsBadge) {
    warningsBadge.textContent = totalWarnings > 0 ? `${totalWarnings} Warnings Flagged` : 'All Confident';
    warningsBadge.className = totalWarnings > 0 ? 'badge badge-warning' : 'badge badge-confident';
  }

  // Bind change event to start page inputs
  document.querySelectorAll('.case-start-input').forEach(inp => {
    inp.addEventListener('change', async (e) => {
      const caseId = e.target.getAttribute('data-case-id');
      const newStart = parseInt(e.target.value, 10);
      if (isNaN(newStart)) return;

      try {
        await fetch(`/api/pdf-jobs/${state.activeJobId}/cases/${caseId}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ start_page: newStart })
        });
        showToast('Start page updated. Click "Recalculate Ranges" to align bounds.', 'info');
      } catch (err) {
        showToast('Failed to update start page', 'danger');
      }
    });
  });
}

// --- Page Inspector Modal ---
async function inspectPage(pageNum) {
  const modal = document.getElementById('inspectorModal');
  const imgEl = document.getElementById('inspectorImage');
  const textEl = document.getElementById('inspectorText');
  const titleEl = document.getElementById('inspectorTitle');

  if (!modal || !state.activeJobId) return;

  titleEl.textContent = `Page ${pageNum} Inspection & Text Analysis`;
  imgEl.src = '';
  textEl.textContent = 'Loading page rendering...';
  modal.classList.add('open');

  try {
    const res = await fetch(`/api/pdf-jobs/${state.activeJobId}/page-preview/${pageNum}`);
    if (!res.ok) throw new Error('Failed to load page preview');
    const data = await res.json();

    imgEl.src = data.thumbnail_base64;
    textEl.textContent = data.text_content || '[No selectable text on page. Rendered for OCR analysis]';
  } catch (err) {
    textEl.textContent = `Error loading preview: ${err.message}`;
  }
}

function closeInspectorModal() {
  const modal = document.getElementById('inspectorModal');
  if (modal) modal.classList.remove('open');
}

// --- Edit Case Modal ---
function openEditCaseModal(caseId) {
  const c = state.detectedCases.find(item => item.id === caseId);
  if (!c) return;

  const newRef = prompt('Enter Case Reference identifier:', c.case_reference);
  if (newRef === null) return;

  const newSeq = prompt('Enter Sequence Number:', c.sequence_number);
  if (newSeq === null) return;

  updateCaseDirect(caseId, {
    case_reference: newRef.trim(),
    sequence_number: parseInt(newSeq, 10)
  });
}

async function updateCaseDirect(caseId, payload) {
  try {
    const res = await fetch(`/api/pdf-jobs/${state.activeJobId}/cases/${caseId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) throw new Error('Update failed');
    const updated = await res.json();

    // Update in local state
    const idx = state.detectedCases.findIndex(i => i.id === caseId);
    if (idx !== -1) state.detectedCases[idx] = updated;

    renderReviewTable(state.activeJob);
    showToast('Case updated successfully.', 'success');
  } catch (e) {
    showToast(e.message, 'danger');
  }
}

// ==========================================================================
// Step D: Splitting Polling
// ==========================================================================

function startSplittingPolling(jobId) {
  if (state.pollingTimer) clearInterval(state.pollingTimer);

  state.pollingTimer = setInterval(async () => {
    try {
      const res = await fetch(`/api/pdf-jobs/${jobId}`);
      if (!res.ok) return;

      const job = await res.json();
      state.activeJob = job;

      const splitProgress = document.getElementById('splitProgressBar');
      const splitStage = document.getElementById('splitCurrentStage');
      if (splitProgress) splitProgress.style.width = `${job.progress_percent}%`;
      if (splitStage) splitStage.textContent = job.current_stage || 'Splitting documents...';

      if (job.status === 'completed') {
        clearInterval(state.pollingTimer);
        showToast('All individual case PDFs generated successfully!', 'success');
        loadSplitLinks(jobId);
        setStep('E');
      } else if (job.status === 'failed') {
        clearInterval(state.pollingTimer);
        showToast(`Splitting failed: ${job.error_message}`, 'danger');
      }
    } catch (err) {
      console.error(err);
    }
  }, 1000);
}

// ==========================================================================
// Step E: Generated Links & Case Document Vault
// ==========================================================================

async function loadSplitLinks(jobId) {
  try {
    const res = await fetch(`/api/documents?job_id=${jobId}`);
    if (!res.ok) throw new Error('Failed to load documents');
    const docs = await res.json();
    renderSplitLinks(docs);

    // Setup ZIP download button
    const zipBtn = document.getElementById('downloadZipBtn');
    if (zipBtn) {
      zipBtn.href = `/api/documents/bundle/zip?job_id=${jobId}`;
      zipBtn.style.display = 'inline-flex';
    }
  } catch (err) {
    showToast(err.message, 'danger');
  }
}

function renderSplitLinks(docs) {
  const container = document.getElementById('linksGridContainer');
  const countBadge = document.getElementById('linksTotalCount');
  if (!container) return;

  container.innerHTML = '';
  if (countBadge) countBadge.textContent = `${docs.length} Individual Case Files`;

  docs.forEach(doc => {
    const tokenObj = doc.active_token;
    const viewUrl = tokenObj ? tokenObj.view_url : '#';
    const downloadUrl = tokenObj ? tokenObj.download_url : '#';

    const card = document.createElement('div');
    card.className = 'link-card';
    card.innerHTML = `
      <div class="link-card-header">
        <div>
          <div class="link-ref">${escapeHtml(doc.case_reference)}</div>
          <div class="link-seq">Sequence Number: <strong>${doc.sequence_number}</strong></div>
        </div>
        <span class="badge badge-confident">Generated</span>
      </div>

      <div class="link-pages">
        Pages ${doc.start_page}–${doc.end_page} (${doc.page_count} pages)
      </div>

      <div class="link-meta-row">
        <span>File: ${escapeHtml(doc.filename)}</span>
        <span>${formatBytes(doc.file_size)}</span>
      </div>

      <div class="link-actions-row">
        <a href="${viewUrl}" target="_blank" class="link-open-btn" title="Open verified PDF document">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
            <polyline points="15 3 21 3 21 9"></polyline>
            <line x1="10" y1="14" x2="21" y2="3"></line>
          </svg>
          Open document
        </a>
        <button class="btn btn-secondary btn-sm" onclick="copyLink('${viewUrl}')" title="Copy secure link">
          Copy Link
        </button>
        <button class="btn btn-secondary btn-sm" onclick="revokeDocLink('${doc.id}')" title="Revoke access token">
          Revoke
        </button>
      </div>
    `;
    container.appendChild(card);
  });
}

function copyLink(url) {
  navigator.clipboard.writeText(url).then(() => {
    showToast('Secure document link copied to clipboard!', 'success');
  }).catch(() => {
    prompt('Copy link:', url);
  });
}

async function revokeDocLink(docId) {
  if (!confirm('Are you sure you want to revoke this document link? Recipients will no longer be able to open it.')) return;
  try {
    const res = await fetch(`/api/documents/${docId}/revoke-link`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: 'Revoked via LexFlow dashboard' })
    });
    if (!res.ok) throw new Error('Revocation failed');
    showToast('Document access link has been revoked.', 'warning');
    if (state.activeJobId) loadSplitLinks(state.activeJobId);
  } catch (err) {
    showToast(err.message, 'danger');
  }
}

// ==========================================================================
// Document Vault Tab
// ==========================================================================

async function loadVaultDocuments() {
  const container = document.getElementById('vaultTableBody');
  if (!container) return;
  container.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px;">Loading documents...</td></tr>';

  try {
    const searchVal = document.getElementById('vaultSearchInput')?.value?.trim() || '';
    const url = searchVal ? `/api/documents?search=${encodeURIComponent(searchVal)}` : '/api/documents';
    const res = await fetch(url);
    const docs = await res.json();
    state.allDocuments = docs;

    if (!docs.length) {
      container.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px; color:#94A3B8;">No split documents found. Split a PDF batch to populate vault.</td></tr>';
      return;
    }

    container.innerHTML = '';
    docs.forEach(d => {
      const tok = d.active_token;
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><span class="ref-code">${escapeHtml(d.case_reference)}</span></td>
        <td><strong>${d.sequence_number}</strong></td>
        <td>Pages ${d.start_page}–${d.end_page} (${d.page_count} pp.)</td>
        <td>${formatBytes(d.file_size)}</td>
        <td>
          ${tok && tok.is_active 
            ? '<span class="badge badge-confident">Active Token</span>' 
            : '<span class="badge badge-danger">Revoked / Expired</span>'}
        </td>
        <td>
          <div style="display:flex; gap:6px;">
            ${tok && tok.is_active ? `
              <a href="${tok.view_url}" target="_blank" class="btn btn-primary btn-sm">Open</a>
              <button class="btn btn-secondary btn-sm" onclick="copyLink('${tok.view_url}')">Copy</button>
              <button class="btn btn-outline-burgundy btn-sm" onclick="revokeDocLink('${d.id}')">Revoke</button>
            ` : `<button class="btn btn-secondary btn-sm" onclick="recreateToken('${d.id}')">Re-issue Link</button>`}
          </div>
        </td>
      `;
      container.appendChild(tr);
    });
  } catch (e) {
    container.innerHTML = `<tr><td colspan="6" style="color:red; text-align:center;">Failed to load vault: ${e.message}</td></tr>`;
  }
}

async function recreateToken(docId) {
  try {
    const res = await fetch(`/api/documents/${docId}/link`, { method: 'GET' });
    if (!res.ok) throw new Error('Could not re-issue link');
    showToast('New access link generated.', 'success');
    loadVaultDocuments();
  } catch (err) {
    showToast(err.message, 'danger');
  }
}

// ==========================================================================
// Batch Jobs Tab
// ==========================================================================

async function loadJobsHistory() {
  const container = document.getElementById('jobsTableBody');
  if (!container) return;
  container.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px;">Loading job history...</td></tr>';

  try {
    const res = await fetch('/api/pdf-jobs');
    const jobs = await res.json();
    if (!jobs.length) {
      container.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:24px; color:#94A3B8;">No processing jobs recorded yet.</td></tr>';
      return;
    }

    container.innerHTML = '';
    jobs.forEach(j => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><strong>${escapeHtml(j.filename)}</strong></td>
        <td>${j.total_pages} pages (${formatBytes(j.file_size)})</td>
        <td><span class="badge badge-info">${j.status}</span></td>
        <td>${j.cases_count || 0} cases</td>
        <td>${new Date(j.created_at).toLocaleString()}</td>
        <td>
          <button class="btn btn-secondary btn-sm" onclick="resumeJob('${j.id}')">
            View / Resume
          </button>
        </td>
      `;
      container.appendChild(tr);
    });
  } catch (e) {
    container.innerHTML = `<tr><td colspan="6" style="color:red;">Error: ${e.message}</td></tr>`;
  }
}

function resumeJob(jobId) {
  state.activeJobId = jobId;
  switchTab('splitter');
  startJobPolling(jobId);
}

// ==========================================================================
// Audit Trail Tab
// ==========================================================================

async function loadAuditTrail() {
  const container = document.getElementById('auditTableBody');
  if (!container) return;
  container.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:24px;">Loading audit logs...</td></tr>';

  try {
    const res = await fetch('/api/documents/security/audit-logs');
    const logs = await res.json();
    if (!logs.length) {
      container.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:24px; color:#94A3B8;">No audit events recorded yet.</td></tr>';
      return;
    }

    container.innerHTML = '';
    logs.forEach(l => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><span class="badge badge-info">${l.event_type}</span></td>
        <td>${l.ip_address || 'Internal / Local'}</td>
        <td><small style="font-family:var(--font-mono);">${l.details || '{}'}</small></td>
        <td>${new Date(l.timestamp).toLocaleString()}</td>
      `;
      container.appendChild(tr);
    });
  } catch (e) {
    container.innerHTML = `<tr><td colspan="5" style="color:red;">Failed to load audit logs: ${e.message}</td></tr>`;
  }
}

// --- Utility Functions ---
function formatBytes(bytes, decimals = 1) {
  if (!bytes) return '0 B';
  const k = 1024;
  const dm = decimals < 0 ? 0 : decimals;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(dm)) + ' ' + sizes[i];
}

function escapeHtml(str) {
  if (!str) return '';
  return str.replace(/[&<>'"]/g, 
    tag => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[tag] || tag)
  );
}
