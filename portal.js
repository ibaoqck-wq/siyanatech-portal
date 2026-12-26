(() => {
'use strict';

const byId = (id) => document.getElementById(id);
const choose = (ar, en) => currentLang === 'ar' ? ar : en;
const value = (id) => byId(id).value.trim();
const routePart = encodeURIComponent;
const reportRoles = new Set(['admin', 'ops_mgr', 'auditor']);
const ticketPhases = new Map([
    ['قيد المعالجة الميدانية', 'pending'], ['تحت الإجراء', 'pending'],
    ['بانتظار مراجعة المشرف', 'review'], ['بانتظار مراجعة المفتش', 'review'],
    ['مغلق ومعتمد نهائياً', 'closed'], ['مغلق من المفتش', 'closed'],
]);
const allowedTabs = {
    dashboard: ['admin', 'ops_mgr', 'auditor'],
    admin: ['admin', 'supervisor', 'coordinator', 'inspector'],
    supervisor: ['admin', 'ops_mgr', 'supervisor', 'coordinator'],
    inspector: ['admin', 'ops_mgr', 'inspector', 'coordinator'],
    audit: ['admin', 'ops_mgr', 'auditor'],
    users: ['admin'],
    regions: ['admin', 'ops_mgr', 'inspector', 'supervisor', 'coordinator', 'tech', 'auditor'],
    tech: ['admin', 'ops_mgr', 'tech'],
};
const tabLabels = {
    dashboard: ['لوحة التحكم', 'Dashboard', 'fa-chart-pie'],
    admin: ['إنشاء بلاغ', 'New ticket', 'fa-file-circle-plus'],
    supervisor: ['بوابة المشرف', 'Supervisor', 'fa-user-check'],
    inspector: ['بوابة المفتش', 'Inspector', 'fa-clipboard-check'],
    audit: ['سجل التدقيق', 'Audit log', 'fa-shield-virus'],
    users: ['إدارة الحسابات', 'Accounts', 'fa-users-gear'],
    regions: ['المدارس والمناطق', 'Regions and schools', 'fa-building-columns'],
    tech: ['بوابة الفنيين', 'Technicians', 'fa-helmet-safety'],
};
const roles = {
    admin: ['مدير النظام', 'System administrator'],
    ops_mgr: ['مدير التشغيل', 'Operations manager'],
    inspector: ['المفتش العام', 'General inspector'],
    supervisor: ['مشرف الصيانة', 'Maintenance supervisor'],
    coordinator: ['منسق العمليات', 'Operations coordinator'],
    tech: ['الفني الميداني', 'Field technician'],
    auditor: ['مراقب التدقيق', 'Auditor'],
};
const statusLabels = new Map([
    ['قيد المعالجة الميدانية', 'Field work in progress'], ['تحت الإجراء', 'In progress'],
    ['بانتظار مراجعة المشرف', 'Awaiting supervisor review'],
    ['بانتظار مراجعة المفتش', 'Awaiting inspector review'],
    ['مغلق ومعتمد نهائياً', 'Closed and approved'], ['مغلق من المفتش', 'Closed by the inspector'],
]);
const showStatus = (status) => currentLang === 'ar' ? status : statusLabels.get(status) || status;
const noData = () => Object.create(null);
const originalLanguage = new WeakMap();
let currentLang = 'ar';
let currentUser = null;
let csrfToken = '';
let mfaRequired = false;
let mfaEnabled = false;
let enrollment = null;
let regions = noData();
let tickets = [];
let users = [];
let auditLogs = [];
let activeTab = '';
let generation = 0;
let pendingTicket = null;
let refreshGeneration = 0;
let imageGeneration = 0;
let base64ImageTemp = '';
let techBase64Temp = noData();
let techDrafts = noData();
let techImageGeneration = noData();
let imageInvoker = null;
let assignment = null;
let assignmentGeneration = 0;
let editingUser = null;
const LOGOUT_PENDING_KEY = 'siyana:logout-pending';
let logoutPending = readLogoutPending();
let logoutCsrf = '';
let logoutInProgress = false;
let loginLocked = false;
let sessionRotation = null;

function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, (character) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;',
    })[character]);
}

function actionArguments(...args) {
    return `data-args="${escapeHTML(JSON.stringify(args))}"`;
}

function getRoleTitle(role) {
    return Object.hasOwn(roles, role) ? choose(...roles[role]) : role;
}

function safeImage(url) {
    return typeof url === 'string' && /^\/api\/tickets\/[A-Za-z0-9][A-Za-z0-9._-]{0,63}\/image\/(report|technician)$/.test(url)
        ? url : '';
}

function getUsers() { return users; }
function getRegions() { return regions; }
function getTickets() { return tickets; }

function showDevice(device) {
    if (currentLang === 'ar') return device;
    return Array.from(byId('deviceType').options).find((option) => option.value === device)?.dataset.english || device;
}

function populateSelect(select, emptyValue, emptyLabel, entries) {
    const selected = select.value;
    select.replaceChildren(new Option(emptyLabel, emptyValue), ...entries.map((entry) => new Option(entry, entry)));
    if (entries.includes(selected)) select.value = selected;
}

function ticketRouting(ticket) {
    const label = ticket.assignedTechName || choose('لم يُسند بعد', 'Unassigned');
    const reason = ticket.rejectionReason ? `<p class="text-xs text-rose-800 font-semibold">
        ${choose('سبب الإعادة للفني', 'Reason returned to technician')} · ${escapeHTML(ticket.rejectionReason)}</p>` : '';
    return `<p class="text-xs text-slate-700 font-semibold">${choose('الفني المسؤول', 'Assigned technician')} · ${escapeHTML(label)}</p>${reason}`;
}

const apiErrors = {
    mfa_code_required: ['أدخل رمز تطبيق المصادقة.', 'Enter the code from your authenticator.'],
    invalid_credentials: ['تحقّق من اسم المستخدم وكلمة المرور ورمز التحقق.', 'Check your username, password and verification code.'],
    invalid_code: ['رمز التحقق غير صحيح أو استُخدم. جرّب رمزًا جديدًا.', 'The verification code is invalid or was used. Try a fresh code.'],
    invalid_mfa_code: ['رمز التحقق غير صحيح أو استُخدم. جرّب رمزًا جديدًا.', 'The verification code is invalid or was used. Try a fresh code.'],
    mfa_required: ['فعّل المصادقة الثنائية لحسابك أولًا.', 'Set up two-factor authentication first.'],
    mfa_setup_required: ['فعّل المصادقة الثنائية لحسابك أولًا.', 'Set up two-factor authentication first.'],
    authentication_required: ['انتهت جلسة العمل. سجّل الدخول من جديد.', 'Your session expired. Sign in again.'],
    invalid_csrf: ['تغيّرت الجلسة. أعد فتح البوابة قبل المحاولة.', 'Your session changed. Reopen the portal before retrying.'],
    unauthorized: ['انتهت جلسة العمل. سجّل الدخول من جديد.', 'Your session expired. Sign in again.'],
    forbidden: ['هذه العملية تتطلب صلاحية أخرى.', 'You do not have permission for this operation.'],
    not_found: ['السجل المطلوب غير متاح لك أو لم يعد موجودًا.', 'The record is unavailable to you or no longer exists.'],
    rate_limited: ['تم بلوغ حد المحاولات. انتظر قليلًا ثم حاول.', 'Too many attempts. Wait before trying again.'],
    try_again_later: ['تم بلوغ حد المحاولات. انتظر قليلًا ثم حاول.', 'Too many attempts. Wait before trying again.'],
    conflict: ['تغيّر السجل أثناء العمل. حدّث القائمة وراجع التغييرات قبل المحاولة.', 'This record changed. Refresh the list and review the changes before retrying.'],
    duplicate_ticket: ['يوجد بلاغ مفتوح للمدرسة ونوع العطل.', 'There is already an open ticket for this school and device type.'],
    duplicate_order_id: ['رقم أمر العمل مستخدم. اختر رقمًا مختلفًا.', 'This order number is already in use. Choose another one.'],
    duplicate_name: ['الاسم مسجل بالفعل.', 'That name already exists.'],
    invalid_input: ['راجع الحقول المطلوبة وصيغها.', 'Check the required fields and their formats.'],
    image_invalid: ['تعذّر قبول الصورة. اختر ملف JPEG أو PNG أو WebP صالحًا.', 'Choose a valid JPEG, PNG or WebP image.'],
    password_policy: ['اختر كلمة مرور طويلة تستوفي سياسة الحساب.', 'Use a long password that meets the account policy.'],
    invalid_password: ['تتطلب كلمة المرور من 14 إلى 128 حرفًا.', 'Passwords must contain 14 to 128 characters.'],
    invalid_username: ['استخدم اسمًا من 3 إلى 64 حرفًا لاتينيًا أو رقمًا، ويمكن إضافة النقطة والشرطة والشرطة السفلية.', 'Use 3 to 64 Latin characters or digits. Periods, hyphens and underscores may also be used.'],
    username_taken: ['اسم المستخدم محجوز لحساب آخر.', 'This username belongs to another account.'],
    cannot_change_own_account: ['يمكنك تغيير كلمة مرورك من أمان الحساب.', 'Use Account security to change your own password.'],
    network: ['تعذّر الاتصال بالخادم. تحقّق من الشبكة وأعد المحاولة.', 'Could not reach the server. Check your connection and retry.'],
    timeout: ['انتهت مهلة الاتصال. تحقّق من النتيجة قبل تكرار الإجراء.', 'The request timed out. Check the outcome before repeating the action.'],
};
const statusErrors = {401:'unauthorized', 403:'forbidden', 404:'not_found', 409:'conflict', 413:'image_invalid', 429:'rate_limited'};

class ApiError extends Error {
    constructor(code, status = 0) {
        super(code);
        this.status = status;
    }
}

