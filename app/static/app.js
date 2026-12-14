const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const csrfToken = $('meta[name="csrf-token"]').content;
const pageNames = {
  dashboard: 'Dashboard', breakdowns: 'Breakdown Management', machines: 'Machine Master',
  history: 'Machine History', reports: 'Reports and Analytics', spares: 'Spare Parts',
  notifications: 'Notifications', users: 'User Management'
};
const state = { user: null, plants: [], departments: [], machines: [], phenomena: [], spares: [], users: [], ticketToken: null };
let toastTimer;
let pendingSubmissionKey = null;

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));
}

function notify(message, error = false) {
  const toast = $('#toast');
  toast.textContent = message;
  toast.classList.toggle('error', error);
  toast.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add('hidden'), 4600);
}

function displayError(error) {
  if (error?.status === 401) {
    showLogin();
    return;
  }
  const detail = error?.detail;
  if (detail && typeof detail === 'object') {
    const existing = detail.existing_tickets?.map((ticket) => ticket.ticket_number).join(', ');
    if (existing) {
      state.duplicateTickets = detail.existing_tickets;
      $('#duplicate-confirm-row').classList.remove('hidden');
      notify(`${detail.message} Existing: ${existing}`, true);
      return;
    }
    notify(detail.message || JSON.stringify(detail), true);
    return;
  }
  notify(detail || error?.message || 'Something went wrong. Please try again.', true);
}

