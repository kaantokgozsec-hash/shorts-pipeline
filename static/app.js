const PAGE_META = {
  create: ['Create', 'Turn a long video into vertically framed shorts'],
  collage: ['Collage', 'Split-screen brainrot clips — gameplay + memes'],
  downloader: ['Downloader', 'Stock the meme folders from IG / TikTok / Shorts'],
  overlay: ['Overlay', 'A fixed image stuck to the glass over every output'],
  overlayvideo: ['Overlay Video', 'Upload a video, get it back with the overlay preset — nothing else'],
  dubbing: ['Voice & Dubbing', 'Full-length voiceovers, saved voices and optional captions'],
  motion: ['HyperFrames', 'Direct, edit and export Jupiter campaigns with HyperFrames'],
  library: ['Library', 'Rendered videos and posting kits'],
  settings: ['Settings', 'Models, keys and hardware'],
  guide: ['Guide', 'How framing, captions and output work'],
};
let activeJobId = null;
let pollInterval = null;
let previewUrl = null;
let previewTimer = null;
let previewController;
let previewVersion = 0;
let previewSignature = '';
let currentView = '';
const viewScroll = {};
const RESOURCE_TASKS = {};
let overlaySavedSignature = '[]';

window.addEventListener('DOMContentLoaded', async () => {
  installJobHistory();
  installStudioInteractions();
  document.addEventListener('input', saveDraft);
  document.addEventListener('change', saveDraft);
  window.addEventListener('popstate', () => switchView(location.hash.slice(1), false));
  switchView(location.hash.slice(1) || 'create', false);
  restoreDraft();
  const settingsTask = loadSettings();
  const initialise = (view, buttonId, tasks) => {
    const run = async () => {
      if (RESOURCE_TASKS[view]) return RESOURCE_TASKS[view];
      const button = document.getElementById(buttonId);
      setButtonBusy(button,true,'Loading…');
      viewNotice(view,view + '-resources','Loading studio resources…');
      RESOURCE_TASKS[view] = (async () => {
        try {
          await tasks(); DRAFT_READY.add(view); restoreDraft(view);
          viewNotice(view,view + '-resources','');
          if (view === 'create') onStyleChange(true);
          if (view === 'overlay') saveOverlayDraft();
        } catch (e) { viewNotice(view,view + '-resources',e.message,run); }
        finally { setButtonBusy(button,false); delete RESOURCE_TASKS[view]; }
      })();
      return RESOURCE_TASKS[view];
    };
    run();
  };
  initialise('create','startBtn',async () => {
    await Promise.all([loadFonts(), loadBgmTracks(), settingsTask.catch(() => loadSettings())]);
  });
  initialise('collage','collageStartBtn',loadCollageMaterials);
  initialise('downloader','dlStartBtn',loadDownloaderTargets);
  initialise('overlay','ovSaveBtn',async () => {
    await Promise.all([loadOverlays(),settingsTask.catch(() => loadSettings())]); restoreOverlayDraft(); syncOverlayControls(); renderOverlayList(); renderOverlayPreview();
  });
  settingsTask.catch(e => viewNotice('settings','settings-load',e.message, async () => {
    try { await loadSettings(); viewNotice('settings','settings-load',''); }
    catch (error) { viewNotice('settings','settings-load',error.message,loadSettings); }
  }));
  fetchSystemStatus(); loadJobs(); loadCollageJobs(); loadDownloadJobs();
  setInterval(() => { if (!document.hidden) fetchSystemStatus(); }, 30000);
  setInterval(() => {
    if (!pollInterval) loadJobs();
    if (!collagePollInterval) loadCollageJobs();
    if (!dlPollInterval) loadDownloadJobs();
  }, 15000);
});

/* ---------- Views ---------- */
function switchView(name, navigate = true) {
  if (!PAGE_META[name]) name = 'create';
  if (name === currentView) return;
  if (currentView) viewScroll[currentView] = window.scrollY;
  if (currentView === 'create') stopBgmPreview();
  document.querySelectorAll('.view.active video').forEach(video => video.pause());
  currentView = name;
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  document.getElementById('view-' + name).classList.add('active');
  document.querySelectorAll('.nav-item').forEach(n => {
    n.classList.toggle('active', n.dataset.view === name);
    if (n.dataset.view === name) n.setAttribute('aria-current','page'); else n.removeAttribute('aria-current');
  });
  const meta = PAGE_META[name] || PAGE_META.create;
  document.getElementById('pageTitle').innerText = meta[0];
  document.getElementById('pageSub').innerText = meta[1];
  document.title = `${meta[0]} · Shorts Studio`;
  if (navigate) history.pushState({view:name},'', '#' + name);
  window.scrollTo({top:viewScroll[name] || 0,behavior:'instant'});
  if (name === 'dubbing' && typeof loadDubbing === 'function') loadDubbing();
  if (name === 'overlayvideo' && typeof loadOverlayVideo === 'function') loadOverlayVideo();
}

/* ---------- System ---------- */
async function fetchSystemStatus() {
  try {
    const d = await apiJson('/api/system');
    document.getElementById('gpuText').innerText = d.gpu_name ? `${d.gpu_name}` : 'CPU mode';
    document.getElementById('gpuText').parentElement.dataset.offline = 'false';
    const pill = document.getElementById('stalePill');
    if (pill) pill.style.display = d.code_stale ? 'flex' : 'none';
  } catch (e) {
    document.getElementById('gpuText').innerText = 'Disconnected · retry';
    document.getElementById('gpuText').parentElement.dataset.offline = 'true';
  }
}

/* ---------- Fonts ---------- */
async function loadFonts() {
  const sel = document.getElementById('fontInput');
  try {
    const d = await apiJson('/api/fonts');
    sel.innerHTML = '';
    (d.fonts || []).forEach(f => {
      const o = document.createElement('option');
      o.value = f.name; o.innerText = f.name;
      sel.appendChild(o);
    });
    if (!sel.options.length) {
      ['The Bold Font', 'Anton', 'Bebas Neue', 'Bangers'].forEach(n => {
        const o = document.createElement('option'); o.value = n; o.innerText = n; sel.appendChild(o);
      });
    }
  } catch (e) { throw e; }
  await loadPresets();
}

/* ---------- Caption presets ---------- */
const PRESET_CACHE = {};
async function loadPresets() {
  const sel = document.getElementById('presetInput');
  if (!sel) return;
  try {
    const d = await apiJson('/api/presets');
    sel.innerHTML = '';
    (d.presets || []).forEach(p => {
      PRESET_CACHE[p.key] = p;
      const o = document.createElement('option');
      o.value = p.key; o.innerText = p.label;
      sel.appendChild(o);
    });
    sel.value = d.default || 'classic';
    if (!DRAFT_READY.has('create')) applyPreset(sel.value);
  } catch (e) { throw e; }
}
function applyPreset(key) {
  const p = PRESET_CACHE[key];
  if (!p) return;
  const setVal = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined && v !== null) el.value = v; };
  setVal('fontInput', p.font_name);
  if (p.font_size) {
    setVal('captionSizeInput', p.font_size);
    const l = document.getElementById('capSizeValue');
    if (l) l.innerText = p.font_size + 'px';
  }
  setVal('captionColorInput', p.caption_color);
  setVal('highlightColorInput', p.highlight_color);
  const hint = document.getElementById('presetHint');
  if (hint && p.description) hint.innerText = p.description;
  onStyleChange(true);
  saveDraft();
}