async function api(path, options = {}) {
    const { method = 'GET', json, csv, csrf = csrfToken } = options;
    const headers = { Accept: csv ? 'text/csv' : 'application/json' };
    if (json !== undefined) headers['Content-Type'] = 'application/json';
    if (method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12_000);
    try {
        const response = await fetch(path, {
            method, headers, body: json === undefined ? undefined : JSON.stringify(json),
            credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal,
        });
        if (!response.ok) {
            const body = await response.json().catch(() => null);
            const fallback = statusErrors[response.status] || (response.status < 500 ? 'invalid_input' : 'network');
            throw new ApiError(body?.error || fallback, response.status);
        }
        return csv ? await response.blob() : await response.json();
    } catch (error) {
        if (error instanceof ApiError) throw error;
        throw new ApiError(controller.signal.aborted ? 'timeout' : 'network');
    } finally {
        clearTimeout(timeout);
    }
}

function showToast(message, type = 'success') {
    const toast = document.createElement('div');
    const color = { success: 'bg-emerald-700', error: 'bg-rose-700', info: 'bg-indigo-700' }[type];
    toast.className = `toast-notification ${color} text-white px-5 py-3.5 rounded-2xl shadow-2xl text-sm font-bold`;
    toast.setAttribute('role', type === 'error' ? 'alert' : 'status');
    toast.textContent = message;
    const container = byId('toast-container');
    while (container.childElementCount >= 3) container.firstElementChild.remove();
    container.append(toast);
    setTimeout(() => toast.remove(), type === 'error' ? 7500 : 3500);
}

function showError(error) {
    const label = Object.hasOwn(apiErrors, error.message) ? apiErrors[error.message]
        : apiErrors[statusErrors[error.status] || 'invalid_input'];
    if (error.status === 401 && currentUser && !['invalid_credentials', 'invalid_code', 'invalid_mfa_code'].includes(error.message)) {
        clearSession();
        showLogin();
    }
    showToast(choose(...label), 'error');
}

function syncConnectionStatus() {
    const status = byId('network-status');
    if (!status) return;
    const offline = !navigator.onLine;
    status.hidden = !offline;
    status.classList.toggle('hidden', !offline);
    status.textContent = offline ? choose(
        'الاتصال غير متاح. أعد الاتصال قبل إرسال التغييرات.',
        'You are offline. Reconnect before submitting changes.'
    ) : '';
    renderLogoutStatus();
}

function readLogoutPending() {
    try { return sessionStorage.getItem(LOGOUT_PENDING_KEY) === '1'; }
    catch (_) { return false; }
}

function rememberLogoutPending(pending) {
    logoutPending = pending;
    try {
        if (pending) sessionStorage.setItem(LOGOUT_PENDING_KEY, '1');
        else sessionStorage.removeItem(LOGOUT_PENDING_KEY);
    } catch (_) {
        // The lock still applies in this page when tab storage is unavailable.
    }
}

function renderLogoutStatus() {
    const status = byId('logout-status');
    const retry = byId('logout-retry');
    status.hidden = !logoutPending;
    status.textContent = logoutPending ? choose(
        'أُغلقت مساحة العمل على هذا الجهاز. لا يزال إنهاء الجلسة على الخادم قيد التأكيد.',
        'The workspace was closed on this device. Server sign-out is still pending.'
    ) : '';
    retry.hidden = !logoutPending;
    retry.disabled = logoutInProgress || !navigator.onLine;
    if (loginLocked !== logoutPending) {
        loginLocked = logoutPending;
        for (const id of ['login-user', 'login-pass', 'login-otp', 'login-submit']) byId(id).disabled = loginLocked;
    }
}

function clearSession() {
    ++generation;
    ++refreshGeneration;
    ++assignmentGeneration;
    byId('app-wrapper').removeAttribute('aria-busy');
    currentUser = null;
    csrfToken = '';
    mfaRequired = false;
    mfaEnabled = false;
    enrollment = null;
    regions = noData();
    tickets = [];
    users = [];
    auditLogs = [];
    techBase64Temp = noData();
    techDrafts = noData();
    techImageGeneration = noData();
    pendingTicket = null;
    assignment = null;
    editingUser = null;
    activeTab = '';
    byId('ticketForm').reset();
    byId('newUsername').form?.reset();
    byId('toast-container').replaceChildren();
    byId('app-wrapper').classList.add('hidden');
    byId('login-pass').value = '';
    if (byId('login-otp')) byId('login-otp').value = '';
    for (const id of ['ticket-search', 'ticket-status-filter', 'newRegionNameInput']) {
        if (byId(id)) byId(id).value = '';
    }
    for (const id of ['selectRegion', 'selectSchool', 'newRegion', 'techRegionFilter']) byId(id).replaceChildren();
    for (const id of ['stat-total', 'stat-pending', 'stat-completed', 'stat-issue']) byId(id).textContent = '0';
    for (const id of ['recent-tickets-table', 'supervisor-tickets-container', 'inspector-tickets-container',
        'users-table-body', 'audit-table-body', 'excel-database-list', 'tech-tickets-container', 'user-role-badge']) {
        byId(id)?.replaceChildren();
    }
    for (const id of ['account-dialog', 'assignment-dialog', 'user-edit-dialog', 'imageModal']) {
        const dialog = byId(id);
        if (dialog?.open) dialog.close();
        if (id !== 'imageModal') dialog?.replaceChildren();
    }
    byId('modalImg').removeAttribute('src');
    clearImage();
}

function showLogin() {
    byId('app-wrapper').classList.add('hidden');
    byId('login-screen').classList.remove('hidden');
}

function acceptSession(session) {
    currentUser = session.user;
    csrfToken = session.csrfToken || '';
    mfaRequired = Boolean(session.mfaRequired);
    mfaEnabled = Boolean(session.mfaEnabled);
}

function showWorkspace() {
    byId('login-screen').classList.add('hidden');
    byId('app-wrapper').classList.remove('hidden');
    byId('user-role-badge').textContent = `${currentUser.name} (${getRoleTitle(currentUser.role)})`;
    updateNavigation();
    if (mfaRequired) {
        for (const tab of Object.keys(allowedTabs)) byId(`tab-${tab}`).classList.add('hidden');
        openAccount();
        return;
    }
    if (!activeTab || !allowedTabs[activeTab]?.includes(currentUser.role)) {
        activeTab = currentUser.role === 'tech' ? 'tech'
            : Object.keys(allowedTabs).find((tab) => allowedTabs[tab].includes(currentUser.role));
    }
    switchTab(activeTab);
}

async function reloadWorkspace() {
    if (!currentUser || mfaRequired) return;
    const request = ++refreshGeneration;
    byId('app-wrapper').setAttribute('aria-busy', 'true');
    try {
        const requests = [api('/api/regions'), api('/api/tickets')];
        if (currentUser.role === 'admin') requests.push(api('/api/users'));
        if (reportRoles.has(currentUser.role)) requests.push(api('/api/audit'));
        const [regionResponse, ticketResponse, ...extra] = await Promise.all(requests);
        if (request !== refreshGeneration || !currentUser) return;
        regions = Object.assign(noData(), regionResponse.regions);
        tickets = ticketResponse.tickets.map((ticket) => ({
            ...ticket, image: safeImage(ticket.image), techImage: safeImage(ticket.techImage),
        }));
        users = currentUser.role === 'admin' ? extra.shift().users : [];
        auditLogs = reportRoles.has(currentUser.role) ? extra[0].logs : [];
        initRegionDropdowns();
        updateSchoolsDropdown();
        initTechRegionFilter();
        renderActiveTab();
    } finally {
        if (request === refreshGeneration) {
            byId('app-wrapper').removeAttribute('aria-busy');
        }
    }
}

async function hydrateSession() {
    if (logoutPending) {
        showLogin();
        renderLogoutStatus();
        return;
    }
    const now = generation;
    const response = await api('/api/auth/session');
    if (now !== generation) return;
    if (!response.user) {
        showLogin();
        return;
    }
    acceptSession(response);
    showWorkspace();
    await reloadWorkspace();
}

async function handleLogin(event) {
    if (logoutPending) return;
    const current = generation;
    const body = {username: value('login-user'), password: byId('login-pass').value};
    if (byId('login-otp')?.value) body.code = value('login-otp');
    let response;
    try {
        response = await api('/api/auth/login', {method: 'POST', json: body});
        if (!response.user) throw new ApiError('invalid_credentials');
    } catch (error) {
        if (current !== generation) return;
        if (error.message === 'mfa_code_required') {
            byId('login-otp-field').hidden = false;
            byId('login-otp').focus();
            showToast(choose(...apiErrors.mfa_code_required), 'info');
            return;
        }
        if (error.status === 401 && !currentUser) throw new ApiError('invalid_credentials');
        throw error;
    }
    if (current !== generation) return;
    clearSession();
    acceptSession(response);
    byId('login-otp-field').hidden = true;
    showWorkspace();
    showToast(choose(`مرحبًا بك، ${currentUser.name}`, `Welcome, ${currentUser.name}`), 'info');
    await reloadWorkspace();
}

async function logout() {
    logoutCsrf = csrfToken;
    rememberLogoutPending(true);
    clearSession();
    byId('login-user').value = '';
    showLogin();
    renderLogoutStatus();
    byId('logout-status').focus();
    await finishLogout();
}

function finishLocalLogout() {
    logoutCsrf = '';
    rememberLogoutPending(false);
    renderLogoutStatus();
    byId('login-user').focus();
    showToast(choose('تم تسجيل الخروج.', 'Signed out.'), 'info');
}

async function finishLogout(refreshSession = false) {
    if (!logoutPending || logoutInProgress || !navigator.onLine || (!logoutCsrf && !refreshSession)) return;
    logoutInProgress = true;
    renderLogoutStatus();
    try {
        // If a password or MFA change is already finishing, end the session it issued.
        const rotated = await sessionRotation?.catch(() => null);
        let token = rotated?.csrfToken || logoutCsrf;
        if (!token || refreshSession) {
            const session = await api('/api/auth/session');
            if (!session.user) {
                finishLocalLogout();
                return;
            }
            token = session.csrfToken;
        }
        await api('/api/auth/logout', {method: 'POST', json: {}, csrf: token});
        finishLocalLogout();
    } catch (error) {
        if (error.status === 401) finishLocalLogout();
        // A changed token requires an explicit retry; do not automatically sign out a newly opened session.
        else if (error.message === 'invalid_csrf') logoutCsrf = '';
    } finally {
        logoutInProgress = false;
        renderLogoutStatus();
    }
}

function retryLogout() {
    return finishLogout(true);
}

