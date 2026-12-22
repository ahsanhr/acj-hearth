import { api, clearSession, login, logout, refreshSession, register } from './api.js';
import { enableNoteMovement, fitCanvas, placeNote } from './notes.js';
import { renderMessages } from './messages.js';
import { createProfile } from './profile.js';
import { createNotifications } from './notifications.js';
import { createOnboarding } from './onboarding.js';

const initialUrl = new URL(window.location.href);
let pendingInvitation = initialUrl.hash.startsWith('#invite=')
  ? new URLSearchParams(initialUrl.hash.slice(1)).get('invite')
  : initialUrl.searchParams.get('invite');
if (initialUrl.hash.startsWith('#invite=') || initialUrl.searchParams.has('invite')) {
  initialUrl.hash = '';
  initialUrl.searchParams.delete('invite');
  window.history.replaceState(null, '', initialUrl);
}

const $ = (id) => document.getElementById(id);
const modal = $('modal-view');
let user = null;
let boards = [];
let activeBoard = null;
let loadVersion = 0;
let boardsLoadVersion = 0;
let listsCursor = null;
let boardsCursor = null;
const noteObserver = new ResizeObserver(() => fitCanvas($('lists')));
const profile = createProfile({
  getUser: () => user,
  getBoards: () => boards,
  getBoardsCursor: () => boardsCursor,
  loadMoreBoards,
  onBoardJoined: (id) => loadBoards(id),
  onUserUpdated: (updated) => {
    Object.assign(user, updated);
    $('navbar-user-display-name').textContent = user.name;
  },
  onCredentialsChanged: (updated) => {
    showLogin();
    $('login-email').value = updated.email;
    $('auth-status').textContent = 'Account details saved. Sign in again with your updated credentials.';
  },
  onBoardUpdated: (updated) => {
    boards = boards.map((board) => board._id === updated._id ? updated : board);
    renderHome();
    renderBoardSelect();
    if (activeBoard?._id === updated._id) {
      activeBoard = updated;
      $('board-heading').textContent = `${updated.boardName} Hearth`;
      $('btn-invite').hidden = updated.allowInviteLinks === false;
    }
    $('board-select').value = activeBoard?._id || '';
  },
  openBoard: (id) => run($('board-select'), () => navigate(id)),
});

const notifications = createNotifications({ getUser: () => user, onUpdate: () => profile.refreshSocial() });
const onboarding = createOnboarding({
  getUser: () => user,
  openView: () => {
    showSection('view-onboarding');
    if (!modal.open) modal.showModal();
    modal.scrollTop = 0;
  },
  onComplete: () => { $('workspace').hidden = false; modal.close(); },
});

function showError(error) {
  const target = $(modal.open ? 'auth-error' : 'app-error');
  target.textContent = error.message || 'Unable to connect. Please try again.';
  target.hidden = false;
}

function clearErrors() {
  $('auth-error').hidden = true;
  $('app-error').hidden = true;
  $('auth-status').textContent = '';
}

function showSection(id) {
  ['view-welcome', 'view-login', 'view-signup', 'view-onboarding', 'view-account'].forEach((view) => {
    $(view).hidden = view !== id;
  });
  clearErrors();
}

function showLogin(message) {
  notifications.stop();
  clearSession();
  user = null;
  boards = [];
  activeBoard = null;
  loadVersion += 1;
  boardsLoadVersion += 1;
  $('workspace').hidden = true;
  noteObserver.disconnect();
  $('lists').replaceChildren();
  listsCursor = null;
  $('btn-load-lists').hidden = true;
  $('board-cards').replaceChildren();
  $('board-heading').textContent = 'Hearth';
  $('app-status').textContent = '';
  $('invitation-link').value = '';
  if (!modal.open) modal.showModal();
  showSection('view-login');
  if (message) showError(new Error(message));
}

