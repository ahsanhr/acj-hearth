import { api } from './api.js';

export function createNotifications({ getUser, onUpdate }) {
  const button = document.getElementById('btn-notifications');
  const badge = document.getElementById('notification-count');
  const status = document.getElementById('notification-status');
  let timer = null;
  let epoch = 0;
  let active = false;
  let pending = false;
  let rerun = false;
  let retry = 10000;

  function stop() {
    epoch += 1;
    active = false;
    clearTimeout(timer);
    timer = null;
    badge.hidden = true;
    badge.textContent = '';
    button.setAttribute('aria-label', 'Notifications');
    status.textContent = '';
  }

  async function poll() {
    clearTimeout(timer);
    if (!active || !getUser() || document.hidden) return;
    if (pending) { rerun = true; return; }
    const current = epoch;
    const actor = getUser();
    pending = true;
    try {
      const counts = await api('/social/notifications');
      if (current !== epoch || actor !== getUser()) return;
      badge.textContent = String(counts.total);
      badge.hidden = counts.total === 0;
      button.setAttribute('aria-label', counts.total ? `Notifications, ${counts.total} unread` : 'Notifications');
      status.textContent = '';
      retry = 10000;
      await onUpdate();
    } catch {
      if (current !== epoch || actor !== getUser()) return;
      status.textContent = 'Notifications will retry automatically.';
      retry = Math.min(retry * 2, 60000);
    } finally {
      pending = false;
      if (active && !document.hidden) timer = setTimeout(poll, rerun || current !== epoch ? 0 : retry);
      rerun = false;
    }
  }

  function start() {
    stop();
    active = true;
    retry = 10000;
    poll();
  }

  document.addEventListener('visibilitychange', () => {
    clearTimeout(timer);
    if (!document.hidden) poll();
  });
  window.addEventListener('focus', () => { if (active) poll(); });
  window.addEventListener('socialchanged', () => { if (active) poll(); });
  return { start, stop };
}