function toggleLanguage() {
    currentLang = currentLang === 'ar' ? 'en' : 'ar';
    document.documentElement.dir = currentLang === 'ar' ? 'rtl' : 'ltr';
    document.documentElement.lang = currentLang;
    for (const label of document.querySelectorAll('#lang-btn-text, [data-language-label]')) {
        label.textContent = choose('English', 'العربية');
    }
    for (const [flag, attribute] of [['data-i18n', 'textContent'], ['data-i18n-label', 'aria-label'],
        ['data-i18n-placeholder', 'placeholder'], ['data-i18n-alt', 'alt']]) {
        for (const element of document.querySelectorAll(`[${flag}]`)) {
            const label = translations[currentLang][element.getAttribute(flag)];
            if (label && attribute === 'textContent') element.textContent = label;
            else if (label) element.setAttribute(attribute, label);
        }
    }
    for (const [flag, attribute] of [['data-english', 'textContent'], ['data-english-label', 'aria-label'],
        ['data-english-placeholder', 'placeholder']]) {
        for (const element of document.querySelectorAll(`[${flag}]`)) {
            if (!originalLanguage.has(element)) originalLanguage.set(element, new Map());
            const originals = originalLanguage.get(element);
            if (!originals.has(attribute)) originals.set(attribute,
                attribute === 'textContent' ? element.textContent : element.getAttribute(attribute));
            const label = choose(originals.get(attribute), element.getAttribute(flag));
            if (attribute === 'textContent') element.textContent = label;
            else if (label !== null) element.setAttribute(attribute, label);
            else element.removeAttribute(attribute);
        }
    }
    syncConnectionStatus();
    if (!currentUser) return;
    byId('user-role-badge').textContent = `${currentUser.name} (${getRoleTitle(currentUser.role)})`;
    updateNavigation();
    initRegionDropdowns();
    updateSchoolsDropdown();
    initTechRegionFilter();
    if (activeTab) switchTab(activeTab);
    if (byId('account-dialog')?.open) renderAccount();
    if (byId('assignment-dialog')?.open) renderAssignment();
    if (byId('user-edit-dialog')?.open) renderEditUser();
}

function updateNavigation() {
    const nav = byId('nav-tabs-container');
    nav.replaceChildren();
    if (mfaRequired) return;
    for (const [tab, roleList] of Object.entries(allowedTabs)) {
        if (!roleList.includes(currentUser.role)) continue;
        const [ar, en, icon] = tabLabels[tab];
        const button = document.createElement('button');
        button.id = `btn-${tab}`;
        button.type = 'button';
        button.className = 'portal-tab px-3 py-2 rounded-xl text-xs font-bold flex items-center gap-1.5';
        button.dataset.action = 'switchTab';
        button.dataset.args = JSON.stringify([tab]);
        const decoration = document.createElement('i');
        decoration.className = `fa-solid ${icon}`;
        decoration.setAttribute('aria-hidden', 'true');
        button.append(decoration, choose(ar, en));
        nav.append(button);
    }
}

function switchTab(tab) {
    if (mfaRequired || !allowedTabs[tab]?.includes(currentUser?.role)) return;
    activeTab = tab;
    for (const name of Object.keys(allowedTabs)) {
        byId(`tab-${name}`).classList.toggle('hidden', name !== tab);
        const button = byId(`btn-${name}`);
        if (button) button.setAttribute('aria-current', name === tab ? 'page' : 'false');
    }
    renderActiveTab();
}

function renderActiveTab() {
    if (!currentUser || mfaRequired || !activeTab) return;
    const render = {
        dashboard: renderDashboard, supervisor: renderSupervisorTickets, inspector: renderInspectorTickets,
        users: renderUsersList, audit: renderAuditLogs, regions: renderExcelDatabaseView, tech: renderTechTickets,
    }[activeTab];
    render?.();
}

function filterTickets(collection) {
    // The search control invokes this action without a collection.
    if (!Array.isArray(collection)) {
        renderActiveTab();
        return;
    }
    const phrase = byId('ticket-search')?.value.trim().toLocaleLowerCase() || '';
    const status = byId('ticket-status-filter')?.value || '';
    return collection.filter((ticket) => {
        const phraseMatches = !phrase || [ticket.id, ticket.region, ticket.school, ticket.device, ticket.supervisor, ticket.completedBy]
            .some((field) => String(field ?? '').toLocaleLowerCase().includes(phrase));
        const statusMatches = !status || ticket.status === status || ticketPhases.get(ticket.status) === status;
        return phraseMatches && statusMatches;
    });
}

async function loadData() {
    await reloadWorkspace();
    showToast(choose('تم تحديث البيانات.', 'Records refreshed.'), 'info');
}

async function save(method, path, json, success, done) {
    const current = generation;
    await api(path, {method, json});
    if (current !== generation || !currentUser) return;
    done?.();
    showToast(success);
    await reloadWorkspace();
}

async function handleCreateUser(event) {
    const body = {
        username: value('newUsername'), password: byId('newPass').value, name: value('newName'),
        role: value('newRole'), region: value('newRegion') || 'ALL',
    };
    await save('POST', '/api/users', body, choose('أُنشئ حساب الموظف.', 'Account created.'), () => event.target.reset());
}

async function deleteUser(username) {
    if (!confirm(choose(`هل تريد إيقاف حساب ${username}؟`, `Deactivate ${username}?`))) return;
    await save('DELETE', `/api/users/${routePart(username)}`, {}, choose('أُوقف الحساب.', 'Account deactivated.'));
}

function editUser(username) {
    editingUser = users.find((user) => user.username === username);
    if (!editingUser || username === currentUser.username) return;
    renderEditUser();
    byId('user-edit-dialog').showModal();
}

function renderEditUser() {
    const {username, name, role, region, active} = editingUser;
    const roleOptions = Object.keys(roles).map((key) => `<option value="${key}" ${role === key ? 'selected' : ''}>${getRoleTitle(key)}</option>`).join('');
    const regionOptions = Object.keys(regions).map((key) => `<option value="${escapeHTML(key)}" ${region === key ? 'selected' : ''}>${escapeHTML(key)}</option>`).join('');
    byId('user-edit-dialog').innerHTML = `<h2 id="user-edit-title">${choose('تعديل حساب', 'Edit account')} <bdi>${escapeHTML(username)}</bdi></h2>
        <form class="account-section" data-action="saveUserEdit" data-event="submit">
            <label for="edit-name">${choose('الاسم الظاهر', 'Display name')}</label>
            <input id="edit-name" value="${escapeHTML(name)}" maxlength="100" required>
            <label for="edit-role">${choose('الدور', 'Role')}</label>
            <select id="edit-role">${roleOptions}</select>
            <label for="edit-region">${choose('النطاق', 'Region')}</label>
            <select id="edit-region"><option value="ALL">${choose('جميع المناطق', 'All regions')}</option>${regionOptions}</select>
            <label for="edit-password">${choose('كلمة مرور بديلة عند الحاجة', 'Replacement password, if needed')}</label>
            <input id="edit-password" type="password" autocomplete="new-password" minlength="14" maxlength="128">
            <label for="edit-account-active"><input id="edit-account-active" type="checkbox" ${active ? 'checked' : ''}>
                ${choose('الحساب نشط', 'Account active')}</label>
            <button type="submit">${choose('حفظ الحساب', 'Save account')}</button>
            <button type="button" data-action="closeUserEdit">${choose('إلغاء', 'Cancel')}</button>
        </form>`;
}

function closeUserEdit() {
    byId('user-edit-dialog').close();
}

async function saveUserEdit() {
    const role = value('edit-role');
    const body = {name: value('edit-name'), role, region: role === 'admin' ? 'ALL' : value('edit-region'),
        active: byId('edit-account-active').checked};
    const password = byId('edit-password').value;
    if (password) body.password = password;
    await save('PATCH', `/api/users/${routePart(editingUser.username)}`, body,
        choose('حُفظت صلاحيات الحساب.', 'Account settings saved.'), closeUserEdit);
}

function openAccount() {
    if (!currentUser) return;
    renderAccount();
    if (!byId('account-dialog').open) byId('account-dialog').showModal();
}

function renderAccount() {
    const dialog = byId('account-dialog');
    if (!dialog) throw new Error('Account dialog unavailable');
    const safeQr = typeof enrollment?.qr === 'string' && /^data:image\/png;base64,[A-Za-z0-9+/]+=*$/.test(enrollment.qr)
        ? enrollment.qr : '';
    dialog.innerHTML = `<h2 id="account-title">${choose('أمان الحساب', 'Account security')}</h2>
        ${!mfaRequired ? `<button type="button" data-action="closeAccount">${choose('إغلاق', 'Close')}</button>`
            : `<button type="button" data-action="logout">${choose('تسجيل الخروج', 'Sign out')}</button>`}
        <section class="account-section">
            <h3>${choose('المصادقة الثنائية', 'Two-factor authentication')}</h3>
            ${mfaEnabled
                ? `<p>${choose('المصادقة الثنائية مفعّلة.', 'Two-factor authentication is enabled.')}</p>`
                : enrollment
                    ? `<p>${choose('امسح الرمز بتطبيق المصادقة أو أدخل المفتاح يدويًا، ثم اكتب الرمز الحالي.',
                        'Scan the code with your authenticator or enter the key manually, then enter the current code.')}</p>
                        ${safeQr ? `<img src="${escapeHTML(safeQr)}" width="160" height="160" alt="${choose('رمز إعداد المصادقة', 'Authenticator setup QR code')}">` : ''}
                        <p><bdi>${escapeHTML(enrollment.secret)}</bdi></p>
                        <form data-action="confirmMfa" data-event="submit">
                            <label for="enroll-code">${choose('رمز التحقق الحالي', 'Current verification code')}</label>
                            <input id="enroll-code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required>
                            <button type="submit">${choose('تفعيل المصادقة', 'Enable authentication')}</button>
                        </form>`
                    : `<p>${choose('اربط حسابك بتطبيق مصادقة لطلب رمز عند الدخول.',
                        'Link an authenticator to require a code at sign-in.')}</p>
                        <button type="button" data-action="prepareMfa">${choose('إعداد المصادقة الثنائية', 'Set up two-factor authentication')}</button>`}
        </section>
        ${mfaRequired ? '' : `<section class="account-section">
            <h3>${choose('تغيير كلمة المرور', 'Change password')}</h3>
            <form data-action="changePassword" data-event="submit">
                <label for="current-password">${choose('كلمة المرور الحالية', 'Current password')}</label>
                <input id="current-password" type="password" autocomplete="current-password" required>
                <label for="new-password">${choose('كلمة المرور الجديدة', 'New password')}</label>
                <input id="new-password" type="password" autocomplete="new-password" minlength="14" maxlength="128" required>
                <button type="submit">${choose('حفظ كلمة المرور', 'Save password')}</button>
            </form>
        </section>`}`;
}