// Disable controls while an operation is pending to prevent duplicate writes.
async function run(container, work) {
  clearErrors();
  const controls = container.matches('button, input, select')
    ? [container]
    : [...container.querySelectorAll('button, input, select, textarea')];
  const enabled = controls.filter((control) => !control.disabled);
  enabled.forEach((control) => { control.disabled = true; });
  try {
    await work();
  } catch (error) {
    showError(error);
  } finally {
    enabled.forEach((control) => { control.disabled = false; });
  }
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, action) {
  const node = element('button', text, 'pill-btn');
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function field(form, labelText, name, value = '', type = 'text') {
  const label = element('label', labelText);
  const input = element(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') input.type = type;
  input.name = name;
  input.value = value || '';
  label.append(input);
  form.append(label);
  return input;
}

function renderTask(task, editable) {
  const row = element('li');
  row.dataset.taskId = task._id;
  const label = element('label', undefined, 'task-label');
  const checkbox = element('input');
  checkbox.type = 'checkbox';
  checkbox.checked = task.completed;
  checkbox.disabled = !editable;
  const title = element('span', task.title);
  title.classList.toggle('completed', task.completed);
  label.append(checkbox, title);
  row.append(label);
  if (task.description) row.append(element('p', task.description));
  if (task.dueDate) row.append(element('p', `Due: ${task.dueDate}`));

  checkbox.addEventListener('change', () => run(checkbox, async () => {
    try {
      const updated = await api(`/tasks/${task._id}`, {
        method: 'PATCH', body: { completed: checkbox.checked },
      });
      task.completed = updated.completed;
      title.classList.toggle('completed', task.completed);
    } catch (error) {
      checkbox.checked = task.completed;
      throw error;
    }
  }));

  if (editable) {
    const editor = element('form', undefined, 'task-editor');
    editor.hidden = true;
    const titleInput = field(editor, 'Title', 'title', task.title);
    titleInput.required = true;
    const description = field(editor, 'Description', 'description', task.description, 'textarea');
    const dueDate = field(editor, 'Due date', 'dueDate', task.dueDate, 'date');
    const save = element('button', 'Save', 'pill-btn');
    save.type = 'submit';
    editor.append(save, button('Cancel', () => { editor.hidden = true; }));
    editor.addEventListener('submit', (event) => {
      event.preventDefault();
      run(editor, async () => {
        const updated = await api(`/tasks/${task._id}`, {
          method: 'PATCH',
          body: {
            title: titleInput.value.trim(),
            description: description.value,
            dueDate: dueDate.value || null,
          },
        });
        row.replaceWith(renderTask(updated, editable));
      });
    });
    row.append(button('Edit', () => { editor.hidden = !editor.hidden; }),
      button('Delete', (event) => {
        if (!window.confirm(`Delete “${task.title}”?`)) return;
        run(event.currentTarget, async () => {
          await api(`/tasks/${task._id}`, { method: 'DELETE' });
          row.remove();
        });
      }), editor);
  }
  return row;
}

function renderList(list, tasks, board, taskCursor = null, taskFailed = false) {
  const note = element('section', undefined, 'sticky-note list-note');
  note.dataset.listId = list._id;
  const editable = [list.ownerID, board.createdBy].includes(user.id);
  if (editable) {
    const handle = button('', () => {});
    handle.className = 'note-handle';
    handle.setAttribute('aria-label', `Move ${list.title}`);
    handle.setAttribute('aria-describedby', 'move-help');
    note.append(handle);
  }
  note.append(element('h2', list.title));
  note.append(element('p', list.ownerID === user.id ? 'Your list' : 'Member’s list'));
  const taskList = element('ul', undefined, 'task-list');
  tasks.forEach((task) => taskList.append(renderTask(task, editable)));
  note.append(taskList);
  const taskStatus = element('p', undefined, 'task-load-status');
  note.append(taskStatus);
  const pageButton = button(taskFailed ? 'Retry loading tasks' : 'Load more tasks', async () => {
    pageButton.disabled = true;
    taskStatus.textContent = taskFailed ? 'Retrying tasks…' : 'Loading more tasks…';
    try {
      const query = taskFailed ? '' : `?cursor=${encodeURIComponent(pageButton.dataset.cursor)}`;
      const page = await api(`/lists/${list._id}/tasks/page${query}`);
      if (!note.isConnected) return;
      const known = new Set([...taskList.children].map((item) => item.dataset.taskId));
      page.items.filter((task) => !known.has(task._id)).forEach((task) => taskList.append(renderTask(task, editable)));
      pageButton.dataset.cursor = page.nextCursor || '';
      pageButton.hidden = !page.nextCursor;
      taskStatus.textContent = '';
    } catch {
      if (note.isConnected) {
        taskStatus.textContent = 'Tasks could not be loaded.';
        pageButton.textContent = 'Retry loading tasks';
        pageButton.disabled = false;
      }
      return;
    }
    pageButton.textContent = 'Load more tasks';
    pageButton.disabled = false;
  });
  pageButton.className = 'pill-btn task-page-button';
  pageButton.dataset.cursor = taskCursor || '';
  pageButton.hidden = !taskFailed && !taskCursor;
  if (taskFailed) taskStatus.textContent = 'Tasks could not be loaded.';
  note.append(pageButton);
  if (editable) {
    const form = element('form', undefined, 'task-editor');
    const title = field(form, 'New task', 'title');
    title.required = true;
    const description = field(form, 'Description', 'description', '', 'textarea');
    const dueDate = field(form, 'Due date', 'dueDate', '', 'date');
    const submit = element('button', 'Add task', 'pill-btn');
    submit.type = 'submit';
    form.append(submit);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      run(form, async () => {
        const task = await api(`/lists/${list._id}/tasks/`, {
          method: 'POST',
          body: {
            title: title.value.trim(), description: description.value,
            dueDate: dueDate.value || null,
          },
        });
        taskList.append(renderTask(task, editable));
        form.reset();
      });
    });
    note.append(form);
  }
  note.append(renderMessages(list._id, user.id));
  return note;
}