function newIdempotencyKey() {
  const browserCrypto = window.crypto;
  if (typeof browserCrypto?.randomUUID === 'function') return browserCrypto.randomUUID();
  if (typeof browserCrypto?.getRandomValues === 'function') {
    const bytes = new Uint8Array(16);
    browserCrypto.getRandomValues(bytes);
    return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

function getSubmissionKey() {
  const keyName = 'et-maintpro-current-submission-key';
  try {
    const storedKey = sessionStorage.getItem(keyName);
    if (storedKey) return storedKey;
    pendingSubmissionKey = pendingSubmissionKey || newIdempotencyKey();
    sessionStorage.setItem(keyName, pendingSubmissionKey);
    return pendingSubmissionKey;
  } catch {
    pendingSubmissionKey = pendingSubmissionKey || newIdempotencyKey();
    return pendingSubmissionKey;
  }
}

function clearSubmissionKey() {
  pendingSubmissionKey = null;
  try {
    sessionStorage.removeItem('et-maintpro-current-submission-key');
  } catch {
    // Keep the in-memory key cleared when browser storage is unavailable.
  }
}

async function api(url, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set('X-CSRF-Token', csrfToken);
  if (options.body && !(options.body instanceof FormData) && typeof options.body !== 'string') {
    headers.set('Content-Type', 'application/json');
    options.body = JSON.stringify(options.body);
  }
  const response = await fetch(url, { credentials: 'same-origin', ...options, headers });
  const contentType = response.headers.get('content-type') || '';
  const payload = contentType.includes('application/json') ? await response.json() : await response.text();
  if (!response.ok) {
    const error = new Error(typeof payload === 'string' ? payload : payload.detail || 'Request failed');
    error.status = response.status;
    error.detail = payload.detail || payload;
    throw error;
  }
  return payload;
}

function showLogin() {
  $('#login-view').classList.remove('hidden');
  $('#app-shell').classList.add('hidden');
}

function showApp(user) {
  state.user = user;
  $('#login-view').classList.add('hidden');
  $('#app-shell').classList.remove('hidden');
  $('#user-name').textContent = user.name;
  $('#user-role').textContent = user.role.replaceAll('_', ' ');
  $('#user-avatar').textContent = user.name.trim().charAt(0).toUpperCase();
  $$('.admin-only').forEach((item) => item.classList.toggle('hidden', user.role !== 'administrator'));
  const userNav = $('[data-page="users"]');
  if (userNav) userNav.classList.toggle('hidden', !['administrator', 'manager'].includes(user.role));
  const operator = user.role === 'operator';
  ['machines', 'spares', 'reports', 'history'].forEach((page) => {
    $(`[data-page="${page}"]`).classList.toggle('hidden', operator);
  });
}

function setPage(name) {
  $$('.page').forEach((page) => page.classList.toggle('active', page.id === `page-${name}`));
  $$('.nav-item').forEach((item) => item.classList.toggle('active', item.dataset.page === name));
  $('#page-title').textContent = pageNames[name] || name;
  const actions = {
    dashboard: loadDashboard, breakdowns: loadBreakdowns, machines: loadMachines,
    history: loadHistoryOptions, reports: loadReports, spares: loadSpares,
    notifications: loadNotifications, users: loadUsers
  };
  actions[name]?.().catch(displayError);
}

function statusBadge(status) {
  const label = String(status || 'unknown').replaceAll('_', ' ');
  return `<span class="badge ${esc(status)}">${esc(label)}</span>`;
}

function emptyRow(columns, message = 'No records found.') {
  return `<tr><td class="empty-row" colspan="${columns}">${esc(message)}</td></tr>`;
}

async function loadLookups() {
  const [plants, departments, phenomena, machines, spares] = await Promise.all([
    api('/api/plants'), api('/api/departments'), api('/api/phenomena'), api('/api/machines'),
    state.user.role === 'operator' ? Promise.resolve([]) : api('/api/spares')
  ]);
  state.plants = plants;
  state.departments = departments;
  state.phenomena = phenomena;
  state.machines = machines;
  state.spares = spares;
  fillSelect($('#plant-filter'), plants, 'All plants', 'code');
  fillSelect($('#report-plant'), plants, 'All plants', 'code');
  fillSelect($('#machine-plant'), plants, 'Select plant', 'code');
  fillSelect($('#user-plant'), plants, 'All plants', 'code');
  fillSelect($('#machine-department'), departments, 'Not specified');
  fillSelect($('#user-department'), departments, 'All departments');
  fillSelect($('#report-machine'), machines, 'Select machine', 'machine_number', 'qr_token');
  fillSelect($('#report-phenomenon'), phenomena, 'Select observed symptom');
  fillSelect($('#history-machine'), machines, 'Choose a machine', 'machine_number');
  fillSelect($('#closure-spares'), spares, 'No spare used');
}

function fillSelect(select, items, placeholder, labelKey = 'name', valueKey = 'id') {
  if (!select) return;
  const previous = select.value;
  const isMultiple = select.multiple;
  const selected = isMultiple ? Array.from(select.selectedOptions).map((option) => option.value) : previous;
  const firstOption = isMultiple ? '' : `<option value="">${esc(placeholder)}</option>`;
  select.innerHTML = firstOption + items.map((item) =>
    `<option value="${esc(item[valueKey])}">${esc(item[labelKey])}${item.plant ? ` · ${esc(item.plant)}` : ''}</option>`
  ).join('');
  if (isMultiple) {
    Array.from(select.options).forEach((option) => { option.selected = selected.includes(option.value); });
  } else if (previous) {
    select.value = previous;
  }
}

async function loadDashboard() {
  const plantId = $('#plant-filter').value;
  const query = plantId ? `?plant_id=${encodeURIComponent(plantId)}` : '';
  const [overview, reports] = await Promise.all([api(`/api/overview${query}`), api(`/api/dashboard-reports${query}`)]);
  const cards = [
    ['Registered machines', overview.machine_count, 'Active assets', '▤'],
    ['Machines under breakdown', overview.machines_under_breakdown, 'Machines with open tickets', '⌁'],
    ['Open breakdowns', overview.open_breakdowns, 'Awaiting resolution', '⚠'],
    ['Awaiting attendance', overview.awaiting_attendance, 'No technician attendance recorded', '◷'],
    ['High / critical open', overview.urgent_open, 'Priority attention', '⌁'],
    ['Reported today', overview.reported_today, 'All classifications', '◷'],
    ['Today unplanned downtime', `${(overview.today_unplanned_downtime_minutes / 60).toFixed(1)} h`, 'Qualifying restoration overlap', '◴'],
    ['Monthly unplanned downtime', `${(overview.monthly_unplanned_downtime_minutes / 60).toFixed(1)} h`, 'Qualifying closed/restored tickets', '◴'],
    ['Monthly MTTR', `${(overview.monthly_mttr_minutes / 60).toFixed(1)} h`, 'Restoration minutes / event count', '↗'],
    ['MTBF', 'Not available', overview.mtbf_message, '∿'],
    ['PM / predictive', 'Not active', 'Planned in later delivery phases', '◇']
  ];
  $('#kpi-grid').innerHTML = cards.map(([title, value, caption, icon]) =>
    `<article class="kpi-card"><div class="kpi-top">${esc(title)}<span class="kpi-icon">${icon}</span></div><div class="kpi-value">${esc(value)}</div><div class="kpi-caption">${esc(caption)}</div></article>`
  ).join('');
  renderBars($('#machine-chart'), reports.top_machines, 'min');
  renderBars($('#phenomenon-chart'), reports.phenomena, 'tickets');
}

function renderBars(container, rows, suffix) {
  if (!rows.length) {
    container.innerHTML = '<div class="empty-chart">No qualifying records yet. Closed Unplanned Breakdown tickets will appear here.</div>';
    return;
  }
  const max = Math.max(...rows.map((row) => row.value), 1);
  container.innerHTML = rows.slice(0, 6).map((row) =>
    `<div class="bar-row"><span class="bar-label" title="${esc(row.label)}">${esc(row.label)}</span><div class="bar-track"><div class="bar-fill" style="width:${Math.max(3, row.value / max * 100)}%"></div></div><span class="bar-value">${esc(row.value)} ${suffix}</span></div>`
  ).join('');
}

async function loadBreakdowns() {
  const params = new URLSearchParams();
  if ($('#status-filter').value) params.set('status', $('#status-filter').value);
  if ($('#breakdown-search').value.trim()) params.set('search', $('#breakdown-search').value.trim());
  const rows = await api(`/api/breakdowns?${params}`);
  $('#breakdown-count').textContent = `${rows.length} ticket${rows.length === 1 ? '' : 's'}`;
  if (!rows.length) {
    $('#breakdown-table').innerHTML = emptyRow(7, 'No breakdown tickets match these filters.');
    return;
  }
  $('#breakdown-table').innerHTML = rows.map((ticket) => {
    const actions = [`<button class="row-action" data-action="details" data-id="${ticket.id}">Details</button>`];
    if (['administrator', 'manager', 'technician'].includes(state.user.role) && ['open', 'acknowledged', 'in_progress'].includes(ticket.status)) {
      if (ticket.status === 'open' && ['administrator', 'manager'].includes(state.user.role))
        actions.push(`<button class="row-action" data-action="accept" data-id="${ticket.id}">Accept</button>`);
      actions.push(`<button class="row-action" data-action="attend" data-id="${ticket.id}">Attend</button>`);
      actions.push(`<button class="row-action" data-action="restore" data-id="${ticket.id}">Restore</button>`);
    }
    if (['administrator', 'manager'].includes(state.user.role) && ticket.status === 'restored')
      actions.push(`<button class="row-action" data-action="close" data-id="${ticket.id}">Close</button>`);
    return `<tr>
      <td><span class="cell-primary">${esc(ticket.ticket_number)}</span><span class="cell-secondary">${esc(ticket.reported_at)}</span></td>
      <td><span class="cell-primary">${esc(ticket.machine_number)}</span><span class="cell-secondary">${esc(ticket.plant)} · ${esc(ticket.department || 'No department')}</span></td>
      <td><span class="cell-primary">${esc(ticket.phenomenon)}</span><span class="cell-secondary problem-text">${esc(ticket.description)}</span></td>
      <td>${statusBadge(ticket.priority)}</td><td>${esc(ticket.assigned_to || 'Unassigned')}</td><td>${statusBadge(ticket.status)}</td>
      <td><div class="row-actions">${actions.join('')}</div></td>
    </tr>`;
  }).join('');
}

async function loadMachines() {
  const search = $('#machine-search').value.trim();
  const rows = await api(`/api/machines${search ? `?search=${encodeURIComponent(search)}` : ''}`);
  state.machines = rows;
  $('#machine-count').textContent = `${rows.length} machine${rows.length === 1 ? '' : 's'}`;
  $('#machine-table').innerHTML = rows.length ? rows.map((machine) =>
    `<tr><td>${esc(machine.sr_no || '—')}</td>
      <td><span class="cell-primary">${esc(machine.name)}</span><span class="cell-secondary">${esc(machine.machine_number)}</span></td>
      <td>${esc(machine.year_of_commissioning || '—')}</td>
      <td>${esc(machine.make || machine.manufacturer || '—')}<span class="cell-secondary">${esc(machine.model || '')}</span></td>
      <td>${esc(machine.location || '—')}</td>
      <td>${esc(machine.ranking || '—')}<span class="cell-secondary">Criticality: ${esc(machine.criticality)}</span></td>
      <td>${esc(machine.plant)}<span class="cell-secondary">${esc(machine.department || 'No department')}</span></td>
      <td>${esc(machine.status)}</td>
      <td><div class="row-actions"><button class="row-action" data-action="qr" data-id="${machine.id}">Download QR</button><button class="row-action" data-action="history-machine" data-id="${machine.id}">History</button>${state.user.role === 'administrator' ? `<button class="row-action" data-action="deactivate-machine" data-id="${machine.id}">Deactivate</button>` : ''}</div></td></tr>`
  ).join('') : emptyRow(9, 'No active machines registered.');
  fillSelect($('#report-machine'), rows, 'Select machine', 'machine_number', 'qr_token');
  fillSelect($('#history-machine'), rows, 'Choose a machine', 'machine_number');
}

async function loadHistoryOptions() {
  if (!state.machines.length) await loadLookups();
  fillSelect($('#history-machine'), state.machines, 'Choose a machine', 'machine_number');
}

async function loadHistory(machineId = $('#history-machine').value) {
  if (!machineId) {
    $('#history-content').innerHTML = '<article class="panel history-card"><h2>Select a machine</h2><p class="muted">Choose an asset to view its official unplanned breakdown history.</p></article>';
    return;
  }
  const params = new URLSearchParams();
  if ($('#history-start').value) params.set('start', $('#history-start').value);
  if ($('#history-end').value) params.set('end', $('#history-end').value);
  const rows = await api(`/api/history/${encodeURIComponent(machineId)}?${params}`);
  const machine = state.machines.find((item) => item.id === machineId);
  const total = rows.reduce((sum, item) => sum + (item.restoration_minutes || 0), 0);
  const summary = `<article class="panel history-card"><h2>${esc(machine?.machine_number || 'Machine history')} · Unplanned Breakdown</h2><p class="muted">${rows.length} qualifying tickets · ${Math.floor(total / 60)} h ${total % 60} min restoration time</p></article>`;
  const table = rows.length ? `<div class="panel table-panel"><div class="table-wrap"><table><thead><tr><th>Ticket / start</th><th>Observed phenomenon</th><th>Confirmed reason</th><th>Corrective action</th><th>Spares</th><th>Attending</th><th>Handover</th><th>Duration</th></tr></thead><tbody>${rows.map((row) =>
    `<tr><td>${esc(row.ticket_number)}<span class="cell-secondary">${esc(row.reported_at)}</span></td><td>${esc(row.phenomenon)}<span class="cell-secondary">${esc(row.priority)} priority</span></td><td>${esc(row.closure?.confirmed_reason || '—')}</td><td>${esc(row.closure?.corrective_action || '—')}</td><td>${esc(row.spares.map((spare) => `${spare.name} × ${spare.quantity} ${spare.unit}`).join(', ') || '—')}</td><td>${esc(row.attendances.map((att) => att.technician).join(', ') || '—')}</td><td>${esc(row.closure?.handover_at || '—')}</td><td>${row.restoration_minutes === null ? '—' : `${Math.floor(row.restoration_minutes / 60)}h ${row.restoration_minutes % 60}m`}</td></tr>`
  ).join('')}</tbody></table></div></div>` : '<article class="panel history-card"><p class="muted">No qualifying Unplanned Breakdown history exists in this period.</p></article>';
  $('#history-content').innerHTML = summary + table;
}

async function loadReports() {
  const params = new URLSearchParams();
  if ($('#report-start').value) params.set('start', $('#report-start').value);
  if ($('#report-end').value) params.set('end', $('#report-end').value);
  if ($('#report-plant').value) params.set('plant_id', $('#report-plant').value);
  const rows = await api(`/api/reports/downtime?${params}`);
  const total = rows.reduce((sum, item) => sum + (item.downtime_minutes || 0), 0);
  const mttr = rows.length ? total / rows.length : 0;
  $('#report-totals').innerHTML = [
    ['Qualifying breakdowns', rows.length], ['Total restoration', `${Math.floor(total / 60)} h ${total % 60} min`],
    ['Mean restoration / event', `${(mttr / 60).toFixed(2)} h`], ['MTBF', 'Insufficient operating-time data']
  ].map(([label, value]) => `<article class="kpi-card"><div class="kpi-top">${esc(label)}</div><div class="kpi-value">${esc(value)}</div></article>`).join('');
  $('#report-table').innerHTML = rows.length ? rows.map((row) =>
    `<tr><td class="cell-primary">${esc(row.ticket_number)}</td><td>${esc(row.plant)} · ${esc(row.machine_number)}<span class="cell-secondary">${esc(row.department)}</span></td><td>${esc(row.start)}</td><td>${esc(row.restored)}</td><td>${Math.floor((row.downtime_minutes || 0) / 60)}h ${(row.downtime_minutes || 0) % 60}m</td><td>${esc(row.phenomenon)}<span class="cell-secondary">${esc(row.confirmed_reason)}</span></td><td>${statusBadge(row.classification)}</td></tr>`
  ).join('') : emptyRow(7, 'No closed/restored Unplanned Breakdown records match these filters.');
  const exportLink = $('.page.active .page-heading .button.secondary');
  const queryString = params.toString();
  exportLink.href = `/api/reports/downtime.csv${queryString ? `?${queryString}` : ''}`;
}

async function loadSpares() {
  state.spares = await api('/api/spares');
  $('#spare-table').innerHTML = state.spares.length ? state.spares.map((part) =>
    `<tr><td class="cell-primary">${esc(part.part_number)}</td><td>${esc(part.name)}</td><td>${esc(part.unit)}</td><td>${esc(part.current_stock)}</td><td>${esc(part.minimum_stock)}</td><td>${part.below_minimum ? '<span class="badge high">Below minimum</span>' : '<span class="badge delivered">In stock</span>'}</td></tr>`
  ).join('') : emptyRow(6, 'No spare parts are registered.');
  fillSelect($('#closure-spares'), state.spares, 'No spare used');
}

async function loadNotifications() {
  const rows = await api('/api/notifications');
  $('#notification-table').innerHTML = rows.length ? rows.map((item) =>
    `<tr><td class="cell-primary">${esc(item.ticket_number)}</td><td>${esc(item.recipient)}<span class="cell-secondary">${esc(item.recipient_role.replaceAll('_', ' '))}</span></td><td>${esc(item.channel)}</td><td>${statusBadge(item.status)}</td><td>${esc(item.attempted_at || '—')}</td><td>${esc(item.error || (item.delivered_at ? `Delivered ${item.delivered_at}` : '—'))}</td><td>${item.channel === 'email' && ['failed', 'not_configured'].includes(item.status) && ['administrator', 'manager'].includes(state.user.role) ? `<button class="row-action" data-action="retry-notification" data-id="${esc(item.id)}">Retry email</button>` : ''}</td></tr>`
  ).join('') : emptyRow(7, 'No notification attempts have been recorded.');
}

async function loadUsers() {
  state.users = await api('/api/users');
  const plants = new Map(state.plants.map((plant) => [plant.id, plant.code]));
  $('#user-table').innerHTML = state.users.map((item) =>
    `<tr><td class="cell-primary">${esc(item.name)}</td><td>${esc(item.username)}</td><td>${esc(item.role.replaceAll('_', ' '))}</td><td>${esc(plants.get(item.plant_id) || 'All plants')}</td><td>${state.user.role === 'administrator' ? `<button class="row-action" data-action="edit-user" data-id="${esc(item.id)}">Edit</button>` : ''}</td></tr>`
  ).join('') || emptyRow(5, 'No active users found.');
}

function openUserDialog(userId = null) {
  const form = $('#user-form');
  const item = userId ? state.users.find((candidate) => candidate.id === userId) : null;
  if (userId && !item) {
    notify('That user is no longer available. Refresh the user list and try again.', true);
    return;
  }
  form.reset();
  form.elements.user_id.value = item?.id || '';
  $('#user-dialog-title').textContent = item ? 'Edit user' : 'Create user';
  const password = form.elements.password;
  password.required = !item;
  $('#user-password-label').textContent = item ? 'New password (optional)' : 'Initial password';
  $('#user-password-help').textContent = item
    ? 'Leave blank to keep the current password. If set, use at least 12 characters.'
    : 'At least 12 characters. Share credentials securely and ask the user to change it.';
  form.querySelector('button[type="submit"]').textContent = item ? 'Save changes' : 'Create user';
  form.elements.display_name.value = item?.name || '';
  form.elements.username.value = item?.username || '';
  form.elements.role.value = item?.role || 'operator';
  form.elements.email.value = item?.email || '';
  form.elements.notification_enabled.checked = item ? item.notification_enabled : true;
  $('#user-plant').value = item?.plant_id ? String(item.plant_id) : '';
  const departments = state.departments.filter((department) =>
    !$('#user-plant').value || String(department.plant_id) === $('#user-plant').value
  );
  fillSelect($('#user-department'), departments, 'All departments');
  $('#user-department').value = item?.department_id ? String(item.department_id) : '';
  openDialog('user-dialog');
}

function openDialog(id) {
  const dialog = $(`#${id}`);
  if (dialog && !dialog.open) dialog.showModal();
}

function localDateTimeValue() {
  const date = new Date();
  date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
  return date.toISOString().slice(0, 16);
}

async function openBreakdownDialog() {
  $('#breakdown-form').reset();
  $('#duplicate-confirm-row').classList.add('hidden');
  const token = state.ticketToken || tokenFromPath();
  if (token) {
    try {
      const machine = await api(`/api/machines/by-qr/${encodeURIComponent(token)}`);
      const option = new Option(`${machine.machine_number} · ${machine.name}`, machine.qr_token, true, true);
      const select = $('#report-machine');
      if (![...select.options].some((item) => item.value === machine.qr_token)) select.add(option);
      select.value = machine.qr_token;
    } catch (error) {
      displayError(error);
      return;
    }
  }
  openDialog('breakdown-dialog');
}

function tokenFromPath() {
  const match = location.pathname.match(/^\/machine\/([^/]+)\/report\/?$/);
  return match ? decodeURIComponent(match[1]) : null;
}

function showTicketDetails(ticket) {
  const closure = ticket.closure;
  const content = `<div class="dialog-heading"><div><p class="eyebrow">${esc(ticket.ticket_number)}</p><h2>${esc(ticket.machine_number)} · ${esc(ticket.phenomenon)}</h2><p class="muted">${esc(ticket.status)} · ${esc(ticket.priority)} priority · Reported ${esc(ticket.reported_at)}</p></div><button type="button" class="icon-button close-dialog" aria-label="Close">×</button></div>
    <div class="detail-grid"><b>Description</b><span>${esc(ticket.description)}</span><b>Assigned technician</b><span>${esc(ticket.assigned_to || 'Unassigned')}</span>
    ${closure ? `<b>Classification</b><span>${esc(ticket.classification)}</span><b>Confirmed reason</b><span>${esc(closure.confirmed_reason)}</span><b>Root cause</b><span>${esc(closure.root_cause)}</span><b>Corrective action</b><span>${esc(closure.corrective_action)}</span><b>Handover</b><span>${esc(closure.handover_at)} · ${Math.floor(ticket.restoration_minutes / 60)}h ${ticket.restoration_minutes % 60}m</span><b>Spares</b><span>${esc(ticket.spares.map((part) => `${part.name} × ${part.quantity} ${part.unit}`).join(', ') || 'None recorded')}</span>` : ''}
    <b>Attendances</b><span>${esc(ticket.attendances.map((item) => `${item.technician} at ${item.attended_at}`).join('; ') || 'Not attended yet')}</span></div>
    <h3 class="timeline-heading">Ticket event history</h3><div class="timeline">${ticket.events.map((event) => `<div class="timeline-item"><strong>${esc(event.type.replaceAll('_', ' '))}</strong><span>${esc(event.user)} · ${esc(event.occurred_at)}</span><small>${esc(event.notes || [event.previous_status, event.new_status].filter(Boolean).join(' → '))}</small></div>`).join('')}</div>`;
  let dialog = $('#detail-dialog');
  if (!dialog) {
    dialog = document.createElement('dialog');
    dialog.id = 'detail-dialog';
    dialog.innerHTML = '<div class="dialog-form" id="detail-content"></div>';
    document.body.append(dialog);
  }
  $('#detail-content', dialog).innerHTML = content;
  dialog.showModal();
  $('.close-dialog', dialog).addEventListener('click', () => dialog.close(), { once: true });
}

async function downloadQr(machineId) {
  const response = await fetch(`/api/machines/${encodeURIComponent(machineId)}/qr.svg`, { credentials: 'same-origin' });
  if (!response.ok) throw new Error('Unable to generate QR code.');
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = `${state.machines.find((item) => item.id === machineId)?.machine_number || 'machine'}-QR.svg`;
  link.click();
  URL.revokeObjectURL(url);
}

async function onTableAction(event) {
  const button = event.target.closest('[data-action]');
  if (!button) return;
  const { action, id } = button.dataset;
  try {
    if (action === 'details') showTicketDetails(await api(`/api/breakdowns/${id}`));
    if (action === 'accept') {
      await api(`/api/breakdowns/${id}/status`, { method: 'POST', body: { status: 'acknowledged' } });
      notify('Job accepted. Acceptance time recorded.');
      await loadBreakdowns();
    }
    if (action === 'attend') {
      const notes = window.prompt('Attendance / diagnosis notes (optional):') || '';
      await api(`/api/breakdowns/${id}/attend`, { method: 'POST', body: { notes } });
      notify('Attendance recorded with server time.');
      await loadBreakdowns();
    }
    if (action === 'restore') {
      const ticket = await api(`/api/breakdowns/${id}`);
      const form = $('#closure-form');
      form.reset();
      form.elements.ticket_id.value = id;
      $('#closure-ticket').textContent = `${ticket.ticket_number} · ${ticket.machine_number}`;
      form.elements.handover_at.value = localDateTimeValue();
      openDialog('closure-dialog');
    }
    if (action === 'close') {
      if (!window.confirm('Mark this restored ticket as administratively closed?')) return;
      await api(`/api/breakdowns/${id}/close`, { method: 'POST' });
      notify('Breakdown administratively closed.');
      await loadBreakdowns();
    }
    if (action === 'qr') await downloadQr(id);
    if (action === 'history-machine') {
      state.machines = await api('/api/machines');
      setPage('history');
      $('#history-machine').value = id;
      await loadHistory(id);
    }
    if (action === 'deactivate-machine') {
      if (!window.confirm('Deactivate this machine? Historical breakdowns will be retained.')) return;
      await api(`/api/machines/${id}/deactivate`, { method: 'PATCH' });
      notify('Machine deactivated.');
      await loadMachines();
    }
    if (action === 'retry-notification') {
      const result = await api(`/api/notifications/${id}/retry`, { method: 'POST' });
      notify(result.status === 'delivered' ? 'Email delivery confirmed.' : `Email status: ${result.status}${result.error ? ` — ${result.error}` : ''}`, result.status !== 'delivered');
      await loadNotifications();
    }
  } catch (error) {
    displayError(error);
  }
}

async function submitForm(form, path, successMessage, mapper = (data) => data, method = 'POST') {
  const data = Object.fromEntries(new FormData(form).entries());
  const result = await api(path, { method, body: mapper(data) });
  form.closest('dialog')?.close();
  form.reset();
  notify(successMessage);
  return result;
}

$('#login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.currentTarget).entries());
  $('#login-error').textContent = '';
  try {
    const result = await api('/api/auth/login', { method: 'POST', body: values });
    showApp(result.user);
    await loadLookups();
    setPage('dashboard');
    if (tokenFromPath()) openBreakdownDialog();
  } catch (error) {
    $('#login-error').textContent = error.detail || error.message;
  }
});

$('#logout-button').addEventListener('click', async () => {
  try {
    await api('/api/auth/logout', { method: 'POST' });
    state.user = null;
    showLogin();
  } catch (error) { displayError(error); }
});

$('#main-nav').addEventListener('click', (event) => {
  const button = event.target.closest('[data-page]');
  if (button && !button.classList.contains('hidden')) setPage(button.dataset.page);
});
$('#plant-filter').addEventListener('change', () => loadDashboard().catch(displayError));
$('#report-plant').addEventListener('change', () => loadReports().catch(displayError));
$('#status-filter').addEventListener('change', () => loadBreakdowns().catch(displayError));
$('#breakdown-search').addEventListener('input', debounce(() => loadBreakdowns().catch(displayError), 250));
$('#machine-search').addEventListener('input', debounce(() => loadMachines().catch(displayError), 250));
$('#run-report').addEventListener('click', () => loadReports().catch(displayError));
$('#load-history').addEventListener('click', () => loadHistory().catch(displayError));
$('#quick-report').addEventListener('click', openBreakdownDialog);
$('#new-breakdown').addEventListener('click', openBreakdownDialog);
$('#new-machine').addEventListener('click', () => openDialog('machine-dialog'));
$('#upload-machines').addEventListener('click', () => $('#machine-import-file').click());
$('#new-user').addEventListener('click', () => openUserDialog());
$('#new-spare').addEventListener('click', () => openDialog('spare-dialog'));
$('#breakdown-table').addEventListener('click', onTableAction);
$('#machine-table').addEventListener('click', onTableAction);
$('#notification-table').addEventListener('click', onTableAction);
$('#user-table').addEventListener('click', (event) => {
  const button = event.target.closest('[data-action="edit-user"]');
  if (button && state.user.role === 'administrator') openUserDialog(button.dataset.id);
});
$$('.close-dialog').forEach((button) => button.addEventListener('click', () => button.closest('dialog').close()));
$('#history-machine').addEventListener('change', () => loadHistory().catch(displayError));
$('#machine-plant').addEventListener('change', (event) => {
  const departments = state.departments.filter((item) => String(item.plant_id) === event.currentTarget.value);
  fillSelect($('#machine-department'), departments, 'Not specified');
});
$('#user-plant').addEventListener('change', (event) => {
  const departments = state.departments.filter((item) => !event.currentTarget.value || String(item.plant_id) === event.currentTarget.value);
  fillSelect($('#user-department'), departments, 'All departments');
});
$('#closure-spares').addEventListener('change', () => {
  $('#spare-quantities').innerHTML = Array.from($('#closure-spares').selectedOptions).map((option) => {
    const part = state.spares.find((item) => item.id === option.value);
    return `<label class="quantity-row">${esc(part?.name || '')} quantity<input type="number" min="1" max="${esc(part?.current_stock || 1)}" value="1" data-spare-quantity="${esc(option.value)}"></label>`;
  }).join('');
});

$('#breakdown-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = Object.fromEntries(new FormData(form).entries());
  try {
    const key = getSubmissionKey();
    const result = await api('/api/breakdowns', {
      method: 'POST',
      headers: { 'Idempotency-Key': key },
      body: {
        machine_qr_token: values.machine_qr_token,
        phenomenon_id: Number(values.phenomenon_id),
        priority: values.priority,
        description: values.description,
        confirm_duplicate: form.elements.confirm_duplicate?.checked || false
      }
    });
    clearSubmissionKey();
    $('#breakdown-dialog').close();
    form.reset();
    notify(`Breakdown submitted: ${result.ticket_number}. Notifications were recorded in the delivery log.`);
    await Promise.all([loadBreakdowns(), loadDashboard()]);
  } catch (error) {
    displayError(error);
  }
});

