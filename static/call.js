(() => {
  const config = document.getElementById('call-config');
  if (!config) return;
  const ROOM_URL = config.dataset.roomUrl;
  const STATUS_URL = config.dataset.statusUrl;
  const SESSION_SECONDS = Number(config.dataset.sessionSeconds) || 300;

const Daily = window.Daily || window.DailyIframe;
const live = document.getElementById('live');
const done = document.getElementById('done');
const orb = document.getElementById('orb');
const status = document.getElementById('status');
const timer = document.getElementById('timer');
const mute = document.getElementById('mute');
const end = document.getElementById('end');
const sound = document.getElementById('sound');
const doneStatus = document.getElementById('done-status');

let ended = false;
let timerId = null;
let remaining = SESSION_SECONDS;
let audioEl = null;
let call = null;

function fmt(n) {
  const m = Math.floor(n / 60);
  const s = n % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function setOrb(mode) {
  orb.className = 'orb' + (mode ? ' ' + mode : '');
}

function setStatus(text) {
  status.textContent = text;
}

function showDone(message) {
  if (ended) return;
  ended = true;
  if (timerId) clearInterval(timerId);
  if (audioEl) audioEl.pause();
  live.hidden = true;
  done.hidden = false;
  if (message) doneStatus.textContent = message;
}

function finish(message) {
  showDone(message);
  if (Daily && call) call.leave().catch(() => {});
}

function startTimer() {
  if (timerId) return;
  timer.textContent = fmt(remaining);
  timerId = setInterval(() => {
    remaining -= 1;
    if (remaining <= 0) {
      remaining = 0;
      timer.textContent = '0:00';
      clearInterval(timerId);
      timerId = null;
      setStatus('Wrapping up…');
      return;
    }
    timer.textContent = fmt(remaining);
  }, 1000);
}

if (!Daily) {
  setOrb('error');
  setStatus('Could not load the call. Refresh and try again.');
} else {
  call = Daily.createCallObject({
    audioSource: true,
    videoSource: false,
    subscribeToTracksAutomatically: true,
    dailyConfig: { experimentalChromeVideoMuteLightOff: true },
  });

  call.on('joined-meeting', () => {
    setStatus('Chris is joining…');
    startTimer();
  });

  call.on('participant-joined', ({ participant }) => {
    if (!participant.local) setStatus('Take your time.');
  });

  call.on('track-started', ({ participant, track, type }) => {
    if (participant.local || type !== 'audio') return;
    audioEl = new Audio();
    audioEl.autoplay = true;
    audioEl.playsInline = true;
    audioEl.srcObject = new MediaStream([track]);
    document.body.appendChild(audioEl);
    audioEl.play().catch(() => { sound.hidden = false; });
  });

  call.on('track-stopped', ({ track }) => {
    if (audioEl && audioEl.srcObject && audioEl.srcObject.getTracks().includes(track)) {
      audioEl.pause();
      audioEl.srcObject = null;
      audioEl = null;
    }
  });

  call.on('active-speaker-change', ({ activeSpeaker }) => {
    if (ended) return;
    const local = call.participants().local;
    const id = activeSpeaker && activeSpeaker.peerId;
    if (!id) setOrb('');
    else if (local && id === local.session_id) setOrb('');
    else setOrb('interviewer');
  });

  call.on('participant-left', ({ participant }) => {
    if (!participant.local) finish('Chris has finished the practice.');
  });

  call.on('left-meeting', () => showDone('The practice has ended.'));

  call.on('camera-error', (event) => {
    console.error(event);
    setOrb('error');
    setStatus('We cannot hear you. Allow microphone access in your browser, then reload.');
  });

  call.on('error', (event) => {
    console.error(event);
    if (!ended) {
      setOrb('error');
      setStatus('Connection problem. Check your microphone and try again.');
    }
  });

  mute.addEventListener('click', () => {
    if (!call) return;
    const muted = call.localAudio();
    call.setLocalAudio(!muted);
    mute.textContent = !muted ? 'Unmute' : 'Mute';
    mute.classList.toggle('muted', !muted);
  });

  end.addEventListener('click', () => {
    if (!window.confirm('End this practice?')) return;
    finish('You ended the practice.');
  });

  sound.addEventListener('click', () => {
    if (audioEl) audioEl.play().catch(() => {});
    sound.hidden = true;
  });

  window.addEventListener('pagehide', () => {
    if (!ended) call.leave().catch(() => {});
  });

  call.join({ url: ROOM_URL, startVideoOff: true }).catch((event) => {
    console.error(event);
    setOrb('error');
    setStatus('Could not connect. Check your internet and microphone, then try again.');
  });
}

async function pollStatus() {
  if (ended) return;
  try {
    const response = await fetch(STATUS_URL);
    const data = await response.json();
    if (data.ended) showDone('Chris has finished the practice.');
  } catch (error) {}
}

setInterval(pollStatus, 5000);

})();