async function selectBoard(boardId) {
  boardsLoadVersion += 1;
  const version = ++loadVersion;
  activeBoard = boards.find((board) => board._id === boardId) || null;
  noteObserver.disconnect();
  $('lists').replaceChildren();
  $('invite-result').hidden = true;
  $('invitation-link').value = '';
  $('board-content').hidden = !activeBoard;
  $('home-page').hidden = !!activeBoard;
  $('nav-home').toggleAttribute('aria-current', !activeBoard);
  if (!activeBoard) $('nav-home').setAttribute('aria-current', 'page');
  $('board-select').value = activeBoard?._id || '';
  $('form-list').hidden = true;
  $('btn-invite').hidden = true;
  $('board-heading').textContent = activeBoard ? `${activeBoard.boardName} Hearth` : 'Your Hearth';
  if (!activeBoard) {
    $('app-status').textContent = '';
    return;
  }
  const board = activeBoard;
  $('app-status').textContent = 'Loading lists…';
  try {
    const snapshot = await api(`/boards/${board._id}/snapshot`);
    const { lists, tasks, taskCursors, taskErrors } = snapshot;
    if (version !== loadVersion) return;
    const failed = new Set(taskErrors);
    $('lists').replaceChildren(...lists.map((list) => renderList(
      list, tasks[list._id] || [], board, taskCursors[list._id], failed.has(list._id),
    )));
    const columnBottoms = [24, 24, 24];
    [...$('lists').children].forEach((note, index) => {
      noteObserver.observe(note);
      const list = lists[index];
      const column = index % 3;
      const position = list.position || { x: 24 + column * 360, y: columnBottoms[column] };
      placeNote(note, position);
      columnBottoms[column] = Math.max(columnBottoms[column], position.y + note.offsetHeight + 32);
      const handle = note.querySelector('.note-handle');
      if (handle) enableNoteMovement(note, handle, position, {
        save: (next) => api(`/lists/${list._id}`, { method: 'PATCH', body: { position: next } }),
        onError: (error) => { if (note.isConnected) showError(error); },
        onStatus: (message) => {
          if (note.isConnected) $('app-status').textContent = message;
        },
      });
    });
    fitCanvas($('lists'));
    listsCursor = snapshot.listsCursor;
    $('btn-load-lists').hidden = !listsCursor;
    $('form-list').hidden = snapshot.ownsList;
    $('btn-invite').hidden = board.createdBy !== user.id;
    $('app-status').textContent = lists.length ? '' : 'No lists yet. Create yours below.';
  } finally {
    if (version === loadVersion && $('app-status').textContent === 'Loading lists…') {
      $('app-status').textContent = '';
    }
  }
}

$('btn-load-lists').addEventListener('click', (event) => run(event.currentTarget, async () => {
  if (!activeBoard || !listsCursor) return;
  const board = activeBoard;
  const version = loadVersion;
  const snapshot = await api(`/boards/${board._id}/snapshot?lists_cursor=${encodeURIComponent(listsCursor)}`);
  if (version !== loadVersion || activeBoard?._id !== board._id) return;
  const { lists, tasks, taskCursors, taskErrors } = snapshot;
  const failed = new Set(taskErrors);
  const offset = $('lists').children.length;
  const notes = lists.map((list) => renderList(
    list, tasks[list._id] || [], board, taskCursors[list._id], failed.has(list._id),
  ));
  $('lists').append(...notes);
  const bottoms = [24, 24, 24];
  [...$('lists').children].forEach((note, index) => {
    noteObserver.observe(note);
    const column = index % 3;
    const list = index < offset ? null : lists[index - offset];
    const position = list?.position || { x: 24 + column * 360, y: bottoms[column] };
    placeNote(note, position);
    bottoms[column] = Math.max(bottoms[column], position.y + note.offsetHeight + 32);
    const handle = note.querySelector('.note-handle');
    if (handle && list) enableNoteMovement(note, handle, position, {
      save: (next) => api(`/lists/${list._id}`, { method: 'PATCH', body: { position: next } }),
      onError: (error) => { if (note.isConnected) showError(error); },
      onStatus: (message) => { if (note.isConnected) $('app-status').textContent = message; },
    });
  });
  listsCursor = snapshot.listsCursor;
  $('btn-load-lists').hidden = !listsCursor;
  $('form-list').hidden = snapshot.ownsList;
  fitCanvas($('lists'));
}));