$('#machine-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  try {
    await api('/api/machines', {
      method: 'POST',
      body: {
        ...data,
        sr_no: data.sr_no ? Number(data.sr_no) : null,
        plant_id: Number(data.plant_id),
        department_id: data.department_id ? Number(data.department_id) : null,
        year_of_commissioning: data.year_of_commissioning || null,
        manufacturer: data.manufacturer || null,
        model: data.model || null,
        serial_number: data.serial_number || null,
        location: data.location || null,
        ranking: data.ranking || null
      }
    });
    form.closest('dialog').close();
    form.reset();
    notify('Machine added. Its unique QR code is ready to download.');
    await Promise.all([loadMachines(), loadLookups()]);
  } catch (error) { displayError(error); }
});

$('#machine-import-file').addEventListener('change', async (event) => {
  const input = event.currentTarget;
  const file = input.files[0];
  if (!file) return;
  const uploadButton = $('#upload-machines');
  const formData = new FormData();
  formData.append('file', file);
  uploadButton.disabled = true;
  try {
    const result = await api('/api/machines/import', { method: 'POST', body: formData });
    notify(`${result.created} machine${result.created === 1 ? '' : 's'} imported successfully.`);
    await Promise.all([loadMachines(), loadLookups()]);
  } catch (error) {
    displayError(error);
  } finally {
    input.value = '';
    uploadButton.disabled = false;
  }
});

