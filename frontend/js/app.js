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
  systemHealth: null,
  vaultSubtab: 'original',
  vaultOriginalDocs: [],
  vaultSplitDocs: [],
  collapsedGroups: { original: {}, split: {} },
  s3Storage: {
    stats: null,
    currentPrefix: '',
    continuationToken: null,
    tokenHistory: [],
    currentFolders: [],
    currentFiles: [],
    rawFiles: [],
    isTruncated: false,
    isLoading: false
  }
};

// --- DOM Ready Initialization ---
document.addEventListener('DOMContentLoaded', () => {
  initNavigation();
  initRoleVisibility();
  initUploadDropzone();
  initReviewEvents();
  initMessagingDropzone();
  fetchHealth();
  initS3StorageWidget();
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

// --- Authenticated Fetch Interceptor ---
const originalFetch = window.fetch;
window.fetch = function(...args) {
  let [resource, config] = args;
  const token = sessionStorage.getItem('lexflow_token');
  if (token && typeof resource === 'string' && resource.startsWith('/api')) {
    config = config || {};
    config.headers = config.headers || {};
    if (config.headers instanceof Headers) {
      if (!config.headers.has('Authorization')) {
        config.headers.set('Authorization', `Bearer ${token}`);
      }
    } else if (Array.isArray(config.headers)) {
      config.headers.push(['Authorization', `Bearer ${token}`]);
    } else {
      if (!config.headers['Authorization']) {
        config.headers['Authorization'] = `Bearer ${token}`;
      }
    }
  }
  return originalFetch.call(this, resource, config);
};

// --- Role-Based Access Scoping (Admin vs Bank) ---
async function initRoleVisibility() {
  const urlParams = new URLSearchParams(window.location.search);
  const roleFromUrl = urlParams.get('role');
  
  // Verify authenticated identity from backend
  let user = null;
  try {
    const res = await fetch('/api/auth/me');
    if (res.ok) {
      const data = await res.json();
      user = data.user;
    }
  } catch (e) {
    console.debug('Session check bypassed:', e);
  }

  // Determine active role
  const role = (roleFromUrl || (user && user.role) || sessionStorage.getItem('lexflow_role') || 'admin').toLowerCase();
  state.userRole = role;

  // Update User Session in sidebar
  const avatarEl = document.getElementById('userAvatarText');
  const nameEl = document.getElementById('userNameText');
  const roleEl = document.getElementById('userRoleText');
  if (avatarEl) avatarEl.textContent = (role === 'bank' ? 'B' : 'A');
  if (nameEl) nameEl.textContent = (user && user.full_name) ? user.full_name : (role === 'bank' ? 'Bank Officer' : 'Administrator');
  if (roleEl) roleEl.textContent = (role === 'bank' ? 'Bank Access' : 'Administrator');

  if (role === 'bank') {
    // Bank Role: Restricted exclusively to Email Tracking & Batch Processing Jobs
    const restrictedTabs = ['splitter', 'vault', 'messaging', 'audit', 'storage'];
    restrictedTabs.forEach(tab => {
      const navItem = document.querySelector(`.nav-item[data-tab="${tab}"]`);
      if (navItem) navItem.style.display = 'none';
      const section = document.getElementById(`tab-${tab}`);
      if (section) section.style.display = 'none';
    });

    // Hide S3 storage widget for Bank role
    const storageWidget = document.getElementById('sidebarStorageWidget');
    if (storageWidget) storageWidget.style.display = 'none';

    // Hide section headers that have no visible items for Bank
    const navLabels = document.querySelectorAll('.sidebar-nav .nav-label');
    if (navLabels.length >= 3) {
      navLabels[1].style.display = 'none'; // Security & Compliance
      navLabels[2].style.display = 'none'; // Cloud Infrastructure
    }

    // Default view for Bank is Email Tracking
    if (restrictedTabs.includes(state.currentTab)) {
      switchTab('tracking');
    }
  }
}

// Global Sign Out handler
async function handleSignOut() {
  try {
    await fetch('/api/auth/logout', { method: 'POST' });
  } catch (e) {}
  sessionStorage.removeItem('lexflow_token');
  sessionStorage.removeItem('lexflow_role');
  sessionStorage.removeItem('lexflow_user');
  window.location.href = '/';
}
window.handleSignOut = handleSignOut;

function switchTab(tab) {
  state.currentTab = tab;
  document.querySelectorAll('.nav-item').forEach(el => {
    el.classList.toggle('active', el.getAttribute('data-tab') === tab);
  });

  document.querySelectorAll('.tab-content').forEach(section => {
    section.style.display = section.id === `tab-${tab}` ? 'block' : 'none';
  });

  // Update top bar dynamically
  const titles = {
    splitter: {
      title: 'Bulk PDF Case Splitter & Document Link Generator',
      subtitle: 'Extract hundreds of individual legal cases by reference markers with zero page loss.'
    },
    vault: {
      title: 'Document Vault',
      subtitle: 'Securely browse, search, and manage split legal case files and access tokens.'
    },
    jobs: {
      title: 'Batch Processing Jobs',
      subtitle: 'Monitor processing pipelines, case extractions, and document generation jobs.'
    },
    audit: {
      title: 'Security & Compliance Audit Trail',
      subtitle: 'Cryptographic access logs, verification records, and administrative events.'
    },
    messaging: {
      title: 'Bulk Personalized Legal Messaging',
      subtitle: 'Upload client spreadsheets, configure salutation protection, and dispatch via Brevo Email and Twilio WhatsApp.'
    },
    tracking: {
      title: 'Email Tracking & Client Delivery Ledger',
      subtitle: 'Real-time client delivery status, submission timestamps, and provider event timelines.'
    },
    storage: {
      title: 'AWS S3 Storage Monitor & File Explorer',
      subtitle: 'Real-time bucket storage telemetry, object counts, and secure cloud file navigation.'
    }
  };

  const meta = titles[tab] || titles.splitter;
  const tEl = document.getElementById('topBarTitle');
  const sEl = document.getElementById('topBarSubtitle');
  if (tEl) tEl.textContent = meta.title;
  if (sEl) sEl.textContent = meta.subtitle;

  stopJobsEmailPolling();

  if (tab === 'vault') {
    loadVaultDocuments();
  } else if (tab === 'jobs') {
    loadJobsHistory();
    startJobsEmailPolling();
  } else if (tab === 'audit') {
    loadAuditTrail();
  } else if (tab === 'messaging') {
    loadMessagingData();
  } else if (tab === 'tracking') {
    loadEmailTrackingClients(1);
  } else if (tab === 'storage') {
    loadS3StorageStats(false);
    loadS3Explorer(state.s3Storage.currentPrefix || '');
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
// Document Vault: Reorganized Two-Section Architecture
// Section 1: Original Documents (Uploaded PDF Bundles)
// Section 2: Splitted Documents (Verified Case Split PDFs)
// ==========================================================================

/**
 * Parses timestamps consistently and formats into local date, exact local time, and sort keys.
 */
function formatLocalDateTime(dateInput) {
  if (!dateInput) {
    return {
      dateStr: '—',
      timeStr: '—',
      fullStr: '—',
      dateLong: 'Unknown Date',
      dateKey: '0000-00-00',
      timestamp: 0
    };
  }

  let s = dateInput;
  if (typeof s === 'string') {
    // If string has no timezone offset, append Z so Date treats it as UTC
    if (!s.endsWith('Z') && !s.includes('+') && !s.match(/T.*-\d{2}:\d{2}$/)) {
      s = s.replace(' ', 'T') + 'Z';
    }
  }

  const d = new Date(s);
  if (isNaN(d.getTime())) {
    return {
      dateStr: String(dateInput),
      timeStr: '',
      fullStr: String(dateInput),
      dateLong: String(dateInput),
      dateKey: '0000-00-00',
      timestamp: 0
    };
  }

  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  const dateKey = `${year}-${month}-${day}`;

  const dateStr = d.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric'
  });

  const timeStr = d.toLocaleTimeString(undefined, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit'
  });

  const dateLong = d.toLocaleDateString(undefined, {
    weekday: 'long',
    year: 'numeric',
    month: 'long',
    day: 'numeric'
  });

  return {
    dateKey,
    dateStr,
    timeStr,
    dateLong,
    fullStr: `${dateStr}, ${timeStr}`,
    timestamp: d.getTime()
  };
}

/**
 * Switch between Section 1 (Original Documents) and Section 2 (Splitted Documents).
 */
function switchVaultSubtab(subtab) {
  state.vaultSubtab = subtab;
  const origBtn = document.getElementById('vaultSubtabOriginal');
  const splitBtn = document.getElementById('vaultSubtabSplit');
  const origSec = document.getElementById('vaultOriginalSection');
  const splitSec = document.getElementById('vaultSplitSection');

  if (subtab === 'original') {
    if (origBtn) origBtn.classList.add('active');
    if (splitBtn) splitBtn.classList.remove('active');
    if (origSec) origSec.style.display = 'block';
    if (splitSec) splitSec.style.display = 'none';
    if (!state.vaultOriginalDocs || !state.vaultOriginalDocs.length) {
      loadVaultOriginalDocuments();
    }
  } else {
    if (splitBtn) splitBtn.classList.add('active');
    if (origBtn) origBtn.classList.remove('active');
    if (splitSec) splitSec.style.display = 'block';
    if (origSec) origSec.style.display = 'none';
    if (!state.vaultSplitDocs || !state.vaultSplitDocs.length) {
      loadVaultSplitDocuments();
    }
  }
}

/**
 * Master entry point: loads both sections and renders active subtab.
 */
async function loadVaultDocuments() {
  await Promise.allSettled([
    loadVaultOriginalDocuments(),
    loadVaultSplitDocuments()
  ]);
}

/**
 * SECTION 1: Load all original documents uploaded by users.
 */
async function loadVaultOriginalDocuments() {
  const container = document.getElementById('vaultOriginalGroupsContainer');
  const badgeEl = document.getElementById('vaultOriginalCountBadge');
  const statsEl = document.getElementById('vaultOriginalStatsText');

  if (container) {
    container.innerHTML = `
      <div style="text-align: center; padding: 36px 20px; color: var(--text-secondary);">
        <div class="spinner" style="margin: 0 auto 12px;"></div>
        <div>Loading original uploaded documents...</div>
      </div>
    `;
  }

  try {
    const res = await fetch('/api/documents/original');
    if (!res.ok) throw new Error(`HTTP error ${res.status}`);
    const docs = await res.json();
    state.vaultOriginalDocs = Array.isArray(docs) ? docs : [];

    if (badgeEl) badgeEl.textContent = state.vaultOriginalDocs.length;
    populateVaultDateFilter('vaultOriginalDateFilter', state.vaultOriginalDocs);
    filterOriginalDocuments();
  } catch (err) {
    if (container) {
      container.innerHTML = `
        <div class="vault-empty-state" style="color: var(--danger-text);">
          <div style="font-weight: 700; margin-bottom: 6px;">Error Loading Original Documents</div>
          <div>${escapeHtml(err.message)}</div>
          <button class="btn btn-secondary btn-sm" onclick="loadVaultOriginalDocuments()" style="margin-top: 14px;">Try Again</button>
        </div>
      `;
    }
    if (statsEl) statsEl.textContent = 'Failed to load documents';
  }
}

/**
 * SECTION 2: Load all split documents generated by PDF Case Splitter.
 */
async function loadVaultSplitDocuments() {
  const container = document.getElementById('vaultSplitGroupsContainer');
  const badgeEl = document.getElementById('vaultSplitCountBadge');
  const statsEl = document.getElementById('vaultSplitStatsText');

  if (container) {
    container.innerHTML = `
      <div style="text-align: center; padding: 36px 20px; color: var(--text-secondary);">
        <div class="spinner" style="margin: 0 auto 12px;"></div>
        <div>Loading split case documents...</div>
      </div>
    `;
  }

  try {
    const res = await fetch('/api/documents');
    if (!res.ok) throw new Error(`HTTP error ${res.status}`);
    const docs = await res.json();
    state.vaultSplitDocs = Array.isArray(docs) ? docs : [];
    state.allDocuments = state.vaultSplitDocs; // backward compatibility

    if (badgeEl) badgeEl.textContent = state.vaultSplitDocs.length;
    populateVaultDateFilter('vaultSplitDateFilter', state.vaultSplitDocs);
    filterSplitDocuments();
  } catch (err) {
    if (container) {
      container.innerHTML = `
        <div class="vault-empty-state" style="color: var(--danger-text);">
          <div style="font-weight: 700; margin-bottom: 6px;">Error Loading Splitted Documents</div>
          <div>${escapeHtml(err.message)}</div>
          <button class="btn btn-secondary btn-sm" onclick="loadVaultSplitDocuments()" style="margin-top: 14px;">Try Again</button>
        </div>
      `;
    }
    if (statsEl) statsEl.textContent = 'Failed to load documents';
  }
}

/**
 * Helper to dynamically populate date filter select with unique dates from dataset.
 */
function populateVaultDateFilter(selectId, docs) {
  const select = document.getElementById(selectId);
  if (!select) return;

  const currentVal = select.value;
  const dateMap = new Map();

  docs.forEach(doc => {
    const info = formatLocalDateTime(doc.created_at);
    if (info.dateKey !== '0000-00-00' && !dateMap.has(info.dateKey)) {
      dateMap.set(info.dateKey, info.dateStr);
    }
  });

  // Sort dates descending (newest first)
  const sortedDates = Array.from(dateMap.entries()).sort((a, b) => b[0].localeCompare(a[0]));

  let html = `<option value="all">${selectId.includes('Original') ? 'All Upload Dates' : 'All Generation Dates'}</option>`;
  sortedDates.forEach(([dateKey, dateStr]) => {
    html += `<option value="${dateKey}">${dateStr}</option>`;
  });

  select.innerHTML = html;
  if (currentVal && dateMap.has(currentVal)) {
    select.value = currentVal;
  }
}

/**
 * Filter Original Documents based on search input and date filter.
 */
function filterOriginalDocuments() {
  const searchVal = document.getElementById('vaultOriginalSearchInput')?.value?.trim().toLowerCase() || '';
  const dateFilter = document.getElementById('vaultOriginalDateFilter')?.value || 'all';

  let filtered = state.vaultOriginalDocs;

  if (searchVal) {
    filtered = filtered.filter(doc => {
      const fn = (doc.filename || '').toLowerCase();
      const cr = (doc.case_reference || '').toLowerCase();
      const allCr = Array.isArray(doc.case_references) ? doc.case_references.join(' ').toLowerCase() : '';
      return fn.includes(searchVal) || cr.includes(searchVal) || allCr.includes(searchVal);
    });
  }

  if (dateFilter !== 'all') {
    filtered = filtered.filter(doc => {
      const info = formatLocalDateTime(doc.created_at);
      return info.dateKey === dateFilter;
    });
  }

  renderOriginalGroups(filtered);
}

/**
 * Filter Splitted Documents based on search, date, and access status.
 */
function filterSplitDocuments() {
  const searchVal = document.getElementById('vaultSplitSearchInput')?.value?.trim().toLowerCase() || '';
  const dateFilter = document.getElementById('vaultSplitDateFilter')?.value || 'all';
  const statusFilter = document.getElementById('vaultSplitStatusFilter')?.value || 'all';

  let filtered = state.vaultSplitDocs;

  if (searchVal) {
    filtered = filtered.filter(doc => {
      const fn = (doc.filename || '').toLowerCase();
      const on = (doc.original_document_name || '').toLowerCase();
      const cr = (doc.case_reference || '').toLowerCase();
      const seq = String(doc.sequence_number || '');
      return fn.includes(searchVal) || on.includes(searchVal) || cr.includes(searchVal) || seq.includes(searchVal);
    });
  }

  if (dateFilter !== 'all') {
    filtered = filtered.filter(doc => {
      const info = formatLocalDateTime(doc.created_at);
      return info.dateKey === dateFilter;
    });
  }

  if (statusFilter !== 'all') {
    filtered = filtered.filter(doc => {
      const isActive = doc.active_token && doc.active_token.is_active;
      if (statusFilter === 'active') return isActive;
      if (statusFilter === 'inactive') return !isActive;
      return true;
    });
  }

  renderSplitGroups(filtered);
}

/**
 * Render Original Documents grouped by upload date (newest dates and uploads first).
 */
function renderOriginalGroups(docs) {
  const container = document.getElementById('vaultOriginalGroupsContainer');
  const statsEl = document.getElementById('vaultOriginalStatsText');
  if (!container) return;

  if (!docs.length) {
    container.innerHTML = `
      <div class="vault-empty-state">
        <svg class="vault-empty-icon" width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
          <polyline points="14 2 14 8 20 8"></polyline>
          <line x1="16" y1="13" x2="8" y2="13"></line>
          <line x1="16" y1="17" x2="8" y2="17"></line>
        </svg>
        <div style="font-weight: 600; font-size: 14px; color: var(--navy-darkest); margin-bottom: 4px;">No Original Documents Found</div>
        <div style="font-size: 12.5px;">Upload a legal PDF bundle to begin batch processing and storage.</div>
        <button class="btn btn-primary btn-sm" onclick="switchTab('splitter')" style="margin-top: 14px;">+ Upload Legal Bundle</button>
      </div>
    `;
    if (statsEl) statsEl.textContent = 'Showing 0 original documents';
    return;
  }

  // 1. Group documents by local upload date
  const groupsMap = new Map();
  docs.forEach(doc => {
    const info = formatLocalDateTime(doc.created_at);
    if (!groupsMap.has(info.dateKey)) {
      groupsMap.set(info.dateKey, {
        dateKey: info.dateKey,
        dateLong: info.dateLong,
        items: []
      });
    }
    groupsMap.get(info.dateKey).items.push({ doc, info });
  });

  // 2. Sort groups by date descending (Newest dates first)
  const sortedGroups = Array.from(groupsMap.values()).sort((a, b) => b.dateKey.localeCompare(a.dateKey));

  // 3. Within each group, sort documents descending by timestamp (Newest uploads first)
  sortedGroups.forEach(grp => {
    grp.items.sort((a, b) => b.info.timestamp - a.info.timestamp);
  });

  if (statsEl) {
    const totalDocs = docs.length;
    const totalDates = sortedGroups.length;
    statsEl.innerHTML = `Showing <strong>${totalDocs}</strong> original ${totalDocs === 1 ? 'document' : 'documents'} across <strong>${totalDates}</strong> upload ${totalDates === 1 ? 'date' : 'dates'}`;
  }

  // 4. Render collapsible date groups efficiently using string builder
  let html = '';
  sortedGroups.forEach(grp => {
    const isCollapsed = Boolean(state.collapsedGroups.original[grp.dateKey]);
    html += `
      <div class="vault-date-group" id="vaultGroup_orig_${grp.dateKey}">
        <div class="vault-date-header" onclick="toggleDateGroup('original', '${grp.dateKey}')">
          <div class="vault-date-header-left">
            <span class="vault-chevron ${isCollapsed ? 'collapsed' : ''}" id="chevron_orig_${grp.dateKey}">▼</span>
            <span class="vault-date-title">📅 ${escapeHtml(grp.dateLong)}</span>
            <span class="badge vault-group-badge">${grp.items.length} ${grp.items.length === 1 ? 'Upload' : 'Uploads'}</span>
          </div>
          <div class="vault-date-header-right">
            <span class="vault-toggle-hint">${isCollapsed ? 'Click to expand' : 'Click to collapse'}</span>
          </div>
        </div>

        <div class="vault-date-body ${isCollapsed ? 'collapsed' : ''}" id="body_orig_${grp.dateKey}">
          <table class="legal-table" style="margin: 0; border: none;">
            <thead>
              <tr>
                <th style="min-width: 240px;">Document Name</th>
                <th style="width: 90px;">File Type</th>
                <th style="width: 100px;">Size</th>
                <th style="min-width: 160px;">Case Reference</th>
                <th style="min-width: 170px;">Upload Date & Time</th>
                <th style="width: 220px; text-align: right;">Available Actions</th>
              </tr>
            </thead>
            <tbody>
              ${grp.items.map(({ doc, info }) => `
                <tr>
                  <td>
                    <div class="vault-doc-title-row">
                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#80142B" stroke-width="2">
                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                        <polyline points="14 2 14 8 20 8"></polyline>
                      </svg>
                      <div>
                        <div style="font-weight: 700; color: var(--navy-darkest);">${escapeHtml(doc.filename)}</div>
                        <div style="font-size: 11px; color: var(--text-secondary); margin-top: 1px;">
                          ${doc.total_pages ? `${doc.total_pages} pages` : 'PDF Bundle'} &bull; ${doc.splits_count ? `${doc.splits_count} split cases generated` : 'Unsplit bundle'}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span class="vault-badge-pdf">${escapeHtml(doc.file_type || 'PDF')}</span>
                  </td>
                  <td>
                    <strong>${formatBytes(doc.file_size)}</strong>
                  </td>
                  <td>
                    <span class="ref-code" title="${escapeHtml(Array.isArray(doc.case_references) ? doc.case_references.join(', ') : doc.case_reference)}">
                      ${escapeHtml(doc.case_reference || '—')}
                    </span>
                  </td>
                  <td>
                    <div class="vault-timestamp-cell">
                      <div style="font-weight: 600; color: var(--navy-darkest); font-size: 12.5px;">${info.dateStr}</div>
                      <div class="vault-time-exact">${info.timeStr}</div>
                    </div>
                  </td>
                  <td style="text-align: right;">
                    <div style="display: inline-flex; gap: 6px; align-items: center; justify-content: flex-end;">
                      <a href="${doc.view_url}" target="_blank" class="btn btn-primary btn-sm" title="View original uploaded PDF">
                        Open
                      </a>
                      <a href="${doc.download_url}" class="btn btn-secondary btn-sm" title="Download original uploaded PDF">
                        Download
                      </a>
                      <button type="button" class="btn btn-outline-burgundy btn-sm" onclick="resumeJob('${doc.id}')" title="Open in PDF Case Splitter">
                        Process
                      </button>
                    </div>
                  </td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;
  });

  container.innerHTML = html;
}

/**
 * Render Splitted Documents grouped by split-generation date (newest dates and documents first).
 */
function renderSplitGroups(docs) {
  const container = document.getElementById('vaultSplitGroupsContainer');
  const statsEl = document.getElementById('vaultSplitStatsText');
  if (!container) return;

  if (!docs.length) {
    container.innerHTML = `
      <div class="vault-empty-state">
        <svg class="vault-empty-icon" width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
          <circle cx="6" cy="6" r="3"></circle>
          <circle cx="6" cy="18" r="3"></circle>
          <line x1="20" y1="4" x2="8.12" y2="15.88"></line>
          <line x1="14.47" y1="14.48" x2="20" y2="20"></line>
          <line x1="8.12" y1="8.12" x2="12" y2="12"></line>
        </svg>
        <div style="font-weight: 600; font-size: 14px; color: var(--navy-darkest); margin-bottom: 4px;">No Splitted Documents Found</div>
        <div style="font-size: 12.5px;">Split a legal PDF bundle in the Splitter tab to generate verified case records.</div>
      </div>
    `;
    if (statsEl) statsEl.textContent = 'Showing 0 split documents';
    return;
  }

  // 1. Group documents by actual split-generation date
  const groupsMap = new Map();
  docs.forEach(doc => {
    const info = formatLocalDateTime(doc.created_at);
    if (!groupsMap.has(info.dateKey)) {
      groupsMap.set(info.dateKey, {
        dateKey: info.dateKey,
        dateLong: info.dateLong,
        items: []
      });
    }
    groupsMap.get(info.dateKey).items.push({ doc, info });
  });

  // 2. Sort groups by date descending (Newest dates first)
  const sortedGroups = Array.from(groupsMap.values()).sort((a, b) => b.dateKey.localeCompare(a.dateKey));

  // 3. Within each group, sort documents descending by timestamp (Newest documents first)
  sortedGroups.forEach(grp => {
    grp.items.sort((a, b) => b.info.timestamp - a.info.timestamp);
  });

  if (statsEl) {
    const totalDocs = docs.length;
    const totalDates = sortedGroups.length;
    statsEl.innerHTML = `Showing <strong>${totalDocs}</strong> split ${totalDocs === 1 ? 'document' : 'documents'} across <strong>${totalDates}</strong> generation ${totalDates === 1 ? 'date' : 'dates'}`;
  }

  // 4. Render collapsible date groups efficiently using string builder
  let html = '';
  sortedGroups.forEach(grp => {
    const isCollapsed = Boolean(state.collapsedGroups.split[grp.dateKey]);
    html += `
      <div class="vault-date-group" id="vaultGroup_split_${grp.dateKey}">
        <div class="vault-date-header" onclick="toggleDateGroup('split', '${grp.dateKey}')">
          <div class="vault-date-header-left">
            <span class="vault-chevron ${isCollapsed ? 'collapsed' : ''}" id="chevron_split_${grp.dateKey}">▼</span>
            <span class="vault-date-title">📅 ${escapeHtml(grp.dateLong)}</span>
            <span class="badge vault-group-badge">${grp.items.length} ${grp.items.length === 1 ? 'Case PDF' : 'Case PDFs'}</span>
          </div>
          <div class="vault-date-header-right">
            <span class="vault-toggle-hint">${isCollapsed ? 'Click to expand' : 'Click to collapse'}</span>
          </div>
        </div>

        <div class="vault-date-body ${isCollapsed ? 'collapsed' : ''}" id="body_split_${grp.dateKey}">
          <table class="legal-table" style="margin: 0; border: none;">
            <thead>
              <tr>
                <th style="min-width: 200px;">Document Name</th>
                <th style="min-width: 170px;">Original Document</th>
                <th style="min-width: 140px;">Case Reference</th>
                <th style="width: 70px;">Seq #</th>
                <th style="min-width: 130px;">Page Range</th>
                <th style="width: 95px;">File Size</th>
                <th style="width: 130px;">Access Status</th>
                <th style="min-width: 160px;">Generation Date & Time</th>
                <th style="width: 210px; text-align: right;">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${grp.items.map(({ doc, info }) => {
                const tok = doc.active_token;
                const hasActiveToken = tok && tok.is_active;
                const splitViewUrl = (hasActiveToken && tok.view_url) ? tok.view_url : (doc.view_url || `/api/documents/${doc.id}/view`);
                const splitDownloadUrl = (hasActiveToken && tok.download_url) ? tok.download_url : (doc.download_url || `/api/documents/${doc.id}/download`);
                const tokenUrl = (hasActiveToken && tok.view_url) ? tok.view_url : '';

                let statusBadge = '<span class="badge badge-secondary">No Token</span>';
                if (hasActiveToken) {
                  statusBadge = '<span class="badge badge-confident">Active Token</span>';
                } else if (tok && !tok.is_active) {
                  statusBadge = '<span class="badge badge-danger">Revoked / Expired</span>';
                }

                return `
                  <tr>
                    <td>
                      <div class="vault-doc-title-row">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#047857" stroke-width="2">
                          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                          <polyline points="14 2 14 8 20 8"></polyline>
                        </svg>
                        <div style="font-weight: 700; color: var(--navy-darkest); word-break: break-word;">${escapeHtml(doc.filename)}</div>
                      </div>
                    </td>
                    <td>
                      <div class="vault-orig-name-tag" title="Original parent legal bundle">
                        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                          <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path>
                        </svg>
                        <span>${escapeHtml(doc.original_document_name || '—')}</span>
                      </div>
                    </td>
                    <td>
                      <span class="ref-code">${escapeHtml(doc.case_reference)}</span>
                    </td>
                    <td>
                      <strong>${doc.sequence_number}</strong>
                    </td>
                    <td style="font-size: 12.5px; white-space: nowrap;">
                      Pages ${doc.start_page}–${doc.end_page} <span style="color: var(--text-secondary); font-size: 11px;">(${doc.page_count} pp.)</span>
                    </td>
                    <td>
                      ${formatBytes(doc.file_size)}
                    </td>
                    <td>
                      ${statusBadge}
                    </td>
                    <td>
                      <div class="vault-timestamp-cell">
                        <div style="font-weight: 600; color: var(--navy-darkest); font-size: 12.5px;">${info.dateStr}</div>
                        <div class="vault-time-exact">${info.timeStr}</div>
                      </div>
                    </td>
                    <td style="text-align: right;">
                      <div style="display: inline-flex; gap: 5px; align-items: center; justify-content: flex-end;">
                        <a href="${splitViewUrl}" target="_blank" class="btn btn-primary btn-sm" title="Open verified PDF document">
                          Open
                        </a>
                        <a href="${splitDownloadUrl}" class="btn btn-secondary btn-sm" title="Download verified PDF document">
                          Download
                        </a>
                        ${hasActiveToken ? `
                          <button type="button" class="btn btn-secondary btn-sm" onclick="copyLink('${tokenUrl}')" title="Copy secure token URL">
                            Copy
                          </button>
                          <button type="button" class="btn btn-outline-burgundy btn-sm" onclick="revokeDocLink('${doc.id}')" title="Revoke access link">
                            Revoke
                          </button>
                        ` : `
                          <button type="button" class="btn btn-secondary btn-sm" onclick="recreateToken('${doc.id}')" title="Generate fresh access link">
                            Re-issue Link
                          </button>
                        `}
                      </div>
                    </td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;
  });

  container.innerHTML = html;
}

/**
 * Toggle collapse/expand for a specific date group.
 */
function toggleDateGroup(section, dateKey) {
  state.collapsedGroups[section][dateKey] = !state.collapsedGroups[section][dateKey];
  const isCollapsed = state.collapsedGroups[section][dateKey];

  const prefix = section === 'original' ? 'orig' : 'split';
  const chevron = document.getElementById(`chevron_${prefix}_${dateKey}`);
  const body = document.getElementById(`body_${prefix}_${dateKey}`);

  if (chevron) {
    if (isCollapsed) {
      chevron.classList.add('collapsed');
    } else {
      chevron.classList.remove('collapsed');
    }
  }

  if (body) {
    if (isCollapsed) {
      body.classList.add('collapsed');
    } else {
      body.classList.remove('collapsed');
    }
  }
}

/**
 * Global Expand All / Collapse All toggle for all date groups in a section.
 */
function toggleAllGroups(section, expand) {
  const docs = section === 'original' ? state.vaultOriginalDocs : state.vaultSplitDocs;
  docs.forEach(doc => {
    const info = formatLocalDateTime(doc.created_at);
    state.collapsedGroups[section][info.dateKey] = !expand;
  });

  if (section === 'original') {
    filterOriginalDocuments();
  } else {
    filterSplitDocuments();
  }
}

/**
 * Re-issue an active secure link for a document.
 */
async function recreateToken(docId) {
  try {
    const res = await fetch(`/api/documents/${docId}/link`, { method: 'GET' });
    if (!res.ok) throw new Error('Could not re-issue link');
    showToast('New secure access link generated.', 'success');
    loadVaultSplitDocuments();
  } catch (err) {
    showToast(err.message, 'danger');
  }
}

/**
 * Revoke an active secure access link.
 */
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
    loadVaultSplitDocuments();
  } catch (err) {
    showToast(err.message, 'danger');
  }
}

