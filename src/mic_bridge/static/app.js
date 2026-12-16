const wrap = document.getElementById('micWrap');
const micBtn = document.getElementById('mic');
const timerEl = document.getElementById('timer');
const meterEl = document.getElementById('meter');
const meterFill = document.getElementById('meterFill');
const statusEl = document.getElementById('status');
const termEl = document.getElementById('term');
const enterEl = document.getElementById('enter');
const chipsEl = document.getElementById('chips');
const segDictate = document.getElementById('modeDictate');
const segMic = document.getElementById('modeMic');
if (localStorage.getItem('micBridgeTerminal') === '1') termEl.checked = true;
termEl.addEventListener('change', () => localStorage.setItem('micBridgeTerminal', termEl.checked ? '1' : '0'));
if (localStorage.getItem('micBridgeEnter') === '0') enterEl.checked = false;
enterEl.addEventListener('change', () => localStorage.setItem('micBridgeEnter', enterEl.checked ? '1' : '0'));

let mode = localStorage.getItem('micBridgeMode') === 'mic' ? 'mic' : 'dictate';
let tickId = null, startedAt = 0, statusTimer = null, wakeLock = null;

function setStatus(text, cls, sticky) {
  clearTimeout(statusTimer);
  statusEl.textContent = text;
  statusEl.className = 'status show' + (cls ? ' ' + cls : '');
  if (!sticky && cls === 'ok') {
    statusTimer = setTimeout(() => statusEl.classList.remove('show'), 3000);
  }
}

function fmt(ms) {
  const s = Math.floor(ms / 1000);
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}

function lockModes(locked) {
  segDictate.disabled = locked;
  segMic.disabled = locked;
}

function applyMode() {
  segDictate.classList.toggle('on', mode === 'dictate');
  segMic.classList.toggle('on', mode === 'mic');
  chipsEl.style.display = mode === 'dictate' ? '' : 'none';
}

function setMode(next) {
  if (next === mode || segDictate.disabled) return;
  mode = next;
  localStorage.setItem('micBridgeMode', mode);
  applyMode();
  clearTimeout(statusTimer);
  statusEl.classList.remove('show');
  statusEl.textContent = '';
}

async function acquireWake() {
  try { if (navigator.wakeLock) wakeLock = await navigator.wakeLock.request('screen'); } catch (e) {}
}
async function releaseWake() {
  try { if (wakeLock) { await wakeLock.release(); wakeLock = null; } } catch (e) {}
}

/* ---- dictate mode: record, stop -> Hex transcribes -> paste ---- */
let rec = null, stream = null, chunks = [], busy = false;

async function start() {
  if (busy || rec) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
    setStatus('mic needs a secure context — open the https url', 'err', true);
    return;
  }
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch (e) { setStatus('mic blocked — allow microphone access', 'err', true); return; }
  await acquireWake();
  lockModes(true);
  chunks = [];
  const types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'];
  const mimeType = types.find(t => MediaRecorder.isTypeSupported(t));
  rec = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
  rec.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
  rec.onstop = finish;
  rec.start(250);
  startedAt = Date.now();
  timerEl.textContent = '0:00';
  timerEl.classList.add('on');
  tickId = setInterval(() => { timerEl.textContent = fmt(Date.now() - startedAt); }, 250);
  wrap.className = 'mic-wrap rec';
  setStatus('listening', 'busy', true);
}

async function finish() {
  clearInterval(tickId); tickId = null;
  timerEl.classList.remove('on');
  await releaseWake();
  const blob = new Blob(chunks, { type: (rec && rec.mimeType) || 'audio/webm' });
  rec = null;
  if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
  if (!blob.size) { wrap.className = 'mic-wrap idle'; lockModes(false); setStatus('nothing heard', 'err', true); return; }
  busy = true;
  wrap.className = 'mic-wrap busy';
  setStatus('transcribing…', 'busy', true);
  const q = new URLSearchParams({
    terminal: termEl.checked ? '1' : '0',
    enter: enterEl.checked ? '1' : '0'
  });
  try {
    const r = await fetch('/api/send?' + q, {
      method: 'POST',
      headers: { 'Content-Type': blob.type },
      body: blob
    });
    const body = await r.text();
    if (!r.ok) throw new Error(body || ('HTTP ' + r.status));
    const j = JSON.parse(body);
    const t = (j.text || '').replace(/\s+/g, ' ').trim();
    const brief = t.length > 70 ? t.slice(0, 70) + '…' : t;
    setStatus(brief ? '“' + brief + '”' : 'sent', 'ok');
  } catch (err) {
    setStatus('error: ' + err.message, 'err', true);
  } finally {
    busy = false;
    lockModes(false);
    wrap.className = 'mic-wrap idle';
  }
}

function dictateTap() {
  if (busy) return;
  if (rec) { if (rec.state === 'recording') rec.stop(); }
  else start();
}

/* ---- mic mode: stream the phone mic to the desktop as a real input device ---- */
let ws = null, mStream = null, ctx = null, procNode = null, muteNode = null;
let live = false, connecting = false, userStop = false;
let pcm = [], pcmSamples = 0;
const FRAME_SAMPLES = 9600; // ~200ms at 48kHz

function resample(input, from, to) {
  if (from === to) return input;
  const ratio = from / to, outLen = Math.floor(input.length / ratio);
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio, i0 = Math.floor(pos);
    const s0 = input[i0], s1 = input[Math.min(i0 + 1, input.length - 1)];
    out[i] = s0 + (s1 - s0) * (pos - i0);
  }
  return out;
}