/* ---------- Live preview ---------- */
function onSmoothingInput(v) {
  document.getElementById('smoothingValue').innerText = Number(v).toFixed(2);
  document.getElementById('setSmoothing').value = v;
}
function onCapSizeInput(v) {
  document.getElementById('capSizeValue').innerText = v + 'px';
  onStyleChange();
}
function onCaptionPosInput(immediate) {
  const input = document.getElementById('captionPosInput');
  if (!input) { onStyleChange(immediate); return; }
  const v = parseInt(input.value, 10) || 0;
  const name = v <= 20 ? ' · top' : (v >= 40 && v <= 60 ? ' · middle' : (v >= 65 ? ' · lower third' : ''));
  const label = document.getElementById('captionPosValue');
  if (label) label.innerText = v + '%' + name;
  onStyleChange(immediate);
}
function onDirectClipChange() {
  const input = document.getElementById('directClipInput');
  const direct = !!(input && input.checked);
  for (const id of ['numClipsInput','forceAnalysisInput','layoutModeInput','smoothingRange','punchInInput']) {
    const el = document.getElementById(id);
    if (el) el.disabled = direct;
  }
  // A direct clip is usually a finished phone-format video: captions belong on
  // the middle line unless the operator already moved the position slider.
  const pos = document.getElementById('captionPosInput');
  if (direct && pos && Number(pos.value) === 80) pos.value = '50';
  const hint = document.getElementById('directClipHint');
  if (hint) hint.innerText = direct
    ? 'Direct clip is on: the whole file becomes one short. No AI moment picking and no reframing — captions, music, hook and overlays still apply.'
    : 'Tick this when your file is already the short you want: the whole file becomes one short with no AI moment picking and no crop. Captions, music, hook and overlays still apply.';
  onCaptionPosInput(true);
}
function onStyleChange(immediate) {
  const badge = document.getElementById('previewBadge');
  const direct = !!document.getElementById('directClipInput')?.checked;
  const mode = direct ? 'direct' : document.getElementById('layoutModeInput').value;
  badge.innerText = mode;
  const hints = {
    auto: 'Auto studies each shot locally and picks the right treatment: a talking head gets a tracked face crop; animation, screen-share, graphics and action footage keep the whole frame so nothing important is cut off.',
    track: 'Every shot is cropped to the largest stable face.',
    wide: 'The whole 16:9 frame is shown at full width over a blurred bed. Nothing is cropped away.',
    general: 'The frame is enlarged and centred over a blurred bed — good for two-person panels.',
    center: 'A fixed centred 9:16 crop with no tracking at all.',
    direct: 'Direct clip: the whole file is kept as one short — no AI moment picking and no crop. The whole frame is fitted (blurred bed if the source is not already the target shape).',
  };
  document.getElementById('layoutHint').innerText = hints[mode] || hints.auto;
  const aw = document.getElementById('activeWordInput');
  aw.max = Math.max(0, document.getElementById('sampleTextInput').value.trim().split(/\s+/).length - 1);
  if (Number(aw.value) > Number(aw.max)) aw.value = aw.max;
  document.getElementById('activeWordValue').innerText = aw.value;
  clearTimeout(previewTimer);
  // Invalidate in-flight work as soon as a control changes, before the debounce.
  previewVersion++; previewController?.abort();
  if (!DRAFT_READY.has('create')) return;
  if (immediate) { renderPreview(); return; }
  previewTimer = setTimeout(renderPreview, 260);
}
async function renderPreview() {
  const version = previewVersion;
  const payload = {
    font_name: document.getElementById('fontInput').value || 'The Bold Font',
    font_size: parseInt(document.getElementById('captionSizeInput').value, 10) || 72,
    primary_color: document.getElementById('captionColorInput').value,
    highlight_color: document.getElementById('highlightColorInput').value,
    headline_banner: document.getElementById('bannerTextInput').value,
    caption_text: document.getElementById('sampleTextInput').value || 'your captions look like this',
    active_word: parseInt(document.getElementById('activeWordInput').value, 10) || 0,
    caption_pos: (parseInt(document.getElementById('captionPosInput')?.value, 10) || 80) / 100,
    layout_mode: document.getElementById('directClipInput')?.checked ? 'wide' : document.getElementById('layoutModeInput').value,
    aspect_ratio: document.getElementById('aspectRatioInput').value,
    caption_preset: document.getElementById('presetInput').value,
  };
  const signature = JSON.stringify(payload);
  const phone = document.getElementById('previewImg').parentElement;
  phone.style.aspectRatio = payload.aspect_ratio.replace(':',' / ');
  const [ratioWidth,ratioHeight] = payload.aspect_ratio.split(':').map(Number);
  phone.style.setProperty('--preview-aspect',ratioWidth / ratioHeight);
  if (signature === previewSignature && previewUrl) {
    phone.setAttribute('aria-busy','false');
    document.getElementById('previewMeta').textContent = `${payload.aspect_ratio} · ${payload.font_name} · ${payload.font_size}px`;
    return;
  }
  previewController = new AbortController();
  phone.setAttribute('aria-busy','true');
  document.getElementById('previewMeta').textContent = 'Updating preview…';
  try {
    const res = await studioFetch('/api/preview-caption', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
      signal: previewController.signal,
    });
    if (!res.ok) throw new Error(await responseError(res));
    const blob = await res.blob();
    if (version !== previewVersion) return;
    const img = document.getElementById('previewImg');
    const nextUrl = URL.createObjectURL(blob);
    const ready = new Image(); ready.src = nextUrl;
    try { await ready.decode(); } catch (error) { URL.revokeObjectURL(nextUrl); throw error; }
    if (version !== previewVersion) { URL.revokeObjectURL(nextUrl); return; }
    const oldUrl = previewUrl; previewUrl = nextUrl; previewSignature = signature; img.src = nextUrl;
    if (oldUrl) URL.revokeObjectURL(oldUrl);
    document.getElementById('previewMeta').innerText =
      `${payload.aspect_ratio} · ${payload.font_name} · ${payload.font_size}px`;
  } catch (e) {
    if (version === previewVersion) document.getElementById('previewMeta').textContent = 'Preview unavailable · change a control to retry';
  } finally { if (version === previewVersion) phone.setAttribute('aria-busy','false'); }
}

/* ---------- Settings ---------- */
async function loadSettings() {
  const saveButton = document.getElementById('settingsSaveBtn');
  setButtonBusy(saveButton,true,'Loading…');
  try {
    const s = await apiJson('/api/settings');
    document.getElementById('setProvider').value = s.llm_provider || 'deepseek';
    document.getElementById('setDeepseekKey').value = s.deepseek_api_key || '';
    document.getElementById('setDeepseekModel').value = s.deepseek_model || 'deepseek-4.1-flash';
    document.getElementById('setDeepseekBaseUrl').value = s.deepseek_base_url || 'https://api.deepseek.com';
    document.getElementById('setGeminiKey').value = s.gemini_api_key || '';
    document.getElementById('setWhisperDevice').value = s.whisper_device || 'auto';
    document.getElementById('setWhisperModel').value = s.whisper_model || 'base';
    document.getElementById('setGeminiModel').value = s.gemini_model || 'gemini-2.5-flash';
    document.getElementById('setOpenaiKey').value = s.openai_api_key || '';
    document.getElementById('setOpenaiModel').value = s.openai_model || 'gpt-4o-mini';
    if (!DRAFT_READY.has('create')) {
      const sm = s.smoothing_factor ?? 0.08;
      document.getElementById('smoothingRange').value = sm;
      document.getElementById('setSmoothing').value = sm;
      document.getElementById('smoothingValue').innerText = Number(sm).toFixed(2);
      if (s.default_aspect_ratio) document.getElementById('aspectRatioInput').value = s.default_aspect_ratio;
      if (s.default_num_clips) document.getElementById('numClipsInput').value = String(s.default_num_clips);
      if (s.default_layout_mode) document.getElementById('layoutModeInput').value = s.default_layout_mode;
    }
    document.getElementById('currentEngineLabel').innerText = s[(s.llm_provider || 'deepseek') + '_model'] || s.llm_provider;
    toggleProviderFields();

    // Fixed screen overlays (list; falls back to the legacy single slot)
    const ovList = (Array.isArray(s.overlays) && s.overlays.length)
      ? s.overlays
      : ((s.overlay && s.overlay.image) ? [s.overlay] : []);
    if (!DRAFT_READY.has('overlay')) {
      OVERLAYS = ovList.map(o => Object.assign({}, OV_DEFAULT, o));
      overlaySavedSignature = JSON.stringify(OVERLAYS); OV_ACTIVE = 0;
      renderOverlayList(); syncOverlayControls(); renderOverlayPreview();
    }
    viewNotice('settings','settings-load','');
  } finally { setButtonBusy(saveButton,false); }
}
function toggleProviderFields() {
  const p = document.getElementById('setProvider').value;
  document.getElementById('deepseekFields').style.display = p === 'deepseek' ? 'block' : 'none';
  document.getElementById('geminiFields').style.display = p === 'gemini' ? 'block' : 'none';
  document.getElementById('openaiFields').style.display = p === 'openai' ? 'block' : 'none';
}
async function saveSettings() {
  const btn = document.getElementById('settingsSaveBtn');
  if (btn.disabled) return;
  setButtonBusy(btn,true,'Saving…');
  const payload = {
    llm_provider: document.getElementById('setProvider').value,
    deepseek_api_key: document.getElementById('setDeepseekKey').value.trim(),
    deepseek_model: document.getElementById('setDeepseekModel').value.trim(),
    deepseek_base_url: document.getElementById('setDeepseekBaseUrl').value.trim(),
    gemini_api_key: document.getElementById('setGeminiKey').value.trim(),
    gemini_model: document.getElementById('setGeminiModel').value.trim(),
    openai_api_key: document.getElementById('setOpenaiKey').value.trim(),
    openai_model: document.getElementById('setOpenaiModel').value.trim(),
    whisper_model: document.getElementById('setWhisperModel').value.trim(),
    whisper_device: document.getElementById('setWhisperDevice').value,
    smoothing_factor: parseFloat(document.getElementById('smoothingRange').value) || 0.08,
    default_aspect_ratio: document.getElementById('aspectRatioInput').value,
    default_num_clips: parseInt(document.getElementById('numClipsInput').value, 10) || 3,
    default_layout_mode: document.getElementById('layoutModeInput').value,
  };
  try {
    await apiJson('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    document.getElementById('currentEngineLabel').textContent = payload[payload.llm_provider + '_model'];
    showToast('Settings saved — applies to the next job', 'ok');
  } catch (e) { showToast(e.message, 'bad'); }
  finally { setButtonBusy(btn,false); }
}
async function testApiConnection() {
  const box = document.getElementById('testResultBox');
  const btn = document.getElementById('testBtn');
  if (btn.disabled) return;
  setButtonBusy(btn,true,'Testing…');
  box.style.display = 'block';
  box.innerHTML = '<div class="banner banner-info">Contacting model endpoint…</div>';
  const payload = {
    llm_provider: document.getElementById('setProvider').value,
    deepseek_api_key: document.getElementById('setDeepseekKey').value.trim(),
    deepseek_model: document.getElementById('setDeepseekModel').value.trim(),
    deepseek_base_url: document.getElementById('setDeepseekBaseUrl').value.trim(),
    gemini_api_key: document.getElementById('setGeminiKey').value.trim(),
    gemini_model: document.getElementById('setGeminiModel').value.trim(),
    openai_api_key: document.getElementById('setOpenaiKey').value.trim(),
    openai_model: document.getElementById('setOpenaiModel').value.trim(),
  };
  try {
    const d = await apiJson('/api/test-llm', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), timeout:100000 });
    box.innerHTML = `<div class="banner ${d.status === 'ok' ? 'banner-ok' : 'banner-err'}">${escapeHtml(d.message)}</div>`;
  } catch (e) {
    box.innerHTML = `<div class="banner banner-err">Network error: ${escapeHtml(String(e))}</div>`;
  } finally { setButtonBusy(btn,false); }
}

