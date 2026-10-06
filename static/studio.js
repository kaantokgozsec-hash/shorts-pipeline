/* Queue controls and stable media galleries for Shorts Studio. */
let STUDIO_JOBS = [];
const IN_FLIGHT = new Set();
const ACTIVE_STATES = ['queued', 'processing', 'cancelling'];
const JOB_APIS = {clip: '/api/jobs', collage: '/api/collage/jobs', download: '/api/downloader/jobs'};
const PENDING_ACTIONS = new Set();
const DRAFT_READY = new Set();
let draftTimer;
let DRAFT_STATE = {};
try { DRAFT_STATE = JSON.parse(localStorage.getItem('studio-draft-v1') || '{}') || {}; } catch (_) {}

async function studioFetch(url, options = {}) {
  const {timeout = 30000, ...init} = options;
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (init.signal?.aborted) controller.abort();
  init.signal?.addEventListener('abort', abort, {once:true});
  const timer = setTimeout(abort, timeout);
  try {
    return await fetch(url, {...init, signal:controller.signal});
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new Error(error.name === 'AbortError'
      ? 'The request timed out. Check the job history before submitting again.'
      : 'Studio is unreachable. Check that the local server is running.');
  } finally {
    clearTimeout(timer); init.signal?.removeEventListener('abort', abort);
  }
}

async function apiJson(url, options) {
  const res = await studioFetch(url, options);
  if (!res.ok) throw new Error(await responseError(res));
  return res.json();
}

function setButtonBusy(button, busy, label) {
  if (!button) return;
  if (busy && !button.dataset.idleLabel) button.dataset.idleLabel = button.textContent.trim();
  button.disabled = busy;
  button.setAttribute('aria-busy', String(busy));
  button.textContent = busy ? label : (button.dataset.idleLabel || button.textContent);
}

function viewNotice(view, key, message, retry) {
  const section = document.getElementById('view-' + view);
  let notice = document.getElementById('notice-' + key);
  if (!notice) {
    notice = document.createElement('div'); notice.id = 'notice-' + key;
    notice.className = 'view-notice'; notice.setAttribute('role', 'status');
    section.prepend(notice);
  }
  notice.hidden = !message;
  notice.dataset.error = String(!!retry);
  notice.replaceChildren();
  if (!message) return;
  const text = document.createElement('span'); text.textContent = message; notice.append(text);
  if (retry) {
    const btn = document.createElement('button'); btn.className = 'btn btn-sm'; btn.textContent = 'Retry';
    btn.onclick = async () => {
      btn.disabled = true;
      try { await retry(); }
      catch (error) { viewNotice(view,key,error.message,retry); }
      finally { if (btn.isConnected) btn.disabled = false; }
    }; notice.append(btn);
  }
}