function toInt16(f32) {
  const i16 = new Int16Array(f32.length);
  for (let i = 0; i < f32.length; i++) {
    let s = f32[i];
    if (s > 1) s = 1; else if (s < -1) s = -1;
    i16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return i16;
}

function micShowLive(secondsAgo) {
  startedAt = Date.now() - (secondsAgo || 0) * 1000;
  wrap.className = 'mic-wrap rec';
  timerEl.textContent = '0:00';
  timerEl.classList.add('on');
  meterEl.classList.add('on');
  tickId = setInterval(() => { timerEl.textContent = fmt(Date.now() - startedAt); }, 500);
  setStatus('live', 'live', true);
  lockModes(true);
}

function micTeardown() {
  live = false;
  clearInterval(tickId); tickId = null;
  timerEl.classList.remove('on');
  meterEl.classList.remove('on');
  meterFill.style.width = '0%';
  wrap.className = 'mic-wrap idle';
  if (procNode) { try { procNode.disconnect(); } catch (e) {} procNode = null; }
  if (muteNode) { try { muteNode.disconnect(); } catch (e) {} muteNode = null; }
  if (ctx) { try { ctx.close(); } catch (e) {} ctx = null; }
  if (mStream) { mStream.getTracks().forEach(t => t.stop()); mStream = null; }
  lockModes(false);
}

function micStartCapture() {
  const AC = window.AudioContext || window.webkitAudioContext;
  ctx = new AC({ sampleRate: 48000 });
  const src = ctx.createMediaStreamSource(mStream);
  procNode = ctx.createScriptProcessor(4096, 1, 1);
  // Keep the processor firing without feeding the mic back out the speakers.
  muteNode = ctx.createGain(); muteNode.gain.value = 0;
  src.connect(procNode); procNode.connect(muteNode); muteNode.connect(ctx.destination);
  pcm = []; pcmSamples = 0;
  procNode.onaudioprocess = (e) => {
    if (!live || !ws || ws.readyState !== 1) return;
    const f32 = resample(e.inputBuffer.getChannelData(0), ctx.sampleRate, 48000);
    let sum = 0, n = 0;
    for (let i = 0; i < f32.length; i += 8) { sum += f32[i] * f32[i]; n++; }
    meterFill.style.width = Math.min(100, Math.sqrt(sum / n) * 340) + '%';
    const i16 = toInt16(f32);
    pcm.push(i16); pcmSamples += i16.length;
    if (pcmSamples >= FRAME_SAMPLES) {
      const merged = new Int16Array(pcmSamples);
      let off = 0;
      for (const c of pcm) { merged.set(c, off); off += c.length; }
      pcm = []; pcmSamples = 0;
      try { ws.send(merged.buffer); } catch (err) {}
    }
  };
}

async function micGoLive() {
  if (live || connecting) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia ||
      !(window.AudioContext || window.webkitAudioContext)) {
    setStatus('mic needs a secure context — open the https url', 'err', true);
    return;
  }
  connecting = true; userStop = false;
  try { mStream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
  catch (e) { connecting = false; setStatus('mic blocked — allow microphone access', 'err', true); return; }
  await acquireWake();
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(proto + '://' + location.host + '/mic/ws');
  ws.onopen = () => {
    connecting = false; live = true;
    try { micStartCapture(); }
    catch (e) { micFail('audio capture failed'); return; }
    micShowLive(0);
  };
  ws.onerror = () => {
    if (connecting) { connecting = false; micTeardown(); releaseWake(); setStatus('could not reach the bridge', 'err', true); }
  };
  ws.onclose = () => {
    if (!userStop) { micTeardown(); releaseWake(); setStatus('connection lost — mic off', 'err', true); }
  };
}

function micFail(msg) {
  connecting = false; userStop = true;
  if (ws) { try { ws.close(); } catch (e) {} ws = null; }
  micTeardown(); releaseWake();
  setStatus(msg, 'err', true);
}

function micTap() {
  if (connecting) return;
  if (!live) { micGoLive(); return; }
  if (ws) {
    userStop = true;
    try { ws.close(1000, 'stop'); } catch (e) {}
    ws = null;
    micTeardown(); releaseWake();
    setStatus('mic off', 'ok');
    return;
  }
  // Live from another tab/page: ask the server to stop it.
  fetch('/api/mic/stop', { method: 'POST' })
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); micTeardown(); releaseWake(); setStatus('mic off', 'ok'); })
    .catch(() => setStatus('stop failed', 'err', true));
}

micBtn.addEventListener('click', () => {
  if (mode === 'dictate') dictateTap(); else micTap();
});
document.addEventListener('keydown', (e) => {
  if (e.code === 'Space' && e.target === document.body) { e.preventDefault(); micBtn.click(); }
});
segDictate.addEventListener('click', () => setMode('dictate'));
segMic.addEventListener('click', () => setMode('mic'));
applyMode();

// If a mic stream is already live (page reloaded, other tab), mirror its state.
if (mode === 'mic') {
  fetch('/api/mic/state')
    .then(r => (r.ok ? r.json() : null))
    .then(j => { if (j && j.live) micShowLive(j.seconds || 0); })
    .catch(() => {});
}

if ('serviceWorker' in navigator && location.protocol === 'https:') {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}