/* ---------- BGM ---------- */
async function loadBgmTracks(preferredId) {
    const tracks = await apiJson('/api/bgm-tracks');
    const sel = document.getElementById('bgmInput');
    const cur = preferredId || sel.value || 'snowfall_ambient';
    sel.innerHTML = '';
    const none = document.createElement('option');
    none.value = 'none'; none.innerText = 'None — add sound in the app';
    sel.appendChild(none);
    tracks.filter(t => t.id !== 'none').forEach(t => {
      const o = document.createElement('option');
      o.value = t.id; o.innerText = t.name + (t.size_mb > 0 ? ` · ${t.size_mb} MB` : '');
      if (t.id === cur) o.selected = true;
      sel.appendChild(o);
    });
    sel.value = [...sel.options].some(o => o.value === cur) ? cur : 'none';
    BGM_TRACKS = tracks;
    onBgmChange();
    if (preferredId) { DRAFT_STATE.bgmInput = sel.value; saveDraft(); flushDraft(); }
}

/* ---------- BGM volume / start / live preview ---------- */
let BGM_TRACKS = [];

function _bgmTrack(id) {
  return BGM_TRACKS.find(t => t.id === (id || document.getElementById('bgmInput').value)) || null;
}

function onBgmChange() {
  stopBgmPreview();
  const track = _bgmTrack();
  const isNone = !track || track.id === 'none' || !track.filename;
  const controls = document.getElementById('bgmControls');
  const startSlider = document.getElementById('bgmStart');
  const dur = track && track.duration ? track.duration : 60;

  startSlider.max = String(Math.max(1, Math.floor(dur)));
  if (parseFloat(startSlider.value) > dur) startSlider.value = '0';
  onBgmStart(startSlider.value);
  onBgmVolume(document.getElementById('bgmVolume').value);

  controls.style.opacity = isNone ? '0.45' : '1';
  document.getElementById('bgmPreviewBtn').disabled = isNone;
  document.getElementById('bgmVolume').disabled = isNone;
  startSlider.disabled = isNone;
  if (isNone) stopBgmPreview();
}

function onBgmVolume(v) {
  const pct = parseInt(v, 10);
  document.getElementById('bgmVolumeValue').innerText = pct + '%';
  const audio = document.getElementById('bgmAudio');
  if (audio) audio.volume = Math.min(1, pct / 100);
}

function onBgmStart(v) {
  document.getElementById('bgmStartValue').innerText = parseFloat(v).toFixed(1) + 's';
  const audio = document.getElementById('bgmAudio');
  if (audio && audio.src && !audio.paused) {
    try { audio.currentTime = parseFloat(v); } catch (e) { /* ignore */ }
  }
}

function stopBgmPreview() {
  const audio = document.getElementById('bgmAudio');
  if (audio) { try { audio.pause(); } catch (e) { /* ignore */ } }
  const btn = document.getElementById('bgmPreviewBtn');
  if (btn) { btn.textContent = '▶ Preview music'; btn.setAttribute('aria-busy','false'); btn.disabled = !_bgmTrack()?.filename; }
}

function toggleBgmPreview() {
  const audio = document.getElementById('bgmAudio');
  const btn = document.getElementById('bgmPreviewBtn');
  const track = _bgmTrack();
  if (!track || !track.filename) { showToast('Pick a music track first', 'bad'); return; }

  if (!audio.paused) { stopBgmPreview(); return; }

  if (btn.getAttribute('aria-busy') === 'true') return;
  btn.setAttribute('aria-busy','true'); btn.textContent = 'Loading music…';
  const source = '/api/bgm-media/' + encodeURIComponent(track.filename);
  audio.src = source;
  audio.volume = Math.min(1, (parseInt(document.getElementById('bgmVolume').value, 10) || 0) / 100);
  audio.onloadedmetadata = () => { audio.currentTime = Math.min(parseFloat(document.getElementById('bgmStart').value) || 0,Math.max(0,audio.duration - .1)); };
  audio.onended = stopBgmPreview;
  audio.onerror = () => { stopBgmPreview(); showToast('This music file could not be played', 'bad'); };
  audio.play().then(() => { btn.textContent = '■ Stop preview'; btn.setAttribute('aria-busy','false'); })
    .catch(e => { stopBgmPreview(); if (e.name !== 'AbortError') showToast('Preview failed: ' + e.message, 'bad'); });
}
async function openBgmFolder() {
  try {
    await apiJson('/api/open-bgm-folder', { method: 'POST' });
    showToast('Opened music folder', 'ok');
    setTimeout(() => loadBgmTracks().catch(e => showToast(e.message,'bad')),2500);
  } catch (e) { showToast(e.message, 'bad'); }
}
async function uploadBgmFile(input) {
  if (input.disabled || !input.files || !input.files.length) return;
  input.disabled = true; input.parentElement.setAttribute('aria-busy','true');
  const fd = new FormData(); fd.append('file', input.files[0]);
  try {
    showToast(`Uploading ${input.files[0].name}…`);
    const res = await studioFetch('/api/upload-bgm', { method: 'POST', body: fd });
    if (!res.ok) throw new Error(await responseError(res));
    const d = await res.json();
    showToast(`Added "${d.track.name}"`, 'ok');
    await loadBgmTracks(d.track.id);
  } catch (e) { showToast('Upload failed: ' + e.message, 'bad'); }
  finally { input.value = ''; input.disabled = false; input.parentElement.setAttribute('aria-busy','false'); }
}