// ==========================================================================
// Batch Jobs Tab
// ==========================================================================

// ==========================================================================
// Email Intelligence Centre — Advanced Tracking Dashboard (Tab 3)
// ==========================================================================
let jobsEmailAllRecords = [];
let jobsEmailCollapsedGroups = {};
let jobsEmailPollingTimer = null;
let activeRecipientHistoryId = null;

async function loadJobsHistory() {
  fetch('/api/messaging/tracking/sync').catch(() => {});
  const container = document.getElementById('jobsEmailGroupsContainer');
  if (container && (!jobsEmailAllRecords || jobsEmailAllRecords.length === 0)) {
    container.innerHTML = `<div class="eit-loading">Loading email intelligence data...</div>`;
  }
  _eitSetStats(null);

  try {
    const res = await fetch('/api/messaging/batch-email-activity?page_size=500');
    if (!res.ok) throw new Error(`Server error: HTTP ${res.status}`);
    const data = await res.json();
    jobsEmailAllRecords = Array.isArray(data.items) ? data.items : [];
    _eitSetStats(data.stats || null, jobsEmailAllRecords);
    filterJobsEmail();
  } catch (err) {
    if (container) container.innerHTML = `<div class="vault-empty-state" style="color:var(--danger-text);">
      <strong>Failed to load email activity</strong><br>
      <span style="font-size:12px;">${escapeHtml(err.message)}</span>
    </div>`;
    _eitSetStats(null);
  }
}

function startJobsEmailPolling() {
  stopJobsEmailPolling();
  // Lightweight real-time update polling every 4 seconds when user is on Batch Processing Jobs tab
  jobsEmailPollingTimer = setInterval(async () => {
    if (state.currentTab !== 'jobs') {
      stopJobsEmailPolling();
      return;
    }
    await refreshJobsEmailSilently();
  }, 4000);
}

function stopJobsEmailPolling() {
  if (jobsEmailPollingTimer) {
    clearInterval(jobsEmailPollingTimer);
    jobsEmailPollingTimer = null;
  }
}

async function refreshJobsEmailSilently() {
  if (state.currentTab !== 'jobs') return;
  try {
    const res = await fetch('/api/messaging/batch-email-activity?page_size=500');
    if (!res.ok) return;
    const data = await res.json();
    const newRecords = Array.isArray(data.items) ? data.items : [];

    // Signature comparison to detect any change in open status, opening timestamp, or delivery status
    const oldSig = jobsEmailAllRecords.map(r => `${r.id}:${r.status}:${r.email_opened}:${r.email_opened_at}`).join('|');
    const newSig = newRecords.map(r => `${r.id}:${r.status}:${r.email_opened}:${r.email_opened_at}`).join('|');

    jobsEmailAllRecords = newRecords;
    _eitSetStats(data.stats || null, jobsEmailAllRecords);

    if (oldSig !== newSig) {
      filterJobsEmail();
      // If modal is open for an active recipient, refresh modal content smoothly
      const modal = document.getElementById('recipientHistoryModal');
      if (modal && modal.classList.contains('open') && activeRecipientHistoryId) {
        openRecipientHistory(activeRecipientHistoryId, true);
      }
    }
  } catch (e) {
    // Silent fail for polling to prevent disruption
  }
}

function _eitSetStats(stats, records) {
  const setEl = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = val !== undefined ? val : '—'; };
  if (!stats && !records) {
    ['eitStatTotal','eitStatDelivered','eitStatSent','eitStatFailed','eitStatPending'].forEach(id => setEl(id, '—'));
    return;
  }
  if (stats) {
    setEl('eitStatTotal', (stats.total || 0).toLocaleString());
    setEl('eitStatDelivered', (stats.delivered || 0).toLocaleString());
    setEl('eitStatSent', (stats.sent || 0).toLocaleString());
    setEl('eitStatFailed', ((stats.failed || 0) + (stats.bounced || 0)).toLocaleString());
    setEl('eitStatPending', (stats.pending || 0).toLocaleString());
  } else if (records) {
    setEl('eitStatTotal', records.length.toLocaleString());
    setEl('eitStatDelivered', records.filter(r => r.status === 'delivered').length.toLocaleString());
    setEl('eitStatSent', records.filter(r => r.status === 'sent' || r.status === 'accepted').length.toLocaleString());
    setEl('eitStatFailed', records.filter(r => r.status === 'failed' || r.status === 'bounced').length.toLocaleString());
    setEl('eitStatPending', records.filter(r => r.status === 'pending').length.toLocaleString());
  }
}

