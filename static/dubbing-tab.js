/* Full-video dubbing. Script drafts and selected project survive page reloads. */
const DUB = {voices:[], jobs:[], selected:'', script:null, dirty:false, page:0, loading:false,
  connected:false, voiceSignature:'', jobsSignature:'', sourceName:'', deleteId:null,
  pending:false, saving:false, discardJob:null};
const DUB_LANGUAGES = {en:'English',tr:'Turkish',az:'Azerbaijani',es:'Spanish',fr:'French',
  de:'German',it:'Italian',pt:'Portuguese',ru:'Russian',ar:'Arabic',hi:'Hindi',zh:'Chinese',
  ja:'Japanese',ko:'Korean',nl:'Dutch',pl:'Polish',uk:'Ukrainian',el:'Greek',ro:'Romanian',
  id:'Indonesian',vi:'Vietnamese',sv:'Swedish',fa:'Persian',he:'Hebrew',bn:'Bengali'};
const dubEl = id => document.getElementById(id);
const dubActive = job => ['queued','processing','cancelling'].includes(job?.status);

function dubLanguageOptions(auto=false) {
  return (auto ? '<option value="Auto">Auto detect</option>' : '') +
    Object.entries(DUB_LANGUAGES).map(([id,name]) => '<option value="' + id + '">' + name + '</option>').join('');
}
function dubTime(seconds) {
  const value = Number(seconds) || 0;
  return (value >= 3600 ? Math.floor(value/3600) + ':' : '') +
    String(Math.floor(value/60)%60).padStart(2,'0') + ':' + (value%60).toFixed(1).padStart(4,'0');
}
function dubStore(key,value) { try { localStorage.setItem('studio-dub-' + key,JSON.stringify(value)); } catch (_) {} }
function dubRead(key) { try { return JSON.parse(localStorage.getItem('studio-dub-' + key) || 'null'); } catch (_) { return null; } }
function dubCaptureForm() {
  const state = {};
  for (const id of ['dubSourcePath','dubVoice','dubLanguage','dubSourceLanguage','dubEngine',
    'dubTranslate','dubKeepBackground','dubCaptions','dubCaptionPreset']) {
    const el = dubEl(id); state[id] = el.type === 'checkbox' ? el.checked : el.value;
  }
  state.sourceName = DUB.sourceName;
  dubStore('form',state);
}
function dubRestoreForm() {
  const state = dubRead('form') || {};
  for (const [id,value] of Object.entries(state)) {
    const el = dubEl(id);
    if (!el) continue;
    if (el.type === 'checkbox') el.checked = !!value;
    else if (el.tagName !== 'SELECT' || [...el.options].some(o => o.value === value)) el.value = value;
  }
  DUB.sourceName = state.sourceName || '';
  dubEl('dubCaptionOptions').hidden = !dubEl('dubCaptions').checked;
}

window.addEventListener('DOMContentLoaded', () => {
  dubEl('dubLanguage').innerHTML = dubLanguageOptions(); dubEl('dubLanguage').value = 'tr';
  dubEl('dubSourceLanguage').innerHTML = '<option value="">Auto detect</option>' + dubLanguageOptions();
  dubEl('dubReferenceLanguage').innerHTML = dubLanguageOptions(true);
  dubEl('dubVideoFile').addEventListener('change',uploadDubVideo);
  dubEl('dubExistingSource').addEventListener('change',event => {
    if (!event.target.value) return;
    dubEl('dubSourcePath').value = event.target.value;
    DUB.sourceName = event.target.selectedOptions[0].textContent; dubCaptureForm();
  });
  dubEl('dubSourcePath').addEventListener('input',() => { DUB.sourceName=''; dubCaptureForm(); });
  dubEl('dubJobSelect').addEventListener('change',event => openDubJob(event.target.value));
  dubEl('view-dubbing').addEventListener('change',event => {
    if (event.target.id === 'dubCaptions') dubEl('dubCaptionOptions').hidden = !event.target.checked;
    if (event.target.id === 'dubVoice') { renderSavedVoices(); renderDubJob(); }
    if (event.target.id?.startsWith('dub')) dubCaptureForm();
  });
  dubEl('dubScriptRows').addEventListener('input',event => {
    const id = Number(event.target.dataset.segmentId), field = event.target.dataset.field;
    const segment = DUB.script?.segments.find(s => s.id === id);
    if (!segment || !field) return;
    segment[field] = field === 'text' ? event.target.value : Number(event.target.value);
    DUB.dirty = true; dubStore('script-' + DUB.selected,DUB.script);
    DUB.discardJob=null; dubEl('dubScriptReloadBtn').textContent='Reload saved script';
    dubEl('dubScriptState').textContent = 'Unsaved edits · draft kept on this device';
  });
  dubRestoreForm(); DUB.selected = dubRead('selected') || '';
  loadDubbing();
  setInterval(() => { if (!document.hidden && currentView === 'dubbing') loadDubbing(); },2500);
});