/* ---------- Jobs ---------- */
async function submitClippingJob() {
  const url = document.getElementById('urlInput').value.trim();
  if (!url) { showToast('Enter a video URL or path first', 'bad'); switchView('create'); return; }
  const btn = document.getElementById('startBtn');
  if (btn.disabled) return;
  if (!DRAFT_READY.has('create')) { showToast('Retry loading studio resources first', 'bad'); return; }
  setButtonBusy(btn,true,'Queuing…');
  const payload = {
    url,
    num_clips: parseInt(document.getElementById('numClipsInput').value, 10),
    aspect_ratio: document.getElementById('aspectRatioInput').value,
    font_name: document.getElementById('fontInput').value,
    bgm_type: document.getElementById('bgmInput').value,
    bgm_volume: (parseInt(document.getElementById('bgmVolume').value, 10) || 0) / 100,
    bgm_start: parseFloat(document.getElementById('bgmStart').value) || 0,
    voice_name: document.getElementById('voiceInput').value,
    layout_mode: document.getElementById('layoutModeInput').value,
    punch_in: document.getElementById('punchInInput').checked,
    force_analysis: document.getElementById('forceAnalysisInput').checked,
    direct_clip: document.getElementById('directClipInput').checked,
    review_captions: document.getElementById('reviewInput').checked,
    smoothing_factor: parseFloat(document.getElementById('smoothingRange').value),
    caption_preset: document.getElementById('presetInput').value,
    caption_size: parseInt(document.getElementById('captionSizeInput').value, 10),
    caption_color: document.getElementById('captionColorInput').value,
    highlight_color: document.getElementById('highlightColorInput').value,
    caption_pos: (parseInt(document.getElementById('captionPosInput').value, 10) || 0) / 100,
    headline_text: document.getElementById('bannerTextInput').value.trim() || null,
    hook_text: document.getElementById('hookTextInput').value.trim() || null,
  };
  try {
    const res = await studioFetch('/api/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    if (!res.ok) throw new Error(await responseError(res));
    const job = await res.json();
    document.getElementById('urlInput').value = '';
    saveDraft();
    activeJobId = job.id;
    renderActiveJob(job);
    startPolling();
    showToast('Clip job queued', 'ok');
    await loadJobs();
    document.getElementById('activeJobCard').scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',block:'start'});
  } catch (e) {
    showToast('Failed to start: ' + e.message, 'bad');
  } finally {
    setButtonBusy(btn,false);
  }
}

async function loadJobs() {
  if (document.hidden || IN_FLIGHT.has('clip')) return;
  IN_FLIGHT.add('clip');
  try {
    const res = await studioFetch('/api/jobs');
    if (!res.ok) throw new Error(await responseError(res));
    const jobs = await res.json();
    viewNotice('create','clip-history',''); viewNotice('library','library-history','');
    const clipJobs = jobs.filter(job => !['motion','dubbing'].includes(job.source));
    renderJobHistory('clip', clipJobs);
    renderJobs(jobs);
    const running = clipJobs.find(j => ['processing', 'cancelling'].includes(j.status)) || clipJobs.filter(j => j.status === 'queued').at(-1);
    if (running) {
      activeJobId = running.id; renderActiveJob(running);
      if (!pollInterval) startPolling();
    } else {
      stopPolling();
      const done = clipJobs.find(j => j.id === activeJobId) || clipJobs[0];
      if (done) renderActiveJob(done);
    }
  } catch (e) { viewNotice('create','clip-history',e.message,loadJobs); viewNotice('library','library-history',e.message,loadJobs); }
  finally { IN_FLIGHT.delete('clip'); }
}

function renderActiveJob(job) {
  const card = document.getElementById('activeJobCard');
  card.classList.add('show');
  document.getElementById('activeJobTitle').innerText = job.title || 'Processing…';
  document.getElementById('activeProgressPct').innerText = `${job.progress}%`;
  document.getElementById('progressBarFill').style.width = `${job.progress}%`;
  document.getElementById('progressBarFill').parentElement.setAttribute('aria-valuenow',job.progress || 0);
  document.getElementById('activeStageText').innerText = job.current_stage || 'Processing…';
  const term = document.getElementById('activeLogTerminal');
  if (job.logs && job.logs.length) {
    updateLogs(term, job.logs);
  }
  document.getElementById('progressBarFill').style.background = 'linear-gradient(90deg,var(--accent),#8b5cf6)';
  if (job.status === 'failed') {
    document.getElementById('activeProgressPct').innerText = 'Failed';
    document.getElementById('progressBarFill').style.background = 'var(--danger)';
    document.getElementById('activeStageText').innerHTML =
      `<span style="color:#fca5a5">${escapeHtml(job.error || 'Pipeline error')}</span>`;
  } else if (job.status === 'completed') {
    document.getElementById('progressBarFill').style.background = 'linear-gradient(90deg,#22c55e,#4f7cff)';
    document.getElementById('activeProgressPct').innerText = '100%';
  } else if (job.status === 'cancelled' || job.status === 'cancelling') {
    document.getElementById('activeProgressPct').innerText = job.status === 'cancelled' ? 'Cancelled' : 'Stopping…';
  }
  const reviewPanel = document.getElementById('captionReviewPanel');
  if (reviewPanel) {
    const waiting = job.status === 'awaiting_review';
    reviewPanel.hidden = !waiting;
    if (waiting && captionReview.jobId !== job.id) loadCaptionReview(job.id);
  }
}

/* ---------- Careful captions review ---------- */
let captionReview = {jobId:'', revision:'', clips:[]};

function captionTime(seconds) {
  const v = Math.max(0, Number(seconds) || 0);
  const m = Math.floor(v / 60), s = v % 60;
  return `${m}:${s < 10 ? '0' : ''}${s.toFixed(1)}`;
}

async function loadCaptionReview(jobId) {
  try {
    const data = await apiJson(`/api/jobs/${jobId}/captions`);
    captionReview = {jobId, revision: data.revision, clips: data.clips || []};
    renderCaptionReview();
  } catch (e) {
    document.getElementById('captionReviewLines').innerHTML = `<div class="banner banner-err">${escapeHtml(e.message)}</div>`;
  }
}

function renderCaptionReview() {
  const box = document.getElementById('captionReviewLines');
  if (!captionReview.clips.length) { box.innerHTML = '<div class="hint">No caption lines to review.</div>'; return; }
  box.innerHTML = captionReview.clips.map(clip => `
    <div style="margin-bottom:12px;">
      <div class="hint" style="margin:0 0 5px;font-weight:600;">Clip ${clip.index} · ${escapeHtml(clip.title || '')}</div>
      ${(clip.lines || []).map((line, li) => `
        <div style="display:flex;gap:8px;align-items:center;margin:3px 0;">
          <span class="kbd" style="min-width:56px;text-align:center;">${captionTime(line.start)}</span>
          <input class="input" style="flex:1;padding:6px 9px;" data-clip="${clip.index}" data-line="${li}" value="${escapeHtml(line.text)}">
        </div>`).join('')}
    </div>`).join('');
}

function collectCaptionEdits() {
  return captionReview.clips.map(clip => ({
    index: clip.index,
    lines: [...document.querySelectorAll(`#captionReviewLines input[data-clip="${clip.index}"]`)].map(input => ({text: input.value})),
  }));
}

async function saveCaptionReview(silent) {
  const state = document.getElementById('reviewState');
  try {
    const data = await apiJson(`/api/jobs/${captionReview.jobId}/captions`, {
      method:'PUT', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({revision: captionReview.revision, clips: collectCaptionEdits()}),
    });
    captionReview = {jobId: captionReview.jobId, revision: data.revision, clips: data.clips || []};
    renderCaptionReview();
    if (state) state.innerText = 'Saved';
    if (!silent) showToast('Caption edits saved', 'ok');
    return true;
  } catch (e) {
    if (state) state.innerText = '';
    showToast(e.message, 'bad');
    return false;
  }
}

async function approveCaptionReview() {
  const button = document.getElementById('reviewApproveBtn');
  if (button.disabled) return;
  setButtonBusy(button, true, 'Approving…');
  try {
    if (!(await saveCaptionReview(true))) return;
    await apiJson(`/api/jobs/${captionReview.jobId}/approve`, {method:'POST'});
    document.getElementById('captionReviewPanel').hidden = true;
    captionReview = {jobId:'', revision:'', clips:[]};
    showToast('Approved — rendering the corrected captions', 'ok');
    startPolling();
    await loadJobs();
  } catch (e) { showToast(e.message, 'bad'); }
  finally { setButtonBusy(button, false); }
}

function startPolling() {
  if (pollInterval) clearInterval(pollInterval);
  pollInterval = setInterval(loadJobs, 1500);
}
function stopPolling() {
  if (pollInterval) { clearInterval(pollInterval); pollInterval = null; }
}

function renderJobs(jobs) {
  STUDIO_JOBS = jobs;
  const grid = document.getElementById('shortsGrid');
  const empty = document.getElementById('emptyGallery');
  const count = document.getElementById('libraryCount');
  let all = [];
  jobs.forEach(job => (job.shorts || []).forEach(s => {
    if (s.exists !== false) all.push({ ...s, headline_banner: job.source === 'motion' ? 'MOTION DESIGN' : s.headline_banner, job_id: job.id,
      created_order:Date.parse(String(job.created_at || job.updated_at || '').replace(' ','T')) || 0 });
  }));
  const query = document.getElementById('librarySearch').value.trim().toLowerCase();
  all = all.filter(s => [s.title, s.upload_title, s.hook_sentence, s.hashtags_text].join(' ').toLowerCase().includes(query));
  if (document.getElementById('librarySort').value === 'score') all.sort((a,b) => (Number(b.score)||0) - (Number(a.score)||0));
  else all.sort((a,b) => b.created_order - a.created_order);
  if (!all.length) {
    setGallery(grid, ''); empty.style.display = 'block'; empty.innerText = query ? 'No videos match this search.' : 'No videos yet. Create one from the Create or Voice & Dub tab.'; count.innerText = '0 videos';
    return;
  }
  empty.style.display = 'none';
  count.innerText = `${all.length} video${all.length === 1 ? '' : 's'}`;
  setGallery(grid, all.map(s => {
    const kit = s.upload_title ? `
      <div class="kit">
        <div class="k">Upload title</div>
        <div style="font-weight:600;">${escapeHtml(s.upload_title)}</div>
        ${s.upload_description ? `<div class="hint" style="margin-top:6px;">${escapeHtml(s.upload_description)}</div>` : ''}
        ${s.hashtags_text ? `<div class="tags">${escapeHtml(s.hashtags_text)}</div>` : ''}
      </div>` : '';
    return `
    <div class="short-card" data-media-key="${escapeHtml(s.filename)}">
      <div class="video-wrapper" ${s.dubbing ? 'style="aspect-ratio:' + Number(s.width)/Number(s.height) + ';max-height:none"' : ''}>
        <video controls preload="none">
          <source src="${escapeHtml(s.media_url || '/api/media/' + encodeURIComponent(s.filename))}" type="video/mp4">
        </video>
      </div>
      <div class="short-body">
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          ${s.headline_banner ? `<span class="badge badge-banner">${escapeHtml(s.headline_banner)}</span>` : ''}
          <span class="badge badge-score">${s.dubbing ? 'FULL VIDEO DUB' : 'score ' + escapeHtml(s.score ?? '—')}</span>
        </div>
        <div class="short-title">${escapeHtml(s.title || 'Untitled clip')}</div>
        ${s.voiceover_hook ? `<div class="quote"><strong>Hook:</strong> "${escapeHtml(s.voiceover_hook)}"</div>`
          : (s.hook_sentence ? `<div class="quote"><strong>Hook:</strong> "${escapeHtml(s.hook_sentence)}"</div>` : '')}
        ${kit}
        <div class="meta-row">
          <span>${s.start_time != null ? `${Number(s.start_time).toFixed(1)}s – ${Number(s.end_time).toFixed(1)}s` : ''}</span>
          ${s.dubbing ? '' : '<button class="btn btn-sm" data-filename="' + escapeHtml(s.filename) + '" onclick="copyPostingKit(this)">Copy posting kit</button>'}
          <a href="${escapeHtml(s.media_url || '/api/media/' + encodeURIComponent(s.filename))}" download class="btn btn-sm">Download</a>
        </div>
      </div>
    </div>`;
  }).join(''));
}

/* ---------- Collage tool ---------- */
let COLLAGE_MATERIALS = { folders: [] };
let collagePollInterval = null;

function _basename(p) { return (p || '').split(/[\\/]/).pop(); }

async function loadCollageMaterials() {
  const materials = await apiJson('/api/collage/materials', {timeout:90000});
  COLLAGE_MATERIALS = materials;

  const folders = COLLAGE_MATERIALS.folders || [];
  const label = document.getElementById('collageRootLabel');
  if (label) label.innerText = (_basename(COLLAGE_MATERIALS.root) || 'materials');

  const topSel = document.getElementById('collageTopFolder');
  const botSel = document.getElementById('collageBottomFolder');
  const names = folders.map(f => f.name);
  const fill = (sel, preferred, fallbackIdx) => {
    if (!sel) return;
    const current = sel.value;
    sel.innerHTML = '';
    names.forEach(n => {
      const o = document.createElement('option');
      o.value = n; o.innerText = `${n} (${(folders.find(f => f.name === n).count)})`;
      sel.appendChild(o);
    });
    if (names.includes(current)) sel.value = current;
    else if (preferred && names.includes(preferred)) sel.value = preferred;
    else if (names[fallbackIdx] !== undefined) sel.value = names[fallbackIdx];
  };
  fill(topSel, 'Memes', 0);
  fill(botSel, 'Gameplays', names.length > 1 ? 1 : 0);

  const buildVideoSelect = (id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const current = sel.value;
    sel.innerHTML = '';
    folders.forEach(f => {
      const og = document.createElement('optgroup'); og.label = `${f.name} (${f.count})`;
      (f.videos || []).forEach(v => {
        const o = document.createElement('option');
        o.value = v.path; o.innerText = `${v.name} · ${v.duration}s`;
        og.appendChild(o);
      });
      sel.appendChild(og);
    });
    if ([...sel.options].some(o => o.value === current)) sel.value = current;
  };
  buildVideoSelect('collageTopVideo');
  buildVideoSelect('collageBottomVideo');

  const panel = document.getElementById('collageMaterials');
  if (panel) {
    panel.innerHTML = folders.length
      ? folders.map(f => `<div class="mat-row"><span class="name">${escapeHtml(f.name)}</span><span class="count">${f.count}</span></div>`).join('')
      : '<div class="hint">No materials found. Check the folder path.</div>';
  }
  onCollageSelectionChange();
  viewNotice('collage','materials-refresh','');
}

async function refreshMaterials() {
  try { await loadCollageMaterials(); showToast('Materials refreshed', 'ok'); }
  catch (e) { viewNotice('collage','materials-refresh',e.message,refreshMaterials); }
}

function onCollageModeChange() {
  const mode = document.getElementById('collageMode').value;
  document.getElementById('collageBatchFields').style.display = mode === 'batch' ? 'block' : 'none';
  document.getElementById('collageManualFields').style.display = mode === 'manual' ? 'block' : 'none';
  onCollageSelectionChange();
}

function onCollageSelectionChange() {
  const mode = document.getElementById('collageMode').value;
  const mt = document.getElementById('collageMuteTop').checked;
  const mb = document.getElementById('collageMuteBottom').checked;
  const fps = document.getElementById('collageFps').value;
  document.getElementById('collageFpsBadge').innerText = fps + ' fps';

  let topText, botText;
  if (mode === 'manual') {
    topText = _basename(document.getElementById('collageTopVideo').value);
    botText = _basename(document.getElementById('collageBottomVideo').value);
  } else {
    topText = document.getElementById('collageTopFolder').value;
    botText = document.getElementById('collageBottomFolder').value;
  }
  const cpTop = document.getElementById('cpTop');
  const cpBottom = document.getElementById('cpBottom');
  cpTop.innerText = `TOP — ${topText || '—'}${mt ? ' (muted)' : ''}`;
  cpBottom.innerText = `BOTTOM — ${botText || '—'}${mb ? ' (muted)' : ''}`;
  cpTop.classList.toggle('muted', mt);
  cpBottom.classList.toggle('muted', mb);
  applySplitPreview((parseInt(document.getElementById('collageSplit').value, 10) || 50) / 100);
}

function onCollageSplitInput(v) {
  const top = parseInt(v, 10);
  document.getElementById('collageSplitValue').innerText = `${top} / ${100 - top}`;
  applySplitPreview(top / 100);
}

function applySplitPreview(fraction) {
  const top = document.getElementById('cpTop');
  const bottom = document.getElementById('cpBottom');
  if (!top || !bottom) return;
  top.style.flex = `0 0 ${(fraction * 100).toFixed(1)}%`;
  bottom.style.flex = '1 1 auto';
}

async function submitCollageJob() {
  const btn = document.getElementById('collageStartBtn');
  if (btn.disabled) return;
  if (!DRAFT_READY.has('collage')) { showToast('Retry loading materials first','bad'); return; }
  const mode = document.getElementById('collageMode').value;
  const payload = {
    mode,
    top_path: mode === 'manual' ? document.getElementById('collageTopVideo').value : null,
    bottom_path: mode === 'manual' ? document.getElementById('collageBottomVideo').value : null,
    top_folder: document.getElementById('collageTopFolder').value,
    bottom_folder: document.getElementById('collageBottomFolder').value,
    count: parseInt(document.getElementById('collageCount').value, 10) || 5,
    top_muted: document.getElementById('collageMuteTop').checked,
    bottom_muted: document.getElementById('collageMuteBottom').checked,
    main_slot: document.getElementById('collageMain').value,
    captions: document.getElementById('collageCaptions').checked,
    fps: parseInt(document.getElementById('collageFps').value, 10) || 60,
    split: (parseInt(document.getElementById('collageSplit').value, 10) || 50) / 100,
    randomize: document.getElementById('collageRandomize').value,
    include_wishlist: document.getElementById('collageWishlist').checked,
  };
  if (mode === 'manual' && (!payload.top_path || !payload.bottom_path)) { showToast('Choose both videos first','bad'); return; }
  if (mode === 'batch' && [payload.top_folder,payload.bottom_folder].some(name => !COLLAGE_MATERIALS.folders.find(f => f.name === name)?.count)) { showToast('Both selected folders need videos. Add them in Downloader.','bad'); return; }
  setButtonBusy(btn,true,'Queuing…');
  try {
    const res = await studioFetch('/api/collage/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    if (!res.ok) throw new Error(await responseError(res));
    showToast('Collage job queued', 'ok');
    await loadCollageJobs();
    startCollagePolling();
  } catch (e) {
    showToast('Failed to start: ' + e.message, 'bad');
  } finally {
    setButtonBusy(btn,false);
  }
}

function startCollagePolling() {
  if (collagePollInterval) clearInterval(collagePollInterval);
  collagePollInterval = setInterval(loadCollageJobs, 1500);
}
function stopCollagePolling() {
  if (collagePollInterval) { clearInterval(collagePollInterval); collagePollInterval = null; }
}

async function loadCollageJobs() {
  if (document.hidden || IN_FLIGHT.has('collage')) return;
  IN_FLIGHT.add('collage');
  try {
    const res = await studioFetch('/api/collage/jobs');
    if (!res.ok) throw new Error(await responseError(res));
    const jobs = await res.json();
    viewNotice('collage','collage-history','');
    renderJobHistory('collage', jobs);
    renderCollageJobs(jobs);
    const running = jobs.find(j => ['processing', 'cancelling'].includes(j.status)) || jobs.filter(j => j.status === 'queued').at(-1);
    if (running) {
      renderCollageJob(running);
      if (!collagePollInterval) startCollagePolling();
    } else {
      stopCollagePolling();
      if (jobs[0]) renderCollageJob(jobs[0]);
    }
  } catch (e) { viewNotice('collage','collage-history',e.message,loadCollageJobs); }
  finally { IN_FLIGHT.delete('collage'); }
}

function renderCollageJob(job) {
  const card = document.getElementById('collageJobCard');
  card.classList.add('show');
  document.getElementById('collageJobTitle').innerText = `Collage — ${job.status}`;
  document.getElementById('collageProgressPct').innerText = `${job.progress}%`;
  document.getElementById('collageBarFill').style.width = `${job.progress}%`;
  document.getElementById('collageBarFill').parentElement.setAttribute('aria-valuenow',job.progress || 0);
  document.getElementById('collageStageText').innerText = job.error || job.current_stage || '';
  document.getElementById('collageProgressPct').textContent = ['failed','cancelled','cancelling'].includes(job.status) ? (job.status === 'cancelling' ? 'Stopping…' : job.status) : `${job.progress}%`;
  const term = document.getElementById('collageLogs');
  if (job.logs && job.logs.length) {
    updateLogs(term, job.logs);
  }
  const bar = document.getElementById('collageBarFill');
  bar.style.background = job.status === 'failed'
    ? 'var(--danger)'
    : (job.status === 'completed' ? 'linear-gradient(90deg,#22c55e,#4f7cff)' : 'linear-gradient(90deg,var(--accent),#8b5cf6)');
}

function renderCollageJobs(jobs) {
  const grid = document.getElementById('collageGrid');
  const empty = document.getElementById('collageEmpty');
  const label = document.getElementById('collageCountLabel');
  let all = [];
  jobs.forEach(j => (j.results || []).forEach(r => { if (r.exists !== false) all.push({ ...r, job_id: j.id }); }));
  if (!all.length) {
    setGallery(grid, ''); empty.style.display = 'block'; label.innerText = '0 collages';
    return;
  }
  empty.style.display = 'none';
  label.innerText = `${all.length} collage${all.length === 1 ? '' : 's'}`;
  setGallery(grid, all.map(r => `
    <div class="short-card" data-media-key="${escapeHtml(r.filename)}">
      <div class="video-wrapper">
        <video controls preload="none">
          <source src="/api/collage/media/${encodeURIComponent(r.filename)}" type="video/mp4">
        </video>
      </div>
      <div class="short-body">
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <span class="badge badge-banner">collage</span>
          <span class="badge badge-score">${r.duration ? Number(r.duration).toFixed(1) + 's' : ''}</span>
        </div>
        <div class="quote"><strong>Top:</strong> ${escapeHtml(r.top_name || '')}<br><strong>Bottom:</strong> ${escapeHtml(r.bottom_name || '')}</div>
        <div class="meta-row">
          <span>${r.file_size ? (r.file_size / 1048576).toFixed(1) + ' MB' : ''}</span>
          <a href="/api/collage/media/${encodeURIComponent(r.filename)}" download class="btn btn-sm">Download</a>
        </div>
      </div>
    </div>`).join(''));
}

async function openCollageFolder() {
  try { await apiJson('/api/collage/open-folder', { method: 'POST' }); showToast('Opened collage output folder', 'ok'); }
  catch (e) { showToast(e.message, 'bad'); }
}

/* ---------- Meme Downloader ---------- */
let dlPollInterval = null;

async function loadDownloaderTargets() {
    const d = await apiJson('/api/downloader/targets');
    const sel = document.getElementById('dlTarget');
    if (sel) {
      const cur = sel.value;
      sel.innerHTML = '';
      (d.targets || []).forEach(t => {
        const o = document.createElement('option');
        o.value = t.name; o.innerText = `${t.name} (${t.count})`;
        sel.appendChild(o);
      });
      if (cur && (d.targets || []).some(t => t.name === cur)) sel.value = cur;
      else if (d.default) sel.value = d.default;
    }
    const panel = document.getElementById('dlTargets');
    if (panel) {
      panel.innerHTML = (d.targets || []).length
        ? d.targets.map(t => `<div class="mat-row"><span class="name">${escapeHtml(t.name)}</span><span class="count">${t.count}</span></div>`).join('')
        : '<div class="hint">No folders found.</div>';
    }
    setCookiesBadge(!!d.has_cookies);
}

function setCookiesBadge(has) {
  const b = document.getElementById('dlCookiesBadge');
  if (b) b.innerText = 'cookies: ' + (has ? 'ready' : 'none');
  const s = document.getElementById('dlCookiesState');
  if (s) { s.innerText = has ? 'loaded \u2713' : 'not uploaded'; s.style.color = has ? '#7ee2a3' : 'var(--text-dim)'; }
}

function onDownloaderModeChange() {
  const m = document.getElementById('dlMode').value;
  document.getElementById('dlBulkFields').style.display = m === 'bulk' ? 'block' : 'none';
}

async function uploadCookies(input) {
  if (input.disabled || !input.files || !input.files.length) return;
  input.disabled = true; input.parentElement.setAttribute('aria-busy','true');
  const fd = new FormData(); fd.append('file', input.files[0]);
  try {
    const res = await studioFetch('/api/downloader/cookies', { method: 'POST', body: fd });
    if (!res.ok) throw new Error(await responseError(res));
    showToast('Cookies saved — Instagram/TikTok should work now', 'ok');
    await loadDownloaderTargets();
  } catch (e) { showToast(e.message, 'bad'); }
  finally { input.value = ''; input.disabled = false; input.parentElement.setAttribute('aria-busy','false'); }
}

async function submitDownloadJob() {
  const btn = document.getElementById('dlStartBtn');
  if (btn.disabled) return;
  if (!DRAFT_READY.has('downloader')) { showToast('Retry loading download folders first','bad'); return; }
  const mode = document.getElementById('dlMode').value;
  const custom = document.getElementById('dlCustomTarget').value.trim();
  const payload = {
    pasted: document.getElementById('dlUrls').value,
    target: custom || document.getElementById('dlTarget').value,
    quality: document.getElementById('dlQuality').value,
    mode,
    playlist_limit: parseInt(document.getElementById('dlLimit').value, 10) || 0,
    reels_only: document.getElementById('dlReelsOnly').checked,
    whatsapp_safe: document.getElementById('dlWhatsappSafe').checked,
    force: document.getElementById('dlForce').checked,
  };
  if (!payload.pasted.trim()) { document.getElementById('dlUrls').focus(); showToast('Paste at least one link','bad'); return; }
  if (!document.getElementById('dlLimit').checkValidity()) { document.getElementById('dlLimit').reportValidity(); return; }
  setButtonBusy(btn,true,'Queuing…');
  try {
    const res = await studioFetch('/api/downloader/jobs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    if (!res.ok) throw new Error(await responseError(res));
    showToast('Download started', 'ok');
    document.getElementById('dlUrls').value = '';
    saveDraft(); flushDraft();
    await loadDownloadJobs();
    startDownloadPolling();
  } catch (e) { showToast('Failed: ' + e.message, 'bad'); }
  finally { setButtonBusy(btn,false); }
}

function startDownloadPolling() { if (dlPollInterval) clearInterval(dlPollInterval); dlPollInterval = setInterval(loadDownloadJobs, 1500); }
function stopDownloadPolling() { if (dlPollInterval) { clearInterval(dlPollInterval); dlPollInterval = null; } }

async function loadDownloadJobs() {
  if (document.hidden || IN_FLIGHT.has('download')) return;
  IN_FLIGHT.add('download');
  try {
    const res = await studioFetch('/api/downloader/jobs');
    if (!res.ok) throw new Error(await responseError(res));
    const jobs = await res.json();
    viewNotice('downloader','download-history','');
    renderJobHistory('download', jobs);
    renderDownloadJobs(jobs);
    const running = jobs.find(j => ['processing', 'cancelling'].includes(j.status)) || jobs.filter(j => j.status === 'queued').at(-1);
    if (running) { renderDownloadJob(running); if (!dlPollInterval) startDownloadPolling(); }
    else { stopDownloadPolling(); if (jobs[0]) renderDownloadJob(jobs[0]); }
  } catch (e) { viewNotice('downloader','download-history',e.message,loadDownloadJobs); }
  finally { IN_FLIGHT.delete('download'); }
}

function renderDownloadJob(job) {
  const card = document.getElementById('dlJobCard');
  card.classList.add('show');
  document.getElementById('dlJobTitle').innerText = 'Download — ' + job.status;
  document.getElementById('dlProgressPct').innerText = job.progress + '%';
  document.getElementById('dlBarFill').style.width = job.progress + '%';
  document.getElementById('dlBarFill').parentElement.setAttribute('aria-valuenow',job.progress || 0);
  document.getElementById('dlStageText').innerText = job.error || job.current_stage || '';
  document.getElementById('dlProgressPct').textContent = ['failed','cancelled','cancelling'].includes(job.status) ? (job.status === 'cancelling' ? 'Stopping…' : job.status) : `${job.progress}%`;
  const term = document.getElementById('dlLogs');
  if (job.logs && job.logs.length) {
    updateLogs(term, job.logs);
  }
  const bar = document.getElementById('dlBarFill');
  bar.style.background = job.status === 'failed'
    ? 'var(--danger)'
    : (job.status === 'completed' ? 'linear-gradient(90deg,#22c55e,#4f7cff)' : 'linear-gradient(90deg,var(--accent),#8b5cf6)');
}

function renderDownloadJobs(jobs) {
  const box = document.getElementById('dlResults');
  const empty = document.getElementById('dlEmpty');
  const label = document.getElementById('dlCountLabel');
  let all = [];
  jobs.forEach(j => (j.results || []).forEach(r => all.push(r)));
  if (!all.length) { box.innerHTML = ''; empty.style.display = 'block'; label.innerText = '0 files'; return; }
  empty.style.display = 'none';
  label.innerText = all.length + ' file' + (all.length === 1 ? '' : 's');
  box.innerHTML = all.map(r => `
    <div class="card" style="padding:12px 14px;">
      <div style="display:flex;justify-content:space-between;gap:12px;align-items:center;">
        <div style="min-width:0;">
          <div style="font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(r.title || r.file)}</div>
          <div class="hint" style="margin-top:2px;">${escapeHtml(r.file)}${r.size ? ' · ' + (r.size / 1048576).toFixed(1) + ' MB' : ''}</div>
        </div>
        <span class="badge badge-score">saved</span>
      </div>
    </div>`).join('');
}

async function openDownloadFolder() {
  const custom = document.getElementById('dlCustomTarget').value.trim();
  const target = custom || document.getElementById('dlTarget').value;
  try {
    await apiJson('/api/downloader/open-folder?target=' + encodeURIComponent(target), { method: 'POST' });
    showToast('Opened ' + target,'ok');
  } catch (e) { showToast(e.message, 'bad'); }
}

/* ---------- Fixed screen overlays (multiple) ---------- */
let OV_OVERLAYS = [];          // available images on disk
let OVERLAYS = [];             // configured overlay list
let OV_ACTIVE = 0;             // index currently being edited
const OV_DEFAULT = { enabled: true, image: '', cx: 0.5, cy: 0.5, width: 0.30, rotation: 0, opacity: 1.0 };

async function loadOverlays() {
  const d = await apiJson('/api/overlays');
  OV_OVERLAYS = d.overlays || [];
  renderOverlayList();
  syncOverlayControls();
  renderOverlayPreview();
}

function _ovActive() {
  OV_ACTIVE = Math.max(0, Math.min(OV_ACTIVE, OVERLAYS.length - 1));
  return OVERLAYS[OV_ACTIVE];
}

function _ovOptions(selected) {
  const missing = selected && !OV_OVERLAYS.some(v => v.name === selected);
  return (missing ? `<option value="${escapeHtml(selected)}" selected>Missing image: ${escapeHtml(selected)}</option>` : '') +
    (!OV_OVERLAYS.length ? '<option value="">No images — upload one</option>' : OV_OVERLAYS.map(v =>
    `<option value="${escapeHtml(v.name)}" ${v.name === selected ? 'selected' : ''}>${escapeHtml(v.name)} · ${v.width}x${v.height}</option>`
  ).join(''));
}

function renderOverlayList() {
  const box = document.getElementById('ovList');
  if (!box) return;
  if (!OVERLAYS.length) { box.innerHTML = '<div class="hint">No overlays yet — click “+ Add overlay”.</div>'; return; }
  box.innerHTML = OVERLAYS.map((o, i) => `
    <div class="ov-row ${i === OV_ACTIVE ? 'selected' : ''}">
        <input type="checkbox" ${o.enabled ? 'checked' : ''} onchange="setOverlayEnabled(${i}, this.checked)" aria-label="Enable overlay ${i + 1}">
        <select class="select" style="font-size:12px;padding:6px 8px;" onchange="setOverlayImage(${i}, this.value)" aria-label="Image for overlay ${i + 1}">
          ${_ovOptions(o.image)}
        </select>
        <button class="btn btn-sm" onclick="selectOverlay(${i})">${i === OV_ACTIVE ? 'editing' : 'edit'}</button>
        <button class="btn btn-sm" onclick="removeOverlay(${i})" aria-label="Remove overlay ${i + 1}" title="Remove overlay from outputs">&#10005;</button>
    </div>`).join('');
}

function setOverlayImage(i, name) {
  if (!OVERLAYS[i]) return;
  OVERLAYS[i].image = name;
  OVERLAYS[i].enabled = true;
  renderOverlayList(); renderOverlayPreview();
  saveOverlayDraft();
}

function addOverlay() {
  // Default a new overlay to an image that isn't used yet, so "Add" doesn't
  // just clone the previous one.
  const used = new Set(OVERLAYS.map(o => o.image));
  const pick = (OV_OVERLAYS.find(v => !used.has(v.name)) || OV_OVERLAYS[0] || { name: '' }).name;
  OVERLAYS.push(Object.assign({}, OV_DEFAULT, { image: pick }));
  OV_ACTIVE = OVERLAYS.length - 1;
  renderOverlayList(); syncOverlayControls(); renderOverlayPreview();
  saveOverlayDraft();
}

function removeOverlay(i) {
  if (!OVERLAYS.length) return;
  OVERLAYS.splice(i, 1);
  OV_ACTIVE = Math.max(0, Math.min(OV_ACTIVE, OVERLAYS.length - 1));
  renderOverlayList(); syncOverlayControls(); renderOverlayPreview();
  saveOverlayDraft();
}

function selectOverlay(i) {
  OV_ACTIVE = i;
  renderOverlayList(); syncOverlayControls(); renderOverlayPreview();
}

function setOverlayEnabled(i, on) {
  OVERLAYS[i].enabled = !!on;
  renderOverlayList(); renderOverlayPreview();
  saveOverlayDraft();
}

function syncOverlayControls() {
  const g = id => document.getElementById(id);
  const o = _ovActive() || OV_DEFAULT;
  g('ovX').value = o.cx; g('ovY').value = o.cy;
  g('ovSize').value = o.width; g('ovRot').value = o.rotation; g('ovOp').value = o.opacity;
  const label = OVERLAYS.length ? `${OV_ACTIVE + 1} of ${OVERLAYS.length}` : 'No overlay selected';
  g('ovActiveName').innerText = label;
  const l2 = g('ovActiveName2');
  if (l2) l2.innerText = label;
  ['ovX','ovY','ovSize','ovRot','ovOp'].forEach(id => { g(id).disabled = !OVERLAYS.length; });
  updateOverlayLabels(o);
}

function onOverlayChange() {
  const g = id => document.getElementById(id);
  const o = _ovActive();
  if (!o) return;
  o.cx = parseFloat(g('ovX').value); o.cy = parseFloat(g('ovY').value);
  o.width = parseFloat(g('ovSize').value); o.rotation = parseFloat(g('ovRot').value);
  o.opacity = parseFloat(g('ovOp').value);

  updateOverlayLabels(o); renderOverlayPreview(); saveOverlayDraft();
}

function updateOverlayLabels(o) {
  const g = id => document.getElementById(id);
  g('ovXVal').innerText = Math.round(o.cx * 100) + '%';
  g('ovYVal').innerText = Math.round(o.cy * 100) + '%';
  g('ovSizeVal').innerText = Math.round(o.width * 100) + '%';
  g('ovRotVal').innerText = Math.round(o.rotation) + '\u00b0';
  g('ovOpVal').innerText = Math.round(o.opacity * 100) + '%';
  const on = OVERLAYS.filter(x => x.enabled && x.image).length;
  g('ovStatusBadge').innerText = on ? (on + ' on') : 'off';

}

function renderOverlayPreview() {
  const stage = document.getElementById('ovImgs');
  if (!stage) return;
  const keep = new Set();
  OVERLAYS.forEach((o,index) => {
    if (!o.enabled || !o.image) return;
    let img = stage.querySelector(`img[data-index="${index}"]`);
    if (!img) { img = document.createElement('img'); img.dataset.index = index; img.alt = o.image; img.draggable = false; stage.appendChild(img); }
    const source = '/api/overlay-media/' + encodeURIComponent(_basename(o.image));
    if (img.getAttribute('src') !== source) img.src = source;
    img.classList.toggle('selected', index === OV_ACTIVE); keep.add(img);
    img.style.left = (o.cx * 100) + '%';
    img.style.top = (o.cy * 100) + '%';
    img.style.width = (o.width * 100) + '%';
    img.style.opacity = o.opacity;
    img.style.transform = `translate(-50%,-50%) rotate(${o.rotation}deg)`;
  });
  for (const img of [...stage.children]) if (!keep.has(img)) img.remove();
  const count = keep.size;
  document.getElementById('ovStatusBadge').textContent = count ? count + ' on' : 'off';
}

function ovPlace(e) {
  const stage = document.getElementById('ovStage');
  const r = stage.getBoundingClientRect();
  const x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  const y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
  document.getElementById('ovX').value = x.toFixed(3);
  document.getElementById('ovY').value = y.toFixed(3);
  onOverlayChange();
}

function ovAnchor(x, y) {
  document.getElementById('ovX').value = x;
  document.getElementById('ovY').value = y;
  onOverlayChange();
}

async function uploadOverlay(input) {
  if (input.disabled || !input.files || !input.files.length) return;
  input.disabled = true; input.parentElement.setAttribute('aria-busy','true');
  const fd = new FormData(); fd.append('file', input.files[0]);
  try {
    showToast('Uploading overlay…');
    const res = await studioFetch('/api/upload-overlay', { method: 'POST', body: fd });
    if (!res.ok) throw new Error(await responseError(res));
    const d = await res.json();
    await loadOverlays();
    if (!OVERLAYS.length) addOverlay();
    OVERLAYS[OV_ACTIVE].image = d.overlay.name;
    OVERLAYS[OV_ACTIVE].enabled = true;
    syncOverlayControls(); renderOverlayList(); renderOverlayPreview();
    saveOverlayDraft(); showToast('Image added — save overlays to apply it', 'ok');
  } catch (e) { showToast('Upload failed: ' + e.message, 'bad'); }
  finally { input.value = ''; input.disabled = false; input.parentElement.setAttribute('aria-busy','false'); }
}

async function saveOverlaySettings() {
  const btn = document.getElementById('ovSaveBtn');
  if (btn.disabled) return;
  if (!DRAFT_READY.has('overlay')) { showToast('Retry loading overlays first','bad'); return; }
  setButtonBusy(btn,true,'Saving…');
  const snapshot = JSON.parse(JSON.stringify(OVERLAYS));
  try {
    const res = await studioFetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ overlays: snapshot, overlay: {...OV_DEFAULT,enabled:false,image:''} }),
    });
    if (!res.ok) throw new Error(await responseError(res));
    overlaySavedSignature = JSON.stringify(snapshot); saveOverlayDraft();
    showToast('Overlays saved — applies to all new outputs', 'ok');
  } catch (e) { showToast(e.message, 'bad'); }
  finally { setButtonBusy(btn,false); }
}