function filterJobsEmail() {
  const search = (document.getElementById('jobsEmailSearch')?.value || '').trim().toLowerCase();
  const status = document.getElementById('jobsStatusFilter')?.value || 'all';
  let filtered = jobsEmailAllRecords;
  if (search) {
    filtered = filtered.filter(r =>
      (r.name || '').toLowerCase().includes(search) ||
      (r.email || '').toLowerCase().includes(search) ||
      (r.subject || '').toLowerCase().includes(search)
    );
  }
  if (status !== 'all') {
    filtered = filtered.filter(r => r.status === status);
  }
  renderJobsEmailGroups(filtered);
}

function renderJobsEmailGroups(records) {
  const container = document.getElementById('jobsEmailGroupsContainer');
  if (!container) return;

  if (!records.length) {
    container.innerHTML = `<div class="vault-empty-state">
      <div style="font-size:32px;margin-bottom:10px;">📭</div>
      <div style="font-weight:600;font-size:14px;color:var(--navy-darkest);margin-bottom:4px;">No Email Records Found</div>
      <div style="font-size:12.5px;color:var(--text-secondary);">Send bulk emails via the Bulk Messaging tab to populate this dashboard.</div>
    </div>`;
    return;
  }

  // Group by local date
  const groupsMap = new Map();
  records.forEach(r => {
    const ts = r.submitted_at || r.accepted_at || r.created_at;
    const info = formatLocalDateTime(ts);
    if (!groupsMap.has(info.dateKey)) {
      groupsMap.set(info.dateKey, { dateKey: info.dateKey, dateLong: info.dateLong, items: [] });
    }
    groupsMap.get(info.dateKey).items.push({ r, info });
  });

  const sortedGroups = Array.from(groupsMap.values()).sort((a, b) => b.dateKey.localeCompare(a.dateKey));
  sortedGroups.forEach(grp => grp.items.sort((a, b) => b.info.timestamp - a.info.timestamp));

  let html = '';
  sortedGroups.forEach(grp => {
    const isCollapsed = Boolean(jobsEmailCollapsedGroups[grp.dateKey]);

    // Mini stats for this date group
    const groupDelivered  = grp.items.filter(({r}) => r.status === 'delivered').length;
    const groupFailed     = grp.items.filter(({r}) => r.status === 'failed' || r.status === 'bounced').length;
    const groupEmailOpen  = grp.items.filter(({r}) => r.email_opened).length;
    const groupDocOpen    = grp.items.filter(({r}) => r.doc_opened).length;
    const groupDocDl      = grp.items.filter(({r}) => r.doc_downloaded).length;

    html += `
      <div class="vault-date-group">
        <div class="vault-date-header" onclick="toggleJobsGroup('${grp.dateKey}')">
          <div class="vault-date-header-left">
            <span class="vault-chevron${isCollapsed ? ' collapsed' : ''}" id="jobsChevron_${grp.dateKey}">&#9660;</span>
            <span class="vault-date-title">&#128197; ${escapeHtml(grp.dateLong)}</span>
            <span class="badge vault-group-badge">${grp.items.length} ${grp.items.length === 1 ? 'email' : 'emails'}</span>
          </div>
          <div class="vault-date-header-right eit-group-mini-stats">
            ${groupDelivered ? `<span class="eit-mini-stat eit-ms-delivered">&#10003; ${groupDelivered} delivered</span>` : ''}
            ${groupFailed    ? `<span class="eit-mini-stat eit-ms-failed">&#10005; ${groupFailed} failed</span>` : ''}
            ${groupEmailOpen ? `<span class="eit-mini-stat eit-ms-open">&#128065; ${groupEmailOpen} opened</span>` : ''}
            ${groupDocOpen   ? `<span class="eit-mini-stat eit-ms-doc">&#128206; ${groupDocOpen} doc viewed</span>` : ''}
            ${groupDocDl     ? `<span class="eit-mini-stat eit-ms-dl">&#8615; ${groupDocDl} downloaded</span>` : ''}
            <span class="vault-toggle-hint">${isCollapsed ? 'Expand' : 'Collapse'}</span>
          </div>
        </div>
        <div class="vault-date-body${isCollapsed ? ' collapsed' : ''}" id="jobsBody_${grp.dateKey}">
          <table class="legal-table eit-table">
            <thead><tr>
              <th class="eit-th-name">Recipient</th>
              <th class="eit-th-subject">Subject</th>
              <th class="eit-th-docs">Docs</th>
              <th class="eit-th-sent">Sent Date &amp; Time</th>
              <th class="eit-th-status">Delivery</th>
              <th class="eit-th-track">Email Open</th>
              <th class="eit-th-track">Doc Open</th>
              <th class="eit-th-track">Doc Download</th>
              <th class="eit-th-action">Action</th>
            </tr></thead>
            <tbody>
              ${grp.items.map(({ r }) => {
                const sentInfo = formatLocalDateTime(r.submitted_at || r.accepted_at || r.created_at);
                return `<tr class="eit-row">
                  <td>
                    <div class="eit-recipient-name">${escapeHtml(r.name || '—')}</div>
                    <div class="eit-recipient-email">${escapeHtml(r.email || '—')}</div>
                  </td>
                  <td class="eit-subject-cell">${escapeHtml(r.subject || '—')}</td>
                  <td class="eit-docs-cell"><strong>${r.docs_sent || (r.document_filename ? 1 : 0)}</strong></td>
                  <td>
                    <div class="eit-date-primary">${sentInfo.dateStr}</div>
                    <div class="vault-time-exact">${sentInfo.timeStr}</div>
                  </td>
                  <td>${getEmailStatusBadge(r.status)}</td>
                  <td class="eit-indicator-cell">${_renderEmailOpenCell(r)}</td>
                  <td class="eit-indicator-cell">${_eitTrackIndicator(r.doc_opened, r.doc_access_count ? `Opened ${r.doc_access_count}×` : 'Opened', 'Not opened')}</td>
                  <td class="eit-indicator-cell">${_eitTrackIndicator(r.doc_downloaded, r.doc_download_count ? `Downloaded ${r.doc_download_count}×` : 'Downloaded', 'Not downloaded')}</td>
                  <td class="eit-action-cell">
                    <button type="button" class="btn btn-secondary btn-sm eit-view-btn"
                      onclick="openRecipientHistory('${r.id}')">View History</button>
                  </td>
                </tr>`;
              }).join('')}
            </tbody>
          </table>
        </div>
      </div>`;
  });
  container.innerHTML = html;
}

function _renderEmailOpenCell(r) {
  if (r.email_opened) {
    const openInfo = formatLocalDateTime(r.email_opened_at || r.first_opened_at || r.last_opened_at);
    const count = r.open_count || 1;
    return `
      <div>
        <span class="eit-ind-pill eit-pill-yes" title="Email opened at ${openInfo.fullStr}">
          <span style="font-weight:700;">✓ Opened${count > 1 ? ` (${count}×)` : ''}</span>
        </span>
        <div class="vault-time-exact" style="font-size:11px;margin-top:2px;color:#047857;font-weight:600;">
          ${openInfo.timeStr} <span style="font-size:10px;color:var(--text-secondary);font-weight:normal;">(${openInfo.dateStr})</span>
        </div>
      </div>`;
  }
  return `
    <div>
      <span class="eit-ind-pill eit-pill-no" title="Tracking pixel not loaded — email unopened or remote images blocked">
        — Not Opened
      </span>
      <div style="font-size:10px;color:var(--text-muted);margin-top:2px;">
        Unopened / Protected
      </div>
    </div>`;
}

function _eitTrackIndicator(isTrue, yesLabel, noLabel) {
  if (isTrue) {
    return `<span class="eit-ind-pill eit-pill-yes" title="${escapeHtml(yesLabel)}">&#10003; ${escapeHtml(yesLabel)}</span>`;
  }
  return `<span class="eit-ind-pill eit-pill-no" title="${escapeHtml(noLabel)}">&#8212; ${escapeHtml(noLabel)}</span>`;
}

function getEmailStatusBadge(status) {
  const map = {
    'delivered': '<span class="badge badge-delivered">Delivered</span>',
    'accepted':  '<span class="badge badge-confident">Sent</span>',
    'sent':      '<span class="badge badge-confident">Sent</span>',
    'failed':    '<span class="badge badge-danger">Failed</span>',
    'pending':   '<span class="badge badge-warning">Pending</span>',
    'bounced':   '<span class="badge badge-bounced">Bounced</span>',
    'skipped':   '<span class="badge badge-secondary">Skipped</span>',
  };
  return map[status] || `<span class="badge badge-secondary">${escapeHtml(status || '—')}</span>`;
}

function toggleJobsGroup(dateKey) {
  jobsEmailCollapsedGroups[dateKey] = !jobsEmailCollapsedGroups[dateKey];
  const chevron = document.getElementById(`jobsChevron_${dateKey}`);
  const body    = document.getElementById(`jobsBody_${dateKey}`);
  if (chevron) chevron.classList.toggle('collapsed', jobsEmailCollapsedGroups[dateKey]);
  if (body)    body.classList.toggle('collapsed',    jobsEmailCollapsedGroups[dateKey]);
}

// --------------------------------------------------------------------------
// Advanced Recipient History Modal
// --------------------------------------------------------------------------
async function openRecipientHistory(recipientId, isSilent = false) {
  activeRecipientHistoryId = recipientId;
  const modal  = document.getElementById('recipientHistoryModal');
  const nameEl = document.getElementById('modalRecipientName');
  const emailEl= document.getElementById('modalRecipientEmail');
  const avatarEl = document.getElementById('modalRecipientAvatar');
  const bodyEl = document.getElementById('modalRecipientBody');
  if (!modal) return;

  modal.classList.add('open');
  if (!isSilent) {
    if (nameEl)  nameEl.textContent  = 'Loading...';
    if (emailEl) emailEl.textContent = '';
    if (avatarEl) avatarEl.textContent = '?';
    if (bodyEl) bodyEl.innerHTML = '<div class="eit-loading" style="padding:48px;">Loading recipient history...</div>';
  }

  try {
    const res = await fetch(`/api/messaging/batch-email-activity/${recipientId}/history`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = await res.json();

    const displayName = d.name || 'Unknown';
    if (nameEl)   nameEl.textContent  = displayName;
    if (emailEl)  emailEl.textContent = d.email || '';
    if (avatarEl) avatarEl.textContent = (displayName[0] || '?').toUpperCase();

    // --- Summary strip ---
    const sentInfo = formatLocalDateTime(d.submitted_at || d.accepted_at || d.created_at);
    const summaryHtml = `
      <div class="eit-summary-strip">
        <div class="eit-summary-item">
          <div class="eit-summary-label">Campaign</div>
          <div class="eit-summary-val">${escapeHtml(d.campaign_title || 'Bulk Dispatch')}</div>
        </div>
        <div class="eit-summary-item">
          <div class="eit-summary-label">Subject</div>
          <div class="eit-summary-val">${escapeHtml(d.subject || '—')}</div>
        </div>
        <div class="eit-summary-item">
          <div class="eit-summary-label">Final Status</div>
          <div class="eit-summary-val">${getEmailStatusBadge(d.status)}</div>
        </div>
        <div class="eit-summary-item">
          <div class="eit-summary-label">Sent At</div>
          <div class="eit-summary-val">${sentInfo.fullStr}</div>
        </div>
        ${d.delivered_at ? `<div class="eit-summary-item">
          <div class="eit-summary-label">Delivered At</div>
          <div class="eit-summary-val" style="color:#047857;font-weight:700;">${formatLocalDateTime(d.delivered_at).fullStr}</div>
        </div>` : ''}
        ${d.failed_at ? `<div class="eit-summary-item">
          <div class="eit-summary-label">Failed At</div>
          <div class="eit-summary-val" style="color:#DC2626;font-weight:700;">${formatLocalDateTime(d.failed_at).fullStr}</div>
        </div>` : ''}
        ${d.bounced_at ? `<div class="eit-summary-item">
          <div class="eit-summary-label">Bounced At</div>
          <div class="eit-summary-val" style="color:#B45309;font-weight:700;">${formatLocalDateTime(d.bounced_at).fullStr}</div>
        </div>` : ''}
        ${d.error_message ? `<div class="eit-summary-item" style="grid-column:1/-1;">
          <div class="eit-summary-label">Error</div>
          <div class="eit-summary-val" style="color:#DC2626;">${escapeHtml(d.error_message)}</div>
        </div>` : ''}
      </div>`;

    // --- Tracking status panel ---
    const emailOpenedHtml = d.email_opened
      ? `<div class="eit-track-pill eit-tpill-yes">
           <div class="eit-tpill-icon">&#128065;</div>
           <div>
             <div class="eit-tpill-title" style="color: #047857;">Email Status: Opened</div>
             <div class="eit-tpill-sub"><strong>Opened at:</strong> ${formatLocalDateTime(d.email_opened_at).fullStr}</div>
             <div class="eit-tpill-warn">Pixel loaded by recipient's email client (${d.email_opened_count}×)</div>
           </div>
         </div>`
      : `<div class="eit-track-pill eit-tpill-no">
           <div class="eit-tpill-icon">&#128065;</div>
           <div>
             <div class="eit-tpill-title" style="color: var(--text-secondary);">Email Status: Not Opened</div>
             <div class="eit-tpill-sub">No tracking pixel load recorded</div>
             <div style="font-size: 10.5px; color: var(--text-muted); margin-top: 4px;">Recipient hasn't opened email or email client blocks remote images.</div>
           </div>
         </div>`;

    const docOpenedHtml = d.doc_opened
      ? `<div class="eit-track-pill eit-tpill-doc">
           <div class="eit-tpill-icon">&#128206;</div>
           <div>
             <div class="eit-tpill-title">Document Opened</div>
             <div class="eit-tpill-sub">${d.doc_access_count}× access recorded via secure link</div>
           </div>
         </div>`
      : `<div class="eit-track-pill eit-tpill-no">
           <div class="eit-tpill-icon">&#128206;</div>
           <div>
             <div class="eit-tpill-title">Document Not Opened</div>
             <div class="eit-tpill-sub">No access recorded via secure link</div>
           </div>
         </div>`;

    const docDownloadedHtml = d.doc_downloaded
      ? `<div class="eit-track-pill eit-tpill-dl">
           <div class="eit-tpill-icon">&#8615;</div>
           <div>
             <div class="eit-tpill-title">Document Downloaded</div>
             <div class="eit-tpill-sub">${d.doc_download_count}× download recorded</div>
           </div>
         </div>`
      : `<div class="eit-track-pill eit-tpill-no">
           <div class="eit-tpill-icon">&#8615;</div>
           <div>
             <div class="eit-tpill-title">Document Not Downloaded</div>
             <div class="eit-tpill-sub">No download recorded</div>
           </div>
         </div>`;

    const trackingPanelHtml = `
      <div class="eit-section-heading">&#128202; Tracking Status</div>
      <div class="eit-track-grid">
        ${emailOpenedHtml}${docOpenedHtml}${docDownloadedHtml}
      </div>`;

    // --- Document section ---
    let docSectionHtml = '';
    if (d.document_filename) {
      docSectionHtml = `
        <div class="eit-section-heading">&#128206; Attached Document</div>
        <div class="eit-doc-panel">
          <div class="eit-doc-info">
            <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="var(--primary-burgundy)" stroke-width="1.5">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
              <polyline points="14 2 14 8 20 8"></polyline>
              <line x1="16" y1="13" x2="8" y2="13"></line>
              <line x1="16" y1="17" x2="8" y2="17"></line>
            </svg>
            <div>
              <div class="eit-doc-name">${escapeHtml(d.document_filename)}</div>
              <div class="eit-doc-sub">Delivered as MIME attachment + secure token link</div>
            </div>
          </div>
          ${d.document_link ? `<a href="${escapeHtml(d.document_link)}" target="_blank" class="btn btn-primary btn-sm">Open Secure Link</a>` : ''}
        </div>`;

      // Document event detail table
      if ((d.document_events || []).length > 0) {
        const docEvRows = d.document_events.map(e => {
          const ts = formatLocalDateTime(e.timestamp);
          const isAccess = e.event_type === 'DOCUMENT_ACCESS';
          return `<tr>
            <td>${isAccess
              ? '<span class="badge badge-info">DOC ACCESS</span>'
              : '<span class="badge badge-confident">DOC DOWNLOAD</span>'}</td>
            <td>${ts.dateStr}</td>
            <td class="vault-time-exact">${ts.timeStr}</td>
            <td style="font-size:11.5px;color:var(--text-secondary);">${escapeHtml(e.ip_address || '—')}</td>
          </tr>`;
        }).join('');
        docSectionHtml += `
          <table class="legal-table eit-event-table" style="margin-top:10px;">
            <thead><tr>
              <th>Event</th><th>Date</th><th>Time</th><th>IP Address</th>
            </tr></thead>
            <tbody>${docEvRows}</tbody>
          </table>`;
      }
    }

    // --- Chronological delivery event timeline ---
    const allDeliveryEvents = d.delivery_events || [];
    const pixelEvents       = d.pixel_events || [];

    // Build unified chronological timeline
    const timelineEvents = [];
    allDeliveryEvents.forEach(e => {
      timelineEvents.push({ ts: e.event_timestamp, type: e.event_type, detail: e.details, providerId: e.provider_message_id, source: 'delivery' });
    });
    pixelEvents.forEach(e => {
      timelineEvents.push({ ts: e.event_timestamp, type: 'email_opened', detail: null, providerId: null, source: 'pixel' });
    });
    (d.document_events || []).forEach(e => {
      timelineEvents.push({ ts: e.timestamp, type: e.event_type, detail: e.details, providerId: null, source: 'doc' });
    });
    timelineEvents.sort((a, b) => {
      const ta = a.ts ? new Date(a.ts).getTime() : 0;
      const tb = b.ts ? new Date(b.ts).getTime() : 0;
      return ta - tb;
    });

    const typeConfig = {
      'sent':                { dot: 'sent',      label: 'Sent', icon: '&#8679;' },
      'accepted':            { dot: 'sent',      label: 'Accepted by Provider', icon: '&#10003;' },
      'delivered':           { dot: 'delivered', label: 'Delivered', icon: '&#9745;' },
      'failed':              { dot: 'failed',    label: 'Failed', icon: '&#10005;' },
      'bounced':             { dot: 'bounced',   label: 'Bounced', icon: '&#8635;' },
      'email_opened':        { dot: 'opened',    label: 'Email Opened', icon: '&#128065;' },
      'email_clicked':       { dot: 'opened',    label: 'Email Link Clicked', icon: '&#128279;' },
      'document_viewed':     { dot: 'doc',       label: 'Document Viewer Session', icon: '&#128206;' },
      'document_downloaded': { dot: 'download',  label: 'Document Downloaded', icon: '&#8615;' },
      'DOCUMENT_ACCESS':     { dot: 'doc',       label: 'Document Opened', icon: '&#128206;' },
      'DOCUMENT_DOWNLOAD':   { dot: 'download',  label: 'Document Downloaded', icon: '&#8615;' },
    };

    let timelineHtml = '';
    if (timelineEvents.length) {
      timelineHtml = `<div class="tracking-timeline">` + timelineEvents.map(ev => {
        const cfg = typeConfig[ev.type] || { dot: 'pending', label: ev.type || 'Event', icon: '&#9679;' };
        const ts = formatLocalDateTime(ev.ts);
        let detailStr = '';
        if (ev.detail) {
          try {
            const det = JSON.parse(ev.detail);
            detailStr = det.error || det.reason || det.note || '';
          } catch { detailStr = String(ev.detail); }
        }
        const isPixel = ev.source === 'pixel';
        return `<div class="tracking-timeline-item">
          <div class="tracking-timeline-dot ${cfg.dot}"></div>
          <div style="flex:1;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span style="font-size:12.5px;font-weight:700;color:var(--navy-darkest);">${cfg.icon} ${cfg.label}</span>
              <span style="font-size:11.5px;color:var(--text-secondary);">${ts.dateStr}, ${ts.timeStr}</span>
            </div>
            ${isPixel ? '<div class="eit-pixel-warning">Tracking pixel loaded by recipient client — exact opening recorded</div>' : ''}
            ${detailStr ? `<div style="font-size:11.5px;color:var(--text-secondary);margin-top:2px;">${escapeHtml(detailStr)}</div>` : ''}
            ${ev.providerId ? `<div style="font-size:10.5px;font-family:var(--font-mono);color:#94A3B8;margin-top:1px;">Provider ID: ${escapeHtml(ev.providerId)}</div>` : ''}
          </div>
        </div>`;
      }).join('') + '</div>';
    } else {
      timelineHtml = '<div style="color:var(--text-secondary);font-size:12.5px;padding:10px 0;">No events recorded yet for this recipient.</div>';
    }

    const timelineSectionHtml = `
      <div class="eit-section-heading">&#128337; Complete Event Timeline</div>
      ${timelineHtml}`;

    bodyEl.innerHTML = summaryHtml + trackingPanelHtml + docSectionHtml + timelineSectionHtml;

  } catch (err) {
    if (bodyEl) bodyEl.innerHTML = `<div style="color:var(--danger-text);padding:20px;text-align:center;">
      <strong>Error loading history</strong><br><span style="font-size:12px;">${escapeHtml(err.message)}</span>
    </div>`;
  }
}

function closeRecipientModal() {
  activeRecipientHistoryId = null;
  const modal = document.getElementById('recipientHistoryModal');
  if (modal) modal.classList.remove('open');
}

// Modal backdrop close
document.addEventListener('DOMContentLoaded', () => {
  const modal = document.getElementById('recipientHistoryModal');
  if (modal) {
    modal.addEventListener('click', e => {
      if (e.target === modal) closeRecipientModal();
    });
  }
});

// Keep resumeJob() intact — used by PDF Splitter tab resume workflow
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

// ==========================================================================
// Bulk Personalized Messaging (Email & WhatsApp) Controller
// ==========================================================================

const msgState = {
  fileId: null,
  filename: null,
  columns: [],
  validationSummary: null,
  sampleRecipients: [],
  allRecipients: [],
  selectedRowIndices: new Set(),
  selectedChannel: 'email', // 'email' or 'whatsapp'
  activePreviewIndex: 0,
  activeJobId: null,
  pollingTimer: null,
  savedTemplates: [],
  modalJobId: null,
  modalPage: 1,
  modalTotal: 0,
  modalRecipients: [],
  providersStatus: null
};

function isCurrentProviderConfigured() {
  if (!msgState.providersStatus) return true;
  if (msgState.selectedChannel === 'email') {
    return !!msgState.providersStatus.email?.configured;
  }
  return !!msgState.providersStatus.whatsapp?.configured;
}

function getEligibleRecipientsList() {
  if (!msgState.allRecipients || !msgState.allRecipients.length) return [];
  const channel = msgState.selectedChannel;
  return msgState.allRecipients.filter(r => (channel === 'email' ? r.is_valid_email : r.is_valid_phone));
}

function getSelectedRecipientsList() {
  if (!msgState.allRecipients || !msgState.allRecipients.length) return [];
  const channel = msgState.selectedChannel;
  return msgState.allRecipients.filter(r => {
    const isEligible = channel === 'email' ? r.is_valid_email : r.is_valid_phone;
    return isEligible && msgState.selectedRowIndices.has(r.row_index);
  });
}

async function updateProviderStatusDisplay() {
  const pill = document.getElementById('providerStatusPill');
  if (!pill) return;

  try {
    const res = await fetch('/api/messaging/providers/status');
    if (!res.ok) throw new Error('Status check failed');
    const status = await res.json();
    msgState.providersStatus = status;

    const channel = msgState.selectedChannel;
    if (channel === 'email') {
      const emailConfig = status.email || {};
      if (emailConfig.configured) {
        pill.className = 'badge badge-confident';
        pill.textContent = `Brevo Active (${emailConfig.sender_email || 'Configured'})`;
        pill.title = `Sender: ${emailConfig.sender_name || ''} <${emailConfig.sender_email || ''}>`;
      } else {
        pill.className = 'badge badge-danger';
        pill.textContent = 'Brevo Not Configured';
        pill.title = 'Add BREVO_API_KEY and verified BREVO_SENDER_EMAIL to .env';
      }
    } else {
      const waConfig = status.whatsapp || {};
      if (waConfig.configured) {
        pill.className = 'badge badge-confident';
        pill.textContent = `Twilio Active (${waConfig.whatsapp_from || 'Configured'})`;
      } else {
        pill.className = 'badge badge-warning';
        pill.textContent = 'Twilio WhatsApp Not Configured';
        pill.title = 'Add TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_WHATSAPP_FROM to .env';
      }
    }
  } catch (err) {
    pill.className = 'badge badge-warning';
    pill.textContent = 'Provider Status Unknown';
  }

  updatePreflightSummary();
}

function initMessagingDropzone() {
  const dropzone = document.getElementById('msgDropzone');
  const fileInput = document.getElementById('msgSpreadsheetInput');
  if (!dropzone || !fileInput) return;

  ['dragenter', 'dragover'].forEach(name => {
    dropzone.addEventListener(name, (e) => {
      e.preventDefault();
      dropzone.classList.add('drag-active');
    });
  });

  ['dragleave', 'drop'].forEach(name => {
    dropzone.addEventListener(name, (e) => {
      e.preventDefault();
      dropzone.classList.remove('drag-active');
    });
  });

  dropzone.addEventListener('drop', (e) => {
    const files = e.dataTransfer.files;
    if (files.length) handleMessagingFileUpload(files[0]);
  });

  fileInput.addEventListener('change', (e) => {
    if (fileInput.files.length) handleMessagingFileUpload(fileInput.files[0]);
  });

  // Enable/disable dispatch button on checkbox change
  const chk = document.getElementById('chkConfirmDispatch');
  if (chk) {
    chk.addEventListener('change', () => {
      updatePreflightSummary();
    });
  }
}

async function loadMessagingData() {
  loadSavedTemplates();
  loadMessagingJobsHistory();
  updateProviderStatusDisplay();
}

async function loadSampleSpreadsheet() {
  try {
    showToast('Loading demo_samples/sample_clients_for_messaging.xlsx...', 'info');
    const res = await fetch('/demo_samples/sample_clients_for_messaging.xlsx');
    if (!res.ok) throw new Error('Sample spreadsheet could not be found.');
    const blob = await res.blob();
    const file = new File([blob], 'sample_clients_for_messaging.xlsx', { 
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' 
    });
    handleMessagingFileUpload(file);
  } catch (err) {
    showToast(`Error loading sample file: ${err.message}`, 'error');
  }
}

async function handleMessagingFileUpload(file) {
  if (!file) return;
  const suffix = file.name.substring(file.name.lastIndexOf('.')).toLowerCase();
  if (!['.xlsx', '.xls', '.csv'].includes(suffix)) {
    showToast('Unsupported file type. Please upload an Excel (.xlsx) or CSV (.csv) spreadsheet.', 'error');
    return;
  }

  showToast(`Uploading and analyzing ${file.name}...`, 'info');
  const badge = document.getElementById('msgFileStatusBadge');
  if (badge) {
    badge.className = 'badge badge-warning';
    badge.textContent = 'Uploading...';
  }

  const formData = new FormData();
  formData.append('file', file);

  try {
    const res = await fetch('/api/messaging/upload', {
      method: 'POST',
      body: formData
    });

    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Upload failed');
    }

    const data = await res.json();
    msgState.fileId = data.file_id;
    msgState.filename = data.filename;
    msgState.columns = data.columns;
    msgState.caseRefCol = (data.suggested_mapping && data.suggested_mapping.case_ref_col) ? data.suggested_mapping.case_ref_col : null;

    // Update UI elements
    if (badge) {
      badge.className = 'badge badge-confident';
      badge.textContent = `${data.total_rows} rows detected`;
    }

    document.getElementById('msgUploadedFilename').textContent = data.filename;
    document.getElementById('msgUploadedStats').textContent = `${data.total_rows} data rows &bull; ${data.columns.length} columns &bull; ${formatBytes(data.file_size)}`;

    // Populate column mapping selectors
    populateMappingSelect('mapNameCol', data.columns, data.suggested_mapping.name_col);
    populateMappingSelect('mapSalutationCol', data.columns, data.suggested_mapping.salutation_col, true);
    populateMappingSelect('mapEmailCol', data.columns, data.suggested_mapping.email_col, true);
    populateMappingSelect('mapPhoneCol', data.columns, data.suggested_mapping.phone_col, true);

    document.getElementById('msgMappingContainer').style.display = 'block';
    showToast('Spreadsheet uploaded! Review and verify column mappings below.', 'success');

    // Automatically trigger initial validation
    validateCurrentSpreadsheet();

  } catch (err) {
    console.error('Spreadsheet upload failed', err);
    showToast(`Error: ${err.message}`, 'error');
    if (badge) {
      badge.className = 'badge badge-danger';
      badge.textContent = 'Upload Error';
    }
  }
}

function populateMappingSelect(elementId, columns, selectedValue, allowEmpty = false) {
  const select = document.getElementById(elementId);
  if (!select) return;
  select.innerHTML = '';

  if (allowEmpty) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '-- Not Applicable / None --';
    select.appendChild(opt);
  }

  columns.forEach(col => {
    const opt = document.createElement('option');
    opt.value = col;
    opt.textContent = col;
    if (col === selectedValue) opt.selected = true;
    select.appendChild(opt);
  });
}