async function loadDubbing() {
  if (DUB.loading) return;
  DUB.loading = true;
  try {
    const [status,voices,jobs] = await Promise.all([
      apiJson('/api/dubbing/status'),apiJson('/api/dubbing/voices'),apiJson('/api/dubbing/jobs')]);
    DUB.connected = status.connected;
    dubEl('dubEngineDot').classList.toggle('connected',status.connected);
    dubEl('dubEngineTitle').textContent = status.connected ? 'Local voice engine ready' : 'Voice engine offline';
    dubEl('dubEngineMessage').textContent = status.message;
    dubEl('dubEngineStart').hidden = status.connected;
    DUB.voices = voices; DUB.jobs = jobs;
    renderSavedVoices(); renderDubJobSelector(); renderDubJob();
    if (!DUB.resourcesLoaded) {
      const [sources,presets] = await Promise.all([apiJson('/api/dubbing/sources'),apiJson('/api/presets')]);
      dubEl('dubExistingSource').innerHTML = '<option value="">Select an existing video…</option>' +
        sources.map(s => '<option value="' + escapeHtml(s.path) + '">' + escapeHtml(s.name) + '</option>').join('');
      dubEl('dubCaptionPreset').innerHTML = presets.presets.map(p => '<option value="' + escapeHtml(p.key) + '">' + escapeHtml(p.label) + '</option>').join('');
      DUB.resourcesLoaded = true; dubRestoreForm();
    }
    viewNotice('dubbing','dub-load','');
    const selected = DUB.jobs.find(j => j.id === DUB.selected);
    if (selected?.segment_count && !DUB.script) await loadDubScript();
  } catch(error) { viewNotice('dubbing','dub-load',error.message,loadDubbing); }
  finally { DUB.loading = false; }
}

async function startVoiceEngine() {
  const button = dubEl('dubEngineStart'); setButtonBusy(button,true,'Starting…');
  try {
    const state = await apiJson('/api/dubbing/engine/start',{method:'POST'});
    dubEl('dubEngineMessage').textContent = state.message;
    showToast(state.message,'ok');
  } catch(error) { showToast(error.message,'bad'); }
  finally { setButtonBusy(button,false); }
}

