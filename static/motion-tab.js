/* Motion Studio companion: load once, preserve its editing state between views. */
let motionReady = false;
let motionOpening = null;
async function openMotionStudio(force = false) {
  if (force && !motionOpening) motionReady = false;
  if (motionReady || motionOpening) return motionOpening;
  const note = document.getElementById('motionStatus');
  const frame = document.getElementById('motionFrame');
  motionOpening = (async () => {
    try {
      note.hidden = false; note.textContent = 'Opening Jupiter Motion Studio…';
      let response = await fetch('/api/motion/status');
      if (!response.ok) throw new Error('Restart Shorts Studio to load the Motion Studio connection.');
      let status = await response.json();
      if (!status.ready) {
        response = await fetch('/api/motion/start', {method:'POST'});
        status = await response.json();
        if (!response.ok) throw new Error(status.detail || 'Motion Studio could not start.');
      }
      const address = new URL(status.url);
      if (!['127.0.0.1','localhost'].includes(address.hostname) || address.protocol !== 'http:') throw new Error('Unexpected Motion Studio address.');
      frame.src = address.href;
      document.getElementById('motionFullWindow').href = address.href;
      frame.hidden = false; note.hidden = true; motionReady = true;
    } catch (error) {
      note.textContent = error.message;
    } finally {motionOpening = null;}
  })();
  return motionOpening;
}
window.addEventListener('DOMContentLoaded', () => {
  const section = document.getElementById('view-motion');
  const update = () => {
    const visible = section.classList.contains('active');
    if (visible) openMotionStudio();
    const frame = document.getElementById('motionFrame');
    if (motionReady) frame.contentWindow?.postMessage({type:'motion-visibility', visible}, new URL(frame.src).origin);
  };
  new MutationObserver(update).observe(section, {attributes:true, attributeFilter:['class']});
  update();
});