async function validateCurrentSpreadsheet() {
  if (!msgState.fileId) {
    showToast('Please upload a spreadsheet first.', 'warning');
    return;
  }

  const nameCol = document.getElementById('mapNameCol').value;
  if (!nameCol) {
    showToast('Please select a Client Name column.', 'error');
    return;
  }

  const salutationCol = document.getElementById('mapSalutationCol').value || null;
  const emailCol = document.getElementById('mapEmailCol').value || null;
  const phoneCol = document.getElementById('mapPhoneCol').value || null;
  const fallbackSal = document.getElementById('fallbackSalutation').value || '';
  const fallbackName = document.getElementById('fallbackName').value || 'Valued Client';

  const btn = document.getElementById('btnValidateSpreadsheet');
  if (btn) btn.disabled = true;

  try {
    const res = await fetch('/api/messaging/validate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        file_id: msgState.fileId,
        mapping: {
          name_col: nameCol,
          salutation_col: salutationCol,
          email_col: emailCol,
          phone_col: phoneCol,
          case_ref_col: msgState.caseRefCol || null
        },
        default_salutation: fallbackSal,
        default_name: fallbackName
      })
    });

    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Validation failed');
    }

    const data = await res.json();
    msgState.validationSummary = data;
    msgState.allRecipients = data.all_records || data.sample_records || [];
    msgState.sampleRecipients = data.sample_records || [];
    msgState.activePreviewIndex = 0;

    // Reset and initialise recipient selection safely
    msgState.selectedRowIndices.clear();
    const currentChannel = msgState.selectedChannel;
    msgState.allRecipients.forEach(r => {
      const isEligible = currentChannel === 'email' ? r.is_valid_email : r.is_valid_phone;
      if (isEligible) {
        msgState.selectedRowIndices.add(r.row_index);
      }
    });

    // Update metrics cards in Section 1
    document.getElementById('metricTotal').textContent = data.total_records.toLocaleString();
    document.getElementById('metricValidEmail').textContent = data.valid_email_count.toLocaleString();
    document.getElementById('metricValidPhone').textContent = data.valid_phone_count.toLocaleString();
    document.getElementById('metricDuplicates').textContent = (data.duplicate_email_count + data.duplicate_phone_count).toLocaleString();
    document.getElementById('metricSkipped').textContent = (data.total_records - (msgState.selectedChannel === 'email' ? data.valid_email_count : data.valid_phone_count)).toLocaleString();

    document.getElementById('msgValidationSummaryBox').style.display = 'block';

    renderRecipientSampleTable(data.sample_records);
    renderClientListSection();
    updatePreflightSummary();
    updateLivePreview();

    showToast(`Validation complete: ${data.total_records} rows analyzed.`, 'success');

  } catch (err) {
    console.error('Validation error', err);
    showToast(`Validation error: ${err.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderRecipientSampleTable(records) {
  const tbody = document.getElementById('msgValidationTableBody');
  if (!tbody) return;
  tbody.innerHTML = '';

  if (!records || !records.length) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; padding:16px;">No rows to display.</td></tr>';
    return;
  }

  records.forEach(r => {
    const tr = document.createElement('tr');
    tr.className = `row-sample-filter ${r.is_valid_email ? 'has-valid-email' : 'invalid-email'} ${r.is_valid_phone ? 'has-valid-phone' : 'invalid-phone'} ${(!r.is_valid_email && !r.is_valid_phone) ? 'is-skipped' : ''}`;

    const emailBadge = r.is_valid_email 
      ? '<span class="badge badge-confident">Valid</span>'
      : `<span class="badge badge-danger" title="${escapeHtml(r.email_skip_reason || 'Invalid')}">${escapeHtml(r.email_skip_reason || 'Invalid')}</span>`;

    const phoneBadge = r.is_valid_phone 
      ? '<span class="badge badge-confident">Valid (E.164)</span>'
      : `<span class="badge badge-danger" title="${escapeHtml(r.phone_skip_reason || 'Invalid')}">${escapeHtml(r.phone_skip_reason || 'Invalid')}</span>`;

    tr.innerHTML = `
      <td><strong>${r.row_index}</strong></td>
      <td>${escapeHtml(r.salutation || '—')}</td>
      <td><strong>${escapeHtml(r.name || '—')}</strong></td>
      <td><code>${escapeHtml(r.email || '—')}</code></td>
      <td><code>${escapeHtml(r.phone || '—')}</code></td>
      <td>${emailBadge}</td>
      <td>${phoneBadge}</td>
    `;
    tbody.appendChild(tr);
  });
}

function filterRecipientSample() {
  const filter = document.getElementById('recipientFilterSelect').value;
  const rows = document.querySelectorAll('#msgValidationTableBody tr');

  rows.forEach(tr => {
    if (filter === 'all') {
      tr.style.display = '';
    } else if (filter === 'valid_email') {
      tr.style.display = tr.classList.contains('has-valid-email') ? '' : 'none';
    } else if (filter === 'valid_phone') {
      tr.style.display = tr.classList.contains('has-valid-phone') ? '' : 'none';
    } else if (filter === 'skipped') {
      tr.style.display = tr.classList.contains('is-skipped') || tr.classList.contains('invalid-email') || tr.classList.contains('invalid-phone') ? '' : 'none';
    }
  });
}

// --- Section 3: Client List and Recipient Selection ---

function renderClientListSection() {
  const tbody = document.getElementById('msgClientListTableBody');
  if (!tbody) return;

  const records = msgState.allRecipients || [];
  if (!records.length) {
    tbody.innerHTML = '<tr><td colspan="6" style="text-align: center; padding: 24px; color: var(--text-muted);">Upload and validate a spreadsheet in Section 1 to view and select clients.</td></tr>';
    updateClientSelectionMetrics();
    return;
  }

  tbody.innerHTML = '';
  const channel = msgState.selectedChannel;

  records.forEach(r => {
    const tr = document.createElement('tr');
    tr.className = 'client-list-row';
    tr.dataset.rowIndex = r.row_index;

    const isEligible = channel === 'email' ? r.is_valid_email : r.is_valid_phone;
    const isSelected = isEligible && msgState.selectedRowIndices.has(r.row_index);
    const skipReason = channel === 'email' ? r.email_skip_reason : r.phone_skip_reason;

    let statusBadge = '';
    if (isEligible) {
      if (channel === 'email' && r.is_duplicate_email) {
        const dupLabel = skipReason || 'Duplicate email';
        statusBadge = `<span class="badge badge-warning" title="${escapeHtml(dupLabel)}">${escapeHtml(dupLabel)}</span>`;
      } else {
        statusBadge = '<span class="badge badge-confident">Eligible</span>';
      }
    } else {
      statusBadge = `<span class="badge badge-danger" title="${escapeHtml(skipReason || 'Ineligible for channel')}">${escapeHtml(skipReason || 'Ineligible')}</span>`;
    }

    tr.innerHTML = `
      <td style="text-align: center;">
        <input type="checkbox" 
               class="chk-client-row" 
               data-row-index="${r.row_index}" 
               ${isSelected ? 'checked' : ''} 
               ${!isEligible ? 'disabled' : ''} 
               style="cursor: ${isEligible ? 'pointer' : 'not-allowed'}; transform: scale(1.15);"
               onchange="onClientCheckboxChange(${r.row_index}, this.checked)">
      </td>
      <td><strong>${r.row_index}</strong></td>
      <td><strong>${escapeHtml(r.name || '—')}</strong></td>
      <td><code>${escapeHtml(r.email || '—')}</code></td>
      <td><code>${escapeHtml(r.phone || '—')}</code></td>
      <td>${statusBadge}</td>
    `;
    tbody.appendChild(tr);
  });

  updateClientSelectionMetrics();
}

function onClientCheckboxChange(rowIndex, checked) {
  if (checked) {
    msgState.selectedRowIndices.add(rowIndex);
  } else {
    msgState.selectedRowIndices.delete(rowIndex);
  }
  updateClientSelectionMetrics();
  updatePreflightSummary();
  updateLivePreview();
}

function toggleSelectAllClients(checked) {
  const channel = msgState.selectedChannel;
  const records = msgState.allRecipients || [];

  if (checked) {
    records.forEach(r => {
      const isEligible = channel === 'email' ? r.is_valid_email : r.is_valid_phone;
      if (isEligible) {
        msgState.selectedRowIndices.add(r.row_index);
      }
    });
  } else {
    msgState.selectedRowIndices.clear();
  }

  const checkboxes = document.querySelectorAll('.chk-client-row');
  checkboxes.forEach(cb => {
    if (!cb.disabled) {
      cb.checked = checked;
    }
  });

  updateClientSelectionMetrics();
  updatePreflightSummary();
  updateLivePreview();
}

function updateClientSelectionMetrics() {
  const channel = msgState.selectedChannel;
  const records = msgState.allRecipients || [];
  const total = records.length;

  let eligibleCount = 0;
  records.forEach(r => {
    const isEligible = channel === 'email' ? r.is_valid_email : r.is_valid_phone;
    if (isEligible) eligibleCount++;
  });

  const selectedList = getSelectedRecipientsList();
  const selectedCount = selectedList.length;
  const ineligibleCount = total - eligibleCount;

  // Update Section 3 metric cards
  const elTotal = document.getElementById('clientSummaryTotal');
  const elEligible = document.getElementById('clientSummaryEligible');
  const elSelected = document.getElementById('clientSummarySelected');
  const elIneligible = document.getElementById('clientSummaryIneligible');
  const elEligibleLabel = document.getElementById('labelEligibleChannel');
  const elSelectAllCount = document.getElementById('selectAllEligibleCount');

  if (elTotal) elTotal.textContent = total.toLocaleString();
  if (elEligible) elEligible.textContent = eligibleCount.toLocaleString();
  if (elSelected) elSelected.textContent = selectedCount.toLocaleString();
  if (elIneligible) elIneligible.textContent = ineligibleCount.toLocaleString();
  if (elEligibleLabel) elEligibleLabel.textContent = channel === 'email' ? 'Eligible (Email)' : 'Eligible (WhatsApp)';
  if (elSelectAllCount) elSelectAllCount.textContent = eligibleCount.toLocaleString();

  // Update Select All Checkbox state (checked, indeterminate, unchecked)
  const chkAll = document.getElementById('chkSelectAllClients');
  if (chkAll) {
    if (eligibleCount === 0) {
      chkAll.checked = false;
      chkAll.indeterminate = false;
      chkAll.disabled = true;
    } else {
      chkAll.disabled = false;
      if (selectedCount === eligibleCount) {
        chkAll.checked = true;
        chkAll.indeterminate = false;
      } else if (selectedCount > 0) {
        chkAll.checked = false;
        chkAll.indeterminate = true;
      } else {
        chkAll.checked = false;
        chkAll.indeterminate = false;
      }
    }
  }

  // Pre-flight metrics sync in Section 4
  const preflightEligible = document.getElementById('preflightEligibleCount');
  const preflightSelected = document.getElementById('preflightSelectedCount');
  if (preflightEligible) preflightEligible.textContent = eligibleCount.toLocaleString();
  if (preflightSelected) preflightSelected.textContent = selectedCount.toLocaleString();
}

function filterClientListRows() {
  const query = (document.getElementById('clientListSearchInput')?.value || '').toLowerCase().trim();
  const rows = document.querySelectorAll('#msgClientListTableBody tr.client-list-row');
  let visibleCount = 0;

  rows.forEach(tr => {
    const text = tr.innerText.toLowerCase();
    if (!query || text.includes(query)) {
      tr.style.display = '';
      visibleCount++;
    } else {
      tr.style.display = 'none';
    }
  });

  const countText = document.getElementById('clientFilterCountText');
  if (countText) {
    countText.textContent = query ? `Showing ${visibleCount} matching records` : 'Showing all records';
  }
}

// --- Channel Selection ---
function selectMessagingChannel(channel) {
  msgState.selectedChannel = channel;

  document.getElementById('btnChannelEmail').classList.toggle('active', channel === 'email');
  document.getElementById('btnChannelWhatsApp').classList.toggle('active', channel === 'whatsapp');

  const waControls = document.getElementById('whatsappTemplateControls');
  if (waControls) {
    waControls.style.display = channel === 'whatsapp' ? 'block' : 'none';
  }

  document.getElementById('emailSubjectContainer').style.display = channel === 'email' ? 'flex' : 'none';
  document.getElementById('emailPreviewBox').style.display = channel === 'email' ? 'block' : 'none';
  document.getElementById('whatsappPreviewBox').style.display = channel === 'whatsapp' ? 'block' : 'none';

  document.getElementById('msgBodyLabel').textContent = channel === 'email' ? 'Message Body' : 'WhatsApp Message Body';
  document.getElementById('summarySelectedChannel').textContent = channel === 'email' ? 'Brevo Transactional Email' : 'Twilio WhatsApp Messaging';

  const btnDispatch = document.getElementById('btnDispatchCampaign');
  if (btnDispatch) {
    btnDispatch.innerHTML = `
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <line x1="22" y1="2" x2="11" y2="13"></line>
        <polygon points="22 2 15 22 11 13 2 9 22 2"></polygon>
      </svg>
      <span>Dispatch Bulk ${channel === 'email' ? 'Email (Brevo)' : 'WhatsApp (Twilio)'}</span>
    `;
  }

  renderClientListSection();

  if (channel === 'whatsapp') {
    loadSavedTemplates();
  }
  updatePreflightSummary();
  updateLivePreview();
  updateProviderStatusDisplay();
}

function updatePreflightSummary() {
  const summaryEl = document.getElementById('preflightSummaryText');
  const preflightChannel = document.getElementById('preflightChannelName');
  const preflightEligible = document.getElementById('preflightEligibleCount');
  const preflightSelected = document.getElementById('preflightSelectedCount');
  const btn = document.getElementById('btnDispatchCampaign');
  const chk = document.getElementById('chkConfirmDispatch');

  const channel = msgState.selectedChannel;
  const channelLabel = channel === 'email' ? 'Brevo Transactional Email' : 'Twilio WhatsApp Messaging';
  if (preflightChannel) preflightChannel.textContent = channelLabel;

  const isConfigured = isCurrentProviderConfigured();
  const eligibleList = getEligibleRecipientsList();
  const selectedList = getSelectedRecipientsList();
  const eligibleCount = eligibleList.length;
  const selectedCount = selectedList.length;

  if (preflightEligible) preflightEligible.textContent = eligibleCount.toLocaleString();
  if (preflightSelected) preflightSelected.textContent = selectedCount.toLocaleString();

  if (!msgState.validationSummary) {
    if (summaryEl) {
      if (!isConfigured) {
        summaryEl.innerHTML = `<span style="color:var(--danger-text); font-weight:600;">⚠ ${channel === 'email' ? 'Brevo API key' : 'Twilio Account credentials'} not configured in .env. Dispatch is disabled.</span>`;
      } else {
        summaryEl.textContent = 'Upload and validate a spreadsheet above to enable dispatch.';
      }
    }
    if (btn) btn.disabled = true;
    return;
  }

  let providerNotice = '';
  if (!isConfigured) {
    providerNotice = `
      <div style="margin-top:6px; padding:6px 10px; background:#FEE2E2; border-radius:4px; color:#991B1B; font-weight:600; font-size:12px;">
        ⚠ ${channel === 'email' 
          ? 'Brevo Email is not configured. Please add BREVO_API_KEY and verified BREVO_SENDER_EMAIL to .env to enable sending.' 
          : 'Twilio WhatsApp is not configured. Please add TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_WHATSAPP_FROM to .env to enable sending.'}
      </div>
    `;
  }

  let selectionNotice = '';
  if (selectedCount === 0) {
    selectionNotice = `
      <div style="margin-top:6px; padding:6px 10px; background:#FEF3C7; border-radius:4px; color:#92400E; font-weight:600; font-size:12px;">
        ⚠ No recipients selected. Please select at least one eligible recipient in Section 3 to enable dispatch.
      </div>
    `;
  }

  const skippedCount = msgState.allRecipients.length - eligibleCount;
  if (summaryEl) {
    summaryEl.innerHTML = `
      Ready to send to <strong>${selectedCount.toLocaleString()}</strong> selected recipients 
      (out of <strong>${eligibleCount.toLocaleString()}</strong> eligible) 
      via <strong>${channelLabel}</strong> 
      (<em>${skippedCount.toLocaleString()} ineligible skipped</em>).
      ${providerNotice}
      ${selectionNotice}
    `;
  }

  const subjectVal = (document.getElementById('msgTemplateSubject')?.value || '').trim();
  const bodyVal = (document.getElementById('msgTemplateBody')?.value || '').trim();
  const isEmailValid = channel !== 'email' || subjectVal.length > 0;
  const isBodyValid = bodyVal.length > 0;

  if (btn && chk) {
    btn.disabled = !(
      chk.checked && 
      selectedCount > 0 && 
      isConfigured && 
      isEmailValid && 
      isBodyValid
    );
  }

  if (channel === 'email' && selectedCount > 0) {
    runPreflightDocumentCheck();
  } else {
    const box = document.getElementById('preflightDocStatusBox');
    if (box) box.style.display = 'none';
  }
}


// --- Template Management ---
async function loadSavedTemplates() {
  const select = document.getElementById('msgSavedTemplatesSelect');
  if (!select) return;

  try {
    const res = await fetch(`/api/messaging/templates?channel=${msgState.selectedChannel}`);
    const templates = await res.json();
    msgState.savedTemplates = templates;

    select.innerHTML = '<option value="">-- Load a Saved Template --</option>';
    templates.forEach(t => {
      const opt = document.createElement('option');
      opt.value = t.id;
      opt.textContent = `${t.name}${t.is_default ? ' (Default)' : ''}`;
      select.appendChild(opt);
    });
  } catch (err) {
    console.error('Failed to load templates', err);
  }
}

function loadSelectedTemplate() {
  const select = document.getElementById('msgSavedTemplatesSelect');
  const tmplId = select.value;
  if (!tmplId) return;

  const tmpl = msgState.savedTemplates.find(t => t.id === tmplId);
  if (!tmpl) return;

  if (tmpl.subject) {
    const subjInput = document.getElementById('msgTemplateSubject');
    if (subjInput) subjInput.value = tmpl.subject;
  }
  const bodyText = document.getElementById('msgTemplateBody');
  if (bodyText) bodyText.value = tmpl.body;

  updateLivePreview();
  showToast(`Loaded template: "${tmpl.name}"`, 'info');
}

async function saveCurrentTemplate() {
  const name = prompt('Enter a name for this reusable legal template:');
  if (!name || !name.trim()) return;

  const subject = msgState.selectedChannel === 'email' ? document.getElementById('msgTemplateSubject').value : null;
  const body = document.getElementById('msgTemplateBody').value;

  try {
    const res = await fetch('/api/messaging/templates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: name.trim(),
        channel: msgState.selectedChannel,
        subject: subject,
        body: body,
        fallback_salutation: document.getElementById('fallbackSalutation').value || '',
        fallback_name: document.getElementById('fallbackName').value || 'Valued Client'
      })
    });

    if (!res.ok) throw new Error('Failed to save template');
    const created = await res.json();
    showToast(`Template "${created.name}" saved successfully!`, 'success');
    loadSavedTemplates();
  } catch (err) {
    showToast(`Error saving template: ${err.message}`, 'error');
  }
}

function insertPlaceholder(placeholder) {
  const textarea = document.getElementById('msgTemplateBody');
  if (!textarea) return;

  const start = textarea.selectionStart;
  const end = textarea.selectionEnd;
  const text = textarea.value;

  textarea.value = text.substring(0, start) + placeholder + text.substring(end);
  textarea.selectionStart = textarea.selectionEnd = start + placeholder.length;
  textarea.focus();
  updateLivePreview();
}

// --- Live Personalization Preview & Navigator ---
let previewDebounceTimer = null;
function updateLivePreview() {
  clearTimeout(previewDebounceTimer);
  previewDebounceTimer = setTimeout(executePreviewCall, 120);
}

async function executePreviewCall() {
  const selectedList = getSelectedRecipientsList();
  const eligibleList = getEligibleRecipientsList();
  const previewCandidates = selectedList.length > 0 
    ? selectedList 
    : (eligibleList.length > 0 ? eligibleList : msgState.sampleRecipients);

  const totalCandidates = previewCandidates.length || 1;
  const currentIdx = Math.min(msgState.activePreviewIndex, totalCandidates - 1);
  const currentRec = previewCandidates[currentIdx] || { 
    name: 'Ganesh Kumar', 
    salutation: 'Mr.', 
    email: 'ganesh@example.com', 
    phone: '+919876543210' 
  };

  const counterEl = document.getElementById('previewRecipientCounter');
  if (counterEl) {
    if (selectedList.length > 0) {
      counterEl.textContent = `Selected Recipient ${currentIdx + 1} of ${totalCandidates}`;
    } else {
      counterEl.textContent = `Recipient ${currentIdx + 1} of ${totalCandidates}`;
    }
  }

  const clientNameEl = document.getElementById('previewActiveClientName');
  if (clientNameEl) {
    clientNameEl.textContent = currentRec.name || 'Sample Client';
  }

  const subject = msgState.selectedChannel === 'email' ? document.getElementById('msgTemplateSubject').value : null;
  const body = document.getElementById('msgTemplateBody').value;
  const fallbackSal = document.getElementById('fallbackSalutation')?.value || '';
  const fallbackName = document.getElementById('fallbackName')?.value || 'Valued Client';

  try {
    const res = await fetch('/api/messaging/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        channel: msgState.selectedChannel,
        subject: subject,
        body: body,
        fallback_salutation: fallbackSal,
        fallback_name: fallbackName,
        sample_recipients: [currentRec]
      })
    });

    if (!res.ok) return;
    const data = await res.json();
    if (!data.previews || !data.previews.length) return;

    const p = data.previews[0];

    if (msgState.selectedChannel === 'email') {
      document.getElementById('previewDestTag').textContent = `to: ${p.destination || 'no-email@detected'}`;
      document.getElementById('previewSubjectLine').textContent = `Subject: ${p.personalized_subject || 'Update Regarding Your Matter'}`;
      document.getElementById('previewBodyText').textContent = p.personalized_body;

      const docNotice = document.getElementById('previewDocAttachmentNotice');
      if (docNotice) {
        if (p.document_filename) {
          docNotice.style.display = 'block';
          const fnEl = document.getElementById('previewDocFilename');
          const dtEl = document.getElementById('previewDocDetails');
          if (fnEl) fnEl.textContent = `Case PDF Attached: ${p.document_filename}`;
          if (dtEl) {
            const tsStr = p.document_timestamp ? formatISTDateTime(p.document_timestamp) : 'Recent';
            dtEl.textContent = `Separated / Uploaded: ${tsStr} • Secure expiring download link included in email`;
          }
        } else {
          docNotice.style.display = 'none';
        }
      }
    } else {
      document.getElementById('previewWhatsAppDest').textContent = `TO: ${p.destination || 'no-phone@detected'}`;
      document.getElementById('previewWhatsAppBody').textContent = p.personalized_body;
      const now = new Date();
      document.getElementById('previewWhatsAppTime').textContent = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    }
  } catch (err) {
    console.error('Preview rendering error', err);
  }
}

function navigatePreview(direction) {
  const selectedList = getSelectedRecipientsList();
  const eligibleList = getEligibleRecipientsList();
  const previewCandidates = selectedList.length > 0 
    ? selectedList 
    : (eligibleList.length > 0 ? eligibleList : msgState.sampleRecipients);

  if (!previewCandidates.length) return;
  const total = previewCandidates.length;
  msgState.activePreviewIndex = (msgState.activePreviewIndex + direction + total) % total;
  updateLivePreview();
}

// --- Bulk Campaign Dispatch ---
async function dispatchBulkCampaign() {
  if (!msgState.fileId) {
    showToast('Please upload a spreadsheet first.', 'error');
    return;
  }

  const selectedIndices = Array.from(msgState.selectedRowIndices);
  if (!selectedIndices.length) {
    showToast('Please select at least one recipient in Section 3 before dispatching.', 'error');
    return;
  }

  const chk = document.getElementById('chkConfirmDispatch');
  if (!chk || !chk.checked) {
    showToast('Please review and check the confirmation checkbox before dispatching.', 'warning');
    return;
  }

  const titleInput = document.getElementById('campaignTitleInput');
  const title = (titleInput && titleInput.value.trim()) 
    ? titleInput.value.trim() 
    : `${msgState.selectedChannel.toUpperCase()} Legal Notification — ${new Date().toLocaleDateString()}`;

  const nameCol = document.getElementById('mapNameCol').value;
  const salutationCol = document.getElementById('mapSalutationCol').value || null;
  const emailCol = document.getElementById('mapEmailCol').value || null;
  const phoneCol = document.getElementById('mapPhoneCol').value || null;
  const fallbackSal = document.getElementById('fallbackSalutation')?.value || '';
  const fallbackName = document.getElementById('fallbackName')?.value || 'Valued Client';
  const subject = msgState.selectedChannel === 'email' ? document.getElementById('msgTemplateSubject').value : null;
  const body = document.getElementById('msgTemplateBody').value;

  const btn = document.getElementById('btnDispatchCampaign');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span>Dispatching Campaign...</span>';
  }

  // Cryptographic UUID idempotency key to prevent accidental duplicate submission
  const idempotencyKey = 'idemp_' + Math.random().toString(36).substring(2) + Date.now();

  try {
    const res = await fetch('/api/messaging/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        title: title,
        channel: msgState.selectedChannel,
        file_id: msgState.fileId,
        mapping: {
          name_col: nameCol,
          salutation_col: salutationCol,
          email_col: emailCol,
          phone_col: phoneCol,
          case_ref_col: msgState.caseRefCol || null
        },
        subject: subject,
        body: body,
        fallback_salutation: fallbackSal,
        fallback_name: fallbackName,
        selected_row_indices: selectedIndices,
        idempotency_key: idempotencyKey,
        require_case_pdf: msgState.selectedChannel === 'email'
      })
    });

    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || 'Dispatch failed');
    }

    const job = await res.json();
    msgState.activeJobId = job.id;
    showToast(`Campaign "${job.title}" successfully queued with ${job.total_recipients} selected recipients! Monitoring progress...`, 'success');

    // Uncheck confirmation and reset button
    chk.checked = false;
    startMessagingJobPolling(job.id);
    loadMessagingJobsHistory();

  } catch (err) {
    console.error('Dispatch error', err);
    showToast(`Dispatch failed: ${err.message}`, 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      selectMessagingChannel(msgState.selectedChannel); // reset button text
    }
  }
}

// --- Active Job Monitoring & Polling ---
function startMessagingJobPolling(jobId) {
  clearInterval(msgState.pollingTimer);
  msgState.activeJobId = jobId;

  const progressBox = document.getElementById('activeJobProgressBox');
  if (progressBox) progressBox.style.display = 'block';

  pollJobStatus();
  msgState.pollingTimer = setInterval(pollJobStatus, 1500);

  async function pollJobStatus() {
    try {
      const res = await fetch(`/api/messaging/jobs/${msgState.activeJobId}`);
      if (!res.ok) return;

      const job = await res.json();
      document.getElementById('activeJobTitle').textContent = job.title;

      const total = job.total_recipients || 1;
      const processed = job.processed_count || 0;
      const pct = Math.min(100, Math.round((processed / total) * 100));

      document.getElementById('activeJobProgressBar').style.width = `${pct}%`;
      document.getElementById('activeJobPercent').textContent = `${pct}% (${job.status})`;
      document.getElementById('activeJobAccepted').textContent = (job.accepted_count || 0).toLocaleString();
      document.getElementById('activeJobFailed').textContent = (job.failed_count || 0).toLocaleString();
      document.getElementById('activeJobSkipped').textContent = (job.skipped_count || 0).toLocaleString();
      document.getElementById('activeJobTotal').textContent = total.toLocaleString();

      if (['completed', 'partially_failed', 'failed', 'cancelled'].includes(job.status)) {
        clearInterval(msgState.pollingTimer);
        msgState.pollingTimer = null;
        showToast(`Campaign finished with status: ${job.status.toUpperCase()}`, job.status === 'completed' ? 'success' : 'warning');
        loadMessagingJobsHistory();
      }
    } catch (e) {
      console.error('Error polling messaging job', e);
    }
  }
}

async function cancelActiveCampaign() {
  if (!msgState.activeJobId) return;
  if (!confirm('Are you sure you want to cancel this campaign? Pending recipients will be skipped.')) return;

  try {
    const res = await fetch(`/api/messaging/jobs/${msgState.activeJobId}/cancel`, { method: 'POST' });
    const data = await res.json();
    showToast(data.message || 'Cancellation requested', 'info');
  } catch (err) {
    showToast(`Error cancelling job: ${err.message}`, 'error');
  }
}

// --- Campaign History & Recipients Drilldown ---
async function loadMessagingJobsHistory() {
  const tbody = document.getElementById('messagingJobsTableBody');
  if (!tbody) return;

  try {
    const res = await fetch('/api/messaging/jobs');
    const jobs = await res.json();

    if (!jobs || !jobs.length) {
      tbody.innerHTML = '<tr><td colspan="9" style="text-align:center; padding:24px; color:#94A3B8;">No messaging campaigns dispatched yet.</td></tr>';
      return;
    }

    tbody.innerHTML = '';
    jobs.forEach(j => {
      const tr = document.createElement('tr');
      const channelBadge = j.channel === 'email'
        ? '<span class="badge badge-info">Brevo Email</span>'
        : '<span class="badge badge-confident">Twilio WhatsApp</span>';

      let statusBadge = '<span class="badge badge-pending">Queued</span>';
      if (j.status === 'completed') statusBadge = '<span class="badge badge-confident">Completed</span>';
      else if (j.status === 'processing') statusBadge = '<span class="badge badge-warning">Processing</span>';
      else if (j.status === 'partially_failed') statusBadge = '<span class="badge badge-warning">Partial Fail</span>';
      else if (j.status === 'failed') statusBadge = '<span class="badge badge-danger">Failed</span>';
      else if (j.status === 'cancelled') statusBadge = '<span class="badge badge-secondary">Cancelled</span>';

      tr.innerHTML = `
        <td><strong>${escapeHtml(j.title)}</strong></td>
        <td>${channelBadge}</td>
        <td>${statusBadge}</td>
        <td><strong>${j.total_recipients}</strong></td>
        <td><span style="color:#065F46; font-weight:600;">${j.accepted_count}</span></td>
        <td><span style="color:#991B1B; font-weight:600;">${j.failed_count}</span></td>
        <td><span style="color:#64748B;">${j.skipped_count}</span></td>
        <td><small>${new Date(j.created_at).toLocaleString()}</small></td>
        <td>
          <button class="btn btn-secondary btn-sm" onclick="openRecipientsModal('${j.id}', '${escapeHtml(j.title)}')">
            Inspect Report
          </button>
        </td>
      `;
      tbody.appendChild(tr);
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="9" style="color:red;">Error loading campaigns: ${err.message}</td></tr>`;
  }
}

