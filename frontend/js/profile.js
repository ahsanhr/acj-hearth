import { api } from './api.js';
import { createSocialPanel } from './social.js';

const $ = (id) => document.getElementById(id);

function node(tag, text) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = text;
  return result;
}

function button(text, action) {
  const result = node('button', text);
  result.type = 'button';
  result.className = 'pill-btn';
  result.addEventListener('click', action);
  return result;
}

export function createProfile({
  getUser, getBoards, getBoardsCursor, loadMoreBoards,
  onUserUpdated, onCredentialsChanged, onBoardUpdated, onBoardJoined, openBoard,
}) {
  let version = 0;
  let preferencesLoaded = false;
  const modal = $('modal-view');
  const account = $('view-account');
  const social = createSocialPanel({ getUser, onJoined: async (id) => { modal.close(); await onBoardJoined(id); } });

  function clearPasswords() {
    ['account-current-password', 'account-new-password', 'account-confirm-password'].forEach((id) => {
      $(id).value = '';
    });
  }

  function status(message) {
    $('account-status').textContent = message;
  }

  async function loadPreferences() {
    const current = getUser();
    const requestVersion = version;
    preferencesLoaded = false;
    $('account-allow-board-adds').disabled = true;
    $('btn-save-preferences').disabled = true;
    $('btn-retry-preferences').hidden = true;
    $('account-preferences-status').textContent = 'Loading preference…';
    try {
      const preferences = await api('/users/me/preferences');
      if (getUser()?.id !== current?.id || requestVersion !== version) return;
      $('account-allow-board-adds').checked = preferences.allow_board_adds;
      preferencesLoaded = true;
      $('account-allow-board-adds').disabled = false;
      $('btn-save-preferences').disabled = false;
      $('account-preferences-status').textContent = '';
    } catch {
      if (getUser()?.id !== current?.id || requestVersion !== version) return;
      $('account-preferences-status').textContent = 'Your invitation preference could not be loaded.';
      $('btn-retry-preferences').hidden = false;
    }
  }

  async function run(container, work) {
    const current = getUser();
    const controls = [container, ...container.querySelectorAll('button, input')]
      .filter((control) => control.matches('button, input') && !control.disabled);
    controls.forEach((control) => { control.disabled = true; });
    $('auth-error').hidden = true;
    status('');
    try {
      await work(current);
    } catch (error) {
      if (getUser() === current && modal.open && !account.hidden) {
        $('auth-error').textContent = error.message || 'Unable to save. Please try again.';
        $('auth-error').hidden = false;
      }
    } finally {
      controls.forEach((control) => { control.disabled = false; });
    }
  }

  function renderBoard(board) {
    const item = node('li');
    item.dataset.boardId = board._id;
    item.append(node('h3', board.boardName));
    const owned = board.createdBy === getUser().id;
    item.append(node('p', owned ? 'Owner' : 'Member'));
    item.append(button('Open board', () => {
      modal.close();
      openBoard(board._id);
    }));
    if (!owned) return item;

    const settings = node('details');
    settings.append(node('summary', 'Board settings'));
    const form = node('form');
    form.className = 'profile-form';
    const label = node('label', 'Board name');
    const name = node('input');
    name.value = board.boardName;
    name.required = true;
    name.maxLength = 128;
    label.append(name);
    form.append(label);
    const invitationLabel = node('label', 'Allow people to join using invitation links');
    invitationLabel.className = 'profile-checkbox';
    const allowLinks = node('input');
    allowLinks.type = 'checkbox';
    allowLinks.disabled = true;
    invitationLabel.prepend(allowLinks);
    const help = node('p', 'Turning this off revokes existing links. Current members keep access. Turning it back on requires creating new links.');
    help.className = 'profile-help';
    form.append(invitationLabel, help);
    const save = node('button', 'Save board settings');
    save.type = 'submit';
    save.className = 'pill-btn';
    save.disabled = true;
    form.append(save);
    let settingsLoaded = false;
    let settingsLoading = false;
    const settingsStatus = node('p');
    settingsStatus.setAttribute('role', 'status');
    async function loadSettings() {
      if (settingsLoading || settingsLoaded) return;
      settingsLoading = true;
      const current = getUser();
      const requestVersion = version;
      retry.hidden = true;
      settingsStatus.textContent = 'Loading board settings…';
      try {
        const values = await api(`/boards/${encodeURIComponent(board._id)}/settings`);
        if (getUser()?.id !== current?.id || requestVersion !== version || !item.isConnected) return;
        allowLinks.checked = values.allowInviteLinks;
        settingsLoaded = true;
        allowLinks.disabled = false;
        save.disabled = false;
        settingsStatus.textContent = '';
      } catch {
        if (getUser()?.id !== current?.id || requestVersion !== version || !item.isConnected) return;
        settingsStatus.textContent = 'Board settings could not be loaded.';
        retry.hidden = false;
      } finally {
        settingsLoading = false;
      }
    }
    const retry = button('Retry loading board settings', loadSettings);
    retry.hidden = true;
    settings.addEventListener('toggle', () => { if (settings.open) loadSettings(); });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(form, async (current) => {
        if (!settingsLoaded) throw new Error('Load board settings before saving.');
        const updated = await api(`/boards/${encodeURIComponent(board._id)}`, {
          method: 'PATCH', body: { boardName: name.value.trim(), allowInviteLinks: allowLinks.checked },
        });
        if (getUser() !== current) return;
        onBoardUpdated(updated);
        item.querySelector('h3').textContent = updated.boardName;
        board = updated;
        name.value = updated.boardName;
        if (!updated.allowInviteLinks) {
          rows.replaceChildren();
          linkStatus.textContent = 'Existing invitation links were revoked.';
        }
        status('Board settings saved.');
      });
    });
    settings.append(form, settingsStatus, retry);

    const links = node('div');
    links.className = 'profile-invitations';
    const linkStatus = node('p');
    linkStatus.setAttribute('role', 'status');
    const rows = node('ul');
    const load = button('Manage invitation links', () => run(load, async (current) => {
      const invitations = await api(`/boards/${encodeURIComponent(board._id)}/invitations`);
      if (getUser() !== current || !item.isConnected) return;
      rows.replaceChildren(...invitations.map((invitation) => {
        const row = node('li');
        const expired = Date.parse(invitation.expiresAt) <= Date.now();
        const state = invitation.revoked ? 'Revoked' : expired ? 'Expired' : 'Active';
        const info = node('span', `${state} · expires ${new Date(invitation.expiresAt).toLocaleString()}`);
        row.append(info);
        if (!invitation.revoked && !expired) {
          const revoke = button('Revoke link', () => run(revoke, async (actor) => {
            await api(`/boards/${encodeURIComponent(board._id)}/invitations/${encodeURIComponent(invitation.id)}`, {
              method: 'DELETE',
            });
            if (getUser() !== actor || !item.isConnected) return;
            info.textContent = 'Revoked';
            revoke.remove();
            status('Invitation link revoked.');
          }));
          row.append(revoke);
        }
        return row;
      }));
      linkStatus.textContent = invitations.length ? '' : 'No invitation links.';
    }));
    links.append(load, linkStatus, rows);
    settings.append(links, node('h4', 'Invite a person'), social.inviteSection(board._id));
    item.append(settings);
    return item;
  }

  function renderBoards() {
    if (!getUser()) return;
    const boards = getBoards();
    const existing = new Map([...$('account-boards').children].map((item) => [item.dataset.boardId, item]));
    $('account-boards').replaceChildren(...boards.map((board) => existing.get(board._id) || renderBoard(board)));
    $('account-boards-empty').hidden = boards.length > 0;
    $('btn-account-load-boards').hidden = !getBoardsCursor();
  }

  function show() {
    version += 1;
    const user = getUser();
    if (!user) return;
    $('form-account').reset();
    $('account-user-display-name').textContent = user.name;
    $('account-user-id').value = user.id;
    $('account-name').value = user.name;
    $('account-email').value = user.email;
    status('');
    $('account-boards').replaceChildren();
    renderBoards();
    loadPreferences();
    social.load();
  }

  modal.addEventListener('close', () => {
    version += 1;
    clearPasswords();
    social.clear();
  });

  $('form-account').addEventListener('submit', (event) => {
    event.preventDefault();
    run(event.currentTarget, async (current) => {
      const name = $('account-name').value.trim();
      const email = $('account-email').value.trim().toLowerCase();
      const password = $('account-new-password').value;
      if (password !== $('account-confirm-password').value) {
        throw new Error('New passwords do not match.');
      }
      const changes = {};
      if (name !== current.name) changes.name = name;
      if (email !== current.email) changes.email = email;
      if (password) changes.new_password = password;
      if (!Object.keys(changes).length) throw new Error('Change a field before saving.');
      const requestVersion = version;
      let updated;
      try {
        updated = await api('/users/me', {
          method: 'PATCH',
          body: { ...changes, current_password: $('account-current-password').value },
        });
      } finally {
        clearPasswords();
      }
      if (getUser() !== current) return;
      if (updated.email !== current.email || password) {
        onCredentialsChanged(updated);
        return;
      }
      onUserUpdated(updated);
      if (requestVersion !== version) return;
      $('account-user-display-name').textContent = updated.name;
      $('account-name').value = updated.name;
      $('account-email').value = updated.email;
      status('Account details saved.');
    });
  });

  $('btn-account-load-boards').addEventListener('click', (event) => {
    run(event.currentTarget, () => loadMoreBoards());
  });

  $('btn-retry-preferences').addEventListener('click', loadPreferences);
  $('form-account-preferences').addEventListener('submit', (event) => {
    event.preventDefault();
    run(event.currentTarget, async (current) => {
      if (!preferencesLoaded) throw new Error('Load your preference before saving.');
      const updated = await api('/users/me/preferences', {
        method: 'PATCH', body: { allow_board_adds: $('account-allow-board-adds').checked },
      });
      if (getUser() !== current) return;
      $('account-allow-board-adds').checked = updated.allow_board_adds;
      status('Invitation preference saved.');
    });
  });

  return { show, renderBoards };
}