$('#closure-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = Object.fromEntries(new FormData(form).entries());
  const spares = $$('[data-spare-quantity]', $('#spare-quantities')).map((field) => ({
    spare_part_id: field.dataset.spareQuantity, quantity: Number(field.value)
  }));
  try {
    await api(`/api/breakdowns/${encodeURIComponent(values.ticket_id)}/restore`, {
      method: 'POST',
      body: {
        ...values,
        handover_at: new Date(values.handover_at).toISOString(),
        spares
      }
    });
    form.closest('dialog').close();
    notify('Machine handover recorded. Downtime and stock are updated once.');
    await Promise.all([loadBreakdowns(), loadSpares(), loadDashboard()]);
  } catch (error) { displayError(error); }
});

$('#user-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = Object.fromEntries(new FormData(form).entries());
  const userId = values.user_id;
  const body = {
    ...values,
    password: values.password || null,
    email: values.email || null,
    plant_id: values.plant_id ? Number(values.plant_id) : null,
    department_id: values.department_id ? Number(values.department_id) : null,
    notification_enabled: form.elements.notification_enabled.checked
  };
  delete body.user_id;
  try {
    await api(userId ? `/api/users/${encodeURIComponent(userId)}` : '/api/users', {
      method: userId ? 'PUT' : 'POST',
      body
    });
    form.closest('dialog').close();
    notify(userId ? 'User details updated.' : 'User created. Share credentials securely.');
    await loadUsers();
  } catch (error) { displayError(error); }
});