// --- Recipients Modal Drilldown ---
function openRecipientsModal(jobId, title) {
  msgState.modalJobId = jobId;
  msgState.modalPage = 1;

  document.getElementById('recipientsModalTitle').textContent = `Delivery Report: ${title || jobId}`;
  document.getElementById('recipientsModal').classList.add('active');

  loadJobRecipients(jobId, 1);
}

function closeRecipientsModal() {
  document.getElementById('recipientsModal').classList.remove('active');
}

async function loadJobRecipients(jobId, page = 1) {
  msgState.modalPage = page;
  const tbody = document.getElementById('recipientsModalTableBody');
  if (!tbody) return;

  tbody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:20px;">Loading recipients...</td></tr>';
  const filter = document.getElementById('recipientsModalFilter').value;
  const statusParam = filter ? `&status_filter=${filter}` : '';

  try {
    const res = await fetch(`/api/messaging/jobs/${jobId}/recipients?page=${page}&page_size=50${statusParam}`);
    const data = await res.json();
    msgState.modalTotal = data.total;
    msgState.modalRecipients = data.recipients;

    document.getElementById('recipientsPaginationInfo').textContent = 
      `Showing ${(page - 1) * 50 + 1}–${Math.min(page * 50, data.total)} of ${data.total} recipients`;

    document.getElementById('btnPrevRecipientsPage').disabled = page <= 1;
    document.getElementById('btnNextRecipientsPage').disabled = page * 50 >= data.total;

    if (!data.recipients.length) {
      tbody.innerHTML = '<tr><td colspan="6" style="text-align:center; padding:20px; color:#94A3B8;">No records match this filter.</td></tr>';
      return;
    }

    tbody.innerHTML = '';
    data.recipients.forEach(r => {
      const tr = document.createElement('tr');
      let stBadge = '<span class="badge badge-pending">Pending</span>';
      if (r.status === 'accepted') stBadge = '<span class="badge badge-confident">Accepted</span>';
      else if (r.status === 'delivered') stBadge = '<span class="badge badge-confident" style="background:#D1FAE5; color:#065F46;">Delivered</span>';
      else if (r.status === 'failed') stBadge = '<span class="badge badge-danger">Failed</span>';
      else if (r.status === 'skipped') stBadge = '<span class="badge badge-warning">Skipped</span>';

      const dest = r.normalized_email || r.normalized_phone || r.raw_email || r.raw_phone || '—';
      const name = `${r.normalized_salutation ? r.normalized_salutation + ' ' : ''}${r.normalized_name || r.raw_name || '—'}`;

      tr.innerHTML = `
        <td>${r.row_index}</td>
        <td><strong>${escapeHtml(name)}</strong></td>
        <td><code>${escapeHtml(dest)}</code></td>
        <td>${stBadge}</td>
        <td><small style="font-family:var(--font-mono); font-size:11px;">${r.provider_message_id ? escapeHtml(r.provider_message_id) : '—'}</small></td>
        <td><small style="color:${r.status === 'failed' ? '#991B1B' : '#64748B'};">${escapeHtml(r.error_message || r.skip_reason || '—')}</small></td>
      `;
      tbody.appendChild(tr);
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" style="color:red;">Error loading recipients: ${err.message}</td></tr>`;
  }
}

function changeRecipientsPage(direction) {
  loadJobRecipients(msgState.modalJobId, msgState.modalPage + direction);
}

function exportRecipientsCSV() {
  if (!msgState.modalRecipients || !msgState.modalRecipients.length) {
    showToast('No recipient data to export.', 'warning');
    return;
  }

  // Sanitize formula injection by prefixing with ' if cell begins with =, +, -, @
  function sanitizeCell(val) {
    if (val === null || val === undefined) return '""';
    let s = String(val).trim();
    if (['=', '+', '-', '@', '\t', '\r'].includes(s[0])) {
      s = "'" + s;
    }
    return `"${s.replace(/"/g, '""')}"`;
  }

  const headers = ['Row', 'Salutation', 'Client Name', 'Destination', 'Status', 'Provider Message ID', 'Error / Reason'];
  const rows = msgState.modalRecipients.map(r => [
    r.row_index,
    r.normalized_salutation || '',
    r.normalized_name || r.raw_name || '',
    r.normalized_email || r.normalized_phone || r.raw_email || r.raw_phone || '',
    r.status,
    r.provider_message_id || '',
    r.error_message || r.skip_reason || ''
  ]);

  const csvContent = [
    headers.map(sanitizeCell).join(','),
    ...rows.map(row => row.map(sanitizeCell).join(','))
  ].join('\r\n');

  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = `LexFlow_Delivery_Report_${msgState.modalJobId || 'export'}.csv`;
  link.click();
  showToast('Delivery report CSV exported successfully!', 'success');
}

function refreshMessagingData() {
  loadSavedTemplates();
  loadMessagingJobsHistory();
  showToast('Messaging history refreshed.', 'info');
}

// ============================================================================
// FEATURE 1 & 2: IST Date Formatter, Document Preflight & Email Tracking
// ============================================================================

/**
 * Format UTC ISO datetime string into Asia/Kolkata (IST) display timezone.
 * Example format: "24 Oct 2026, 10:42:18 AM IST"
 */
function formatISTDateTime(isoString) {
  if (!isoString) return '—';
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return isoString;
    const formatter = new Intl.DateTimeFormat('en-IN', {
      timeZone: 'Asia/Kolkata',
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: true
    });
    return `${formatter.format(d)} IST`;
  } catch (e) {
    return isoString;
  }
}

/**
 * Pre-flight document verification against Document Vault for selected recipients.
 */
async function runPreflightDocumentCheck() {
  const channel = msgState.selectedChannel;
  const box = document.getElementById('preflightDocStatusBox');
  const badge = document.getElementById('preflightDocSummaryBadge');
  const warningText = document.getElementById('preflightDocWarningText');
  if (!box || !badge) return;

  if (channel !== 'email') {
    box.style.display = 'none';
    return;
  }

  box.style.display = 'block';
  const selectedList = getSelectedRecipientsList();
  if (!selectedList.length) {
    badge.className = 'badge badge-secondary';
    badge.textContent = 'No recipients selected';
    if (warningText) warningText.textContent = 'Select eligible recipients in Section 3 to verify their associated case PDFs in Document Vault.';
    return;
  }

  badge.className = 'badge badge-info';
  badge.textContent = 'Scanning Vault...';

  try {
    const nameCol = document.getElementById('mapNameCol')?.value || '';
    const salutationCol = document.getElementById('mapSalutationCol')?.value || null;
    const emailCol = document.getElementById('mapEmailCol')?.value || null;
    const phoneCol = document.getElementById('mapPhoneCol')?.value || null;
    const fallbackSal = document.getElementById('fallbackSalutation')?.value || '';
    const fallbackName = document.getElementById('fallbackName')?.value || 'Valued Client';

    const requestBody = (msgState.fileId && nameCol)
      ? {
          channel: 'email',
          file_id: msgState.fileId,
          mapping: {
            name_col: nameCol,
            salutation_col: salutationCol,
            email_col: emailCol,
            phone_col: phoneCol,
            case_ref_col: msgState.caseRefCol || null
          },
          selected_row_indices: selectedList.map(r => r.row_index),
          fallback_salutation: fallbackSal,
          fallback_name: fallbackName
        }
      : {
          channel: 'email',
          recipients: selectedList.map(r => ({
            row_index: r.row_index,
            name: r.name,
            email: r.email,
            salutation: r.salutation
          })),
          fallback_salutation: fallbackSal,
          fallback_name: fallbackName
        };

    const res = await fetch('/api/messaging/preflight-documents', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestBody)
    });

    if (!res.ok) throw new Error('Failed to verify documents');
    const data = await res.json();

    const readyCount = (data.available_count !== undefined) ? data.available_count : (data.with_document_count || 0);
    const missingCount = (data.missing_count !== undefined) ? data.missing_count : (data.missing_document_count || 0);
    const totalCount = data.total_recipients || data.total_selected || selectedList.length;
    const missingItems = (data.items || data.results || []).filter(item => item.is_missing);

    if (missingCount === 0) {
      badge.className = 'badge badge-delivered';
      badge.textContent = `All ${readyCount} Case PDFs Available`;
      if (warningText) {
        warningText.innerHTML = `<span style="color:#047857; font-weight:600;">✓ All ${readyCount} selected recipients have a verified case PDF in Document Vault. Each will receive their newest document as a secure expiring link and email attachment.</span>`;
      }
    } else {
      badge.className = 'badge badge-warning';
      badge.textContent = `${readyCount}/${totalCount} Case PDFs Found (${missingCount} Missing)`;
      if (warningText) {
        const missingListHtml = missingItems.length
          ? `<div style="margin-top:6px; font-weight:600; color:#B45309;">Documents missing for:</div><ul style="margin:4px 0 0 18px; padding:0; color:#92400E;">${missingItems.map(item => `<li>${escapeHtml(item.name || 'Unnamed')} (row ${item.row_index}) – ${escapeHtml(item.status_note || 'no case document found')}</li>`).join('')}</ul>`
          : '';
        warningText.innerHTML = `<span style="color:#B45309; font-weight:600;">⚠ ${missingCount} recipient(s) currently do not have a matching case document in Document Vault. If Case PDF delivery is required, dispatch for recipients without documents will be safely prevented.</span>${missingListHtml}`;
      }
    }
  } catch (err) {
    badge.className = 'badge badge-danger';
    badge.textContent = 'Verification Error';
    if (warningText) warningText.textContent = `Could not verify Document Vault: ${err.message}`;
  }
}