function routeBoardId() {
  const hash = window.location.hash.slice(1);
  return hash.startsWith('board=') ? new URLSearchParams(hash).get('board') : null;
}

async function showRoute() {
  if (!user) return;
  const id = routeBoardId();
  if (id && !boards.some((board) => board._id === id)) {
    const currentUser = user;
    const hash = window.location.hash;
    const version = ++loadVersion;
    boardsLoadVersion += 1;
    let requested = null;
    try {
      requested = await api(`/boards/${encodeURIComponent(id)}`);
    } catch (error) {
      if (![400, 403, 404].includes(error.status)) throw error;
    }
    if (user !== currentUser || version !== loadVersion || hash !== window.location.hash) return;
    if (requested?._id === id) {
      boards.push(requested);
      renderHome();
      renderBoardSelect();
    }
  }
  await selectBoard(id);
  if (id && !activeBoard) {
    window.history.replaceState(null, '', '#home');
    showError(new Error('That board is unavailable or you no longer have access.'));
  }
}

async function navigate(boardId) {
  const hash = boardId ? `#board=${encodeURIComponent(boardId)}` : '#home';
  if (window.location.hash !== hash) window.history.pushState(null, '', hash);
  await showRoute();
}

function renderHome() {
  $('home-empty').hidden = boards.length > 0;
  $('board-cards').replaceChildren(...boards.map((board) => {
    const card = element('a', undefined, 'board-card');
    card.href = `#board=${encodeURIComponent(board._id)}`;
    card.dataset.boardId = board._id;
    card.append(element('h3', board.boardName));
    card.append(element('p', board.createdBy === user.id ? 'Owned by you' : 'Shared with you'));
    card.append(element('span', 'Open board →'));
    return card;
  }));
  $('btn-load-boards').hidden = !boardsCursor;
}

function renderAccountBoards() {
  profile.renderBoards();
}

async function loadBoards(preferredId = routeBoardId()) {
  const currentUser = user;
  const version = ++boardsLoadVersion;
  const page = await api('/boards/page');
  if (user !== currentUser || !user || version !== boardsLoadVersion) return;
  boards = page.items;
  boardsCursor = page.nextCursor;
  if (modal.open && !$('view-account').hidden) renderAccountBoards();
  renderHome();
  renderBoardSelect();
  $('board-select').disabled = boards.length === 0;
  await navigate(preferredId);
}

function renderBoardSelect() {
  const homeOption = element('option', 'Choose a board…');
  homeOption.value = '';
  $('board-select').replaceChildren(homeOption, ...boards.map((board) => {
    const option = element('option', board.boardName);
    option.value = board._id;
    return option;
  }));
}

async function loadMoreBoards() {
  if (!boardsCursor) return;
  const version = boardsLoadVersion;
  const page = await api(`/boards/page?cursor=${encodeURIComponent(boardsCursor)}`);
  if (version !== boardsLoadVersion || !user) return;
  const known = new Set(boards.map((board) => board._id));
  boards.push(...page.items.filter((board) => !known.has(board._id)));
  boardsCursor = page.nextCursor;
  renderHome();
  renderBoardSelect();
  if (modal.open && !$('view-account').hidden) renderAccountBoards();
}
$('btn-load-boards').addEventListener('click', (event) => run(event.currentTarget, loadMoreBoards));

async function enterWorkspace() {
  user = await api('/users/me');
  $('navbar-user-display-name').textContent = user.name;
  $('workspace').hidden = true;
  await loadBoards();
  if (!user) return;
  notifications.start();
  if (await onboarding.check()) { $('workspace').hidden = false; modal.close(); }
}

$('btn-goto-login').addEventListener('click', () => showSection('view-login'));
$('btn-goto-signup').addEventListener('click', () => showSection('view-signup'));
$('btn-login-back-welcome').addEventListener('click', () => showSection('view-welcome'));
$('btn-signup-back-welcome').addEventListener('click', () => showSection('view-welcome'));

