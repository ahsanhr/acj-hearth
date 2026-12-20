import { api } from './api.js';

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

function personLabel(person) {
  const label = node('div', person.name);
  const id = node('code', person.id);
  label.append(node('br'), id);
  return label;
}

export function createSocialPanel({ getUser, onJoined }) {
  let version = 0;
  const root = document.getElementById('social-panel');
  const error = node('p');
  error.className = 'error';
  error.setAttribute('role', 'alert');
  error.hidden = true;
  const status = node('p');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  root.append(error, status);

  async function run(container, work) {
    const actor = getUser();
    const current = version;
    const controls = [container, ...container.querySelectorAll('button, input, select')]
      .filter((control) => control.matches('button, input, select') && !control.disabled);
    controls.forEach((control) => { control.disabled = true; });
    error.hidden = true;
    try {
      await work(() => getUser() === actor && current === version);
    } catch (failure) {
      if (getUser() === actor && current === version) {
        error.textContent = failure.message || 'Please try again.';
        error.hidden = false;
      }
    } finally {
      controls.forEach((control) => { control.disabled = false; });
    }
  }

  const settings = node('form');
  settings.className = 'profile-form';
  const discovery = node('input');
  discovery.type = 'checkbox';
  discovery.id = 'social-discoverable';
  const requests = node('input');
  requests.type = 'checkbox';
  requests.id = 'social-friend-requests';
  for (const [input, text] of [[discovery, 'Let people find me by display name'], [requests, 'Accept new friend requests']]) {
    const label = node('label', text);
    label.className = 'profile-checkbox';
    label.prepend(input);
    settings.append(label);
  }
  const policyLabel = node('label', 'Who can send me board invitations?');
  const policy = node('select');
  policy.id = 'social-board-policy';
  for (const [value, text] of [['friends', 'Friends only'], ['anyone', 'Anyone'], ['nobody', 'Nobody']]) {
    const option = node('option', text);
    option.value = value;
    policy.append(option);
  }
  policyLabel.append(policy);
  settings.append(policyLabel);
  const help = node('p', 'Invitation requests need your acceptance. Hiding your name still allows lookup using your full user ID.');
  help.className = 'profile-help';
  settings.append(help);
  const save = node('button', 'Save social preferences');
  save.className = 'pill-btn';
  save.type = 'submit';
  settings.append(save);
  let settingsReady = false;
  const settingsStatus = node('p');
  settingsStatus.setAttribute('role', 'status');
  const settingsRetry = button('Retry social preferences', () => loadSettings());
  settingsRetry.hidden = true;
  root.append(settings, settingsStatus, settingsRetry);

  async function loadSettings() {
    settingsReady = false;
    [discovery, requests, policy, save].forEach((control) => { control.disabled = true; });
    settingsRetry.hidden = true;
    settingsStatus.textContent = 'Loading social preferences…';
    const current = version;
    const actor = getUser();
    try {
      const values = await api('/users/me/social-preferences');
      if (current !== version || actor !== getUser()) return;
      discovery.checked = values.discoverable;
      requests.checked = values.allow_friend_requests;
      policy.value = values.board_invites;
      settingsReady = true;
      [discovery, requests, policy, save].forEach((control) => { control.disabled = false; });
      settingsStatus.textContent = '';
    } catch {
      if (current !== version || actor !== getUser()) return;
      settingsStatus.textContent = 'Social preferences could not be loaded.';
      settingsRetry.hidden = false;
    }
  }

  settings.addEventListener('submit', (event) => {
    event.preventDefault();
    run(settings, async (active) => {
      if (!settingsReady) throw new Error('Load your social preferences before saving.');
      await api('/users/me/social-preferences', {
        method: 'PATCH', body: { discoverable: discovery.checked, allow_friend_requests: requests.checked, board_invites: policy.value },
      });
      if (active()) status.textContent = 'Social preferences saved.';
    });
  });

  const groups = [];
  function group(title, id, path, render) {
    const section = node('details');
    section.open = true;
    section.append(node('summary', title));
    const list = node('ul');
    list.id = id;
    const message = node('p');
    message.setAttribute('role', 'status');
    let cursor = null;
    let loaded = false;
    let sequence = 0;
    const more = button('Load more', () => run(more, () => load(true)));
    more.hidden = true;
    const retry = button('Retry', () => run(retry, () => load(loaded)));
    retry.hidden = true;
    async function load(append = false) {
      const actor = getUser();
      const current = version;
      const requestSequence = ++sequence;
      message.textContent = 'Loading…';
      retry.hidden = true;
      try {
        const page = await api(`${path}${append && cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`);
        if (actor !== getUser() || current !== version || requestSequence !== sequence) return;
        if (!append) list.replaceChildren();
        const known = new Set([...list.children].map((row) => row.dataset.id));
        for (const item of page.items) {
          if (known.has(item.id)) continue;
          const row = render(item);
          row.dataset.id = item.id;
          list.append(row);
        }
        cursor = page.nextCursor;
        loaded = true;
        more.hidden = !cursor;
        message.textContent = list.children.length ? '' : 'Nothing here yet.';
      } catch (failure) {
        if (actor !== getUser() || current !== version || requestSequence !== sequence) return;
        message.textContent = failure.message || 'Could not load this section.';
        retry.hidden = false;
      }
    }
    section.append(list, message, more, retry);
    groups.push({ load, clear: () => { sequence += 1; list.replaceChildren(); cursor = null; loaded = false; more.hidden = true; } });
    root.append(section);
  }

  async function refresh() {
    await Promise.all(groups.map((item) => item.load()));
  }

  function friendRow(item, view) {
    const row = node('li');
    row.append(personLabel(item.person));
    if (view === 'friends') {
      row.append(button('Remove friend', (event) => {
        if (!window.confirm(`Remove ${item.person.name} from your friends? Existing boards stay shared.`)) return;
        run(event.currentTarget, async (active) => {
          await api(`/friends/${item.person.id}`, { method: 'DELETE' });
          if (!active()) return;
          status.textContent = 'Friend removed. Existing board memberships stay the same.';
          await refresh();
        });
      }));
    } else {
      const actions = view === 'incoming' ? [['accept', 'Accept friend request'], ['decline', 'Decline friend request']] : [['cancel', 'Cancel friend request']];
      for (const [action, text] of actions) {
        row.append(button(text, () => run(row, async (active) => {
          await api(`/friends/requests/${item.id}/${action}`, { method: 'POST' });
          if (!active()) return;
          status.textContent = action === 'accept' ? 'Friend request accepted.' : 'Friend request closed.';
          await refresh();
        })));
      }
    }
    return row;
  }

  function invitationRow(item, incoming) {
    const row = node('li');
    row.append(node('strong', item.boardName), personLabel(item.person));
    row.append(node('p', `Expires ${new Date(item.expiresAt).toLocaleString()}`));
    const actions = incoming ? [['accept', 'Accept board invitation'], ['decline', 'Decline board invitation']] : [['cancel', 'Cancel board invitation']];
    for (const [action, text] of actions) {
      row.append(button(text, () => run(row, async (active) => {
        const result = await api(`/board-invitations/${item.id}/${action}`, { method: 'POST' });
        if (!active()) return;
        status.textContent = action === 'accept' ? 'Board invitation accepted.' : 'Board invitation closed.';
        await refresh();
        if (action === 'accept' && active()) await onJoined(result.boardID);
      })));
    }
    return row;
  }

  function searchForm(inviteBoard = null) {
    const wrapper = node('section');
    const form = node('form');
    form.className = 'profile-form';
    const label = node('label', inviteBoard ? 'Find someone to invite by exact name or user ID' : 'Find people by exact name or user ID');
    const query = node('input');
    query.type = 'search';
    query.required = true;
    query.minLength = 2;
    query.maxLength = 128;
    label.append(query);
    const search = node('button', 'Search people');
    search.type = 'submit';
    search.className = 'pill-btn';
    form.append(label, search);
    const results = node('ul');
    results.className = 'people-search-results';
    const empty = node('p');
    empty.setAttribute('role', 'status');
    let cursor = null;
    let submitted = '';
    let searchVersion = 0;
    const more = button('More search results', () => run(more, (active) => perform(true, active)));
    more.hidden = true;
    async function perform(append, active) {
      const currentSearch = ++searchVersion;
      const page = await api(`/users/search?q=${encodeURIComponent(submitted)}${append && cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`);
      if (!active() || currentSearch !== searchVersion) return;
      if (!append) results.replaceChildren();
      for (const person of page.items) {
        const row = node('li');
        row.dataset.personId = person.id;
        row.append(personLabel(person));
        if (person.relationship === 'none') {
          const add = button('Add friend', () => run(row, async (stillActive) => {
            await api('/friends/requests', { method: 'POST', body: { user_id: person.id } });
            if (!stillActive()) return;
            add.replaceWith(node('p', 'Friend request sent.'));
            status.textContent = 'Friend request sent.';
            await refresh();
          }));
          row.append(add);
        } else {
          row.append(node('p', { friend: 'Friend', incoming: 'Incoming friend request — see your inbox.', outgoing: 'Friend request sent.' }[person.relationship]));
        }
        if (inviteBoard) {
          row.append(button('Invite to board', (event) => run(row, async (stillActive) => {
            await api(`/boards/${inviteBoard}/direct-invitations`, { method: 'POST', body: { user_id: person.id } });
            if (!stillActive()) return;
            event.target.textContent = 'Invitation sent';
            status.textContent = 'Board invitation sent. They must accept before joining.';
            await refresh();
          })));
        }
        results.append(row);
      }
      cursor = page.nextCursor;
      more.hidden = !cursor;
      empty.textContent = results.children.length ? '' : 'No matching people. Try their full user ID.';
    }
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      submitted = query.value.trim();
      cursor = null;
      more.hidden = true;
      run(form, (active) => perform(false, active));
    });
    wrapper.append(form, empty, results, more);
    return wrapper;
  }

  root.append(node('h3', 'Find friends'), searchForm());
  root.append(button('Refresh friends and invitations', () => run(root, refresh)));
  const explanation = node('p', 'Requests appear here. Refresh or reopen your profile to check for updates.');
  explanation.className = 'profile-help';
  root.append(explanation);
  group('Friends', 'friends-list', '/friends?view=friends', (item) => friendRow(item, 'friends'));
  group('Incoming friend requests', 'friend-requests', '/friends?view=incoming', (item) => friendRow(item, 'incoming'));
  group('Sent friend requests', 'sent-friend-requests', '/friends?view=outgoing', (item) => friendRow(item, 'outgoing'));
  group('Board invitation inbox', 'board-invitations', '/board-invitations?direction=incoming', (item) => invitationRow(item, true));
  group('Sent board invitations', 'sent-board-invitations', '/board-invitations?direction=outgoing', (item) => invitationRow(item, false));

  function clear() {
    version += 1;
    for (const item of groups) item.clear();
    root.querySelectorAll('input[type=search]').forEach((input) => { input.value = ''; });
    root.querySelectorAll('.people-search-results').forEach((list) => list.replaceChildren());
    error.hidden = true;
    status.textContent = '';
  }

  return { load: () => { clear(); loadSettings(); refresh(); }, clear, inviteSection: searchForm };
}
