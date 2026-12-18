/* Admin Console: data loading and actions for the dashboard sections (moved out of templates/admin/dashboard.html). */
// Global state
let currentPage = {
    users: 1,
    lessons: 1,
    documents: 1
};

// Load dashboard stats
function loadDashboardStats() {
    // Stats are passed from server-side rendering via data attribute
    const statsElement = document.getElementById('dashboard-stats-data');
    if (statsElement) {
        try {
            const stats = JSON.parse(statsElement.textContent || '{}');
            document.getElementById('stat-total-users').textContent = stats.total_users || 0;
            document.getElementById('stat-total-teachers').textContent = stats.total_teachers || 0;
            document.getElementById('stat-total-students').textContent = stats.total_students || 0;
            document.getElementById('stat-total-lessons').textContent = stats.total_lessons || 0;
            document.getElementById('stat-total-documents').textContent = stats.total_documents || 0;
            document.getElementById('stat-total-coupons').textContent = stats.total_coupons || 0;
            const total = stats.total_users || 0, t = stats.total_teachers || 0, st = stats.total_students || 0;
            const other = Math.max(0, total - t - st);
            const pct = n => total ? Math.round(n * 100 / total) : 0;
            [['Teachers', t], ['Students', st], ['Admins', other]].forEach(([k, n]) => {
                const bar = document.getElementById('adMix' + k), lab = document.getElementById('adMix' + k + 'Pct');
                if (bar) bar.style.width = (total ? n * 100 / total : 0) + '%';
                if (lab) lab.textContent = pct(n) + '% · ' + n;
            });
        } catch (e) {
            console.error('Error parsing dashboard stats:', e);
        }
    }
}

// Sidebar / overview navigation
function adGo(sectionName) {
    showSection(sectionName);
    adToggleSidebar(false);
    window.scrollTo({ top: 0 });
}

function adOpenUsers(role) {
    const f = document.getElementById('user-role-filter');
    if (f) f.value = role || 'all';
    adSyncUserRoleTabs();
    adGo('users');
}

// Role sub-tabs mirror #user-role-filter (the value loadUsers() reads)
function adSyncUserRoleTabs() {
    const f = document.getElementById('user-role-filter');
    const role = f ? f.value : 'all';
    document.querySelectorAll('#adUserRoleTabs .ad-stab').forEach(b => {
        const on = b.dataset.role === role;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
    });
}

function adSetUserRole(role) {
    const f = document.getElementById('user-role-filter');
    if (f) f.value = role;
    adSyncUserRoleTabs();
    loadUsers();
}

// Section navigation
function showSection(sectionName) {
    const target = document.getElementById(sectionName + '-section');
    if (!target) return;

    // Hide all sections, show the selected one
    document.querySelectorAll('.section').forEach(s => s.classList.add('hidden'));
    target.classList.remove('hidden');
    adSetActiveNav(sectionName);
    if (location.hash !== '#' + sectionName) history.replaceState(null, '', '#' + sectionName);

    // Load settings when settings section is shown
    if (sectionName === 'settings') {
        loadLLMSettings();
    }

    // Load section data
    if (sectionName === 'dashboard') {
        loadDashboardStats();
    } else if (sectionName === 'users') {
        loadUsers();
    } else if (sectionName === 'approvals') {
        loadApprovals();
    } else if (sectionName === 'daily-usage') {
        loadDailyUsage();
    } else if (sectionName === 'student-groups') {
        loadStudentGroups();
    } else if (sectionName === 'student-reports') {
        loadStudentReports();
    } else if (sectionName === 'prompts') {
        loadRagSystemPrompt();
    } else if (sectionName === 'coupons') {
        loadCoupons();
    } else if (sectionName === 'lessons') {
        loadLessons();
    } else if (sectionName === 'documents') {
        loadDocuments();
    } else if (sectionName === 'diagnostic') {
        loadAdminDiagnostics();
    } else if (sectionName === 'theme') {
        loadAdminThemeSettings();
    } else if (sectionName === 'settings') {
        loadLLMProvider();
    }
}

