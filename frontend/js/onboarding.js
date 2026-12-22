import { api } from './api.js';

export function createOnboarding({ getUser, openView, onComplete }) {
  const form = document.getElementById('form-onboarding');
  const discovery = document.getElementById('onboarding-discoverable');
  const policy = document.getElementById('onboarding-board-policy');
  const save = document.getElementById('btn-onboarding-save');
  const retry = document.getElementById('btn-onboarding-retry');
  const status = document.getElementById('onboarding-status');
  let ready = false;

  function fill(values) {
    discovery.checked = values.discoverable;
    policy.value = values.board_invites;
    ready = true;
    [discovery, policy, save].forEach((control) => { control.disabled = false; });
    retry.hidden = true;
    status.textContent = '';
  }

  async function load() {
    const actor = getUser();
    ready = false;
    [discovery, policy, save].forEach((control) => { control.disabled = true; });
    retry.hidden = true;
    status.textContent = 'Loading your choices…';
    try {
      const values = await api('/users/me/social-preferences');
      if (actor !== getUser()) return;
      fill(values);
    } catch {
      if (actor !== getUser()) return;
      status.textContent = 'Could not load your privacy choices. Please retry.';
      retry.hidden = false;
    }
  }

  retry.addEventListener('click', load);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!ready) return;
    const actor = getUser();
    [discovery, policy, save].forEach((control) => { control.disabled = true; });
    status.textContent = 'Saving…';
    try {
      await api('/users/me/social-preferences', {
        method: 'PATCH', body: { discoverable: discovery.checked, board_invites: policy.value, onboarding_completed: true },
      });
      if (actor !== getUser()) return;
      status.textContent = '';
      onComplete();
    } catch (error) {
      if (actor !== getUser()) return;
      status.textContent = error.message || 'Could not save your choices. Please retry.';
    } finally {
      if (actor === getUser()) [discovery, policy, save].forEach((control) => { control.disabled = false; });
    }
  });

  async function check() {
    const actor = getUser();
    try {
      const values = await api('/users/me/social-preferences');
      if (actor !== getUser()) return false;
      if (values.onboarding_completed) return true;
      openView();
      fill(values);
      return false;
    } catch {
      if (actor !== getUser()) return false;
      openView();
      await load();
      return false;
    }
  }
  return { check };
}