$('navbar-user-display-name').addEventListener('click', () => {
  profile.show();
  showSection('view-account');
  modal.showModal();
  modal.scrollTop = 0;
});
$('btn-account-back').addEventListener('click', () => modal.close());
$('btn-notifications').addEventListener('click', () => {
  profile.show();
  showSection('view-account');
  if (!modal.open) modal.showModal();
  document.getElementById('social-panel').scrollIntoView({ block: 'start' });
});

modal.addEventListener('cancel', (event) => {
  if ($('view-account').hidden) event.preventDefault();
});

$('form-login').addEventListener('submit', (event) => {
  event.preventDefault();
  run(event.currentTarget, async () => {
    await login($('login-email').value, $('login-password').value);
    $('form-login').reset();
    await enterWorkspace();
  });
});

$('form-signup').addEventListener('submit', (event) => {
  event.preventDefault();
  run(event.currentTarget, async () => {
    const email = $('signup-email').value;
    const password = $('signup-password').value;
    const name = $('signup-name').value.trim();
    const discoverable = $('signup-discoverable').checked;
    await register(email, password, discoverable);
    // Registration does not accept a name or create a session.
    $('form-signup').reset();
    showSection('view-login');
    $('login-email').value = email;
    try {
      await login(email, password);
      await api('/users/me', {
        method: 'PATCH', body: { name, current_password: password },
      });
      await enterWorkspace();
    } catch (error) {
      showError(new Error(`Account created. ${error.message} Sign in to continue.`));
    }
  });
});

$('btn-logout').addEventListener('click', (event) => run(event.currentTarget, async () => {
  try {
    await logout();
    window.history.replaceState(null, '', '#home');
    showLogin();
  } catch (error) {
    showLogin('Could not confirm logout on the server. Retry signing in and logging out.');
    throw error;
  }
}));
window.addEventListener('sessionexpired', (event) => {
  showLogin(event.detail.message || 'Your session expired. Please sign in again.');
});

window.addEventListener('hashchange', () => run($('board-select'), showRoute));
$('board-select').addEventListener('change', (event) => {
  run(event.currentTarget, () => navigate(event.target.value));
});
$('btn-refresh').addEventListener('click', (event) => run(event.currentTarget, () => loadBoards()));
$('form-board').addEventListener('submit', (event) => {
  event.preventDefault();
  run(event.currentTarget, async () => {
    const board = await api('/boards/', {
      method: 'POST',
      body: { boardName: $('board-name').value.trim(), createdBy: user.id, members: [] },
    });
    $('form-board').reset();
    await loadBoards(board._id);
  });
});
$('form-list').addEventListener('submit', (event) => {
  event.preventDefault();
  const boardId = activeBoard._id;
  run(event.currentTarget, async () => {
    await api(`/boards/${boardId}/lists/`, {
      method: 'POST', body: { ownerID: user.id, title: $('list-title').value.trim() },
    });
    $('form-list').reset();
    if (activeBoard?._id === boardId) await selectBoard(boardId);
  });
});
$('btn-invite').addEventListener('click', (event) => {
  const boardId = activeBoard._id;
  run(event.currentTarget, async () => {
    const invitation = await api(`/boards/${boardId}/invitations`, { method: 'POST' });
    if (activeBoard?._id !== boardId) return;
    const link = new URL(window.location.pathname, window.location.origin);
    link.hash = `invite=${encodeURIComponent(invitation.token)}`;
    $('invitation-link').value = link.href;
    $('invite-result').hidden = false;
  });
});
$('form-invitation').addEventListener('submit', (event) => {
  event.preventDefault();
  run(event.currentTarget, async () => {
    let token = $('invitation-token').value.trim();
    if (token.startsWith('https://') || token.startsWith('http://')) {
      const link = new URL(token);
      token = link.hash.startsWith('#invite=')
        ? new URLSearchParams(link.hash.slice(1)).get('invite')
        : link.searchParams.get('invite');
    }
    if (!token) throw new Error('Enter a valid invitation token or link.');
    const result = await api('/boards/invitations/accept', {
      method: 'POST', body: { token },
    });
    pendingInvitation = null;
    $('form-invitation').reset();
    await loadBoards(result.boardID);
  });
});

async function start() {
  if (pendingInvitation) $('invitation-token').value = pendingInvitation;
  // Do not flash the login dialog while restoring an existing session.
  $('app-status').textContent = 'Restoring session…';
  try {
    await refreshSession();
  } catch (error) {
    showLogin(error.status === 401 ? undefined : error.message);
    if (error.status === 401) showSection('view-welcome');
    return;
  }
  try {
    await enterWorkspace();
  } catch (error) {
    if (!user) showLogin(error.message);
    else showError(error);
  }
}

start();