function renderSavedVoices() {
  const select = dubEl('dubVoice'), selected = select.value || (dubRead('form') || {}).dubVoice;
  const options = DUB.voices.map(v => '<option value="' + v.id + '">' + escapeHtml(v.name) + '</option>').join('');
  if (select.dataset.signature !== options) {
    select.innerHTML = '<option value="">Choose a saved voice…</option>' + options;
    select.value = DUB.voices.some(v => v.id === selected) ? selected : '';
    select.dataset.signature = options;
  }
  dubEl('dubVoiceCount').textContent = DUB.voices.length + ' saved';
  const signature = JSON.stringify([DUB.voices,select.value]);
  if (DUB.voiceSignature === signature) return;
  DUB.voiceSignature = signature;
  const panel = dubEl('dubVoices'), existing = new Map([...panel.children].map(e => [e.dataset.voiceId,e]));
  const keep = new Set();
  panel.querySelector('p.hint')?.remove();
  for (const voice of DUB.voices) {
    let card = existing.get(voice.id);
    if (!card) {
      card = document.createElement('div'); card.className='dub-voice-card'; card.dataset.voiceId=voice.id;
      card.innerHTML = '<header><div><strong></strong><div class="hint dub-voice-meta"></div></div><button class="btn btn-sm">Use voice</button></header>' +
        '<audio controls preload="none"></audio><details><summary>Rename or edit reference transcript</summary>' +
        '<label class="label">Voice name<input class="input dub-edit-name" maxlength="100"></label>' +
        '<label class="label">Reference language<select class="select dub-edit-language">' + dubLanguageOptions(true) + '</select></label>' +
        '<label class="label">Exact reference transcript<textarea class="input dub-edit-text" rows="2" maxlength="4000"></textarea></label>' +
        '<div class="dub-toolbar"><button class="btn btn-sm dub-voice-save">Save changes</button><button class="btn btn-ghost btn-sm dub-voice-delete">Delete voice</button></div></details>';
      card.querySelector('audio').src='/api/dubbing/voices/' + voice.id + '/audio';
      card.querySelector('header button').onclick=() => {
        select.value=voice.id; dubCaptureForm(); renderSavedVoices(); showToast('Selected ' + voice.name,'ok');
      };
      card.querySelector('.dub-voice-save').onclick=() => updateSavedVoice(voice.id,card);
      card.querySelector('.dub-voice-delete').onclick=() => {
        DUB.deleteId=voice.id;
        dubEl('dubDeleteMessage').textContent='Delete “' + (DUB.voices.find(v => v.id===voice.id)?.name || 'this voice') + '”?';
        dubEl('dubDeleteDialog').showModal();
      };
      panel.append(card);
    }
    card.classList.toggle('selected',select.value===voice.id);
    card.querySelector('strong').textContent=voice.name;
    card.querySelector('.dub-voice-meta').textContent=dubTime(voice.duration) + ' · ' + (DUB_LANGUAGES[voice.language] || 'Auto detect');
    // Keep ongoing edits and audio playback intact while jobs poll.
    if (!card.querySelector('details').open) {
      card.querySelector('.dub-edit-name').value=voice.name;
      card.querySelector('.dub-edit-language').value=voice.language;
      card.querySelector('.dub-edit-text').value=voice.ref_text || '';
    }
    keep.add(card);
  }
  for (const card of [...panel.children]) if (!keep.has(card)) card.remove();
  if (!DUB.voices.length) {
    panel.innerHTML='<p class="hint">Save a reference to build your voice library.</p>'; dubEl('dubAddVoice').open=true;
  }
}

async function saveNewVoice() {
  const button=dubEl('dubSaveVoiceBtn'), file=dubEl('dubReferenceFile').files[0];
  if (!file || !dubEl('dubVoiceName').value.trim()) { showToast('Enter a name and choose a reference recording.','bad'); return; }
  const body=new FormData(); body.append('file',file); body.append('name',dubEl('dubVoiceName').value.trim());
  body.append('language',dubEl('dubReferenceLanguage').value); body.append('ref_text',dubEl('dubReferenceText').value);
  body.append('start',dubEl('dubReferenceStart').value); body.append('length',dubEl('dubReferenceLength').value);
  setButtonBusy(button,true,'Saving reference…');
  try {
    const voice=await apiJson('/api/dubbing/voices',{method:'POST',body,timeout:180000});
    DUB.voices.unshift(voice); renderSavedVoices(); dubEl('dubVoice').value=voice.id; dubCaptureForm(); renderSavedVoices();
    dubEl('dubReferenceFile').value=''; dubEl('dubReferenceText').value=''; dubEl('dubVoiceName').value='';
    dubEl('dubAddVoice').open=false; showToast('Voice saved: ' + voice.name,'ok');
  } catch(error) { showToast(error.message,'bad'); }
  finally { setButtonBusy(button,false); }
}
async function updateSavedVoice(id,card) {
  const button=card.querySelector('.dub-voice-save'); setButtonBusy(button,true,'Saving…');
  try {
    const voice=await apiJson('/api/dubbing/voices/' + id,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      name:card.querySelector('.dub-edit-name').value.trim(),language:card.querySelector('.dub-edit-language').value,ref_text:card.querySelector('.dub-edit-text').value})});
    DUB.voices=DUB.voices.map(v => v.id===id ? voice : v); card.querySelector('details').open=false;
    renderSavedVoices(); showToast('Voice updated','ok');
  } catch(error) { showToast(error.message,'bad'); }
  finally { setButtonBusy(button,false); }
}
async function confirmVoiceDelete() {
  const button=dubEl('dubDeleteConfirm'); setButtonBusy(button,true,'Deleting…');
  try {
    await apiJson('/api/dubbing/voices/' + DUB.deleteId,{method:'DELETE'});
    DUB.voices=DUB.voices.filter(v => v.id!==DUB.deleteId); renderSavedVoices(); dubCaptureForm();
    dubEl('dubDeleteDialog').close(); showToast('Saved voice deleted. Videos were preserved.','ok');
  } catch(error) { showToast(error.message,'bad'); }
  finally { setButtonBusy(button,false); }
}