function closeAccount() {
    if (!mfaRequired) byId('account-dialog').close();
}

async function prepareMfa() {
    const current = generation;
    const started = await api('/api/auth/mfa/setup', {method: 'POST', json: {}});
    if (current !== generation || !currentUser || !byId('account-dialog').open) return;
    enrollment = started;
    renderAccount();
    byId('enroll-code').focus();
}

async function confirmMfa() {
    const current = generation;
    const response = await rotateSession('/api/auth/mfa/confirm', {code: value('enroll-code')});
    if (current !== generation || !currentUser) return;
    acceptSession(response);
    enrollment = null;
    closeAccount();
    showWorkspace();
    showToast(choose('تم تفعيل المصادقة الثنائية.', 'Two-factor authentication enabled.'));
    await reloadWorkspace();
}

async function changePassword() {
    const current = generation;
    const response = await rotateSession('/api/auth/password', {
        currentPassword: byId('current-password').value, newPassword: byId('new-password').value,
    });
    if (current !== generation || !currentUser) return;
    acceptSession(response);
    closeAccount();
    showToast(choose('تم تغيير كلمة المرور وإنهاء الجلسات الأخرى.', 'Password changed and other sessions signed out.'));
}

async function rotateSession(path, json) {
    const request = api(path, {method: 'POST', json});
    sessionRotation = request;
    try {
        const response = await request;
        if (logoutPending) logoutCsrf = response.csrfToken || logoutCsrf;
        return response;
    } finally {
        if (sessionRotation === request) sessionRotation = null;
    }
}

function newRequestId() {
    return [...crypto.getRandomValues(new Uint8Array(16))]
        .map((number) => number.toString(16).padStart(2, '0')).join('');
}

async function createTicket(event) {
    const form = event.target;
    const body = {
        id: value('orderNumberInput'), region: value('selectRegion'), school: value('selectSchool'),
        device: value('deviceType'), supervisor: value('supervisorName'), sla: value('slaLevel'),
    };
    if (!body.id) delete body.id;
    if (base64ImageTemp) body.image = base64ImageTemp;
    const signature = JSON.stringify(body);
    if (pendingTicket?.signature !== signature) pendingTicket = {signature, requestId: newRequestId()};
    body.requestId = pendingTicket.requestId;
    try {
        await api('/api/tickets', {method: 'POST', json: body});
    } catch (error) {
        if (error.message !== 'duplicate_ticket') throw error;
        const confirmed = confirm(choose(
            'يوجد بلاغ مفتوح لهذه المدرسة ونوع العطل. هل تريد إنشاء بلاغ آخر؟',
            'An open ticket already exists for this school and device type. Create another anyway?'
        ));
        if (!confirmed) return;
        await api('/api/tickets', {method: 'POST', json: {...body, allowDuplicate: true}});
    }
    pendingTicket = null;
    form.reset();
    clearImage();
    showToast(choose('أُرسل البلاغ إلى فريق المنطقة.', 'Ticket sent to the regional team.'));
    const next = {admin: 'dashboard', supervisor: 'supervisor', coordinator: 'supervisor', inspector: 'inspector'};
    await reloadWorkspace();
    switchTab(next[currentUser?.role]);
}

function ticketPath(id) { return `/api/tickets/${routePart(id)}`; }

async function requestTicketAction(id, action, fields = {}) {
    const ticket = tickets.find((entry) => entry.id === id);
    if (!ticket) throw new ApiError('not_found', 404);
    try {
        await api(`${ticketPath(id)}/action`, {method: 'POST', json: {action, version: ticket.version, ...fields}});
    } catch (error) {
        if (error.status === 409) await reloadWorkspace().catch(() => {});
        throw error;
    }
}

async function updateTicketWithTechReport(id, status) {
    const comment = byId(`tech-comment-${id}`).value.trim();
    const image = techBase64Temp[id];
    await requestTicketAction(id, status === 'بانتظار مراجعة المشرف' ? 'tech_submit' : 'tech_progress',
        image ? {comment, image} : {comment});
    delete techDrafts[id];
    delete techBase64Temp[id];
    showToast(choose('حُفظ تقرير الفني.', 'Technician report saved.'));
    await reloadWorkspace();
}

async function supervisorApproveTicket(id) {
    await requestTicketAction(id, 'supervisor_approve');
    showToast(choose('اعتُمد البلاغ وأُرسل إلى المفتش.', 'Ticket approved and sent to the inspector.'));
    await reloadWorkspace();
}

async function rejectTicketBackToTech(id) {
    const reason = prompt(choose('أدخل سبب إعادة البلاغ إلى الفني.', 'Enter the reason for returning the ticket.'));
    if (!reason?.trim()) return;
    await requestTicketAction(id, 'supervisor_reject', {reason: reason.trim()});
    showToast(choose('أُعيد البلاغ إلى الفني.', 'Ticket returned to the technician.'));
    await reloadWorkspace();
}

async function inspectorCloseTicket(id) {
    await requestTicketAction(id, 'inspector_close');
    showToast(choose('أُغلق البلاغ واعتمد نهائيًا.', 'Ticket closed and finally approved.'));
    await reloadWorkspace();
}

async function assignTechnician(id) {
    const attempt = ++assignmentGeneration;
    const result = await api(`${ticketPath(id)}/technicians`);
    if (attempt !== assignmentGeneration || !currentUser) return;
    assignment = {ticket: tickets.find((ticket) => ticket.id === id), technicians: result.technicians};
    if (!assignment.ticket) throw new ApiError('not_found', 404);
    renderAssignment();
    byId('assignment-dialog').showModal();
}

function renderAssignment() {
    const {ticket, technicians} = assignment;
    const options = technicians.map((tech) => `<option value="${escapeHTML(tech.username)}"
        ${tech.username === ticket.assignedTech ? 'selected' : ''}>${escapeHTML(tech.name)}</option>`).join('');
    byId('assignment-dialog').innerHTML = `<h2 id="assignment-title">${choose('إسناد البلاغ إلى فني', 'Assign a technician')}</h2>
        <form data-action="saveAssignment" data-event="submit">
            <label for="assignment-tech">${choose('الفني المسؤول', 'Assigned technician')}</label>
            <select id="assignment-tech"><option value="">${choose('دون إسناد', 'Unassigned')}</option>${options}</select>
            <button type="submit">${choose('حفظ الإسناد', 'Save assignment')}</button>
            <button type="button" data-action="closeAssignment">${choose('إلغاء', 'Cancel')}</button>
        </form>`;
}

function closeAssignment() {
    byId('assignment-dialog').close();
}

async function saveAssignment() {
    const username = value('assignment-tech');
    await requestTicketAction(assignment.ticket.id, 'assign_technician', {username, version: assignment.ticket.version});
    closeAssignment();
    showToast(choose('حُفظ إسناد البلاغ.', 'Assignment saved.'));
    await reloadWorkspace();
}

const regionsPath = '/api/regions';
const regionPath = (name) => `${regionsPath}/${routePart(name)}`;
const schoolsPath = (name) => `${regionPath(name)}/schools`;
const schoolPath = (region, name) => `${schoolsPath(region)}/${routePart(name)}`;

async function handleAddNewRegion(event) {
    const name = value('newRegionNameInput');
    if (!name) return;
    await save('POST', regionsPath, {name}, choose('أُضيفت المنطقة.', 'Region added.'), () => event.target.reset());
}

async function handleRenameRegion(oldName) {
    const name = prompt(choose('أدخل الاسم الجديد للمنطقة.', 'Enter the new region name.'), oldName)?.trim();
    if (name && name !== oldName) await save('PATCH', regionPath(oldName), {name}, choose('حُفظ اسم المنطقة.', 'Region renamed.'));
}

async function handleDeleteRegion(name) {
    if (confirm(choose(`هل تريد أرشفة منطقة ${name}؟ ستُحفظ البلاغات السابقة.`, `Archive region ${name}? Existing work orders will be retained.`))) {
        await save('DELETE', regionPath(name), {}, choose('أُرشفت المنطقة.', 'Region archived.'));
    }
}

async function handleAddNewSchool(event, region) {
    const name = event.target.querySelector('input').value.trim();
    if (name) await save('POST', schoolsPath(region), {name}, choose('أُضيفت المدرسة.', 'School added.'));
}

async function handleEditSchool(region, index) {
    const previous = regions[region]?.[index];
    if (!previous) return;
    const name = prompt(choose('أدخل بيانات المدرسة المحدثة.', 'Enter the updated school name.'), previous)?.trim();
    if (name && name !== previous) {
        await save('PATCH', schoolPath(region, previous), {name}, choose('حُفظت بيانات المدرسة.', 'School updated.'));
    }
}

async function handleDeleteSchool(region, index) {
    const name = regions[region]?.[index];
    if (name && confirm(choose(`هل تريد أرشفة مدرسة ${name}؟ ستُحفظ البلاغات السابقة.`, `Archive school ${name}? Existing work orders will be retained.`))) {
        await save('DELETE', schoolPath(region, name), {}, choose('أُرشفت المدرسة.', 'School archived.'));
    }
}