function saveOverlayDraft() {
  if (!DRAFT_READY.has('overlay')) return;
  const dirty = JSON.stringify(OVERLAYS) !== overlaySavedSignature;
  try {
    if (dirty) localStorage.setItem('studio-overlay-draft',JSON.stringify({base:overlaySavedSignature,overlays:OVERLAYS,active:OV_ACTIVE}));
    else localStorage.removeItem('studio-overlay-draft');
  } catch (_) {}
  const btn = document.getElementById('ovSaveBtn');
  btn.dataset.idleLabel = dirty ? 'Save overlays · unsaved changes' : 'Save overlays';
  if (!btn.disabled) btn.textContent = btn.dataset.idleLabel;
}

function restoreOverlayDraft() {
  try {
    const draft = JSON.parse(localStorage.getItem('studio-overlay-draft') || 'null');
    if (draft && draft.base === overlaySavedSignature && Array.isArray(draft.overlays)) {
      OVERLAYS = draft.overlays.map(o => ({...OV_DEFAULT,...o})); OV_ACTIVE = draft.active || 0;
    }
  } catch (_) {}
}

/* ---------- Misc ---------- */
async function openOutputFolder() {
  try { await apiJson('/api/open-folder', { method: 'POST' }); showToast('Opened output folder', 'ok'); }
  catch (e) { showToast(e.message, 'bad'); }
}
let toastTimer = null;
function showToast(msg, kind) {
  const t = document.getElementById('toast');
  t.innerText = msg;
  t.className = 'toast show' + (kind === 'ok' ? ' ok' : kind === 'bad' ? ' bad' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = 'toast'; }, kind === 'bad' ? 6500 : 4000);
}
function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str).replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[m]);
}

