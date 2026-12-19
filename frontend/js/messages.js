import { api } from './api.js';

const MAX_LENGTH = 5000;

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

function messageInput(form, labelText, value = '') {
  const label = element('label', labelText);
  const input = element('textarea');
  input.name = 'message';
  input.required = true;
  input.rows = 3;
  input.value = value;
  const count = element('small');
  function validate() {
    // Python counts Unicode code points, not JavaScript's UTF-16 code units.
    const length = Array.from(input.value).length;
    count.textContent = `${length} / ${MAX_LENGTH} characters`;
    input.setCustomValidity(!input.value.trim()
      ? 'Enter a message with non-whitespace text.'
      : length > MAX_LENGTH ? 'Messages may contain at most 5,000 characters.' : '');
  }
  input.addEventListener('input', validate);
  validate();
  label.append(input);
  form.append(label, count);
  return input;
}

// Each mounted list owns its conversation state. Detached panels cannot publish
// late responses into another board or a new authenticated session.
export function renderMessages(listId, userId) {
  const panel = element('details', undefined, 'messages-panel');
  panel.dataset.messagesListId = listId;
  panel.append(element('summary', 'Messages'));
  const content = element('div', undefined, 'messages-content');
  const status = element('p', '', 'message-status');
  status.setAttribute('role', 'status');
  const error = element('p', '', 'error');
  error.setAttribute('role', 'alert');
  error.hidden = true;
  const rows = element('ol', undefined, 'message-list');
  rows.setAttribute('aria-label', 'Messages');
  const records = new Map();
  // Drafts belong to this mounted list panel and are keyed by message ID so
  // refresh/load-more renders cannot discard an in-progress edit.
  const editDrafts = new Map();
  let nextCursor = null;
  let loaded = false;
  let busy = false;
  let replyTo = null;

  const composer = element('form', undefined, 'message-editor');
  const replyStatus = element('p', '', 'message-reply');
  replyStatus.hidden = true;
  const cancelReply = button('Cancel reply', () => setReply(null));
  cancelReply.hidden = true;
  composer.append(replyStatus, cancelReply);
  const text = messageInput(composer, 'New message');
  const send = element('button', 'Send message', 'pill-btn');
  send.type = 'submit';
  composer.append(send);

  function replyLabel(id) {
    const target = records.get(id);
    if (!target) return `Reply to message ${id}`;
    return target.deleted ? 'Reply to deleted message' : `Reply to ${target.author}: ${target.message.slice(0, 100)}`;
  }

  function setReply(id) {
    replyTo = id;
    replyStatus.hidden = id === null;
    cancelReply.hidden = id === null;
    replyStatus.textContent = id === null ? '' : replyLabel(id);
    if (id !== null) text.focus();
  }

  async function perform(work) {
    if (busy || !panel.isConnected) return;
    busy = true;
    error.hidden = true;
    content.setAttribute('aria-busy', 'true');
    const controls = [...content.querySelectorAll('button, textarea')].filter((node) => !node.disabled);
    controls.forEach((node) => { node.disabled = true; });
    try {
      await work();
    } catch (failure) {
      if (panel.isConnected) {
        error.textContent = failure.message || 'Unable to load messages. Please try again.';
        error.hidden = false;
        status.textContent = '';
      }
    } finally {
      busy = false;
      content.removeAttribute('aria-busy');
      controls.forEach((node) => { node.disabled = false; });
    }
  }

  function renderRow(message) {
    const row = element('li', undefined, 'message');
    row.dataset.messageId = message.id;
    row.classList.toggle('message-deleted', message.deleted);
    const meta = element('div', undefined, 'message-meta');
    const date = new Date(message.createdAt);
    const time = element('time', Number.isNaN(date.getTime()) ? '' : date.toLocaleString());
    time.dateTime = message.createdAt;
    meta.append(element('strong', message.author), time);
    row.append(meta);
    if (message.replyTo) row.append(element('p', replyLabel(message.replyTo), 'message-reply'));
    row.append(element('p', message.message, 'message-text'));
    const actions = element('div', undefined, 'message-actions');
    // All board members may reply, including to a tombstone.
    actions.append(button('Reply', () => setReply(message.id)));
    if (!message.deleted && message.userID === userId) {
      const editor = element('form', undefined, 'message-editor');
      const draft = editDrafts.get(message.id);
      editor.hidden = !draft?.open;
      const edited = messageInput(editor, 'Edit message text', draft?.value ?? message.message);
      edited.addEventListener('input', () => {
        const current = editDrafts.get(message.id) || { open: true };
        editDrafts.set(message.id, { ...current, value: edited.value, open: true });
      });
      const save = element('button', 'Save message', 'pill-btn');
      save.type = 'submit';
      editor.append(save, button('Cancel edit', () => {
        edited.value = message.message;
        edited.dispatchEvent(new Event('input'));
        editDrafts.delete(message.id);
        editor.hidden = true;
      }));
      editor.addEventListener('submit', (event) => {
        event.preventDefault();
        perform(async () => {
          const updated = await api(`/messages/${encodeURIComponent(message.id)}`, {
            method: 'PATCH', body: { message: edited.value },
          });
          if (!panel.isConnected) return;
          editDrafts.delete(message.id);
          records.set(updated.id, updated);
          paint();
          status.textContent = 'Message saved.';
        });
      });
      actions.append(button('Edit message', () => {
        const open = editor.hidden;
        editor.hidden = !open;
        if (open) {
          editDrafts.set(message.id, { value: edited.value, open: true });
          edited.focus();
        } else {
          edited.value = message.message;
          edited.dispatchEvent(new Event('input'));
          editDrafts.delete(message.id);
        }
      }), button('Delete message', () => {
        if (!window.confirm('Delete this message? Its content will be permanently removed.')) return;
        perform(async () => {
          const deleted = await api(`/messages/${encodeURIComponent(message.id)}`, { method: 'DELETE' });
          if (!panel.isConnected) return;
          editDrafts.delete(message.id);
          records.set(deleted.id, deleted);
          paint();
          status.textContent = 'Message deleted.';
        });
      }));
      row.append(actions, editor);
    } else {
      row.append(actions);
    }
    return row;
  }

  function paint() {
    const sorted = [...records.values()].sort((left, right) => (
      Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id)
    ));
    rows.replaceChildren(...sorted.map(renderRow));
    more.hidden = nextCursor === null;
    if (replyTo !== null) replyStatus.textContent = replyLabel(replyTo);
  }

  async function load(reset) {
    status.textContent = 'Loading messages…';
    const params = new URLSearchParams({ limit: '50' });
    if (!reset && nextCursor !== null) params.set('cursor', nextCursor);
    const page = await api(`/lists/${encodeURIComponent(listId)}/messages/?${params}`);
    if (!panel.isConnected) return;
    if (reset) records.clear();
    page.items.forEach((message) => records.set(message.id, message));
    nextCursor = page.nextCursor;
    loaded = true;
    paint();
    status.textContent = records.size ? '' : 'No messages yet. Start the conversation.';
  }

  const refresh = button('Refresh messages', () => perform(() => load(true)));
  const more = button('Load more messages', () => perform(() => load(false)));
  more.hidden = true;
  content.append(refresh, status, error, rows, more, composer);
  panel.append(content);
  panel.addEventListener('toggle', () => {
    if (panel.open && !loaded) perform(() => load(true));
  });
  composer.addEventListener('submit', (event) => {
    event.preventDefault();
    perform(async () => {
      const message = await api(`/lists/${encodeURIComponent(listId)}/messages/`, {
        method: 'POST', body: { message: text.value, ...(replyTo !== null && { replyTo }) },
      });
      if (!panel.isConnected) return;
      records.set(message.id, message);
      text.value = '';
      text.dispatchEvent(new Event('input'));
      setReply(null);
      paint();
      rows.scrollTop = rows.scrollHeight;
      status.textContent = 'Message sent.';
    });
  });
  return panel;
}