// User Management
async function loadUsers(page = 1) {
    const role = document.getElementById('user-role-filter').value;
    const search = document.getElementById('user-search').value;
    // search fires per keystroke: ignore responses that arrive after a newer request
    const seq = loadUsers._seq = (loadUsers._seq || 0) + 1;

    try {
        const params = new URLSearchParams({
            role: role,
            search: search,
            page: page,
            per_page: 50
        });

        const response = await fetch(`/admin/users?${params}`);
        const data = await response.json();
        if (seq !== loadUsers._seq) return;

        if (data.success) {
            renderUsersTable(data.users);
            renderPagination('users-pagination', data, loadUsers);
        } else {
            showNotification('Error loading users: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error loading users:', error);
        showNotification('Error loading users', 'error');
    }
}

function adEsc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

const AD_ROLE_TONE = { admin: 'navy', teacher: 'green', student: 'purple' };

const AD_ICON_BASE = '/static/admin/icons/';

// Empty state in the teacher/student tone: icon, one line, optional call to action
function adEmptyRow(cols, title, sub = '', opts = {}) {
    const ic = opts.img
        ? `<img class="ad-empty-img" src="${AD_ICON_BASE}${opts.img}" alt="">`
        : `<span class="ad-empty-ic"><i class="fas ${opts.icon || 'fa-inbox'}"></i></span>`;
    const cta = opts.cta ? `<button type="button" class="ad-btn ad-btn-primary ad-btn-sm" onclick="${opts.cta.onclick}"><i class="fas fa-plus"></i>${opts.cta.label}</button>` : '';
    return `<tr><td colspan="${cols}" class="ad-empty-cell"><div class="ad-empty">${ic}<h3>${title}</h3>${sub ? `<p>${sub}</p>` : ''}${cta}</div></td></tr>`;
}

function renderUsersTable(users) {
    const tbody = document.getElementById('users-tbody');
    if (users.length === 0) {
        tbody.innerHTML = adEmptyRow(7, 'No users found', 'Try another search or role.', { icon: 'fa-user-slash' });
        return;
    }

    tbody.innerHTML = users.map(user => {
        const tone = AD_ROLE_TONE[user.role] || 'grey';
        const tier = String(user.subscription_tier || 'free').replace('_', ' ');
        return `
        <tr>
            <td class="id">${user.id}</td>
            <td><div class="ad-user-cell"><span class="ad-initial ${tone}">${adEsc((user.full_name || user.username || '?').charAt(0).toUpperCase())}</span><span><b>${adEsc(user.full_name || user.username)}</b><br><small class="muted">${adEsc(user.username)}</small></span></div></td>
            <td>${adEsc(user.school_name || 'Not provided')}</td>
            <td class="muted">${adEsc(user.useremail)}</td>
            <td><span class="ad-pill ${tone}">${adEsc(user.role)}</span></td>
            <td><span class="ad-pill ${tier === 'free' ? 'grey' : ''}">${adEsc(tier)}</span></td>
            <td class="actions">
                <button type="button" onclick="editUser(${user.id})" class="ad-icon-btn" title="Edit user" aria-label="Edit ${adEsc(user.username)}"><i class="fas fa-pen"></i></button>
                <button type="button" onclick="changeUserPassword(${user.id})" class="ad-icon-btn warn" title="Change password" aria-label="Change password for ${adEsc(user.username)}"><i class="fas fa-key"></i></button>
                <button type="button" onclick="deleteUser(${user.id})" class="ad-icon-btn danger" title="Delete user" aria-label="Delete ${adEsc(user.username)}"><i class="fas fa-trash"></i></button>
            </td>
        </tr>`;
    }).join('');
}

// Account approvals (self-registered accounts wait here until an admin approves them)
let adApprovalStatus = 'pending';

function adSetApprovalStatus(status) {
    adApprovalStatus = status;
    document.querySelectorAll('#adApprovalTabs .ad-stab').forEach(b => {
        const on = b.dataset.status === status;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
    });
    loadApprovals();
}

async function loadApprovals() {
    const tbody = document.getElementById('approvals-tbody');
    if (!tbody) return;
    const seq = loadApprovals._seq = (loadApprovals._seq || 0) + 1;
    try {
        const response = await fetch(`/admin/approvals?status=${encodeURIComponent(adApprovalStatus)}`);
        const data = await response.json();
        if (seq !== loadApprovals._seq) return;
        if (!data.success) {
            showNotification('Error loading approvals: ' + data.error, 'error');
            return;
        }
        const badge = document.getElementById('approvals-pending-count');
        if (badge) badge.textContent = data.pending_count || '';
        if (!data.users.length) {
            tbody.innerHTML = adEmptyRow(7, adApprovalStatus === 'pending' ? 'No accounts waiting for approval' : 'No accounts here', '', { icon: 'fa-user-check' });
            return;
        }
        tbody.innerHTML = data.users.map(u => {
            const tone = AD_ROLE_TONE[u.role] || 'grey';
            const when = u.created_at ? new Date(u.created_at + (u.created_at.endsWith('Z') ? '' : 'Z')).toLocaleString() : '';
            const approveBtn = u.approval_status !== 'approved'
                ? `<button type="button" onclick="setAccountApproval(${u.id}, 'approve')" class="ad-btn ad-btn-primary ad-btn-sm" title="Approve"><i class="fas fa-check"></i>Approve</button>` : '';
            const rejectBtn = u.approval_status !== 'rejected'
                ? `<button type="button" onclick="setAccountApproval(${u.id}, 'reject')" class="ad-btn ad-btn-sm" title="Reject"><i class="fas fa-times"></i>${u.approval_status === 'approved' ? 'Revoke' : 'Reject'}</button>` : '';
            return `
            <tr>
                <td class="id">${u.id}</td>
                <td><div class="ad-user-cell"><span class="ad-initial ${tone}">${adEsc((u.full_name || u.username || '?').charAt(0).toUpperCase())}</span><span><b>${adEsc(u.full_name || u.username)}</b><br><small class="muted">${adEsc(u.username)}</small></span></div></td>
                <td>${adEsc(u.school_name || 'Not provided')}</td>
                <td class="muted">${adEsc(u.useremail)}</td>
                <td><span class="ad-pill ${tone}">${adEsc(u.role)}</span></td>
                <td class="muted">${adEsc(when)}</td>
                <td class="actions">${approveBtn} ${rejectBtn}</td>
            </tr>`;
        }).join('');
    } catch (error) {
        console.error('Error loading approvals:', error);
        showNotification('Error loading approvals', 'error');
    }
}

async function setAccountApproval(userId, action) {
    if (action === 'reject' && !confirm('Reject this account? The user will not be able to log in.')) return;
    try {
        const response = await fetch(`/admin/users/${userId}/${action}`, { method: 'POST' });
        const data = await response.json();
        if (data.success) {
            showNotification(action === 'approve' ? 'Account approved — the user can now log in.' : 'Account rejected.', 'success');
            loadApprovals();
        } else {
            showNotification('Error: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error updating approval:', error);
        showNotification('Error updating approval', 'error');
    }
}

// Global Prompt Management
function estimateTokensRough(text) {
    if (!text) return 0;
    return Math.max(0, Math.floor(text.length / 4));
}

// Subject-scoped chat prompts. Mathematics is the default prompt (both fields, as before
// subjects); other subjects only have their own teaching prompt, and the server adds the tool
// instructions to it. Empty = that subject uses the Mathematics prompt.
const RAG_DEFAULT_SUBJECT = 'Math';
let ragPromptCurrentSubject = RAG_DEFAULT_SUBJECT;
let ragPromptMaxTok = null;
let ragPromptSaved = { with_pdf: '', no_pdf: '' };

// [textarea id, estimate span id, counter id, API field, label]
const RAG_PROMPT_FIELDS = [
    ['rag-prompt-with-pdf', 'rag-est-with-pdf', 'rp-count-with-pdf', 'prompt_with_pdf', 'Prompt'],
    ['rag-prompt-no-pdf', 'rag-est-no-pdf', 'rp-count-no-pdf', 'prompt_no_pdf', 'When no PDF is uploaded'],
];

function ragPromptIsDefault() { return ragPromptCurrentSubject === RAG_DEFAULT_SUBJECT; }

function ragPromptSubjectLabel(subject) {
    const tab = document.querySelector(`.rp-tab[data-subject="${subject || ragPromptCurrentSubject}"]`);
    return tab ? tab.dataset.label : (subject || ragPromptCurrentSubject);
}

function ragPromptActiveFields() {
    return ragPromptIsDefault() ? RAG_PROMPT_FIELDS : RAG_PROMPT_FIELDS.slice(0, 1);
}

function ragPromptDirty() {
    const w = document.getElementById('rag-prompt-with-pdf');
    const n = document.getElementById('rag-prompt-no-pdf');
    if (w && w.value !== ragPromptSaved.with_pdf) return true;
    return ragPromptIsDefault() && n && n.value !== ragPromptSaved.no_pdf;
}

function showRagPromptTooLong(message) {
    const el = document.getElementById('rag-prompt-too-long');
    if (!el) return;
    el.textContent = message || '';
    el.classList.toggle('hidden', !message);
}

// Returns the fields over the token limit (and updates counters, meter and the message).
function updateRagAdminTokenEstimates() {
    const max = ragPromptMaxTok;
    const over = [];
    document.querySelectorAll('.rag-max-tok').forEach(el => { el.textContent = max != null ? max.toLocaleString() : '—'; });
    ragPromptActiveFields().forEach(([taId, estId, countId, , label]) => {
        const ta = document.getElementById(taId);
        const tokens = ta ? estimateTokensRough(ta.value) : 0;
        const tooLong = max != null && tokens > max;
        const est = document.getElementById(estId);
        if (est) est.textContent = tokens.toLocaleString();
        const count = document.getElementById(countId);
        if (count) count.classList.toggle('over', tooLong);
        if (taId === 'rag-prompt-with-pdf') {
            const bar = document.getElementById('rp-meter-with-pdf');
            if (bar) {
                const pct = max ? Math.min(100, Math.round(tokens * 100 / max)) : 0;
                bar.style.width = pct + '%';
                bar.classList.toggle('over', tooLong);
                bar.classList.toggle('warn', !tooLong && pct >= 85);
            }
        }
        if (tooLong) over.push({ label, tokens });
    });
    if (over.length) {
        showRagPromptTooLong(
            `This prompt is too long (~${over[0].tokens.toLocaleString()} tokens; the limit is ${max.toLocaleString()}). ` +
            'Please reduce the prompt size before saving. Nothing is cut off automatically.'
        );
    } else {
        showRagPromptTooLong('');
    }
    return over;
}

function onRagPromptInput() {
    updateRagAdminTokenEstimates();
    const statusEl = document.getElementById('rag-prompt-status');
    if (statusEl && ragPromptDirty()) statusEl.textContent = 'Unsaved changes.';
}

function renderRagSubjectStatuses(statuses) {
    document.querySelectorAll('.rp-tab').forEach(tab => {
        const st = (statuses || {})[tab.dataset.subject];
        const dot = tab.querySelector('.rp-dot');
        if (dot && st) dot.className = 'rp-dot' + (st === 'own' ? ' own' : st === 'default' ? ' default' : '');
        const active = tab.dataset.subject === ragPromptCurrentSubject;
        tab.classList.toggle('active', active);
        tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
}

function renderRagPromptHeader(data) {
    const label = ragPromptSubjectLabel();
    const isDefault = ragPromptIsDefault();
    const hasOwn = (data.sources || {}).prompt_with_pdf === 'subject';
    const set = (id, fn) => { const el = document.getElementById(id); if (el) fn(el); };
    set('rp-title', el => { el.textContent = isDefault ? 'Mathematics (default prompt)' : label; });
    set('rp-badge', el => {
        el.className = 'ad-pill ' + (isDefault ? '' : hasOwn ? 'green' : 'grey');
        el.textContent = isDefault ? 'Default' : hasOwn ? 'Own prompt' : 'Uses Mathematics';
    });
    set('rp-state', el => {
        el.textContent = isDefault
            ? (hasOwn ? 'Saved prompt in use.' : 'Built-in prompt in use (nothing saved yet).')
            : hasOwn ? `${label} chats use the prompt below, plus the tool instructions.`
                : `${label} has no prompt yet, so its chats use the Mathematics prompt. Write one below to give ${label} its own.`;
        if (data.updated_at) el.textContent += ' Last saved ' + new Date(data.updated_at).toLocaleString() + '.';
    });
    set('rp-math-note', el => el.classList.toggle('hidden', !isDefault));
    set('rp-tools-note', el => el.classList.toggle('hidden', isDefault));
    set('rp-advanced', el => { el.hidden = !isDefault; });
    set('rp-main-label', el => { el.textContent = isDefault ? 'Prompt when a PDF is uploaded' : `${label} teaching prompt`; });
    set('rag-prompt-with-pdf', el => {
        el.classList.toggle('font-mono', isDefault);
        el.placeholder = isDefault
            ? 'System instructions with placeholders {filename}, {page_info}, {thread_id}'
            : `Paste or write how the AI should teach ${label}. Leave empty to use the Mathematics prompt.`;
    });
    set('rp-reset', el => {
        el.querySelector('span').textContent = isDefault ? 'Reset to built-in default' : `Remove ${label} prompt`;
        el.disabled = !hasOwn;
    });
    set('rp-save', el => { el.querySelector('span').textContent = `Save ${isDefault ? 'Mathematics' : label} prompt`; });
}

function selectRagPromptSubject(subject) {
    if (subject === ragPromptCurrentSubject) return;
    if (ragPromptDirty() && !confirm(`You have unsaved changes for ${ragPromptSubjectLabel()}. Discard them?`)) return;
    ragPromptCurrentSubject = subject;
    renderRagSubjectStatuses(null);
    loadRagSystemPrompt();
}

async function loadRagSystemPrompt() {
    const statusEl = document.getElementById('rag-prompt-status');
    const subject = ragPromptCurrentSubject;
    try {
        const response = await fetch('/admin/prompt/rag?subject=' + encodeURIComponent(subject));
        const data = await response.json();
        if (!data.success) {
            showNotification('Error loading prompt: ' + data.error, 'error');
            return;
        }
        if (subject !== ragPromptCurrentSubject) return; // subject changed while loading
        ragPromptMaxTok = data.max_prompt_tokens != null ? data.max_prompt_tokens
            : (data.limits || {}).max_system_body_tokens_estimated;
        ragPromptSaved = { with_pdf: data.prompt_with_pdf || '', no_pdf: data.prompt_no_pdf || '' };
        document.getElementById('rag-prompt-with-pdf').value = ragPromptSaved.with_pdf;
        const noPdf = document.getElementById('rag-prompt-no-pdf');
        if (noPdf) noPdf.value = ragPromptSaved.no_pdf;
        renderRagSubjectStatuses(data.subject_statuses);
        renderRagPromptHeader(data);
        updateRagAdminTokenEstimates();
        if (statusEl) statusEl.textContent = '';
    } catch (error) {
        console.error('Error loading RAG prompt:', error);
        showNotification('Error loading prompt', 'error');
    }
}

async function saveRagSystemPrompt() {
    const over = updateRagAdminTokenEstimates();
    if (over.length) {
        showNotification('Prompt too long. Please reduce the prompt size before saving. Nothing was saved.', 'error');
        return;
    }
    const subject = ragPromptCurrentSubject;
    const label = ragPromptSubjectLabel();
    const body = { subject };
    ragPromptActiveFields().forEach(([taId, , , field]) => {
        const ta = document.getElementById(taId);
        if (ta) body[field] = ta.value;
    });
    if (!ragPromptIsDefault() && !body.prompt_with_pdf.trim()) {
        if (!confirm(`The ${label} prompt is empty. Save anyway? ${label} will use the Mathematics prompt.`)) return;
    }
    try {
        const response = await fetch('/admin/prompt/rag', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        const data = await response.json();
        if (data.success) {
            showNotification(`${label} prompt saved.`, 'success');
            loadRagSystemPrompt();
        } else {
            const msg = data.error || 'Save failed';
            if (data.code === 'RAG_PROMPT_TOO_LONG') {
                if (data.max_system_body_tokens_estimated != null) ragPromptMaxTok = data.max_system_body_tokens_estimated;
                updateRagAdminTokenEstimates();
                showRagPromptTooLong(msg);
            }
            showNotification(msg, 'error');
        }
    } catch (error) {
        console.error('Error saving RAG prompt:', error);
        showNotification('Error saving prompt', 'error');
    }
}

async function resetRagSystemPrompt() {
    const label = ragPromptSubjectLabel();
    const question = ragPromptIsDefault()
        ? 'Reset the Mathematics prompt to the built-in default? Subjects without their own prompt use it too.'
        : `Remove the ${label} prompt? ${label} chats will use the Mathematics prompt.`;
    if (!confirm(question)) return;
    try {
        const response = await fetch('/admin/prompt/rag?subject=' + encodeURIComponent(ragPromptCurrentSubject), { method: 'DELETE' });
        const data = await response.json();
        if (data.success) {
            showNotification(ragPromptIsDefault() ? 'Mathematics prompt reset to the built-in default.' : `${label} prompt removed.`, 'success');
            ragPromptSaved = { with_pdf: '', no_pdf: '' };
            loadRagSystemPrompt();
        } else {
            showNotification('Error: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error resetting RAG prompt:', error);
        showNotification('Error resetting prompt', 'error');
    }
}

// Coupon Management
async function loadCoupons() {
    try {
        const response = await fetch('/admin/coupons');
        const data = await response.json();

        if (data.success) {
            renderCouponsTable(data.coupons);
        } else {
            showNotification('Error loading coupons: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error loading coupons:', error);
        showNotification('Error loading coupons', 'error');
    }
}

function renderCouponsTable(coupons) {
    const tbody = document.getElementById('coupons-tbody');
    if (coupons.length === 0) {
        tbody.innerHTML = adEmptyRow(6, 'No coupons yet', 'Create a coupon to grant Pro or Pro Plus access.', { icon: 'fa-ticket-alt', cta: { label: 'Create Coupon', onclick: 'showCreateCouponModal()' } });
        return;
    }

    tbody.innerHTML = coupons.map(coupon => `
        <tr>
            <td class="strong"><span class="ad-code">${adEsc(coupon.code)}</span></td>
            <td><span class="ad-pill">${adEsc(String(coupon.subscription_tier || '').replace('_', ' '))}</span></td>
            <td>${coupon.used_count}</td>
            <td class="muted">${coupon.max_uses || 'Unlimited'}</td>
            <td><span class="ad-pill ${coupon.is_active ? 'green' : 'red'}">${coupon.is_active ? 'Active' : 'Inactive'}</span></td>
            <td class="actions">
                <button type="button" onclick="deleteCoupon(${coupon.id})" class="ad-icon-btn danger" title="Delete coupon" aria-label="Delete coupon ${adEsc(coupon.code)}"><i class="fas fa-trash"></i></button>
            </td>
        </tr>
    `).join('');
}

// Lesson Management
async function loadLessons() {
    try {
        const response = await fetch('/admin/lessons');
        const data = await response.json();

        if (data.success) {
            renderLessonsTable(data.lessons);
        } else {
            showNotification('Error loading lessons: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error loading lessons:', error);
        showNotification('Error loading lessons', 'error');
    }
}

function renderLessonsTable(lessons) {
    const tbody = document.getElementById('lessons-tbody');
    if (lessons.length === 0) {
        tbody.innerHTML = adEmptyRow(5, 'No lessons yet', 'Lessons appear here as soon as teachers create them.', { img: 'my-lessons.png' });
        return;
    }

    tbody.innerHTML = lessons.map(lesson => `
        <tr>
            <td class="id">${lesson.id}</td>
            <td class="strong">${adEsc(lesson.title)}</td>
            <td class="muted">${adEsc(lesson.teacher_name)}</td>
            <td class="muted">${new Date(lesson.created_at).toLocaleDateString()}</td>
            <td class="actions">
                <button type="button" onclick="deleteLesson(${lesson.id})" class="ad-icon-btn danger" title="Delete lesson" aria-label="Delete lesson ${adEsc(lesson.title)}"><i class="fas fa-trash"></i></button>
            </td>
        </tr>
    `).join('');
}

// Document Management
async function loadDocuments() {
    try {
        const response = await fetch('/admin/documents');
        const data = await response.json();

        if (data.success) {
            renderDocumentsTable(data.documents);
        } else {
            showNotification('Error loading documents: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error loading documents:', error);
        showNotification('Error loading documents', 'error');
    }
}

function renderDocumentsTable(documents) {
    const tbody = document.getElementById('documents-tbody');
    if (documents.length === 0) {
        tbody.innerHTML = adEmptyRow(6, 'No documents yet', 'PDFs uploaded for chat and lessons will be listed here.', { icon: 'fa-file-pdf' });
        return;
    }

    tbody.innerHTML = documents.map(doc => `
        <tr>
            <td class="id">${doc.id}</td>
            <td class="strong"><i class="fas fa-file-pdf" style="color:#dc2626;margin-right:8px;"></i>${adEsc(doc.file_name)}</td>
            <td class="muted">${adEsc(doc.username)}</td>
            <td class="muted">${formatFileSize(doc.file_size)}</td>
            <td class="muted">${new Date(doc.uploaded_at).toLocaleDateString()}</td>
            <td class="actions">
                <button type="button" onclick="deleteDocument(${doc.id})" class="ad-icon-btn danger" title="Delete document" aria-label="Delete ${adEsc(doc.file_name)}"><i class="fas fa-trash"></i></button>
            </td>
        </tr>
    `).join('');
}

// Utility functions
function formatFileSize(bytes) {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return Math.round(bytes / Math.pow(k, i) * 100) / 100 + ' ' + sizes[i];
}

function showNotification(message, type = 'info') {
    const toast = document.getElementById('notification-toast');
    const messageEl = document.getElementById('toast-message');
    const iconEl = document.getElementById('toast-icon');

    messageEl.textContent = message;

    const icons = { success: 'fa-check', error: 'fa-exclamation', warning: 'fa-exclamation-triangle', info: 'fa-info' };
    const kind = icons[type] ? type : 'info';
    toast.className = `ad-toast ${kind}`;
    iconEl.innerHTML = `<i class="fas ${icons[kind]}"></i>`;

    clearTimeout(showNotification._t);
    showNotification._t = setTimeout(() => {
        hideNotification();
    }, 5000);
}

function hideNotification() {
    document.getElementById('notification-toast').classList.add('hidden');
}

function closeModal(modalId) {
    document.getElementById(modalId).classList.add('hidden');
}

function openModal(modalId) {
    document.getElementById(modalId).classList.remove('hidden');
}

function renderPagination(containerId, data, loadFunction) {
    const container = document.getElementById(containerId);
    if (!container || data.total_pages <= 1) {
        if (container) container.innerHTML = '';
        return;
    }

    let html = '<div class="ad-pagination">';
    html += `<span>Showing ${(data.page - 1) * data.per_page + 1} to ${Math.min(data.page * data.per_page, data.total)} of ${data.total} results</span>`;
    html += '<div style="display:flex;gap:8px;">';
    html += `<button type="button" class="ad-btn ad-btn-outline ad-btn-sm" ${data.page > 1 ? `onclick="${loadFunction.name}(${data.page - 1})"` : 'disabled'}>Previous</button>`;
    html += `<button type="button" class="ad-btn ad-btn-outline ad-btn-sm" ${data.page < data.total_pages ? `onclick="${loadFunction.name}(${data.page + 1})"` : 'disabled'}>Next</button>`;
    html += '</div></div>';
    container.innerHTML = html;
}

// Create User
function showCreateUserModal() {
    // Reset form
    document.getElementById('create-user-form').reset();
    openModal('create-user-modal');
}

async function createUser(event) {
    event.preventDefault();

    const data = {
        username: document.getElementById('create-username').value.trim(),
        full_name: document.getElementById('create-full-name').value.trim(),
        school_name: document.getElementById('create-school-name').value.trim(),
        useremail: document.getElementById('create-email').value.trim(),
        password: document.getElementById('create-password').value,
        role: document.getElementById('create-role').value,
        class_standard: document.getElementById('create-class-standard').value.trim() || 'N/A',
        medium: document.getElementById('create-medium').value.trim() || 'N/A'
    };
    if (data.role === 'student' && data.class_standard === 'N/A') {
        // a student's grade decides which diagnostic they get
        showNotification('Class Standard (grade 1-12) is required for students', 'error');
        return;
    }

    try {
        const response = await fetch('/admin/users', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });

        const result = await response.json();

        if (result.success) {
            showNotification('User created successfully!', 'success');
            closeModal('create-user-modal');
            loadUsers(); // Refresh user list
        } else {
            showNotification('Error: ' + (result.error || 'Failed to create user'), 'error');
        }
    } catch (error) {
        console.error('Error creating user:', error);
        showNotification('Error creating user: ' + error.message, 'error');
    }
}

// Edit User
async function editUser(userId) {
    try {
        // Load user data directly by ID
        const response = await fetch(`/admin/users/${userId}`);
        const data = await response.json();

        if (data.success && data.user) {
            const user = data.user;
            document.getElementById('edit-user-id').value = user.id;
            document.getElementById('edit-username').value = user.username;
            document.getElementById('edit-full-name').value = user.full_name || user.username;
            document.getElementById('edit-school-name').value = user.school_name || '';
            document.getElementById('edit-school-name').required = Boolean(user.school_name);
            document.getElementById('edit-email').value = user.useremail;
            document.getElementById('edit-role').value = user.role;
            document.getElementById('edit-class-standard').value = user.class_standard || '';
            document.getElementById('edit-medium').value = user.medium || '';
            document.getElementById('edit-subscription-tier').value = user.subscription_tier || 'free';

            openModal('edit-user-modal');
        } else {
            showNotification('Error: ' + (data.error || 'User not found'), 'error');
        }
    } catch (error) {
        console.error('Error loading user:', error);
        showNotification('Error loading user: ' + error.message, 'error');
    }
}

async function updateUser(event) {
    event.preventDefault();

    const userId = document.getElementById('edit-user-id').value;
    const data = {
        username: document.getElementById('edit-username').value.trim(),
        full_name: document.getElementById('edit-full-name').value.trim(),
        school_name: document.getElementById('edit-school-name').value.trim(),
        useremail: document.getElementById('edit-email').value.trim(),
        role: document.getElementById('edit-role').value,
        class_standard: document.getElementById('edit-class-standard').value.trim() || 'N/A',
        medium: document.getElementById('edit-medium').value.trim() || 'N/A',
        subscription_tier: document.getElementById('edit-subscription-tier').value
    };

    try {
        const response = await fetch(`/admin/users/${userId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });

        const result = await response.json();

        if (result.success) {
            showNotification('User updated successfully!', 'success');
            closeModal('edit-user-modal');
            loadUsers(); // Refresh user list
        } else {
            showNotification('Error: ' + (result.error || 'Failed to update user'), 'error');
        }
    } catch (error) {
        console.error('Error updating user:', error);
        showNotification('Error updating user: ' + error.message, 'error');
    }
}

// Create Coupon
function showCreateCouponModal() {
    // Reset form
    document.getElementById('create-coupon-form').reset();
    openModal('create-coupon-modal');
}

async function createCoupon(event) {
    event.preventDefault();

    const code = document.getElementById('create-coupon-code').value.trim().toUpperCase();
    const data = {
        code: code,
        subscription_tier: document.getElementById('create-coupon-tier').value,
        description: document.getElementById('create-coupon-description').value.trim(),
        max_uses: document.getElementById('create-coupon-max-uses').value || null,
        expires_at: document.getElementById('create-coupon-expires').value || null
    };

    // Convert expires_at to ISO format if provided
    if (data.expires_at) {
        const date = new Date(data.expires_at);
        data.expires_at = date.toISOString();
    }

    // Convert max_uses to integer if provided
    if (data.max_uses) {
        data.max_uses = parseInt(data.max_uses);
    }

    try {
        const response = await fetch('/admin/coupons', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });

        const result = await response.json();

        if (result.success) {
            showNotification('Coupon created successfully!', 'success');
            closeModal('create-coupon-modal');
            loadCoupons(); // Refresh coupon list
        } else {
            showNotification('Error: ' + (result.error || 'Failed to create coupon'), 'error');
        }
    } catch (error) {
        console.error('Error creating coupon:', error);
        showNotification('Error creating coupon: ' + error.message, 'error');
    }
}

function changeUserPassword(userId) {
    const newPassword = prompt('Enter new password:');
    if (newPassword) {
        fetch(`/admin/users/${userId}/change-password`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ password: newPassword })
        })
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    showNotification('Password changed successfully!', 'success');
                } else {
                    showNotification('Error: ' + data.error, 'error');
                }
            });
    }
}

function deleteUser(userId) {
    if (!confirm('Are you sure you want to delete this user?')) return;

    fetch(`/admin/users/${userId}`, { method: 'DELETE' })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                showNotification('User deleted successfully!', 'success');
                loadUsers();
            } else {
                showNotification('Error: ' + data.error, 'error');
            }
        });
}

function deleteCoupon(couponId) {
    if (!confirm('Are you sure you want to delete this coupon?')) return;

    fetch(`/admin/coupons/${couponId}`, { method: 'DELETE' })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                showNotification('Coupon deleted successfully!', 'success');
                loadCoupons();
            } else {
                showNotification('Error: ' + data.error, 'error');
            }
        });
}

function deleteLesson(lessonId) {
    if (!confirm('Are you sure you want to delete this lesson?')) return;

    fetch(`/admin/lessons/${lessonId}`, { method: 'DELETE' })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                showNotification('Lesson deleted successfully!', 'success');
                loadLessons();
            } else {
                showNotification('Error: ' + data.error, 'error');
            }
        });
}

function deleteDocument(docId) {
    if (!confirm('Are you sure you want to delete this document?')) return;

    fetch(`/admin/documents/${docId}`, { method: 'DELETE' })
        .then(r => r.json())
        .then(data => {
            if (data.success) {
                showNotification('Document deleted successfully!', 'success');
                loadDocuments();
            } else {
                showNotification('Error: ' + data.error, 'error');
            }
        });
}

// LLM Provider Management
async function loadLLMProvider() {
    try {
        const response = await fetch('/admin/settings/llm-provider');
        const data = await response.json();

        if (data.success) {
            const provider = data.provider || 'openai';
            document.getElementById('provider-openai').checked = provider === 'openai';
            document.getElementById('provider-groq').checked = provider === 'groq';
        } else {
            showNotification('Error loading LLM provider: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error loading LLM provider:', error);
        showNotification('Error loading LLM provider', 'error');
    }
}

// Load LLM settings
async function loadLLMSettings() {
    try {
        const response = await fetch('/admin/settings/llm');
        const data = await response.json();

        if (data.success) {
            const settings = data.settings;

            // Set active provider
            document.querySelector(`input[name="active-provider"][value="${settings.active_provider}"]`).checked = true;

            // OpenAI settings
            if (settings.openai_api_key_set) {
                document.getElementById('openai-key-status').textContent = '✓ Key is set';
                document.getElementById('openai-key-status').classList.add('text-green-600');
            } else {
                document.getElementById('openai-key-status').textContent = '⚠ Not set';
                document.getElementById('openai-key-status').classList.add('text-yellow-600');
            }
            document.getElementById('openai-default-model').value = settings.openai_default_model;
            document.getElementById('openai-allow-user-selection').checked = settings.openai_allow_user_model_selection;

            // Groq settings
            if (settings.groq_api_key_set) {
                document.getElementById('groq-key-status').textContent = '✓ Key is set';
                document.getElementById('groq-key-status').classList.add('text-green-600');
            } else {
                document.getElementById('groq-key-status').textContent = '⚠ Not set';
                document.getElementById('groq-key-status').classList.add('text-yellow-600');
            }
            document.getElementById('groq-default-model').value = settings.groq_default_model;
            document.getElementById('groq-allow-user-selection').checked = settings.groq_allow_user_model_selection;
            document.getElementById('rag-answer-quality-gate').checked = settings.rag_answer_quality_gate_enabled !== false;
        }
    } catch (error) {
        console.error('Error loading LLM settings:', error);
    }
}

// Save LLM settings
async function saveLLMSettings() {
    const activeProvider = document.querySelector('input[name="active-provider"]:checked');

    if (!activeProvider) {
        showNotification('Please select an active provider', 'warning');
        return;
    }

    const settings = {
        active_provider: activeProvider.value,
        openai_api_key: document.getElementById('openai-api-key').value.trim(),
        openai_default_model: document.getElementById('openai-default-model').value,
        openai_allow_user_model_selection: document.getElementById('openai-allow-user-selection').checked,
        groq_api_key: document.getElementById('groq-api-key').value.trim(),
        groq_default_model: document.getElementById('groq-default-model').value,
        groq_allow_user_model_selection: document.getElementById('groq-allow-user-selection').checked,
        rag_answer_quality_gate_enabled: document.getElementById('rag-answer-quality-gate').checked
    };

    // Only include API keys if they were provided (non-empty)
    if (!settings.openai_api_key) {
        delete settings.openai_api_key;
    }
    if (!settings.groq_api_key) {
        delete settings.groq_api_key;
    }

    try {
        const response = await fetch('/admin/settings/llm', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(settings)
        });

        const data = await response.json();

        if (data.success) {
            showNotification('LLM settings saved successfully!', 'success');
            // Clear password fields
            document.getElementById('openai-api-key').value = '';
            document.getElementById('groq-api-key').value = '';
            // Reload settings to update status
            loadLLMSettings();
        } else {
            showNotification('Error saving settings: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error saving LLM settings:', error);
        showNotification('Error saving LLM settings', 'error');
    }
}

// Legacy function for backward compatibility
async function saveLLMProvider() {
    const selectedProvider = document.querySelector('input[name="llm-provider"]:checked');

    if (!selectedProvider) {
        showNotification('Please select a provider', 'warning');
        return;
    }

    try {
        const response = await fetch('/admin/settings/llm-provider', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider: selectedProvider.value })
        });

        const data = await response.json();

        if (data.success) {
            showNotification(`LLM provider set to ${data.provider.toUpperCase()} successfully!`, 'success');
        } else {
            showNotification('Error saving provider: ' + data.error, 'error');
        }
    } catch (error) {
        console.error('Error saving LLM provider:', error);
        showNotification('Error saving LLM provider', 'error');
    }
}

// Initialize dashboard on load
document.addEventListener('DOMContentLoaded', function () {
    loadDashboardStats();
    const today = document.getElementById('adTodayLabel');
    if (today) today.textContent = new Date().toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
    // Deep links (/admin/#users) from the sidebar on Load Testing / LLM Telemetry, and reloads
    const initial = location.hash.slice(1);
    if (initial && initial !== 'dashboard' && document.getElementById(initial + '-section')) showSection(initial);
});
window.addEventListener('hashchange', function () {
    const h = location.hash.slice(1);
    if (h && document.getElementById(h + '-section')) showSection(h);
});