/* ---------- Overlay Video (exact video, overlay preset only) ---------- */
let ovvJobId = null, ovvTimer = null;

function onOverlayVideoFile(input) {
  const name = input.files && input.files[0] ? input.files[0].name : '';
  document.getElementById('ovvFileName').innerText = name || 'No file chosen';
  if (name) document.getElementById('ovvPath').value = '';
}

async function loadOverlayVideo() {
  try {
    const [settings, jobs] = await Promise.all([apiJson('/api/settings'), apiJson('/api/overlay-video/jobs')]);
    const list = Array.isArray(settings.overlays) ? settings.overlays
      : (settings.overlay && settings.overlay.image ? [settings.overlay] : []);
    const active = list.filter(s => s && s.enabled !== false && s.image);
    document.getElementById('ovvSpecCount').innerText = active.length
      ? `${active.length} overlay${active.length === 1 ? '' : 's'} active`
      : 'no overlays — unchanged copy';
    if (jobs && jobs.length) renderOverlayVideoJob(jobs[0]);
  } catch (e) { viewNotice('overlayvideo', 'ovv-load', e.message, loadOverlayVideo); }
}

function renderOverlayVideoJob(job) {
  ovvJobId = job.id;
  document.getElementById('ovvStatus').innerText = job.status;
  document.getElementById('ovvStage').innerText = job.current_stage || '';
  document.getElementById('ovvProgressFill').style.width = `${job.progress || 0}%`;
  const player = document.getElementById('ovvPlayer');
  const link = document.getElementById('ovvDownload');
  if (job.status === 'completed' && job.filename) {
    const url = `/api/overlay-video/media/${encodeURIComponent(job.filename)}`;
    if (player.dataset.src !== url) {
      player.dataset.src = url; player.src = url; player.load();
    }
    player.style.display = 'block';
    link.href = url; link.download = job.filename; link.style.display = 'inline-block';
  }
  if (['queued', 'processing'].includes(job.status)) startOvvPolling(); else stopOvvPolling();
}