/**
 * FEATURE 2: Email Tracking & Delivery Ledger
 */
const trackingState = {
  page: 1,
  limit: 25,
  total: 0,
  search: '',
  status: '',
  selectedClientEmail: null
};

async function loadEmailTrackingClients(page = 1) {
  fetch('/api/messaging/tracking/sync').catch(() => {});
  trackingState.page = Math.max(1, page);
  const searchInput = document.getElementById('trackingSearchInput');
  const statusFilter = document.getElementById('trackingStatusFilter');
  if (searchInput) trackingState.search = searchInput.value.trim();
  if (statusFilter) trackingState.status = statusFilter.value;

  const tbody = document.getElementById('trackingTableBody');
  if (!tbody) return;

  tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; padding: 28px; color: var(--text-secondary);">Loading email delivery records...</td></tr>';

  try {
    const params = new URLSearchParams({
      page: String(trackingState.page),
      limit: String(trackingState.limit)
    });
    if (trackingState.search) params.append('search', trackingState.search);
    if (trackingState.status) params.append('status', trackingState.status);

    const res = await fetch(`/api/messaging/tracking/clients?${params.toString()}`);
    if (!res.ok) throw new Error('Failed to load tracking data');
    const data = await res.json();

    trackingState.total = data.total_clients || 0;
    const clients = data.clients || [];

    // Update pagination info
    const infoEl = document.getElementById('trackingPaginationInfo');
    const totalPages = Math.max(1, Math.ceil(trackingState.total / trackingState.limit));
    if (infoEl) {
      infoEl.textContent = `Showing page ${trackingState.page} of ${totalPages} (${trackingState.total.toLocaleString()} total clients)`;
    }
    const prevBtn = document.getElementById('btnPrevTrackingPage');
    const nextBtn = document.getElementById('btnNextTrackingPage');
    if (prevBtn) prevBtn.disabled = trackingState.page <= 1;
    if (nextBtn) nextBtn.disabled = trackingState.page >= totalPages;

    if (!clients.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; padding: 32px; color: var(--text-muted);">No email tracking records found matching current criteria.</td></tr>';
      return;
    }

    tbody.innerHTML = '';
    clients.forEach(c => {
      const tr = document.createElement('tr');

      // Status Badge
      let badgeClass = 'badge-pending';
      let st = (c.latest_status || 'pending').toLowerCase();
      if (st === 'delivered') badgeClass = 'badge-delivered';
      else if (st === 'sent' || st === 'accepted') badgeClass = 'badge-sent';
      else if (st === 'bounced') badgeClass = 'badge-bounced';
      else if (st === 'failed') badgeClass = 'badge-danger';
      else if (st === 'sending') badgeClass = 'badge-sending';
      else if (st === 'cancelled') badgeClass = 'badge-secondary';

      const statusBadge = `<span class="badge ${badgeClass}">${escapeHtml(st.toUpperCase())}</span>`;

      // Open Signal
      let openSignalHtml = '<span style="color:var(--text-muted); font-size:12px;">Not detected</span>';
      if ((c.open_count && c.open_count > 0) || c.first_opened_at) {
        openSignalHtml = `
          <div style="display:flex; flex-direction:column; gap:2px;">
            <span style="color:#047857; font-weight:700; font-size:12px; display:inline-flex; align-items:center; gap:5px;">
              <span style="width:7px; height:7px; border-radius:50%; background:#10B981;"></span>
              Open signal detected (${c.open_count || 1})
            </span>
            <small style="color:var(--text-secondary); font-size:11px;">
              ${formatISTDateTime(c.last_opened_at || c.first_opened_at)}
            </small>
          </div>
        `;
      }

      // Document Activity
      let docActivityHtml = '<span style="color:var(--text-muted); font-size:12px;">No document attached</span>';
      if (c.latest_document_filename) {
        const docViews = c.document_access_count || 0;
        const docDownloads = c.document_download_count || 0;
        if (docViews > 0 || docDownloads > 0 || c.first_document_accessed_at) {
          docActivityHtml = `
            <div style="display:flex; flex-direction:column; gap:2px;">
              <span style="color:#1E40AF; font-weight:700; font-size:12px; display:inline-flex; align-items:center; gap:5px;">
                <span style="width:7px; height:7px; border-radius:50%; background:#3B82F6;"></span>
                Document accessed
              </span>
              <small style="color:var(--text-secondary); font-size:11px;">
                ${docViews} view(s) &bull; ${docDownloads} download(s)
              </small>
            </div>
          `;
        } else {
          docActivityHtml = `
            <div style="display:flex; flex-direction:column; gap:2px;">
              <span style="color:var(--text-muted); font-size:12px;">No tracked access detected</span>
              <small style="color:var(--text-secondary); font-size:11px; font-family:var(--font-mono);">${escapeHtml(c.latest_document_filename)}</small>
            </div>
          `;
        }
      }

      tr.innerHTML = `
        <td>
          <a href="#" style="font-weight:700; color:var(--primary-burgundy); text-decoration:none;" onclick="openClientTrackingModal('${escapeHtml(c.client_email)}'); return false;">
            ${escapeHtml(c.client_name || 'Client')}
          </a>
          <div style="font-size:11px; color:var(--text-secondary); margin-top:2px;">${c.total_emails_sent || 1} total email(s)</div>
        </td>
        <td><code>${escapeHtml(c.client_email)}</code></td>
        <td>${statusBadge}</td>
        <td>${openSignalHtml}</td>
        <td>${docActivityHtml}</td>
        <td><small>${formatISTDateTime(c.latest_submitted_at)}</small></td>
        <td>
          <button class="btn btn-secondary btn-sm" onclick="openClientTrackingModal('${escapeHtml(c.client_email)}')">
            Inspect History
          </button>
        </td>
      `;
      tbody.appendChild(tr);
    });
  } catch (err) {
    console.error('Tracking query error', err);
    tbody.innerHTML = `<tr><td colspan="7" style="color:red; text-align:center; padding:20px;">Error loading tracking: ${err.message}</td></tr>`;
  }
}