function installStudioInteractions() {
  const main = document.getElementById('main-content'); main.tabIndex = -1;
  document.querySelector('.skip-link').onclick = e => { e.preventDefault(); main.focus({preventScroll:true}); window.scrollTo({top:0,behavior:'instant'}); };
  document.querySelectorAll('.nav-item').forEach(button => {
    button.title = button.textContent.trim();
    button.setAttribute('aria-controls', 'view-' + button.dataset.view);
  });
  // Connect labels inside row/swatch wrappers as well as direct field labels.
  document.querySelectorAll('label.label:not([for])').forEach(label => {
    const sibling = label.nextElementSibling;
    const input = sibling?.matches('input,select,textarea') ? sibling : sibling?.querySelector('input[id],select[id],textarea[id]');
    if (input?.id) label.htmlFor = input.id;
  });
  document.querySelectorAll('.bar').forEach(bar => {
    bar.setAttribute('role','progressbar'); bar.setAttribute('aria-label','Job progress');
    bar.setAttribute('aria-valuemin','0'); bar.setAttribute('aria-valuemax','100');
  });
  const status = document.getElementById('gpuText').parentElement;
  status.classList.add('connection-pill'); status.title = 'Refresh connection and hardware status';
  status.tabIndex = 0; status.setAttribute('role','button');
  status.onclick = fetchSystemStatus;
  status.onkeydown = e => { if (['Enter',' '].includes(e.key)) { e.preventDefault(); fetchSystemStatus(); } };
  const stage = document.getElementById('ovStage');
  let dragging = false;
  stage.addEventListener('pointerdown', e => {
    if (!OVERLAYS.length || e.button !== 0) return;
    e.preventDefault(); stage.focus({preventScroll:true}); dragging = true;
    stage.setPointerCapture(e.pointerId); ovPlace(e);
  });
  stage.addEventListener('pointermove', e => { if (dragging) ovPlace(e); });
  const stop = () => { if (dragging) saveOverlayDraft(); dragging = false; };
  stage.addEventListener('pointerup', stop); stage.addEventListener('pointercancel', stop);
  stage.addEventListener('lostpointercapture', stop);
  stage.addEventListener('keydown', e => {
    const delta = {ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
    if (!delta || !OVERLAYS.length) return;
    e.preventDefault(); const o = _ovActive(), step = e.shiftKey ? .05 : .005;
    ovAnchor(Math.max(0, Math.min(1, o.cx + delta[0]*step)), Math.max(0, Math.min(1, o.cy + delta[1]*step)));
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { flushDraft(); stopBgmPreview(); }
    else { fetchSystemStatus(); loadJobs(); loadCollageJobs(); loadDownloadJobs(); }
  });
  window.addEventListener('pagehide', () => { flushDraft(); saveOverlayDraft(); });
}

function updateQueueBadge(kind, jobs) {
  const view = {clip:'create',collage:'collage',download:'downloader'}[kind];
  const nav = document.querySelector(`.nav-item[data-view="${view}"]`);
  let badge = nav.querySelector('.nav-count');
  if (!badge) { badge = document.createElement('span'); badge.className = 'nav-count'; nav.append(badge); }
  const count = jobs.filter(j => ACTIVE_STATES.includes(j.status)).length;
  badge.hidden = !count; if (badge.textContent !== String(count)) badge.textContent = count;
  badge.setAttribute('aria-label', count + ' active jobs');
}

function installJobHistory() {
  for (const [kind, cardId] of Object.entries({clip:'activeJobCard', collage:'collageJobCard', download:'dlJobCard'})) {
    const panel = document.createElement('div');
    panel.className = 'card'; panel.style.marginTop = '22px';
    panel.innerHTML = `<div class="card-head"><div class="card-title">Job history &amp; queue</div></div><div class="card-body" id="history-${kind}"><div class="hint">No jobs yet.</div></div>`;
    document.getElementById(cardId).after(panel);
  }
}

function renderJobHistory(kind, jobs) {
  const panel = document.getElementById('history-' + kind);
  if (!panel) return;
  const ordered = [...jobs.filter(j => ['processing', 'cancelling'].includes(j.status)),
    ...jobs.filter(j => j.status === 'queued').reverse(),
    ...jobs.filter(j => !ACTIVE_STATES.includes(j.status)).slice(0, 12)];
  updateQueueBadge(kind, jobs);
  if (!ordered.length) { panel.innerHTML = '<div class="hint">No jobs yet.</div>'; return; }
  panel.querySelector('.hint:only-child')?.remove();
  const existing = new Map([...panel.children].map(row => [row.dataset.jobId, row]));
  const keep = new Set(); let cursor = panel.firstElementChild;
  for (const j of ordered) {
    let row = existing.get(j.id);
    if (!row) {
      row = document.createElement('div'); row.className = 'job-row'; row.dataset.jobId = j.id;
      row.innerHTML = '<div class="job-row-main"><div class="job-row-title"><strong></strong><div class="hint"><time></time> · <span class="job-status"></span></div></div><button class="btn btn-sm" onclick="jobAction(this)"></button></div><div class="job-stage hint"></div>';
    }
    const active = ACTIVE_STATES.includes(j.status);
    const title = j.title || (kind === 'clip' ? j.url || 'Clip job' : kind === 'collage' ? 'Collage batch' : 'Download batch');
    const action = active ? 'cancel' : 'retry';
    const signature = JSON.stringify([title,j.created_at,j.status,j.progress,j.error,j.current_stage,PENDING_ACTIONS.has(kind + ':' + j.id)]);
    if (row.dataset.signature === signature) {
      keep.add(row); if (row !== cursor) panel.insertBefore(row,cursor); cursor = row.nextElementSibling; continue;
    }
    row.dataset.signature = signature;
    row.querySelector('strong').textContent = title;
    const time = row.querySelector('time'); time.dateTime = j.created_at || '';
    const date = new Date(j.created_at); time.textContent = Number.isNaN(date.getTime()) ? (j.created_at || '') : date.toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
    const status = row.querySelector('.job-status'); status.dataset.status = j.status;
    status.textContent = j.status + (active ? ' · ' + Number(j.progress || 0) + '%' : '');
    const stage = row.querySelector('.job-stage'); stage.textContent = j.error || j.current_stage || '';
    stage.style.color = j.status === 'failed' ? '#fca5a5' : '';
    const button = row.querySelector('button'); Object.assign(button.dataset, {kind,jobId:j.id,action});
    button.disabled = j.status === 'cancelling' || PENDING_ACTIONS.has(kind + ':' + j.id);
    button.textContent = active ? (j.status === 'cancelling' ? 'Stopping…' : 'Cancel') : (j.status === 'completed' ? 'Run again' : 'Retry');
    keep.add(row); if (row !== cursor) panel.insertBefore(row,cursor); cursor = row.nextElementSibling;
  }
  for (const row of [...panel.children]) if (!keep.has(row)) row.remove();
}

async function jobAction(button) {
  const {kind, jobId, action} = button.dataset;
  const key = kind + ':' + jobId;
  if (PENDING_ACTIONS.has(key)) return;
  PENDING_ACTIONS.add(key); setButtonBusy(button,true,action === 'cancel' ? 'Stopping…' : 'Queuing…');
  try {
    const res = await studioFetch(`${JOB_APIS[kind]}/${encodeURIComponent(jobId)}/${action}`, {method:'POST'});
    if (!res.ok) throw new Error(await responseError(res));
    showToast(action === 'cancel' ? 'Stopping safely; finished files will be kept' : 'New job queued with the same settings', 'ok');
    await ({clip:loadJobs, collage:loadCollageJobs, download:loadDownloadJobs}[kind])();
  } catch (e) { showToast(e.message, 'bad'); }
  finally { PENDING_ACTIONS.delete(key); setButtonBusy(button,false); await ({clip:loadJobs,collage:loadCollageJobs,download:loadDownloadJobs}[kind])(); }
}

async function responseError(res) {
  const data = await res.json().catch(() => ({}));
  if (Array.isArray(data.detail)) return data.detail.map(e => `${e.loc.slice(1).join('.')}: ${e.msg}`).join('; ');
  return typeof data.detail === 'string' ? data.detail : `Server error ${res.status}`;
}

function updateLogs(element, logs) {
  const text = JSON.stringify(logs || []);
  if (element.dataset.logs === text) return;
  const follow = element.scrollHeight - element.scrollTop - element.clientHeight < 40;
  element.dataset.logs = text;
  element.innerHTML = (logs || []).map(l => `<div class="${l.includes('ERROR') ? 'err' : ''}">${escapeHtml(l)}</div>`).join('');
  if (follow) element.scrollTop = element.scrollHeight;
}

function setGallery(grid, html) {
  if (grid._lastHtml === html) return;
  grid._lastHtml = html;
  const existing = new Map([...grid.children].map(card => [card.dataset.mediaKey, card]));
  const template = document.createElement('template'); template.innerHTML = html;
  const keep = new Set();
  let cursor = grid.firstElementChild;
  for (const newCard of [...template.content.children]) {
    const card = existing.get(newCard.dataset.mediaKey) || newCard;
    if (card !== newCard) {
      const oldBody = card.querySelector('.short-body');
      const newBody = newCard.querySelector('.short-body');
      if (oldBody && newBody && oldBody.innerHTML !== newBody.innerHTML) oldBody.replaceWith(newBody);
    }
    keep.add(card);
    if (card !== cursor) grid.insertBefore(card, cursor);
    cursor = card.nextElementSibling;
  }
  for (const card of [...grid.children]) if (!keep.has(card)) card.remove();
}

function draftInputs() {
  return [...document.querySelectorAll('#view-create input[id], #view-create select[id], #view-create textarea[id], #view-collage input[id], #view-collage select[id], #view-downloader input[id], #view-downloader select[id], #view-downloader textarea[id]')]
    .filter(el => !['password','file','hidden'].includes(el.type));
}
function saveDraft(event) {
  if (event && !draftInputs().includes(event.target)) return;
  const view = event?.target.closest('.view')?.id;
  for (const el of draftInputs()) {
    const section = el.closest('.view').id;
    if (view ? section !== view : !DRAFT_READY.has(section.replace('view-',''))) continue;
    if (el.tagName === 'SELECT' && !el.options.length) continue;
    DRAFT_STATE[el.id] = el.type === 'checkbox' ? el.checked : el.value;
  }
  clearTimeout(draftTimer); draftTimer = setTimeout(flushDraft,200);
}
function flushDraft() {
  clearTimeout(draftTimer);
  try { localStorage.setItem('studio-draft-v1', JSON.stringify(DRAFT_STATE)); } catch (_) {}
}
function restoreDraft(view) {
  try {
    const draft = DRAFT_STATE;
    for (const el of draftInputs()) {
      if (view && el.closest('.view').id !== 'view-' + view) continue;
      if (!(el.id in draft)) continue;
      if (el.type === 'checkbox') el.checked = !!draft[el.id];
      else if (el.tagName !== 'SELECT' || [...el.options].some(o => o.value === draft[el.id])) el.value = draft[el.id];
    }
    if (!view || view === 'create') {
      onSmoothingInput(document.getElementById('smoothingRange').value);
      onCapSizeInput(document.getElementById('captionSizeInput').value);
      onCaptionPosInput();
      onBgmVolume(document.getElementById('bgmVolume').value);
      onBgmStart(document.getElementById('bgmStart').value);
      onBgmChange();
      const preset = PRESET_CACHE[document.getElementById('presetInput').value];
      if (preset) document.getElementById('presetHint').textContent = preset.description;
      if (typeof onDirectClipChange === 'function') onDirectClipChange();
    }
    if (!view || view === 'collage') {
      onCollageModeChange();
      document.getElementById('collageCountValue').innerText = document.getElementById('collageCount').value;
      onCollageSplitInput(document.getElementById('collageSplit').value);
    }
    if (!view || view === 'downloader') onDownloaderModeChange();
  } catch (e) { console.warn('Draft restore', e); }
}

async function copyPostingKit(button) {
  const short = STUDIO_JOBS.flatMap(j => j.shorts || []).find(s => s.filename === button.dataset.filename);
  if (!short) return;
  const text = [short.upload_title || short.title, short.upload_description, short.hashtags_text].filter(Boolean).join('\n\n');
  try { await navigator.clipboard.writeText(text); showToast('Posting kit copied', 'ok'); }
  catch (e) { showToast('Clipboard unavailable in this browser', 'bad'); }
}