function startOvvPolling() {
  if (ovvTimer) return;
  ovvTimer = setInterval(async () => {
    if (document.hidden || currentView !== 'overlayvideo' || !ovvJobId) return;
    try { renderOverlayVideoJob(await apiJson(`/api/overlay-video/jobs/${ovvJobId}`)); } catch (_) {}
  }, 1500);
}
function stopOvvPolling() { if (ovvTimer) { clearInterval(ovvTimer); ovvTimer = null; } }

async function startOverlayVideo() {
  const file = document.getElementById('ovvFile').files[0];
  const path = document.getElementById('ovvPath').value.trim();
  if (!file && !path) { showToast('Choose a video or paste a path first', 'bad'); return; }
  const btn = document.getElementById('ovvStartBtn');
  if (btn.disabled) return;
  setButtonBusy(btn, true, 'Uploading…');
  try {
    let job;
    if (file) {
      const form = new FormData(); form.append('file', file);
      job = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/overlay-video/upload');
        xhr.upload.onprogress = event => {
          if (!event.lengthComputable) return;
          const pct = Math.round(event.loaded / event.total * 100);
          document.getElementById('ovvProgressFill').style.width = pct + '%';
          document.getElementById('ovvStage').innerText = `Uploading… ${pct}%`;
        };
        xhr.onload = () => {
          try {
            const data = JSON.parse(xhr.responseText || '{}');
            if (xhr.status >= 200 && xhr.status < 300) resolve(data);
            else reject(new Error(data.detail || `Upload failed (${xhr.status})`));
          } catch (_) { reject(new Error('Upload failed')); }
        };
        xhr.onerror = () => reject(new Error('Upload failed'));
        xhr.send(form);
      });
      document.getElementById('ovvFileName').innerText = 'Uploaded';
      document.getElementById('ovvFile').value = '';
    } else {
      job = await apiJson('/api/overlay-video', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }), timeout: 120000,
      });
      document.getElementById('ovvPath').value = '';
    }
    renderOverlayVideoJob(job);
    showToast('Overlay video queued', 'ok');
    startOvvPolling();
  } catch (e) {
    showToast(e.message, 'bad');
    document.getElementById('ovvStage').innerText = e.message;
  } finally {
    setButtonBusy(btn, false);
  }
}