function changeTrackingPage(direction) {
  loadEmailTrackingClients(trackingState.page + direction);
}

function resetTrackingFilters() {
  const searchInput = document.getElementById('trackingSearchInput');
  const statusFilter = document.getElementById('trackingStatusFilter');
  if (searchInput) searchInput.value = '';
  if (statusFilter) statusFilter.value = '';
  loadEmailTrackingClients(1);
}

async function openClientTrackingModal(clientEmail) {
  trackingState.selectedClientEmail = clientEmail;
  const modal = document.getElementById('clientTrackingModal');
  const nameEl = document.getElementById('trackingModalClientName');
  const emailEl = document.getElementById('trackingModalClientEmail');
  const countEl = document.getElementById('trackingModalEmailCount');
  const listEl = document.getElementById('trackingModalEmailsList');

  if (!modal) return;
  modal.classList.add('open');
  modal.classList.add('active');

  if (nameEl) nameEl.textContent = 'Loading client records...';
  if (emailEl) emailEl.textContent = clientEmail;
  if (countEl) countEl.textContent = '...';
  if (listEl) listEl.innerHTML = '<div style="text-align:center; padding:30px; color:var(--text-secondary);">Fetching historical email attempts and delivery event log...</div>';

  try {
    const res = await fetch(`/api/messaging/tracking/clients/${encodeURIComponent(clientEmail)}`);
    if (!res.ok) throw new Error('Client history not found');
    const data = await res.json();

    if (nameEl) nameEl.textContent = data.client_name || 'Client Email Record';
    if (emailEl) emailEl.textContent = data.client_email;
    if (countEl) countEl.textContent = `${data.total_emails || 0} Emails Recorded`;

    if (!data.emails || !data.emails.length) {
      listEl.innerHTML = '<div style="text-align:center; padding:24px; color:var(--text-muted);">No email history recorded for this client.</div>';
      return;
    }

    listEl.innerHTML = '';
    data.emails.forEach(em => {
      const card = document.createElement('div');
      card.className = 'tracking-card';

      let badgeClass = 'badge-pending';
      const st = (em.status || 'pending').toLowerCase();
      if (st === 'delivered') badgeClass = 'badge-delivered';
      else if (st === 'sent' || st === 'accepted') badgeClass = 'badge-sent';
      else if (st === 'bounced') badgeClass = 'badge-bounced';
      else if (st === 'failed') badgeClass = 'badge-danger';
      else if (st === 'sending') badgeClass = 'badge-sending';
      else if (st === 'cancelled') badgeClass = 'badge-secondary';

      // Case PDF info section
      let caseDocHtml = '';
      if (em.document_filename) {
        const linkHtml = em.document_link 
          ? `<a href="${escapeHtml(em.document_link)}" target="_blank" rel="noopener" style="color:var(--primary-burgundy); font-weight:600; text-decoration:underline;">Secure Client Download Link</a>`
          : '<span style="color:var(--text-secondary);">Link generated during dispatch</span>';

        caseDocHtml = `
          <div style="background:#F8FAFC; border:1px solid #E2E8F0; border-radius:4px; padding:10px 14px; margin: 12px 0; font-size:12.5px;">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
              <span style="font-weight:700; color:var(--navy-darkest); display:flex; align-items:center; gap:6px;">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line></svg>
                Delivered Case PDF: <code>${escapeHtml(em.document_filename)}</code>
              </span>
              <span>${linkHtml}</span>
            </div>
            <div style="font-size:11px; color:#64748B; margin-top:4px;">
              Delivered as both a MIME attachment and verified token-scoped download link.
            </div>
          </div>
        `;
      }

      // Event Timeline
      let timelineItemsHtml = '';
      if (em.events && em.events.length) {
        em.events.forEach(ev => {
          const evType = (ev.event_type || 'event').toLowerCase();
          const eventLabelMap = {
            'email_opened': 'EMAIL OPEN SIGNAL DETECTED',
            'document_viewed': 'DOCUMENT VIEWER SESSION',
            'document_downloaded': 'DOCUMENT DOWNLOADED',
            'delivered': 'CONFIRMED DELIVERY',
            'sent': 'DISPATCHED TO BREVO',
            'deferred': 'DELIVERY DEFERRED',
            'bounced': 'EMAIL BOUNCED',
            'failed': 'DELIVERY FAILED',
            'queued': 'QUEUED IN SYSTEM'
          };
          const displayLabel = eventLabelMap[evType] || ev.event_type.replace(/_/g, ' ').toUpperCase();
          timelineItemsHtml += `
            <div class="tracking-timeline-item">
              <div class="tracking-timeline-dot ${escapeHtml(evType)}"></div>
              <div style="font-size:12px; font-weight:700; color:var(--navy-darkest);">
                ${escapeHtml(displayLabel)}
                <span style="font-weight:normal; color:var(--text-secondary); margin-left:8px;">${formatISTDateTime(ev.event_timestamp)}</span>
              </div>
              ${ev.details ? `<div style="font-size:11.5px; color:#475569; margin-top:2px;">${escapeHtml(ev.details)}</div>` : ''}
              ${ev.provider_message_id ? `<div style="font-size:10.5px; font-family:var(--font-mono); color:#94A3B8; margin-top:1px;">Provider ID: ${escapeHtml(ev.provider_message_id)}</div>` : ''}
            </div>
          `;
        });
      } else {
        timelineItemsHtml = '<div style="font-size:11.5px; color:var(--text-muted); padding:4px 0;">No provider webhook events received yet.</div>';
      }

      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:8px;">
          <div>
            <div style="font-size:14px; font-weight:700; color:var(--navy-darkest);">
              ${escapeHtml(em.subject || 'Legal Notification')}
            </div>
            <div style="font-size:12px; color:var(--text-secondary); margin-top:2px;">
              Campaign: <strong>${escapeHtml(em.campaign_title || 'Bulk Campaign')}</strong>
              &bull; Channel: Brevo Transactional Email
            </div>
          </div>
          <span class="badge ${badgeClass}">${escapeHtml(st.toUpperCase())}</span>
        </div>

        ${caseDocHtml}

        <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap:10px; margin-top:10px; padding:10px; background:var(--bg-subtle); border-radius:4px; font-size:11.5px;">
          <div>
            <span style="color:var(--text-secondary); font-weight:600;">LexFlow Queued:</span><br>
            <strong>${formatISTDateTime(em.created_at)}</strong>
          </div>
          <div>
            <span style="color:var(--text-secondary); font-weight:600;">Worker Submission:</span><br>
            <strong>${formatISTDateTime(em.submitted_at)}</strong>
          </div>
          <div>
            <span style="color:var(--text-secondary); font-weight:600;">Provider Acceptance:</span><br>
            <strong>${formatISTDateTime(em.accepted_at)}</strong>
          </div>
          <div>
            <span style="color:var(--text-secondary); font-weight:600;">Mail Server Delivery:</span><br>
            <strong style="color:${em.delivered_at ? '#047857' : 'inherit'};">${formatISTDateTime(em.delivered_at)}</strong>
          </div>
        </div>

        <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap:12px; margin-top:10px; padding:12px 14px; background:#F8FAFC; border:1px solid #E2E8F0; border-radius:4px; font-size:12px;">
          <div>
            <div style="font-size:11px; font-weight:700; text-transform:uppercase; color:var(--text-secondary); margin-bottom:4px;">Email Open Telemetry</div>
            <div style="font-weight:700; color:${(em.open_count && em.open_count > 0) || em.first_opened_at ? '#047857' : 'var(--text-muted)'}; display:flex; align-items:center; gap:6px;">
              <span style="width:8px; height:8px; border-radius:50%; background:${(em.open_count && em.open_count > 0) || em.first_opened_at ? '#10B981' : '#CBD5E1'};"></span>
              ${(em.open_count && em.open_count > 0) || em.first_opened_at ? `Open Signal Detected (${em.open_count || 1})` : 'Not detected'}
            </div>
            ${em.first_opened_at ? `<div style="font-size:11px; color:#64748B; margin-top:3px;">First detected: <strong>${formatISTDateTime(em.first_opened_at)}</strong></div>` : ''}
            ${em.last_opened_at && em.last_opened_at !== em.first_opened_at ? `<div style="font-size:11px; color:#64748B;">Last detected: <strong>${formatISTDateTime(em.last_opened_at)}</strong></div>` : ''}
          </div>
          <div>
            <div style="font-size:11px; font-weight:700; text-transform:uppercase; color:var(--text-secondary); margin-bottom:4px;">Document Access Telemetry</div>
            <div style="font-weight:700; color:${(em.document_access_count > 0 || em.document_download_count > 0) ? '#1E40AF' : 'var(--text-muted)'}; display:flex; align-items:center; gap:6px;">
              <span style="width:8px; height:8px; border-radius:50%; background:${(em.document_access_count > 0 || em.document_download_count > 0) ? '#3B82F6' : '#CBD5E1'};"></span>
              ${(em.document_access_count > 0 || em.document_download_count > 0) ? 'Document Accessed' : (em.document_filename ? 'No tracked document access detected' : 'No document associated')}
            </div>
            ${em.document_filename ? `
              <div style="font-size:11px; color:#64748B; margin-top:3px;">
                Viewer Sessions: <strong>${em.document_access_count || 0}</strong> &bull; Downloads: <strong>${em.document_download_count || 0}</strong>
              </div>
              ${em.first_document_accessed_at ? `<div style="font-size:11px; color:#64748B;">First access: <strong>${formatISTDateTime(em.first_document_accessed_at)}</strong></div>` : ''}
              ${em.last_document_accessed_at && em.last_document_accessed_at !== em.first_document_accessed_at ? `<div style="font-size:11px; color:#64748B;">Last access: <strong>${formatISTDateTime(em.last_document_accessed_at)}</strong></div>` : ''}
            ` : ''}
          </div>
        </div>

        ${em.error_message ? `<div style="margin-top:10px; padding:8px 12px; background:#FEF2F2; border:1px solid #FECACA; border-radius:4px; font-size:12px; color:#B91C1C;"><strong>Delivery Error / Failure:</strong> ${escapeHtml(em.error_message)}</div>` : ''}

        <div style="margin-top:14px;">
          <div style="font-size:12px; font-weight:700; color:var(--navy-darkest); margin-bottom:6px;">Event Timeline (IST)</div>
          <div class="tracking-timeline">
            ${timelineItemsHtml}
          </div>
        </div>
      `;
      listEl.appendChild(card);
    });
  } catch (err) {
    listEl.innerHTML = `<div style="color:red; padding:16px;">Error loading client details: ${err.message}</div>`;
  }
}

function closeClientTrackingModal() {
  const modal = document.getElementById('clientTrackingModal');
  if (modal) {
    modal.classList.remove('open');
    modal.classList.remove('active');
  }
}

// ==============================================================================
// AWS S3 Storage Monitor & File Explorer Controller
// ==============================================================================

function formatCompactSidebarTime(isoString) {
  if (!isoString) return 'just now';
  try {
    const d = new Date(isoString);
    if (isNaN(d.getTime())) return 'just now';
    return d.toLocaleTimeString('en-IN', {
      timeZone: 'Asia/Kolkata',
      hour: '2-digit',
      minute: '2-digit',
      hour12: true
    });
  } catch (e) {
    return 'just now';
  }
}

function initS3StorageWidget() {
  const widget = document.getElementById('sidebarStorageWidget');
  if (widget) {
    widget.addEventListener('click', () => {
      switchTab('storage');
    });
  }
  // Load initial stats for sidebar widget
  loadS3StorageStats(false);

  // Periodic auto-refresh every 60 seconds
  if (state.s3Storage.refreshInterval) {
    clearInterval(state.s3Storage.refreshInterval);
  }
  state.s3Storage.refreshInterval = setInterval(() => {
    loadS3StorageStats(false);
  }, 60000);
}

async function loadS3StorageStats(forceRefresh = false) {
  try {
    const res = await fetch(`/api/storage/s3/stats?force_refresh=${forceRefresh}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.s3Storage.stats = data;
    renderS3SidebarWidget(data);
    renderS3OverviewCards(data);
  } catch (err) {
    console.error('Failed to load S3 storage stats:', err);
    renderS3SidebarWidgetError(err.message);
  }
}

function renderS3SidebarWidget(stats) {
  const pill = document.getElementById('sidebarS3StatusPill');
  const statusText = document.getElementById('sidebarS3StatusText');
  const usedText = document.getElementById('sidebarS3UsedText');
  const quotaText = document.getElementById('sidebarS3QuotaText');
  const progressFill = document.getElementById('sidebarS3ProgressFill');
  const regionText = document.getElementById('sidebarS3RegionText');
  const objCountText = document.getElementById('sidebarS3ObjectCountText');
  const lastUpdatedText = document.getElementById('sidebarS3LastUpdatedText');
  const badge = document.getElementById('navS3ObjectCountBadge');

  if (stats.status === 'connected') {
    if (pill) {
      pill.className = 'storage-status-pill';
      if (statusText) statusText.textContent = 'Connected';
    }
    if (usedText) usedText.textContent = stats.total_bytes_formatted || '0 B';

    if (stats.quota_bytes && stats.quota_bytes > 0) {
      if (quotaText) quotaText.textContent = `/ ${stats.quota_bytes_formatted}`;
      const usedPct = typeof stats.used_percent === 'number' ? stats.used_percent : 0;
      if (progressFill) {
        progressFill.style.width = `${Math.min(100, Math.max(0, usedPct))}%`;
        progressFill.style.background = usedPct >= 90
          ? '#EF4444'
          : 'linear-gradient(90deg, var(--gold-accent), var(--primary-burgundy))';
      }
    } else {
      if (quotaText) quotaText.textContent = '';
      if (progressFill) {
        progressFill.style.width = '100%';
        progressFill.style.background = 'linear-gradient(90deg, var(--gold-accent), var(--primary-burgundy))';
      }
    }

    if (regionText) regionText.textContent = stats.region || 'ap-south-2';
    if (objCountText) objCountText.textContent = `${(stats.total_objects || 0).toLocaleString()} objects`;
    if (lastUpdatedText) lastUpdatedText.textContent = stats.last_refreshed ? `Updated ${formatCompactSidebarTime(stats.last_refreshed)}` : '';
    if (badge) {
      badge.textContent = (stats.total_objects || 0).toLocaleString();
      badge.style.display = 'inline-block';
    }
  } else {
    if (pill) {
      pill.className = 'storage-status-pill error';
      if (statusText) statusText.textContent = stats.status === 'unconfigured' ? 'Offline' : 'Error';
    }
    if (usedText) usedText.textContent = 'Storage unavailable';
    if (quotaText) quotaText.textContent = '';
    if (progressFill) {
      progressFill.style.width = '0%';
      progressFill.style.background = 'rgba(255, 255, 255, 0.12)';
    }
    if (objCountText) objCountText.textContent = 'Check credentials';
    if (lastUpdatedText) lastUpdatedText.textContent = '';
  }
}

function renderS3SidebarWidgetError(errMsg) {
  const pill = document.getElementById('sidebarS3StatusPill');
  const statusText = document.getElementById('sidebarS3StatusText');
  const usedText = document.getElementById('sidebarS3UsedText');
  const quotaText = document.getElementById('sidebarS3QuotaText');
  const progressFill = document.getElementById('sidebarS3ProgressFill');
  const objCountText = document.getElementById('sidebarS3ObjectCountText');
  const lastUpdatedText = document.getElementById('sidebarS3LastUpdatedText');

  if (pill) {
    pill.className = 'storage-status-pill error';
    if (statusText) statusText.textContent = 'Error';
  }
  if (usedText) usedText.textContent = 'Storage unavailable';
  if (quotaText) quotaText.textContent = '';
  if (progressFill) progressFill.style.width = '0%';
  if (objCountText) objCountText.textContent = 'Error';
  if (lastUpdatedText) lastUpdatedText.textContent = '';
}

function renderS3OverviewCards(stats) {
  const bucketNameEl = document.getElementById('s3StatBucketName');
  const regionEl = document.getElementById('s3StatRegion');
  const totalBytesEl = document.getElementById('s3StatTotalBytes');
  const quotaSubtextEl = document.getElementById('s3StatQuotaSubtext');
  const totalObjectsEl = document.getElementById('s3StatTotalObjects');
  const folderCountEl = document.getElementById('s3StatFolderCount');
  const badgeEl = document.getElementById('s3StatStatusBadge');
  const lastRefreshedEl = document.getElementById('s3StatLastRefreshed');
  const codeEl = document.getElementById('s3HeaderBucketCode');

  if (codeEl && stats.bucket) codeEl.textContent = stats.bucket;
  if (bucketNameEl) bucketNameEl.textContent = stats.bucket || '—';
  if (regionEl) regionEl.textContent = `Region: ${stats.region || 'ap-south-2'} • Private SSE-S3`;

  if (totalBytesEl) totalBytesEl.textContent = stats.total_bytes_formatted || '0 B';

  if (stats.quota_bytes && stats.quota_bytes > 0) {
    if (quotaSubtextEl) quotaSubtextEl.textContent = `Quota: ${stats.quota_bytes_formatted} (${stats.used_percent}% used)`;

    const quotaCard = document.getElementById('s3QuotaCard');
    if (quotaCard) quotaCard.style.display = 'block';

    const progressText = document.getElementById('s3QuotaProgressText');
    const progressBar = document.getElementById('s3QuotaProgressBar');
    const percentLabel = document.getElementById('s3QuotaPercentLabel');
    const remainingLabel = document.getElementById('s3QuotaRemainingLabel');

    if (progressText) progressText.textContent = `${stats.total_bytes_formatted} / ${stats.quota_bytes_formatted}`;
    if (progressBar) progressBar.style.width = `${Math.min(100, stats.used_percent || 0)}%`;
    if (percentLabel) percentLabel.textContent = `${stats.used_percent}% of quota utilized`;
    if (remainingLabel) remainingLabel.textContent = `${stats.remaining_bytes_formatted} remaining`;
  } else {
    if (quotaSubtextEl) quotaSubtextEl.textContent = 'No quota limit (Actual usage)';
    const quotaCard = document.getElementById('s3QuotaCard');
    if (quotaCard) quotaCard.style.display = 'none';
  }

  if (totalObjectsEl) totalObjectsEl.textContent = `${stats.total_objects.toLocaleString()} Objects`;
  if (folderCountEl) folderCountEl.textContent = `${(stats.top_folders || []).length} active prefixes in bucket`;

  if (badgeEl) {
    if (stats.status === 'connected') {
      badgeEl.className = 'badge badge-success';
      badgeEl.style.background = '#DCFCE7';
      badgeEl.style.color = '#15803D';
      badgeEl.textContent = 'Connected (Live)';
    } else {
      badgeEl.className = 'badge badge-danger';
      badgeEl.style.background = '#FEE2E2';
      badgeEl.style.color = '#B91C1C';
      badgeEl.textContent = stats.status === 'unconfigured' ? 'Unconfigured' : 'Connection Error';
    }
  }

  if (lastRefreshedEl) {
    if (stats.last_refreshed) {
      lastRefreshedEl.textContent = `Refreshed: ${formatISTDateTime(stats.last_refreshed)}`;
    } else {
      lastRefreshedEl.textContent = 'Refreshed: Just now';
    }
  }
}

async function loadS3Explorer(prefix = '', token = null) {
  state.s3Storage.isLoading = true;
  state.s3Storage.currentPrefix = prefix;

  const tableBody = document.getElementById('s3ExplorerTableBody');
  const emptyState = document.getElementById('s3ExplorerEmptyState');
  const errorState = document.getElementById('s3ExplorerErrorState');
  const countLabel = document.getElementById('s3ExplorerCountLabel');
  const nextBtn = document.getElementById('s3NextPageBtn');
  const prevBtn = document.getElementById('s3PrevPageBtn');
  const searchInput = document.getElementById('s3ExplorerSearchInput');

  if (searchInput) searchInput.value = '';
  if (emptyState) emptyState.style.display = 'none';
  if (errorState) errorState.style.display = 'none';

  if (tableBody) {
    tableBody.innerHTML = `
      <tr>
        <td colspan="6" style="text-align: center; padding: 36px 20px; color: var(--text-secondary);">
          <div class="spinner" style="margin: 0 auto 10px; width: 24px; height: 24px;"></div>
          <span>Retrieving objects from AWS S3 (ap-south-2)...</span>
        </td>
      </tr>
    `;
  }

  try {
    let url = `/api/storage/s3/objects?prefix=${encodeURIComponent(prefix)}`;
    if (token) {
      url += `&continuation_token=${encodeURIComponent(token)}`;
    }

    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    const data = await res.json();

    if (data.error) throw new Error(data.error);

    state.s3Storage.currentFolders = data.folders || [];
    state.s3Storage.currentFiles = data.files || [];
    state.s3Storage.rawFiles = data.files || [];
    state.s3Storage.isTruncated = data.is_truncated;
    state.s3Storage.continuationToken = data.next_continuation_token;

    renderS3Breadcrumbs(data.breadcrumbs || []);
    renderS3TableRows(data.folders || [], data.files || []);

    const totalInView = (data.folders || []).length + (data.files || []).length;
    if (countLabel) {
      countLabel.textContent = `Showing ${totalInView} item${totalInView === 1 ? '' : 's'} in ${prefix ? `'${prefix}'` : 'Root'}`;
    }

    if (nextBtn) {
      nextBtn.disabled = !data.is_truncated;
    }
    if (prevBtn) {
      prevBtn.disabled = state.s3Storage.tokenHistory.length === 0;
    }

  } catch (err) {
    console.error('Failed to load S3 objects:', err);
    if (tableBody) tableBody.innerHTML = '';
    if (errorState) {
      errorState.style.display = 'block';
      const msgEl = document.getElementById('s3ExplorerErrorMessage');
      if (msgEl) msgEl.textContent = err.message || 'Could not list objects from S3 bucket.';
    }
  } finally {
    state.s3Storage.isLoading = false;
  }
}

function renderS3Breadcrumbs(breadcrumbs) {
  const container = document.getElementById('s3BreadcrumbsTrail');
  if (!container) return;

  container.innerHTML = '';
  breadcrumbs.forEach((crumb, idx) => {
    const isLast = idx === breadcrumbs.length - 1;

    const crumbEl = document.createElement('span');
    crumbEl.className = `s3-breadcrumb-crumb ${isLast ? 'active' : ''}`;
    crumbEl.textContent = crumb.name;
    if (!isLast) {
      crumbEl.title = `Navigate to ${crumb.prefix || 'Root'}`;
      crumbEl.addEventListener('click', () => {
        state.s3Storage.tokenHistory = [];
        loadS3Explorer(crumb.prefix);
      });
    }
    container.appendChild(crumbEl);

    if (!isLast) {
      const divEl = document.createElement('span');
      divEl.className = 's3-breadcrumb-divider';
      divEl.textContent = '>';
      container.appendChild(divEl);
    }
  });

  const parentBtn = document.getElementById('s3ParentDirBtn');
  if (parentBtn) {
    parentBtn.disabled = breadcrumbs.length <= 1;
  }
}

function renderS3TableRows(folders, files) {
  const tableBody = document.getElementById('s3ExplorerTableBody');
  const emptyState = document.getElementById('s3ExplorerEmptyState');
  if (!tableBody) return;

  tableBody.innerHTML = '';

  if (folders.length === 0 && files.length === 0) {
    if (emptyState) emptyState.style.display = 'block';
    return;
  }

  if (emptyState) emptyState.style.display = 'none';

  // Render Folders first
  folders.forEach(f => {
    const tr = document.createElement('tr');
    tr.className = 's3-row-clickable';
    tr.innerHTML = `
      <td>
        <span class="s3-icon-folder">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor">
            <path d="M10 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V8c0-1.1-.9-2-2-2h-8l-2-2z"></path>
          </svg>
        </span>
        <strong style="color: var(--navy-darkest); font-family: var(--font-mono); font-size: 13px;">${escapeHtml(f.name)}</strong>
      </td>
      <td>
        <span class="s3-type-pill folder">Folder</span>
      </td>
      <td style="color: var(--text-secondary); font-family: var(--font-mono); font-size: 12px;">—</td>
      <td style="color: var(--text-secondary); font-size: 12px;">—</td>
      <td style="text-align: right; color: var(--text-secondary); font-size: 12px;">—</td>
      <td style="text-align: right;">
        <button class="btn btn-secondary btn-sm" onclick="event.stopPropagation(); navigateS3Folder('${escapeHtml(f.prefix)}')">
          Open &rarr;
        </button>
      </td>
    `;
    tr.addEventListener('click', () => {
      state.s3Storage.tokenHistory = [];
      loadS3Explorer(f.prefix);
    });
    tableBody.appendChild(tr);
  });

  // Render Files
  files.forEach(f => {
    const tr = document.createElement('tr');
    const isPdf = f.type === 'pdf';
    tr.innerHTML = `
      <td>
        <span class="s3-icon-file ${isPdf ? 'pdf' : ''}">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
            <polyline points="14 2 14 8 20 8"></polyline>
          </svg>
        </span>
        <span style="font-family: var(--font-mono); font-size: 12.5px; color: var(--navy-darkest);">${escapeHtml(f.filename)}</span>
      </td>
      <td>
        <span class="s3-type-pill ${isPdf ? 'pdf' : ''}">${isPdf ? 'PDF' : escapeHtml(f.type.toUpperCase())}</span>
      </td>
      <td style="font-family: var(--font-mono); font-size: 12px; font-weight: 600;">
        ${escapeHtml(f.size_formatted)}
      </td>
      <td style="font-size: 11.5px; font-family: var(--font-mono); color: var(--text-secondary);">
        ${escapeHtml(f.storage_class || 'STANDARD')}
      </td>
      <td style="text-align: right; font-size: 11.5px; color: var(--text-secondary); font-family: var(--font-mono);">
        ${escapeHtml(f.last_modified_formatted || '—')}
      </td>
      <td style="text-align: right;">
        <div class="s3-action-btn-group">
          <button class="btn btn-secondary btn-sm" title="Secure inline view in new tab" onclick="viewS3Object('${escapeHtml(f.key)}')">
            View
          </button>
          <button class="btn btn-secondary btn-sm" title="Download via presigned URL" onclick="downloadS3Object('${escapeHtml(f.key)}')">
            Download
          </button>
        </div>
      </td>
    `;
    tableBody.appendChild(tr);
  });
}

function navigateS3Folder(prefix) {
  state.s3Storage.tokenHistory = [];
  loadS3Explorer(prefix);
}

function navigateS3ParentFolder() {
  const current = state.s3Storage.currentPrefix || '';
  if (!current) return;

  const parts = current.replace(/\/$/, '').split('/');
  parts.pop();
  const parent = parts.length > 0 ? parts.join('/') + '/' : '';
  state.s3Storage.tokenHistory = [];
  loadS3Explorer(parent);
}

function filterS3ExplorerRows() {
  const query = (document.getElementById('s3ExplorerSearchInput')?.value || '').trim().toLowerCase();
  const filteredFolders = state.s3Storage.currentFolders.filter(f => !query || f.name.toLowerCase().includes(query));
  const filteredFiles = state.s3Storage.rawFiles.filter(f => !query || f.filename.toLowerCase().includes(query));
  renderS3TableRows(filteredFolders, filteredFiles);

  const countLabel = document.getElementById('s3ExplorerCountLabel');
  if (countLabel) {
    countLabel.textContent = `Showing ${filteredFolders.length + filteredFiles.length} item(s)${query ? ` matching '${query}'` : ''}`;
  }
}

function navigateS3NextPage() {
  if (!state.s3Storage.continuationToken) return;
  state.s3Storage.tokenHistory.push(state.s3Storage.continuationToken);
  loadS3Explorer(state.s3Storage.currentPrefix, state.s3Storage.continuationToken);
}

function navigateS3PrevPage() {
  if (state.s3Storage.tokenHistory.length === 0) return;
  state.s3Storage.tokenHistory.pop();
  const prevToken = state.s3Storage.tokenHistory.length > 0
    ? state.s3Storage.tokenHistory[state.s3Storage.tokenHistory.length - 1]
    : null;
  loadS3Explorer(state.s3Storage.currentPrefix, prevToken);
}

function refreshS3Storage(force = true) {
  showToast('Refreshing S3 bucket telemetry...', 'info');
  loadS3StorageStats(force);
  loadS3Explorer(state.s3Storage.currentPrefix || '');
}

async function viewS3Object(key) {
  try {
    showToast('Generating secure temporary view link...', 'info');
    const res = await fetch(`/api/storage/s3/presigned-url?key=${encodeURIComponent(key)}&inline=true`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (data.url) {
      window.open(data.url, '_blank', 'noopener,noreferrer');
    }
  } catch (err) {
    console.error('Failed to view S3 object:', err);
    showToast(`Failed to open document: ${err.message}`, 'error');
  }
}

async function downloadS3Object(key) {
  try {
    showToast('Preparing secure download link...', 'info');
    const res = await fetch(`/api/storage/s3/presigned-url?key=${encodeURIComponent(key)}&inline=false`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (data.url) {
      const a = document.createElement('a');
      a.href = data.url;
      a.download = key.split('/').pop() || 'document.pdf';
      document.body.appendChild(a);
      a.click();
      a.remove();
    }
  } catch (err) {
    console.error('Failed to download S3 object:', err);
    showToast(`Failed to download: ${err.message}`, 'error');
  }
}