async function uploadDubVideo() {
  const file=dubEl('dubVideoFile').files[0];
  if (!file) return;
  dubEl('dubPrepareBtn').disabled=true;
  const label=dubEl('dubUploadStatus'); label.textContent='Uploading…';
  try {
    const body=new FormData(); body.append('file',file);
    const data=await new Promise((resolve,reject) => {
      const request=new XMLHttpRequest(); request.open('POST','/api/dubbing/upload'); request.timeout=3600000;
      request.upload.onprogress=event => { if (event.lengthComputable) label.textContent='Uploading ' + Math.round(event.loaded/event.total*100) + '%'; };
      request.onerror=() => reject(new Error('Upload connection failed. Try again.'));
      request.ontimeout=() => reject(new Error('Upload timed out.'));
      request.onload=() => {
        let data; try { data=JSON.parse(request.responseText); } catch (_) { reject(new Error('Invalid upload response.')); return; }
        if (request.status<200 || request.status>=300) reject(new Error(data.detail || 'Upload failed.')); else resolve(data);
      };
      request.send(body);
    });
    dubEl('dubSourcePath').value=data.path; DUB.sourceName=data.name; dubCaptureForm();
    label.textContent=data.name + ' · ' + dubTime(data.duration) + ' · ' + data.width + '×' + data.height;
  } catch(error) { label.textContent=error.message; showToast(error.message,'bad'); }
  finally { dubEl('dubPrepareBtn').disabled=false; dubEl('dubVideoFile').value=''; }
}

