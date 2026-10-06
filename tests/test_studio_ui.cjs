/* Offline tests for asynchronous UI behaviour; no browser, network or assets. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

module.exports = async function run() {
  const fields = {};
  const phone = {style:{setProperty() {}}, setAttribute(name,value) { this[name] = value; }};
  for (const [id,value] of Object.entries({fontInput:'Anton',captionSizeInput:'72',
    captionColorInput:'#FFFFFF',highlightColorInput:'#FFE600',bannerTextInput:'Demo',
    sampleTextInput:'one two three four',activeWordInput:'2',layoutModeInput:'auto',
    aspectRatioInput:'9:16',presetInput:'classic',previewBadge:'',layoutHint:'',
    activeWordValue:'',previewMeta:'',previewImg:''})) fields[id] = {value,parentElement:phone};
  fields.directClipInput = {checked:false, parentElement:phone};
  fields.directClipHint = {innerText:'', parentElement:phone};
  fields.captionPosInput = {value:'80', parentElement:phone};
  fields.captionPosValue = {innerText:'', parentElement:phone};
  let requests = [];
  const sandbox = vm.createContext({
    console, setTimeout, clearTimeout, AbortController, Blob, Response,
    URL:{createObjectURL:() => 'blob:fixture-' + Math.random(), revokeObjectURL:() => {}},
    Image: class { decode() { return Promise.resolve(); } },
    localStorage:{getItem:()=>null,setItem:()=>{}},
    window:{addEventListener:()=>{}},
    document:{getElementById:id=>fields[id]},
    // Deliberately ignore abort so an obsolete response can still arrive.
    fetch: (url, options) => new Promise(resolve => requests.push({url,options,resolve})),
  });
  for (const filename of ['studio.js','app.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../static',filename),'utf8'),sandbox,{filename});
  }
  // Response.blob() can settle a macrotask later depending on the Node version,
  // so give async handlers a few short ticks instead of a single setTimeout(0).
  const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(resolve => setTimeout(resolve, 2)); };
  vm.runInContext("DRAFT_READY.add('create')",sandbox);
  sandbox.onStyleChange(true);
  fields.captionSizeInput.value = '92'; sandbox.onStyleChange(true);
  assert.equal(requests.length,2);
  assert.equal(requests[0].options.signal.aborted,true);
  requests[1].resolve(new Response(new Blob(['latest'])));
  await settle();
  const newest = fields.previewImg.src;
  assert.match(fields.previewMeta.innerText,/92px/);
  requests[0].resolve(new Response(new Blob(['obsolete'])));
  await settle();
  assert.equal(fields.previewImg.src,newest,'Obsolete previews must never replace the latest image');
  assert.equal(phone['aria-busy'],'false');

  // A change invalidates the current request during the debounce, too.
  fields.captionSizeInput.value = '94'; sandbox.onStyleChange(true);
  fields.captionSizeInput.value = '96'; sandbox.onStyleChange(false);
  requests[2].resolve(new Response(new Blob(['obsolete during debounce'])));
  await settle();
  assert.equal(fields.previewImg.src,newest);
  sandbox.onStyleChange(true); // clears the outstanding debounce timer
  requests[3].resolve(new Response(new Blob(['final'])));
  await settle();
  assert.match(fields.previewMeta.innerText,/96px/);
  const requestCount = requests.length; await sandbox.renderPreview();
  assert.equal(requests.length,requestCount,'Unchanged previews reuse the displayed image');

  // Returning to the displayed style while another style is loading must reset
  // the loading state and canvas shape without a redundant request.
  fields.aspectRatioInput.value = '1:1'; sandbox.onStyleChange(true);
  fields.aspectRatioInput.value = '9:16'; sandbox.onStyleChange(true);
  assert.equal(requests.length,requestCount + 1);
  assert.equal(phone['aria-busy'],'false');
  assert.equal(phone.style.aspectRatio,'9 / 16');
  const restored = fields.previewImg.src;
  requests[requestCount].resolve(new Response(new Blob(['obsolete square'])));
  await settle();
  assert.equal(fields.previewImg.src,restored);

  const error = await sandbox.responseError(new Response(JSON.stringify({detail:[
    {loc:['body','playlist_limit'],msg:'Must be at least zero'}]}),{status:422}));
  assert.equal(error,'playlist_limit: Must be at least zero');

  // Direct clip mode: badge switches, the hint explains it, and the preview
  // requests the whole-frame fit instead of the selected framing mode.
  fields.directClipInput.checked = true;
  sandbox.onDirectClipChange();
  assert.equal(fields.previewBadge.innerText,'direct');
  assert.match(fields.directClipHint.innerText,/whole file becomes one short/i);
  assert.equal(JSON.parse(requests[requests.length-1].options.body).layout_mode,'wide');
  assert.equal(JSON.parse(requests[requests.length-1].options.body).caption_pos,0.5,
    'Direct clips default the captions to the middle line');
  assert.equal(fields.captionPosValue.innerText,'50% · middle');

  sandbox.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await assert.rejects(sandbox.apiJson('/api/jobs'),/Studio is unreachable/);

  return ['Latest preview wins, including during debounce','Unchanged previews skip network work',
    'Validation errors identify the field','Connection failures have useful messages',
    'Direct clip previews the whole-frame fit'];
};

if (require.main === module) module.exports().then(results => {
  for (const result of results) console.log('PASS ' + result);
}).catch(error => { console.error(error); process.exitCode = 1; });