$('#spare-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const values = Object.fromEntries(new FormData(form).entries());
  try {
    await api('/api/spares', { method: 'POST', body: {
      ...values, opening_stock: Number(values.opening_stock), minimum_stock: Number(values.minimum_stock)
    } });
    form.closest('dialog').close();
    notify('Spare part added.');
    await loadSpares();
  } catch (error) { displayError(error); }
});

$('#global-search').addEventListener('keydown', async (event) => {
  if (event.key !== 'Enter' || !event.currentTarget.value.trim()) return;
  try {
    const result = await api(`/api/search?q=${encodeURIComponent(event.currentTarget.value.trim())}`);
    const message = `${result.machines.length} machines, ${result.breakdowns.length} breakdowns, ${result.spares.length} spares`;
    notify(message);
    if (result.breakdowns.length) {
      $('#breakdown-search').value = event.currentTarget.value.trim();
      setPage('breakdowns');
    } else if (result.machines.length) {
      $('#machine-search').value = event.currentTarget.value.trim();
      setPage('machines');
    }
  } catch (error) { displayError(error); }
});

function debounce(callback, wait) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => callback(...args), wait);
  };
}

async function boot() {
  state.ticketToken = tokenFromPath();
  try {
    const user = await api('/api/auth/me');
    showApp(user);
    await loadLookups();
    setPage(state.ticketToken ? 'breakdowns' : 'dashboard');
    if (state.ticketToken) openBreakdownDialog();
  } catch (error) {
    if (error.status === 401) showLogin();
    else {
      $('#connection-error').textContent = `Unable to reach the maintenance service: ${error.message}`;
      $('#connection-error').classList.remove('hidden');
      showLogin();
    }
  }
}

boot();