async function prepareFullDub() {
  const button=dubEl('dubPrepareBtn');
  const payload={source_path:dubEl('dubSourcePath').value.trim(),source_name:DUB.sourceName,
    voice_id:dubEl('dubVoice').value,target_language:dubEl('dubLanguage').value,source_language:dubEl('dubSourceLanguage').value || null,
    translate:dubEl('dubTranslate').checked,captions:dubEl('dubCaptions').checked,keep_background:dubEl('dubKeepBackground').checked,
    caption_preset:dubEl('dubCaptionPreset').value || 'classic',engine:dubEl('dubEngine').value};
  if (!payload.source_path || !payload.voice_id) { showToast('Choose a source video and a saved voice.','bad'); return; }
  setButtonBusy(button,true,'Queuing preparation…');
  try {
    const job=await apiJson('/api/dubbing/jobs',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    DUB.jobs.unshift(job); DUB.selected=job.id; DUB.script=null; DUB.dirty=false; DUB.page=0;
    dubStore('selected',job.id); renderDubJobSelector(); renderDubJob(); renderDubScript();
    showToast('Full-video script preparation queued','ok');
  } catch(error) { showToast(error.message,'bad'); }
  finally { setButtonBusy(button,false); }
}

function renderDubJobSelector() {
  const signature=JSON.stringify(DUB.jobs.map(j => [j.id,j.title,j.status]));
  if (signature!==DUB.jobsSignature) {
    DUB.jobsSignature=signature;
    dubEl('dubJobSelect').innerHTML='<option value="">Select a dubbing project…</option>' + DUB.jobs.map(j =>
      '<option value="' + j.id + '">' + escapeHtml(j.title) + ' · ' + escapeHtml(j.status) + '</option>').join('');
  }
  if (!DUB.jobs.some(j => j.id===DUB.selected)) {
    DUB.selected=DUB.jobs[0]?.id || ''; DUB.script=null; DUB.dirty=false;
    if (DUB.jobs[0]) restoreDubJobForm(DUB.jobs[0]);
    dubStore('selected',DUB.selected);
  }
  dubEl('dubJobSelect').value=DUB.selected;
  const nav=document.querySelector('.nav-item[data-view="dubbing"]');
  let badge=nav.querySelector('.nav-count');
  if (!badge) { badge=document.createElement('span'); badge.className='nav-count'; nav.append(badge); }
  const count=DUB.jobs.filter(dubActive).length; badge.hidden=!count; badge.textContent=count;
}
async function openDubJob(id) {
  if (DUB.pending || DUB.saving) { dubEl('dubJobSelect').value=DUB.selected; return; }
  DUB.selected=id; DUB.script=null; DUB.dirty=false; DUB.page=0; dubStore('selected',id);
  DUB.discardJob=null; dubEl('dubScriptReloadBtn').textContent='Reload saved script';
  const job=DUB.jobs.find(j => j.id===id);
  if (job) restoreDubJobForm(job);
  renderDubJob(); renderDubScript();
  if (job?.segment_count) await loadDubScript();
}
function restoreDubJobForm(job) {
  const cfg=job.config;
  for (const [id,value] of Object.entries({dubSourcePath:cfg.source_path,dubVoice:cfg.voice_id,
    dubEngine:cfg.engine,dubLanguage:cfg.target_language,dubSourceLanguage:cfg.source_language || '',
    dubCaptionPreset:cfg.caption_preset || 'classic'})) dubEl(id).value=value;
  for (const [id,value] of Object.entries({dubTranslate:cfg.translate,dubCaptions:cfg.captions,
    dubKeepBackground:cfg.keep_background})) dubEl(id).checked=!!value;
  DUB.sourceName=cfg.source_name || '';
  dubEl('dubCaptionOptions').hidden=!cfg.captions; dubCaptureForm(); renderSavedVoices();
}
async function loadDubScript() {
  const id=DUB.selected;
  try {
    const script=await apiJson('/api/dubbing/jobs/' + id + '/script');
    if (id!==DUB.selected) return;
    const draft=dubRead('script-' + id);
    DUB.script=draft?.revision===script.revision ? draft : script;
    DUB.dirty=!!draft && draft.revision===script.revision && JSON.stringify(draft.segments)!==JSON.stringify(script.segments);
    renderDubScript(); renderDubJob();
  } catch(error) { showToast(error.message,'bad'); }
}
async function reloadDubScript() {
  if (DUB.pending || DUB.saving) return;
  if (DUB.dirty && DUB.discardJob!==DUB.selected) {
    DUB.discardJob=DUB.selected;
    dubEl('dubScriptReloadBtn').textContent='Discard edits and reload';
    showToast('Click Discard edits and reload to replace this local draft with the saved script.','bad'); return;
  }
  DUB.discardJob=null; dubEl('dubScriptReloadBtn').textContent='Reload saved script';
  try { localStorage.removeItem('studio-dub-script-' + DUB.selected); } catch (_) {}
  await loadDubScript();
}
function renderDubJob() {
  const job=DUB.jobs.find(j => j.id===DUB.selected);
  for (const id of ['dubProgress','dubToolbar','dubLogDetails']) dubEl(id).hidden=!job;
  if (!job) return;
  dubEl('dubJobTitle').textContent=job.title + ' · ' + (DUB_LANGUAGES[job.config.target_language] || job.config.target_language);
  dubEl('dubProgressText').textContent=job.status + ' · ' + Number(job.progress || 0) + '%';
  dubEl('dubProgressFill').style.width=Number(job.progress || 0) + '%';
  dubEl('dubProgressBar').setAttribute('aria-valuenow',job.progress || 0);
  dubEl('dubStage').textContent=job.error || job.current_stage;
  dubEl('dubStage').style.color=job.error ? '#fca5a5' : '';
  dubEl('dubCancelBtn').hidden=!dubActive(job); dubEl('dubCancelBtn').disabled=job.status==='cancelling';
  dubEl('dubRetryBtn').hidden=!['failed','cancelled'].includes(job.status);
  const busy=dubActive(job) || DUB.pending || DUB.saving;
  dubEl('dubRenderBtn').disabled=busy || !DUB.script || !DUB.connected || !dubEl('dubVoice').value;
  dubEl('dubScriptSaveBtn').disabled=busy || !DUB.script;
  dubEl('dubScriptReloadBtn').disabled=busy || !DUB.script;
  dubEl('dubJobSelect').disabled=DUB.pending || DUB.saving;
  dubEl('dubScriptRows').querySelectorAll('input,textarea').forEach(el => el.disabled=busy);
  updateLogs(dubEl('dubLogs'),job.logs);
  const ratio=job.media.width / job.media.height;
  setGallery(dubEl('dubResults'),(job.results || []).map(r => '<div class="short-card" data-media-key="' + r.filename +
    '"><div class="video-wrapper" style="aspect-ratio:' + ratio + '"><video controls preload="none" src="/api/dubbing/media/' +
    encodeURIComponent(r.filename) + '"></video></div><div class="short-body"><div class="short-title">' +
    escapeHtml(DUB_LANGUAGES[r.language] || r.language) + ' · ' + escapeHtml(job.voice_name) + '</div><p class="hint">' +
    dubTime(r.duration) + ' · Captions ' + (r.captions ? 'on' : 'off') + '</p><div class="dub-toolbar"><a class="btn btn-sm" download href="/api/dubbing/media/' +
    encodeURIComponent(r.filename) + '">Download video</a><a class="btn btn-sm" download href="/api/dubbing/media/' +
    encodeURIComponent(r.audio_filename) + '">Download voice track</a></div></div></div>').join(''));
}
function renderDubScript() {
  const script=DUB.script, panel=dubEl('dubScriptRows'); panel.replaceChildren();
  dubEl('dubScriptEmpty').hidden=!!script; dubEl('dubPagination').hidden=!script;
  dubEl('dubScriptState').textContent=DUB.dirty ? 'Unsaved edits · local draft restored' : script ? 'Script saved' : '';
  if (!script) return;
  const total=Math.ceil(script.segments.length/40); DUB.page=Math.min(DUB.page,total-1);
  const active=dubActive(DUB.jobs.find(j => j.id===DUB.selected));
  for (const s of script.segments.slice(DUB.page*40,DUB.page*40+40)) {
    const row=document.createElement('div'); row.className='dub-script-row';
    row.innerHTML='<div class="dub-time"><strong>#' + s.id + '</strong><div>' + dubTime(s.start) + '–' + dubTime(s.end) +
      '</div><details><summary>Edit timing</summary><label>Start<input class="input" type="number" min="0" step=".01" data-field="start"></label>' +
      '<label>End<input class="input" type="number" min="0" step=".01" data-field="end"></label></details></div><div class="dub-original"></div>' +
      '<textarea class="input" rows="2" maxlength="2000" data-field="text" aria-label="Dialogue segment ' + s.id + '"></textarea>';
    row.querySelector('.dub-original').textContent=s.text_original;
    for (const field of ['start','end','text']) {
      const input=row.querySelector('[data-field="' + field + '"]');
      input.value=s[field]; input.dataset.segmentId=s.id; input.disabled=active;
    }
    panel.append(row);
  }
  dubEl('dubPageLabel').textContent='Page ' + (DUB.page+1) + ' / ' + total + ' · ' + script.segments.length + ' segments';
  dubEl('dubPrevPage').disabled=DUB.page===0; dubEl('dubNextPage').disabled=DUB.page>=total-1;
}
function dubScriptPage(delta) { DUB.page+=delta; renderDubScript(); }
async function saveDubScript(quiet=false) {
  if (DUB.saving) return false;
  if (!DUB.script) return false;
  if (!DUB.dirty) return true;
  const id=DUB.selected, button=dubEl('dubScriptSaveBtn'); DUB.saving=true;
  setButtonBusy(button,true,'Saving…'); renderDubJob();
  try {
    const script=await apiJson('/api/dubbing/jobs/' + id + '/script',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(DUB.script)});
    if (DUB.selected===id) { DUB.script=script; DUB.dirty=false; dubStore('script-' + id,script); dubEl('dubScriptState').textContent='Script saved'; }
    if (!quiet) showToast('Script saved','ok'); return true;
  } catch(error) { showToast(error.message,'bad'); return false; }
  finally { DUB.saving=false; setButtonBusy(button,false); renderDubJob(); }
}
async function renderFullDub() {
  if (DUB.pending || DUB.saving) return;
  const id=DUB.selected, button=dubEl('dubRenderBtn');
  if (!id) return;
  const options={voice_id:dubEl('dubVoice').value,captions:dubEl('dubCaptions').checked,
    keep_background:dubEl('dubKeepBackground').checked,engine:dubEl('dubEngine').value,
    caption_preset:dubEl('dubCaptionPreset').value || 'classic'};
  DUB.pending=true; setButtonBusy(button,true,'Queuing voiceover…'); renderDubJob();
  try {
    if (!(await saveDubScript(true))) return;
    await apiJson('/api/dubbing/jobs/' + id + '/render',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(options)});
    showToast('Full voiceover queued. Completed segments are reused.','ok'); await loadDubbing();
  } catch(error) { showToast(error.message,'bad'); }
  finally { DUB.pending=false; setButtonBusy(button,false); renderDubJob(); }
}
async function dubJobAction(action) {
  const button=dubEl(action==='cancel' ? 'dubCancelBtn' : 'dubRetryBtn'); setButtonBusy(button,true,'Updating…');
  try { await apiJson('/api/dubbing/jobs/' + DUB.selected + '/' + action,{method:'POST'}); await loadDubbing(); }
  catch(error) { showToast(error.message,'bad'); }
  finally { setButtonBusy(button,false); renderDubJob(); }
}
