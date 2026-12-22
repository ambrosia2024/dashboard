(function () {
  const IDLE_TIMEOUT_MS = 30 * 60 * 1000; // 30 minutes
  const WARNING_MS = 5 * 60 * 1000;
  // Shared across tabs: one idle tab must not log out the tab being worked in.
  const STORAGE_KEY = 'lx_last_activity_at';

  const badge = document.getElementById('idle-timer-badge');
  const logoutForm = document.getElementById('idle-logout-form');
  if (!logoutForm) return;  // the visible countdown badge is optional

  function readShared() {
    try { return Number(localStorage.getItem(STORAGE_KEY)) || 0; } catch (_e) { return 0; }
  }
  function writeShared(at) {
    try { localStorage.setItem(STORAGE_KEY, String(at)); } catch (_e) { /* storage unavailable */ }
  }

  let lastActivityAt = Date.now();
  writeShared(lastActivityAt);

  function formatMMSS(ms) {
    const totalSec = Math.max(0, Math.ceil(ms / 1000));
    const mm = String(Math.floor(totalSec / 60)).padStart(2, '0');
    const ss = String(totalSec % 60).padStart(2, '0');
    return `${mm}:${ss}`;
  }

  function resetIdleTimer() {
    lastActivityAt = Date.now();
    writeShared(lastActivityAt);
    hideBanner();
  }

  function logoutNow() {
    try {
      logoutForm.submit();
    } catch (_e) {
      window.location.href = '/accounts/login/';
    }
  }

  // An in-page notice instead of alert()/confirm(): dialogs froze the page and
  // its timer, so an unattended machine stayed signed in while one was open.
  let banner = null;
  function showBanner(remaining) {
    if (!banner) {
      banner = document.createElement('div');
      banner.setAttribute('role', 'status');
      banner.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:3000;'
        + 'background:#112b39;color:#fff;padding:12px 16px;border-radius:10px;box-shadow:0 10px 30px rgba(17,43,57,.25);'
        + 'font-size:14px;display:flex;gap:12px;align-items:center;max-width:92vw;';
      const text = document.createElement('span');
      const stay = document.createElement('button');
      stay.type = 'button';
      stay.textContent = 'Stay signed in';
      stay.style.cssText = 'border:0;border-radius:8px;padding:6px 12px;background:#376EB5;color:#fff;font-weight:600;cursor:pointer;';
      stay.addEventListener('click', resetIdleTimer);
      banner.appendChild(text);
      banner.appendChild(stay);
      document.body.appendChild(banner);
    }
    banner.firstChild.textContent = `You will be signed out after ${formatMMSS(remaining)} without activity.`;
    banner.hidden = false;
  }
  function hideBanner() {
    if (banner) banner.hidden = true;
  }

  function tick() {
    // Activity in any tab counts.
    const shared = readShared();
    if (shared > lastActivityAt) lastActivityAt = shared;

    const remaining = IDLE_TIMEOUT_MS - (Date.now() - lastActivityAt);
    if (badge) badge.textContent = `Session: ${formatMMSS(remaining)}`;

    if (remaining <= 0) {
      logoutNow();
      return;
    }
    if (remaining <= WARNING_MS) showBanner(remaining); else hideBanner();
  }

  // Typing counts as activity: a long answer typed without touching the mouse
  // must not end in a logout.
  ['mousemove', 'touchmove', 'keydown', 'pointerdown', 'scroll'].forEach((evt) => {
    window.addEventListener(evt, resetIdleTimer, { passive: true });
  });

  setInterval(tick, 1000);
  tick();
})();