async function exportTicketsCSV() {
    const current = generation;
    const query = new URLSearchParams();
    if (byId('ticket-search')?.value) query.set('q', value('ticket-search'));
    const status = byId('ticket-status-filter')?.value;
    if (status) query.set('status', status);
    const blob = await api(`/api/tickets.csv?${query}`, {csv: true});
    if (current !== generation || !currentUser) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `SiyanaTech_${new Date().toISOString().slice(0, 10)}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast(choose('صُدّر ملف CSV.', 'CSV report downloaded.'));
}

async function compressedPhoto(file) {
    const maxBytes = 10 * 1024 * 1024;
    if (!file || file.size < 1 || file.size > maxBytes || !/^image\/(jpeg|png|webp|heic|heif)$/.test(file.type)) {
        throw new ApiError('image_invalid');
    }
    const url = URL.createObjectURL(file);
    try {
        const image = new Image();
        await new Promise((resolve, reject) => {
            image.onload = resolve;
            image.onerror = () => reject(new ApiError('image_invalid'));
            image.src = url;
        });
        const {naturalWidth, naturalHeight} = image;
        if (!naturalWidth || !naturalHeight || naturalWidth * naturalHeight > 40_000_000) throw new ApiError('image_invalid');
        const scale = Math.min(1, 800 / Math.max(naturalWidth, naturalHeight));
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(naturalWidth * scale));
        canvas.height = Math.max(1, Math.round(naturalHeight * scale));
        const context = canvas.getContext('2d');
        context.fillStyle = '#fff';
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.drawImage(image, 0, 0, canvas.width, canvas.height);
        return canvas.toDataURL('image/jpeg', 0.76);
    } finally {
        URL.revokeObjectURL(url);
    }
}

async function handleImageUpload(input) {
    if (!input.files?.length) return;
    const selected = ++imageGeneration;
    try {
        const image = await compressedPhoto(input.files[0]);
        if (selected !== imageGeneration) return;
        base64ImageTemp = image;
        byId('imagePreview').src = image;
        byId('imagePreviewContainer').classList.remove('hidden');
    } finally {
        input.value = '';
    }
}

function clearImage() {
    ++imageGeneration;
    base64ImageTemp = '';
    byId('ticketFileCamera').value = '';
    byId('ticketFileGallery').value = '';
    byId('imagePreview').removeAttribute('src');
    byId('imagePreviewContainer').classList.add('hidden');
}

async function handleTechImageUpload(input, id) {
    if (!input.files?.length) return;
    const current = generation;
    const selected = (techImageGeneration[id] || 0) + 1;
    techImageGeneration[id] = selected;
    try {
        const image = await compressedPhoto(input.files[0]);
        if (current === generation && techImageGeneration[id] === selected) {
            techBase64Temp[id] = image;
            renderTechTickets();
        }
    } finally {
        input.value = '';
    }
}

function clearTechImage(id) {
    techImageGeneration[id] = (techImageGeneration[id] || 0) + 1;
    delete techBase64Temp[id];
    renderTechTickets();
}

function openImageModal(src, event) {
    if (!safeImage(src)) return;
    imageInvoker = event?.target.closest('[data-action="openImageModal"]');
    byId('modalImg').src = src;
    byId('imageModal').showModal();
}

function closeImageModal() {
    byId('imageModal').close();
}

function registerEvents() {
    const actions = {
        handleLogin, toggleLanguage, logout, retryLogout, switchTab, openAccount, closeAccount, prepareMfa, confirmMfa, changePassword,
        createTicket, handleImageUpload, clearImage, updateSchoolsDropdown, loadData, filterTickets, exportTicketsCSV,
        assignTechnician, closeAssignment, saveAssignment, supervisorApproveTicket, rejectTicketBackToTech, inspectorCloseTicket,
        handleCreateUser, deleteUser, editUser, closeUserEdit, saveUserEdit, handleAddNewRegion, handleRenameRegion, handleDeleteRegion,
        handleAddNewSchool, handleEditSchool, handleDeleteSchool, renderTechTickets, handleTechImageUpload, clearTechImage,
        updateTicketWithTechReport, openImageModal, closeImageModal,
    };
    const busy = new WeakSet();
    for (const type of ['click', 'change', 'input', 'submit']) {
        document.addEventListener(type, async (event) => {
            const node = event.target.closest?.('[data-action]');
            if (!node || (node.dataset.event || 'click') !== type) return;
            const key = node.dataset.action;
            if (!Object.hasOwn(actions, key)) return;
            if (type === 'submit') event.preventDefault();
            const control = type === 'submit' ? event.submitter : node;
            if (busy.has(node)) return;
            let args;
            try { args = JSON.parse(node.dataset.args || '[]'); } catch (_) { return; }
            if (!Array.isArray(args)) return;
            if (node.dataset.pass === 'event') args.unshift(event);
            if (node.dataset.pass === 'element') args.unshift(node);
            if (key === 'openImageModal') args.push(event);
            const previous = control?.disabled;
            busy.add(node);
            if (control?.matches('button, input[type="submit"]')) control.disabled = true;
            try {
                await actions[key](...args);
            } catch (error) {
                showError(error);
            } finally {
                busy.delete(node);
                if (control?.matches('button, input[type="submit"]')) control.disabled = previous;
            }
        });
    }
    document.addEventListener('input', ({target}) => {
        if (target.dataset.ticketDraft) techDrafts[target.dataset.ticketDraft] = target.value;
    });
    document.addEventListener('keydown', (event) => {
        if (['Enter', ' '].includes(event.key) && event.target.matches('[role="button"][data-action="openImageModal"]')) {
            event.preventDefault();
            event.target.click();
        }
    });
    byId('imageModal').addEventListener('close', () => {
        byId('modalImg').removeAttribute('src');
        imageInvoker?.focus();
        imageInvoker = null;
    });
    byId('account-dialog').addEventListener('cancel', (event) => {
        if (mfaRequired) event.preventDefault();
    });
    byId('account-dialog').addEventListener('close', () => {
        enrollment = null;
        byId('account-dialog').replaceChildren();
    });
    byId('assignment-dialog').addEventListener('close', () => {
        assignment = null;
        byId('assignment-dialog').replaceChildren();
    });
    byId('user-edit-dialog').addEventListener('close', () => {
        editingUser = null;
        byId('user-edit-dialog').replaceChildren();
    });
    window.addEventListener('online', () => {
        syncConnectionStatus();
        void finishLogout();
    });
    window.addEventListener('offline', syncConnectionStatus);
    window.addEventListener('pagehide', () => {
        clearSession();
        showLogin();
    });
    window.addEventListener('pageshow', ({persisted}) => {
        if (persisted) hydrateSession().catch(showError);
    });
}

const translations = {
    ar: {
        login_heading: "تسجيل الدخول",
        login_help: "استخدم الحساب الذي خصصه لك مسؤول الشركة.",
        login_otp: "رمز التحقق",
        login_roles_title: "أدوار فريق التشغيل",
        role_admin: "مدير النظام",
        role_ops_mgr: "مدير التشغيل",
        role_inspector: "المفتش العام",
        role_supervisor: "مشرف الصيانة",
        role_coordinator: "منسق العمليات",
        role_tech: "الفني الميداني",
        role_auditor: "مراقب التدقيق",
        skip_to_content: "انتقل إلى المحتوى",
        portal_sections: "أقسام البوابة",
        account_security: "أمان الحساب",
        dashboard_title: "لوحة التحكم",
        ticket_search: "ابحث برقم الأمر أو المدرسة أو نوع العطل",
        ticket_status_filter: "حالة أمر العمل",
        filter_all: "جميع الحالات",
        data_table: "جدول البيانات",
        attachment_preview: "معاينة الصورة المرفقة",
        clear_attachment: "إزالة الصورة",
        close_dialog: "إغلاق",
        pwa_install: "تثبيت البوابة",
        portal_footer: "SiyanaTech Enterprise — جميع الحقوق محفوظة © 2026 | Enterprise Grade System",
        app_title: "SiyanaTech Enterprise",
        login_sub: "نظام إدارة الصيانة والأعمال الميدانية المؤسسي",
        label_username: "اسم المستخدم",
        label_password: "كلمة المرور",
        btn_login: "تسجيل الدخول",
        btn_logout: "خروج",
        stat_total: "إجمالي أمور العمل",
        stat_pending: "قيد المعالجة الميدانية",
        stat_review: "بانتظار الاعتماد والمراجعة",
        stat_closed: "مغلق ومعتمد نهائياً",
        table_title: "سجل التذاكر وأوامر العمل الميدانية",
        btn_export: "تصدير تقرير Excel",
        btn_refresh: "تحديث",
        th_order_no: "رقم أمر العمل",
        th_image: "صورة التكت",
        th_region: "المنطقة",
        th_school: "المدرسة والرمز",
        th_device: "نوع العطل",
        th_sla: "مستوى SLA",
        th_status: "الحالة",
        th_date: "التاريخ",
        tab_upload_title: "إنشاء ورفع أمر عمل جديد",
        tab_upload_sub: "أدخل بيانات البلاغ بدقة مع ربطه بالمنطقة، المدرسة، والأولوية الزمنية SLA",
        label_order_number: "رقم أمر العمل (Work Order No):",
        label_sla_level: "مستوى الأولوية والمهلة (SLA):",
        label_attach_image: "إرفاق صورة التكت الميداني:",
        btn_camera: "تصوير بالكاميرا مباشرة",
        btn_gallery: "رفع صورة من المعرض",
        label_select_region: "اختر المنطقة:",
        label_select_school: "اختر المدرسة والرمز:",
        label_device_type: "نوع العطل / الجهاز",
        label_reporter_name: "اسم المُبلغ (المشرف/المنسق/المفتش)",
        btn_send_ticket: "إرسال التكت لفني المنطقة مع فحص التكرار",
        supervisor_tab_title: "بوابة المشرف والمنسق (اعتماد وتوزيع البلاغات)",
        supervisor_tab_sub: "مراجعة تقارير الفنيين الميدانية، اعتماد الإنجاز المرحلي أو إعادة التكت للفني",
        inspector_tab_title: "بوابة المفتش العام (المراجعة النهائية والإغلاق)",
        inspector_tab_sub: "الموافقة النهائية لإغلاق التكّتات بعد مراجعة تقارير الفني والمشرف",
        users_tab_title: "إدارة حسابات النظام والصلاحيات المؤسسية",
        users_tab_sub: "إضافة وتعطيل وإدارة المستخدمين وفق مصفوفة RBAC ذات الـ 7 أدوار",
        audit_tab_title: "سجل التدقيق الأمني والعمليات (Audit Log)",
        audit_tab_sub: "سجل خادمي يوثق تسجيل الدخول والتغييرات وعمليات النظام بصلاحيات عرض محددة",
        schools_tab_title: "قاعدة بيانات وإدارة المدارس والمناطق",
        schools_tab_sub: "استعراض وإدارة المدارس والرموز الرسمية الموزعة على القطاعات الميدانية",
        tech_tab_title: "بوابة التنفيذ الميداني للفنيين",
        tech_tab_sub: "تصفح بلاغات المنطقة المتوجه إليها، معالجة الأعطال، رفع الصور، وتسجيل تقارير الإنجاز",
        label_heading_to: "المنطقة المتوجه لها:"
    },
    en: {
        login_heading: "Sign in",
        login_help: "Use the account assigned by your company administrator.",
        login_otp: "Verification code",
        login_roles_title: "Operations team roles",
        role_admin: "System administrator",
        role_ops_mgr: "Operations manager",
        role_inspector: "General inspector",
        role_supervisor: "Maintenance supervisor",
        role_coordinator: "Operations coordinator",
        role_tech: "Field technician",
        role_auditor: "Auditor",
        skip_to_content: "Skip to content",
        portal_sections: "Portal sections",
        account_security: "Account security",
        dashboard_title: "Dashboard",
        ticket_search: "Search by order number, school or issue",
        ticket_status_filter: "Work order status",
        filter_all: "All statuses",
        data_table: "Data table",
        attachment_preview: "Attachment preview",
        clear_attachment: "Remove photo",
        close_dialog: "Close",
        pwa_install: "Install the portal",
        portal_footer: "SiyanaTech Enterprise — All rights reserved © 2026 | Enterprise Grade System",
        app_title: "SiyanaTech Enterprise",
        login_sub: "Enterprise Field Maintenance & Operations Management",
        label_username: "Username",
        label_password: "Password",
        btn_login: "Sign in",
        btn_logout: "Logout",
        stat_total: "Total Work Orders",
        stat_pending: "Field In-Progress",
        stat_review: "Awaiting Approval",
        stat_closed: "Closed & Approved",
        table_title: "Field Work Orders Log",
        btn_export: "Export Excel Report",
        btn_refresh: "Refresh Data",
        th_order_no: "Work Order No",
        th_image: "Ticket Image",
        th_region: "Region",
        th_school: "School & Code",
        th_device: "Device Issue",
        th_sla: "SLA Level",
        th_status: "Status",
        th_date: "Created Date",
        tab_upload_title: "Create New Work Order",
        tab_upload_sub: "Enter ticket data accurately linked with region, school, and SLA priority",
        label_order_number: "Main Work Order Number:",
        label_sla_level: "Priority and SLA deadline:",
        label_attach_image: "Attach Field Ticket Image:",
        btn_camera: "Capture via Camera",
        btn_gallery: "Upload from Gallery",
        label_select_region: "Select Region:",
        label_select_school: "Select School & Code:",
        label_device_type: "Device / Issue Category",
        label_reporter_name: "Reporter Name (Supervisor/Inspector/Coordinator)",
        btn_send_ticket: "Submit Work Order with Duplicate Check",
        supervisor_tab_title: "Supervisor & Coordinator Portal",
        supervisor_tab_sub: "Review field technician reports, approve progress or reject back to tech",
        inspector_tab_title: "General Inspector Portal (Final Closure)",
        inspector_tab_sub: "Final review & official closure after supervisor verification",
        users_tab_title: "User Management & RBAC Permissions",
        users_tab_sub: "Create and manage system accounts based on 7 RBAC roles",
        audit_tab_title: "Security and operations audit log",
        audit_tab_sub: "Server-side record of sign-ins, changes and operations with restricted access",
        schools_tab_title: "Schools & Regions Management Database",
        schools_tab_sub: "View and manage official school codes distributed across sectors",
        tech_tab_title: "Field Technician Execution Portal",
        tech_tab_sub: "View sector tickets, execute repairs, upload proof photos, and submit reports",
        label_heading_to: "Heading to Sector:"
    }
};

function renderUsersList() {
    let users = getUsers();
    let tbody = document.getElementById('users-table-body');
    if (!tbody) return;

    let html = '';
    users.forEach(u => {
        const regDisplay = (u.region === 'ALL' || !u.region) ? choose('جميع المناطق', 'All regions') : u.region;
        html += `
            <tr class="hover:bg-slate-50 transition">
                <td class="p-3 font-mono font-bold text-indigo-700">${escapeHTML(u.username)}</td>
                <td class="p-3 font-bold text-slate-800">${escapeHTML(u.name)}</td>
                <td class="p-3"><span class="bg-indigo-50 text-indigo-800 border border-indigo-100 px-2 py-0.5 rounded-md text-[10px] font-bold">${escapeHTML(getRoleTitle(u.role))}</span></td>
                <td class="p-3 font-bold text-slate-600">${escapeHTML(regDisplay)}</td>
                <td class="p-3">
                    <span>${u.active ? choose('نشط', 'Active') : choose('موقوف', 'Inactive')}</span>
                    ${u.username === currentUser.username ? `<span> · ${choose('حسابك', 'Your account')}</span>` : `
                        <button type="button" data-action="editUser" ${actionArguments(u.username)} class="text-indigo-700 font-bold">${choose('تعديل', 'Edit')}</button>
                        ${u.active ? `<button type="button" data-action="deleteUser" ${actionArguments(u.username)} class="text-rose-700 font-bold">${choose('إيقاف', 'Deactivate')}</button>` : ''}
                    `}
                </td>
            </tr>
        `;
    });
    tbody.innerHTML = html;
}


function renderAuditLogs() {
    let logs = auditLogs;
    let tbody = document.getElementById('audit-table-body');
    if (!tbody) return;

    let html = '';
    if (logs.length === 0) {
        html = `<tr><td colspan="5" class="p-6 text-center text-slate-400">${choose('لا توجد سجلات أمنية مسجلة حالياً', 'No audit events yet.')}</td></tr>`;
    } else {
        logs.slice(0, 50).forEach(log => {
            html += `
                <tr class="hover:bg-slate-50 transition">
                    <td class="p-3 text-slate-500">${escapeHTML(log.timestamp)}</td>
                    <td class="p-3 font-bold text-indigo-700">${escapeHTML(log.username)} (${escapeHTML(log.role)})</td>
                    <td class="p-3 font-bold text-slate-800">${escapeHTML(log.eventType)}</td>
                    <td class="p-3 font-mono text-indigo-600">${escapeHTML(log.orderId)}</td>
                    <td class="p-3 text-slate-600">${escapeHTML(log.details)}</td>
                </tr>
            `;
        });
    }
    tbody.innerHTML = html;
}


function initRegionDropdowns() {
    const names = Object.keys(getRegions());
    populateSelect(byId('selectRegion'), '', choose('— اختر المنطقة —', '— Select region —'), names);
    populateSelect(byId('newRegion'), 'ALL', choose('جميع المناطق', 'All regions'), names);
}


function updateSchoolsDropdown() {
    populateSelect(byId('selectSchool'), '', choose('— اختر المدرسة —', '— Select school —'),
        getRegions()[byId('selectRegion').value] || []);
}


function renderDashboard() {
    let tickets = getTickets();
    let total = tickets.length;
    let pending = tickets.filter(t => t.status === 'قيد المعالجة الميدانية' || t.status === 'تحت الإجراء').length;
    let completed = tickets.filter(t => t.status === 'بانتظار مراجعة المشرف' || t.status === 'بانتظار مراجعة المفتش').length;
    let closed = tickets.filter(t => t.status === 'مغلق ومعتمد نهائياً' || t.status === 'مغلق من المفتش').length;

    document.getElementById('stat-total').textContent = total;
    document.getElementById('stat-pending').textContent = pending;
    document.getElementById('stat-completed').textContent = completed;
    document.getElementById('stat-issue').textContent = closed;

    let tableHtml = '';
    if (filterTickets(tickets).length === 0) {
        tableHtml = `<tr><td colspan="8" class="p-6 text-center text-slate-400">${choose('لا توجد تذاكر مطابقة للعرض الحالي', 'No tickets match the current view.')}</td></tr>`;
    } else {
        filterTickets(tickets).forEach(t => {
            let badgeColor = 'bg-amber-100 text-amber-800';
            if (t.status === 'بانتظار مراجعة المشرف') badgeColor = 'bg-blue-100 text-blue-800';
            if (t.status === 'بانتظار مراجعة المفتش') badgeColor = 'bg-indigo-100 text-indigo-800';
            if (t.status.includes('مغلق')) badgeColor = 'bg-emerald-100 text-emerald-800';

            let slaColor = 'bg-slate-100 text-slate-700';
            if (t.sla === 'Critical') slaColor = 'bg-rose-100 text-rose-800 font-bold';
            if (t.sla === 'High') slaColor = 'bg-orange-100 text-orange-800 font-bold';

            let imgThumb = t.image ? `<img src="${escapeHTML(t.image)}" role="button" tabindex="0" alt="${choose('عرض صورة البلاغ', 'View ticket image')}" loading="lazy" data-action="openImageModal" ${actionArguments(t.image)} class="w-10 h-10 rounded-lg object-cover cursor-pointer hover:opacity-80 border shadow-2xs">` : `<span class="text-[10px] text-slate-400">${choose('بدون صورة', 'No photo')}</span>`;

            tableHtml += `
                <tr class="hover:bg-slate-50 transition">
                    <td class="p-3.5 font-mono font-bold text-indigo-700"><bdi>${escapeHTML(t.id)}</bdi></td>
                    <td class="p-3.5">${imgThumb}</td>
                    <td class="p-3.5 font-semibold text-slate-800">${escapeHTML(t.region)}</td>
                    <td class="p-3.5 font-bold text-slate-800">${escapeHTML(t.school)}</td>
                    <td class="p-3.5 text-slate-600">${escapeHTML(showDevice(t.device))}</td>
                    <td class="p-3.5"><span class="px-2 py-0.5 rounded-md text-[10px] ${slaColor}">${escapeHTML(t.sla || 'Medium')}</span></td>
                    <td class="p-3.5"><span class="px-2.5 py-1 rounded-full text-[10px] font-bold ${badgeColor}">${escapeHTML(showStatus(t.status))}</span></td>
                    <td class="p-3.5 text-slate-400">${escapeHTML(t.date)}</td>
                </tr>
            `;
        });
    }
    document.getElementById('recent-tickets-table').innerHTML = tableHtml;
}


function renderSupervisorTickets() {
    let tickets = getTickets().filter(t => t.status === 'بانتظار مراجعة المشرف' || t.status === 'قيد المعالجة الميدانية' || t.status === 'بانتظار مراجعة المفتش' || t.status.includes('مغلق'));
    let container = document.getElementById('supervisor-tickets-container');
    let html = '';

    if (tickets.length === 0) {
        html = `<div class="col-span-full bg-white p-12 rounded-3xl text-center text-slate-400 border border-slate-200">
            <i class="fa-solid fa-clipboard-question text-4xl mb-3 text-slate-300"></i>
            <p class="text-xs font-bold">${choose('لا توجد بلاغات بانتظار مراجعة المشرف/المنسق حالياً', 'No tickets in the supervisor view.')}</p>
        </div>`;
    } else {
        tickets.forEach(t => {
            let badgeColor = 'bg-blue-100 text-blue-800';
            if (t.status.includes('مغلق')) badgeColor = 'bg-emerald-100 text-emerald-800';

            let imgBox = t.image ? `<img src="${escapeHTML(t.image)}" role="button" tabindex="0" alt="${choose('عرض صورة البلاغ', 'View ticket image')}" loading="lazy" data-action="openImageModal" ${actionArguments(t.image)} class="w-full h-28 object-cover rounded-xl cursor-pointer border mb-2">` : '';
            let techReportBox = (t.techComment || t.techImage) ? `
                <div class="bg-indigo-50/70 p-3 rounded-2xl border border-indigo-100 space-y-2">
                    <p class="text-[11px] font-bold text-indigo-900"><i class="fa-solid fa-helmet-safety ml-1"></i> ${choose('تنفيذ الفني', 'Technician')} (${escapeHTML(t.completedBy || choose('غير محدد', 'Unspecified'))}):</p>
                    ${t.techComment ? `<p class="text-xs text-slate-700 bg-white p-2 rounded-xl border border-slate-100">${escapeHTML(t.techComment)}</p>` : ''}
                    ${t.techImage ? `<img src="${escapeHTML(t.techImage)}" role="button" tabindex="0" alt="${choose('عرض صورة البلاغ', 'View ticket image')}" loading="lazy" data-action="openImageModal" ${actionArguments(t.techImage)} class="w-full h-20 object-cover rounded-xl cursor-pointer border">` : ''}
                </div>
            ` : `<p class="text-xs text-slate-400">${choose('بانتظار معالجة الفني الميداني', 'Awaiting technician work.')}</p>`;

            let supervisorAction = t.status === 'بانتظار مراجعة المشرف' ? `
                <div class="grid grid-cols-2 gap-2">
                    <button data-action="supervisorApproveTicket" ${actionArguments(t.id)} class="bg-indigo-700 hover:bg-indigo-800 text-white font-bold py-2 rounded-xl text-xs transition shadow-xs">
                        <i class="fa-solid fa-check ml-1"></i> ${choose('اعتماد للمفتش', 'Approve for inspector')}
                    </button>
                    <button data-action="rejectTicketBackToTech" ${actionArguments(t.id)} class="bg-rose-600 hover:bg-rose-700 text-white font-bold py-2 rounded-xl text-xs transition shadow-xs">
                        <i class="fa-solid fa-rotate-left ml-1"></i> ${choose('إعادة للفني', 'Return to technician')}
                    </button>
                </div>
            ` : `<div class="text-xs text-center font-bold text-slate-500 py-1.5">${choose('حالة التكت:', 'Ticket status:')} ${escapeHTML(showStatus(t.status))}</div>`;

            html += `
                <div class="bg-white rounded-3xl shadow-sm border border-slate-200 p-5 flex flex-col justify-between space-y-4">
                    <div>
                        <div class="flex justify-between items-start mb-3">
                            <span class="text-xs font-mono font-bold text-indigo-700 bg-indigo-50 px-2.5 py-1 rounded-lg">${escapeHTML(t.id)}</span>
                            <span class="px-2.5 py-0.5 rounded-full text-[10px] font-bold ${badgeColor}">${escapeHTML(showStatus(t.status))}</span>
                        </div>
                        <h3 class="font-bold text-slate-800 text-sm mb-1">${escapeHTML(t.school)}</h3>
                        <p class="text-xs text-indigo-700 font-bold mb-3">${escapeHTML(t.region)} | ${choose('الجهاز:', 'Device:')} ${escapeHTML(showDevice(t.device))}</p>
                        ${imgBox}
                        ${techReportBox}
                    </div>
                    <div class="border-t border-slate-100 pt-3">${supervisorAction}
                        ${ticketPhases.get(t.status) === 'pending' ? `<button type="button" class="language-button"
                            data-action="assignTechnician" ${actionArguments(t.id)}>${choose('إسناد لفني', 'Assign technician')}</button>` : ''}
                    </div>
                </div>
            `;
        });
    }
    container.innerHTML = html;
}


function renderInspectorTickets() {
    let tickets = getTickets().filter(t => t.status === 'بانتظار مراجعة المفتش' || t.status.includes('مغلق'));
    let container = document.getElementById('inspector-tickets-container');
    let html = '';

    if (tickets.length === 0) {
        html = `<div class="col-span-full bg-white p-12 rounded-3xl text-center text-slate-400 border border-slate-200">
            <i class="fa-solid fa-clipboard-question text-4xl mb-3 text-slate-300"></i>
            <p class="text-xs font-bold">${choose('لا توجد بلاغات بانتظار المراجعة النهائية للمفتش حالياً', 'No tickets in the inspector view.')}</p>
        </div>`;
    } else {
        tickets.forEach(t => {
            let badgeColor = 'bg-indigo-100 text-indigo-800';
            if (t.status.includes('مغلق')) badgeColor = 'bg-emerald-100 text-emerald-800';

            let imgBox = t.image ? `<img src="${escapeHTML(t.image)}" role="button" tabindex="0" alt="${choose('عرض صورة البلاغ', 'View ticket image')}" loading="lazy" data-action="openImageModal" ${actionArguments(t.image)} class="w-full h-28 object-cover rounded-xl cursor-pointer border mb-2">` : '';
            let techReportBox = `
                <div class="bg-indigo-50/70 p-3 rounded-2xl border border-indigo-100 space-y-1">
                    <p class="text-xs font-bold text-indigo-900">${choose('الفني المنفذ:', 'Technician:')} <span class="text-slate-800">${escapeHTML(t.completedBy || choose('غير محدد', 'Unspecified'))}</span></p>
                    ${t.techComment ? `<p class="text-xs text-slate-700">${escapeHTML(t.techComment)}</p>` : ''}
                </div>
            `;

            let closeActionBtn = t.status.includes('مغلق') ? `
                <div class="bg-slate-100 text-slate-600 text-center py-2 rounded-xl text-xs font-bold flex items-center justify-center gap-1">
                    <i class="fa-solid fa-circle-check text-emerald-600"></i> ${choose('تم الإغلاق النهائي المعتمد', 'Final closure approved')}
                </div>
            ` : `
                <button data-action="inspectorCloseTicket" ${actionArguments(t.id)} class="w-full bg-emerald-600 hover:bg-emerald-700 text-white font-bold py-2.5 rounded-xl text-xs transition shadow-sm">
                    <i class="fa-solid fa-check-double ml-1"></i> ${choose('اعتماد وإغلاق التكت نهائياً', 'Approve and close ticket')}
                </button>
            `;

            html += `
                <div class="bg-white rounded-3xl shadow-sm border border-slate-200 p-5 flex flex-col justify-between space-y-4">
                    <div>
                        <div class="flex justify-between items-start mb-3">
                            <span class="text-xs font-mono font-bold text-indigo-700 bg-indigo-50 px-2.5 py-1 rounded-lg">${escapeHTML(t.id)}</span>
                            <span class="px-2.5 py-0.5 rounded-full text-[10px] font-bold ${badgeColor}">${escapeHTML(showStatus(t.status))}</span>
                        </div>
                        <h3 class="font-bold text-slate-800 text-sm mb-1">${escapeHTML(t.school)}</h3>
                        <p class="text-xs text-indigo-700 font-bold mb-3">${escapeHTML(t.region)} | ${choose('الجهاز:', 'Device:')} ${escapeHTML(showDevice(t.device))}</p>
                        ${imgBox}
                        ${techReportBox}
                    </div>
                    <div class="border-t border-slate-100 pt-3">${closeActionBtn}</div>
                </div>
            `;
        });
    }
    container.innerHTML = html;
}


function initTechRegionFilter() {
    populateSelect(byId('techRegionFilter'), 'all', choose('جميع المناطق المتاحة', 'All assigned regions'), Object.keys(getRegions()));
}


function renderTechTickets() {
    let tickets = getTickets();
    let selectedRegion = document.getElementById('techRegionFilter').value;

    if (selectedRegion !== 'all') {
        tickets = tickets.filter(t => t.region === selectedRegion);
    }

    let container = document.getElementById('tech-tickets-container');
    let html = '';

    if (tickets.length === 0) {
        html = `<div class="col-span-full bg-white p-12 rounded-3xl text-center text-slate-400 border border-slate-200">
            <i class="fa-solid fa-folder-open text-4xl mb-3 text-slate-300"></i>
            <p class="text-xs font-bold">${choose('لا توجد بلاغات مسجلة لهذه المنطقة حالياً', 'No tickets for this region.')}</p>
        </div>`;
    } else {
        tickets.forEach(t => {
            let borderCol = 'border-amber-200 bg-amber-50/10';
            let badgeColor = 'bg-amber-100 text-amber-800';
            if (t.status === 'بانتظار مراجعة المشرف') {
                borderCol = 'border-blue-200 bg-blue-50/10';
                badgeColor = 'bg-blue-100 text-blue-800';
            }
            if (t.status.includes('مغلق')) {
                borderCol = 'border-emerald-200 bg-emerald-50/10';
                badgeColor = 'bg-emerald-100 text-emerald-800';
            }

            let imgBox = t.image ? `<div class="mb-3"><img src="${escapeHTML(t.image)}" role="button" tabindex="0" alt="${choose('عرض صورة البلاغ', 'View ticket image')}" loading="lazy" data-action="openImageModal" ${actionArguments(t.image)} class="w-full h-28 object-cover rounded-xl cursor-pointer border"></div>` : '';
            let currentTechImgPreview = techBase64Temp[t.id] ? `
                <div class="relative inline-block mt-2">
                    <img src="${escapeHTML(techBase64Temp[t.id])}" alt="${choose('معاينة صورة الإنجاز', 'Preview of completed work')}" class="h-20 rounded-lg object-cover border">
                    <button type="button" data-action="clearTechImage" ${actionArguments(t.id)} aria-label="${choose('إزالة صورة الإنجاز', 'Remove completed work photo')}" class="absolute -top-2 -right-2 bg-rose-600 text-white rounded-full w-5 h-5 flex items-center justify-center text-[10px]"><i class="fa-solid fa-xmark"></i></button>
                </div>
            ` : '';

            let existingTechReport = (t.techComment || t.completedBy || t.techImage) ? `
                <div class="bg-slate-50 p-2.5 rounded-xl border border-slate-200 text-xs space-y-1 mb-2">
                    <p class="font-bold text-slate-800">${choose('تنفيذ بواسطة:', 'Completed by:')} ${escapeHTML(t.completedBy || choose('غير محدد', 'Unspecified'))}</p>
                    ${t.techComment ? `<p class="text-slate-600">${escapeHTML(t.techComment)}</p>` : ''}
                    ${t.techImage ? `<img src="${escapeHTML(t.techImage)}" role="button" tabindex="0" alt="${choose('صورة الإنجاز', 'Completed work photo')}" loading="lazy" data-action="openImageModal" ${actionArguments(t.techImage)} class="h-20 rounded-lg object-cover">` : ''}
                </div>
            ` : '';

            html += `
                <div class="bg-white rounded-3xl shadow-sm border ${borderCol} p-5 flex flex-col justify-between space-y-4">
                    <div>
                        <div class="flex justify-between items-start mb-3">
                            <span class="text-xs font-mono font-bold text-indigo-700 bg-indigo-50 px-2.5 py-1 rounded-lg">${escapeHTML(t.id)}</span>
                            <span class="px-2.5 py-0.5 rounded-full text-[10px] font-bold ${badgeColor}">${escapeHTML(showStatus(t.status))}</span>
                        </div>
                        <h3 class="font-bold text-slate-800 text-sm mb-1">${escapeHTML(t.school)}</h3>
                        <p class="text-xs text-indigo-700 font-bold mb-3">${choose('المنطقة:', 'Region:')} ${escapeHTML(t.region)} | ${choose('الجهاز:', 'Device:')} ${escapeHTML(showDevice(t.device))}</p>
                        ${imgBox}
                        ${existingTechReport}
                    </div>

                    ${ticketPhases.get(t.status) === 'pending' ? `
                    <div class="bg-slate-50 p-3.5 rounded-2xl border border-slate-200 space-y-2.5">
                        <label class="block text-xs font-bold text-slate-700"><i class="fa-solid fa-pen-to-square ml-1 text-indigo-600"></i> ${choose('تقرير الفني (وصف العمل وصورته):', 'Technician report (work and photo):')}</label>
                        <textarea maxlength="4000" data-ticket-draft="${escapeHTML(t.id)}" aria-label="${choose('تقرير الفني', 'Technician report')}" id="tech-comment-${escapeHTML(t.id)}" rows="2" placeholder="${choose('اكتب وصف الإجراء الميداني...', 'Describe the work performed…')}" class="w-full bg-white border border-slate-200 rounded-xl p-2 text-xs focus:outline-none focus:ring-1 focus:ring-indigo-600">${escapeHTML(Object.hasOwn(techDrafts, t.id) ? techDrafts[t.id] : t.techComment || '')}</textarea>
                        <div class="flex items-center justify-between">
                            <label class="cursor-pointer bg-white border border-slate-200 hover:bg-slate-100 text-slate-700 px-3 py-1.5 rounded-xl text-xs font-bold transition flex items-center gap-1">
                                <i class="fa-solid fa-camera text-indigo-600"></i> ${choose('إرفاق صورة الإنجاز', 'Attach a completed-work photo')}
                                <input type="file" accept="image/jpeg,image/png,image/webp" capture="environment" class="sr-only" data-action="handleTechImageUpload" data-event="change" data-pass="element" ${actionArguments(t.id)}>
                            </label>
                        </div>
                        <div id="tech-preview-container-${escapeHTML(t.id)}">${currentTechImgPreview}</div>
                    </div>

                    <div class="border-t border-slate-100 pt-3">
                        <div class="grid grid-cols-2 gap-2">
                            <button data-action="updateTicketWithTechReport" ${actionArguments(t.id, 'قيد المعالجة الميدانية')} class="py-2 px-1 text-xs font-bold rounded-xl border bg-slate-50 text-slate-700 hover:bg-slate-100">${choose('قيد العمل', 'Save in progress')}</button>
                            <button data-action="updateTicketWithTechReport" ${actionArguments(t.id, 'بانتظار مراجعة المشرف')} class="py-2 px-1 text-xs font-bold rounded-xl border bg-indigo-700 text-white hover:bg-indigo-800 shadow-xs"><i class="fa-solid fa-check ml-1"></i> ${choose('إنجاز وإرسال للمشرف', 'Send to supervisor')}</button>
                        </div>
                    </div>` : ''}
                </div>
            `;
        });
    }
    container.innerHTML = html;
}


function renderExcelDatabaseView() {
    let regions = getRegions();
    let container = document.getElementById('excel-database-list');
    let adminAddRegionContainer = document.getElementById('admin-add-region-container');

    // Show admin controls if logged in as System Admin
    if (currentUser && currentUser.role === 'admin') {
        if (adminAddRegionContainer) adminAddRegionContainer.classList.remove('hidden');
    } else {
        if (adminAddRegionContainer) adminAddRegionContainer.classList.add('hidden');
    }

    let html = '';
    Object.keys(regions).forEach(reg => {
        let schools = regions[reg];
        let schoolsHtml = schools.map((s, idx) => {
            let adminSchoolControls = (currentUser && currentUser.role === 'admin') ? `
                <span class="school-actions">
                    <button type="button" data-action="handleEditSchool" ${actionArguments(reg, idx)} aria-label="${choose('تعديل المدرسة', 'Edit school')}: ${escapeHTML(s)}" class="text-indigo-600 hover:text-indigo-800"><i class="fa-solid fa-pen-to-square text-[10px]" aria-hidden="true"></i></button>
                    <button type="button" data-action="handleDeleteSchool" ${actionArguments(reg, idx)} aria-label="${choose('أرشفة المدرسة', 'Archive school')}: ${escapeHTML(s)}" class="text-rose-600 hover:text-rose-800"><i class="fa-solid fa-trash text-[10px]" aria-hidden="true"></i></button>
                </span>
            ` : '';

            return `
                <span class="inline-flex items-center bg-slate-50 border border-slate-200 text-slate-800 text-xs px-3 py-1.5 rounded-xl font-semibold">
                    <i class="fa-solid fa-school text-indigo-600 ml-1.5"></i> ${escapeHTML(s)}
                    ${adminSchoolControls}
                </span>
            `;
        }).join('');

        let adminRegionControls = (currentUser && currentUser.role === 'admin') ? `
            <div class="flex items-center gap-1.5">
                <button data-action="handleRenameRegion" ${actionArguments(reg)} class="text-xs bg-indigo-50 hover:bg-indigo-100 text-indigo-700 font-bold px-2.5 py-1 rounded-lg border border-indigo-200 transition"><i class="fa-solid fa-pen ml-1"></i> ${choose('تعديل الاسم', 'Rename region')}</button>
                <button data-action="handleDeleteRegion" ${actionArguments(reg)} class="text-xs bg-rose-50 hover:bg-rose-100 text-rose-700 font-bold px-2.5 py-1 rounded-lg border border-rose-200 transition"><i class="fa-solid fa-trash ml-1" aria-hidden="true"></i> ${choose('أرشفة المنطقة', 'Archive region')}</button>
            </div>
        ` : '';

        let adminAddSchoolForm = (currentUser && currentUser.role === 'admin') ? `
            <form data-action="handleAddNewSchool" data-event="submit" data-pass="event" ${actionArguments(reg)} class="flex gap-2 pt-2 border-t border-slate-100">
                <input type="text" id="new-school-input-${escapeHTML(reg)}" required placeholder="${choose('اسم المدرسة والرمز الجديد [مثال: المجمع التعليمي DMXX]', 'School name and code (e.g. Example School DMXX)')}" class="bg-slate-50 border border-slate-200 rounded-xl px-3 py-1.5 text-xs font-bold text-slate-800 focus:outline-none focus:ring-1 focus:ring-indigo-600 flex-grow">
                <button type="submit" class="bg-indigo-700 hover:bg-indigo-800 text-white font-bold px-3 py-1.5 rounded-xl text-xs transition shadow-2xs whitespace-nowrap"><i class="fa-solid fa-plus ml-1"></i> ${choose('إضافة مدرسة', 'Add school')}</button>
            </form>
        ` : '';

        html += `
            <div class="bg-white border border-slate-200 rounded-3xl p-5 space-y-3 shadow-2xs">
                <div class="flex flex-col sm:flex-row justify-between items-start sm:items-center border-b border-slate-100 pb-3 gap-2">
                    <div class="flex items-center gap-2">
                        <h3 class="font-black text-slate-800 text-sm flex items-center gap-1.5"><i class="fa-solid fa-map-location-dot text-indigo-600"></i> ${choose('المنطقة / القطاع:', 'Region / sector:')} ${escapeHTML(reg)}</h3>
                        <span class="text-[11px] bg-indigo-50 text-indigo-800 font-bold px-2.5 py-0.5 rounded-full">${choose('عدد المدارس:', 'Schools:')} ${schools.length}</span>
                    </div>
                    ${adminRegionControls}
                </div>
                <div class="flex flex-wrap gap-2 pt-1">${schoolsHtml || `<span class="text-xs text-slate-400">${choose('لا توجد مدارس مسجلة في هذه المنطقة حتى الآن', 'There are no schools in this region yet.')}</span>`}</div>
                ${adminAddSchoolForm}
            </div>
        `;
    });
    container.innerHTML = html;
}

registerEvents();
syncConnectionStatus();
hydrateSession().catch(showError);
})();
