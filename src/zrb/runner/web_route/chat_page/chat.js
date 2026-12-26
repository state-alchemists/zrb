let currentSessionId = null;
let eventSource = null;
let pendingApproval = null;
let currentApprovalToolCallId = null;
let currentPage = 1;
let totalPages = 1;
let isInEditMode = false;
let streamingBubble = null;
let thinkingBubble = null;
let lastAnswerBubble = null; // settled streaming bubble, replaced in place once `markdown` arrives
let pendingAttachments = []; // [{path, name}] — uploaded, not yet sent with a message

if (typeof mermaid !== 'undefined') {
    mermaid.initialize({ startOnLoad: false, theme: 'neutral' });
}

// mermaid reads the block's literal text, so this can't reuse escapeHtml() (no <br> for \n)
function escapeHtmlEntities(text) {
    return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

const markedRenderer = (typeof marked !== 'undefined') ? new marked.Renderer() : null;
if (markedRenderer) {
    const defaultCodeRenderer = markedRenderer.code.bind(markedRenderer);
    markedRenderer.code = function(token) {
        if (token && token.lang === 'mermaid') {
            return `<pre class="mermaid">${escapeHtmlEntities(token.text)}</pre>`;
        }
        return defaultCodeRenderer(token);
    };
    marked.setOptions({ renderer: markedRenderer });
}

function renderAssistantMarkdown(rawMarkdown) {
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
        return escapeHtml(rawMarkdown); // vendored renderer missing -- show the source, don't break the chat
    }
    return DOMPurify.sanitize(marked.parse(rawMarkdown));
}

function renderMathAndDiagrams(rootEl) {
    if (typeof renderMathInElement !== 'undefined') {
        renderMathInElement(rootEl, {
            delimiters: [
                {left: '$$', right: '$$', display: true},
                {left: '$', right: '$', display: false}
            ],
            throwOnError: false
        });
    }
    if (typeof mermaid !== 'undefined') {
        const diagrams = rootEl.querySelectorAll('.mermaid');
        if (diagrams.length > 0) {
            mermaid.run({ nodes: diagrams }).catch(err => console.error('Mermaid render failed:', err));
        }
    }
}

// A tool call or return: its short line, and when the server sent one, the
// full form it expands to on click or Enter -- the CLI's Ctrl+O.
function createToolRow(text, detail) {
    const row = document.createElement('div');
    row.className = 'message tool-call';
    const content = document.createElement('div');
    content.className = 'message-content';
    content.textContent = text;
    row.appendChild(content);
    if (detail) {
        row.classList.add('expandable');
        row.tabIndex = 0;
        // No role="button": Pico would style the row as a button.
        row.setAttribute('aria-expanded', 'false');
        row.title = 'Click to expand';
        row.dataset.collapsed = text;
        row.dataset.detail = detail;
    }
    return row;
}

function toggleToolRow(row) {
    const isExpanded = row.getAttribute('aria-expanded') === 'true';
    row.setAttribute('aria-expanded', String(!isExpanded));
    row.title = isExpanded ? 'Click to expand' : 'Click to collapse';
    row.querySelector('.message-content').textContent =
        isExpanded ? row.dataset.collapsed : row.dataset.detail;
}

function finalizeAssistantBubble(contentEl, rawMarkdown) {
    contentEl.innerHTML = renderAssistantMarkdown(rawMarkdown);
    contentEl.classList.add('markdown');
    renderMathAndDiagrams(contentEl);
}

async function loadSessions(page = 1) {
    currentPage = page;
    const response = await fetch(`/api/v1/chat/sessions?page=${page}&limit=10`);
    const data = await response.json();
    const sessionList = document.getElementById('session-list');
    totalPages = data.total_pages || 1;
    
    if (data.sessions.length === 0 && page === 1) {
        sessionList.innerHTML = '<p>No sessions yet. Create one to start chatting!</p>';
    } else {
        sessionList.innerHTML = data.sessions.map(session => `
            <div class="session-item" data-session-id="${session.session_id}" data-session-name="${session.session_name}">
                <span class="session-name">${session.session_name}</span>
                <span class="session-info">
                    ${session.is_processing ? '⏳ ' : ''}
                    ${session.message_count} messages
                </span>
            </div>
        `).join('');
    }
    
    sessionList.querySelectorAll('.session-item').forEach(item => {
        item.addEventListener('click', () => {
            selectSession(item.dataset.sessionId, item.dataset.sessionName);
        });
    });
    
    renderPagination(data.page, totalPages);
}

function renderPagination(page, total) {
    const pagination = document.getElementById('pagination');
    if (!pagination) return;
    
    let html = '';
    if (total > 1) {
        const maxVisible = 5;
        let start = Math.max(1, page - Math.floor(maxVisible / 2));
        let end = Math.min(total, start + maxVisible - 1);
        
        if (end - start < maxVisible - 1) {
            start = Math.max(1, end - maxVisible + 1);
        }
        
        html += `<button class="pagination-btn first-btn" ${page <= 1 ? 'disabled' : ''}>⏮ First</button>`;
        html += `<button class="pagination-btn prev-btn" ${page <= 1 ? 'disabled' : ''}>◀ Prev</button>`;
        
        for (let i = start; i <= end; i++) {
            html += `<button class="pagination-btn page-btn" data-page="${i}" ${i === page ? 'disabled' : ''}>${i}</button>`;
        }
        
        html += `<button class="pagination-btn next-btn" ${page >= total ? 'disabled' : ''}>Next ▶</button>`;
        html += `<button class="pagination-btn last-btn" ${page >= total ? 'disabled' : ''}>Last ⏭</button>`;
    }
    pagination.innerHTML = html;
    
    pagination.querySelectorAll('.pagination-btn:not([disabled])').forEach(btn => {
        btn.addEventListener('click', () => {
            const p = btn.dataset.page;
            if (p) {
                loadSessions(parseInt(p));
            } else {
                if (btn.classList.contains('first-btn') && page > 1) loadSessions(1);
                if (btn.classList.contains('prev-btn') && page > 1) loadSessions(page - 1);
                if (btn.classList.contains('next-btn') && page < total) loadSessions(page + 1);
                if (btn.classList.contains('last-btn') && page < total) loadSessions(total);
            }
        });
    });
}

async function selectSession(sessionId, sessionName) {
    currentSessionId = sessionId;
    document.getElementById('session-selector').classList.add('hidden');
    document.getElementById('chat-container').classList.remove('hidden');
    document.getElementById('current-session-name').textContent = sessionName || sessionId;

    await loadMessages();
    connectSSE();
    pollApproval();
}

function backToSessions() {
    if (eventSource) {
        eventSource.close();
        eventSource = null;
    }
    currentSessionId = null;
    pendingAttachments = [];
    renderPendingAttachments();
    document.getElementById('chat-container').classList.add('hidden');
    document.getElementById('session-selector').classList.remove('hidden');
    loadSessions();
}

async function createNewSession() {
    const nameInput = document.getElementById('new-session-name');
    const sessionName = nameInput.value.trim();
    nameInput.value = '';
    const response = await fetch('/api/v1/chat/sessions', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({session_name: sessionName || undefined})
    });
    const data = await response.json();
    selectSession(data.session_id, data.session_name);
}

async function deleteSession() {
    if (!currentSessionId) return;
    if (!confirm('Delete this session?')) return;
    
    await fetch(`/api/v1/chat/sessions/${currentSessionId}`, {
        method: 'DELETE'
    });
    backToSessions();
}

async function loadMessages() {
    if (!currentSessionId) return;
    
    const response = await fetch(`/api/v1/chat/sessions/${currentSessionId}/messages`);
    const data = await response.json();
    
    const messagesDiv = document.getElementById('messages');
    // A row per stored part, the way the CLI replays a session: what the user
    // typed, the answer, the thinking and each tool call and return. The
    // classes are the ones the live stream gives the same rows.
    const rowClasses = {
        user: 'user',
        assistant: 'assistant',
        thinking: 'assistant thinking',
        tool_call: 'tool-call',
    };
    messagesDiv.replaceChildren();
    for (const msg of data.messages) {
        const rowClass = rowClasses[msg.role] || 'assistant';
        if (rowClass === 'tool-call') {
            messagesDiv.appendChild(createToolRow(msg.content || '', msg.detail));
            continue;
        }
        const isMarkdown = rowClass === 'assistant';
        const content = isMarkdown
            ? renderAssistantMarkdown(msg.content || '')
            : escapeHtml(msg.content || '');
        const contentClass = isMarkdown ? 'message-content markdown' : 'message-content';
        messagesDiv.insertAdjacentHTML(
            'beforeend',
            `<div class="message ${rowClass}"><div class="${contentClass}">${content}</div></div>`
        );
        if (msg.live_context) {
            // Runtime state (time, git, todos...) auto-appended to the turn --
            // not something the user typed, so it renders as separate, faint
            // metadata rather than inside the user's own bubble.
            messagesDiv.insertAdjacentHTML(
                'beforeend',
                `<div class="message live-context"><div class="message-content">${escapeHtml(msg.live_context)}</div></div>`
            );
        }
    }
    renderMathAndDiagrams(messagesDiv);

    messagesDiv.scrollTop = messagesDiv.scrollHeight;
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML.replace(/\n/g, '<br>');
}

function connectSSE() {
    if (eventSource) {
        eventSource.close();
    }
    
    eventSource = new EventSource(`/api/v1/chat/sessions/${currentSessionId}/streaming`);
    
    eventSource.onmessage = async (event) => {
        const data = JSON.parse(event.data);
        console.log('SSE message:', data);
        
        if (data.status === 'connected') {
            console.log('SSE connected');
            return;
        }
        
        if (data.text) {
            const messagesDiv = document.getElementById('messages');
            const kind = data.type || 'text';

            if (kind === 'streaming') {
                // Remove ephemeral progress spinner
                const spinner = document.getElementById('sse-progress');
                if (spinner) spinner.remove();
                // Append to streaming bubble, creating it if needed
                if (!streamingBubble || !messagesDiv.contains(streamingBubble)) {
                    streamingBubble = document.createElement('div');
                    streamingBubble.className = 'message assistant streaming';
                    const content = document.createElement('div');
                    content.className = 'message-content';
                    streamingBubble.appendChild(content);
                    messagesDiv.appendChild(streamingBubble);
                }
                streamingBubble.querySelector('.message-content').appendChild(
                    document.createTextNode(data.text)
                );

            } else if (kind === 'thinking') {
                // Remove ephemeral progress spinner
                const spinner = document.getElementById('sse-progress');
                if (spinner) spinner.remove();
                // Append to thinking bubble, creating it if needed
                if (!thinkingBubble || !messagesDiv.contains(thinkingBubble)) {
                    thinkingBubble = document.createElement('div');
                    thinkingBubble.className = 'message assistant thinking';
                    const content = document.createElement('div');
                    content.className = 'message-content';
                    thinkingBubble.appendChild(content);
                    messagesDiv.appendChild(thinkingBubble);
                }
                thinkingBubble.querySelector('.message-content').appendChild(
                    document.createTextNode(data.text)
                );

            } else if (kind === 'tool_call') {
                // Persistent tool call row (not ephemeral)
                messagesDiv.appendChild(createToolRow(data.text, data.detail));

            } else if (kind === 'usage') {
                if (streamingBubble) {
                    streamingBubble.classList.remove('streaming');
                }
                // also clears it when null, so a stale bubble can't leak into the next turn
                lastAnswerBubble = streamingBubble;
                streamingBubble = null;
                thinkingBubble = null;
                // Usage stats footer row
                const row = document.createElement('div');
                row.className = 'message usage';
                const content = document.createElement('div');
                content.className = 'message-content';
                content.textContent = data.text;
                row.appendChild(content);
                messagesDiv.appendChild(row);

            } else if (kind === 'markdown') {
                const spinner = document.getElementById('sse-progress');
                if (spinner) spinner.remove();
                let targetBubble = (lastAnswerBubble && messagesDiv.contains(lastAnswerBubble))
                    ? lastAnswerBubble
                    : null;
                if (!targetBubble) {
                    // no live bubble to replace (e.g. reconnected mid-turn) -- append a new one
                    targetBubble = document.createElement('div');
                    targetBubble.className = 'message assistant';
                    const content = document.createElement('div');
                    content.className = 'message-content';
                    targetBubble.appendChild(content);
                    messagesDiv.appendChild(targetBubble);
                }
                finalizeAssistantBubble(targetBubble.querySelector('.message-content'), data.text);
                lastAnswerBubble = null;

            } else if (kind === 'todo_progress') {
                const row = document.createElement('div');
                row.className = 'message todo-progress';
                // Parse ~DATA~ line for structured stats
                const dataMatch = data.text.match(/~DATA~(\{.*\})/);
                let stats = {total: 0, completed: 0, in_progress: 0, pending: 0};
                if (dataMatch) {
                    try { stats = JSON.parse(dataMatch[1]); } catch(e) {}
                }
                const pct = stats.total > 0 ? Math.round(stats.completed / stats.total * 100) : 0;
                // Extract change description (first line before blank) and todo items
                const cleanText = data.text.replace(/~DATA~.*/, '').trim();
                const lines = cleanText.split('\n');
                const changeLine = lines.length > 1 && lines[1] === '' ? lines[0] : '';
                // Build HTML: change banner + progress bar + todo items
                let html = '';
                if (changeLine) {
                    html += `<div class="todo-change">${escapeHtml(changeLine)}</div>`;
                }
                if (stats.total > 0) {
                    html += `
                        <div class="todo-progress-bar">
                            <div class="todo-progress-fill" style="width:${pct}%"></div>
                        </div>
                        <div class="todo-progress-stats">
                            <span class="todo-stat done">✅ ${stats.completed}</span>
                            <span class="todo-stat total">${stats.completed}/${stats.total}</span>
                            <span class="todo-stat pct">${pct}%</span>
                            ${stats.in_progress > 0 ? `<span class="todo-stat progress">▶️ ${stats.in_progress}</span>` : ''}
                            ${stats.pending > 0 ? `<span class="todo-stat pending">☐ ${stats.pending}</span>` : ''}
                        </div>
                    `;
                    // Render the todo list items
                    const itemLines = lines.filter(l => l.match(/^\s{2}[✅▶️✗]|^\s{2}\s{2}/));
                    if (itemLines.length > 0) {
                        html += '<div class="todo-items">';
                        for (const item of itemLines) {
                            const trimmed = item.replace(/^\s+/, '');
                            html += `<div class="todo-item">${escapeHtml(trimmed)}</div>`;
                        }
                        html += '</div>';
                    }
                } else {
                    html += '<div class="todo-empty">Todo list is empty</div>';
                }
                row.innerHTML = html;
                messagesDiv.appendChild(row);

            } else {
                // kind === 'text' or unknown: normal assistant message
                const spinner = document.getElementById('sse-progress');
                if (spinner) spinner.remove();
                const lastMsg = messagesDiv.lastElementChild;
                if (lastMsg && lastMsg.classList.contains('assistant') &&
                    !lastMsg.classList.contains('tool-call') &&
                    !lastMsg.classList.contains('usage')) {
                    lastMsg.querySelector('.message-content').appendChild(
                        document.createTextNode(data.text)
                    );
                } else {
                    const msgDiv = document.createElement('div');
                    msgDiv.className = 'message assistant';
                    const msgContent = document.createElement('div');
                    msgContent.className = 'message-content';
                    msgContent.appendChild(document.createTextNode(data.text));
                    msgDiv.appendChild(msgContent);
                    messagesDiv.appendChild(msgDiv);
                }
            }

            messagesDiv.scrollTop = messagesDiv.scrollHeight;
        }
        // Don't call checkApproval() here - polling handles it
    };
    
    eventSource.onerror = (error) => {
        console.log('SSE error, reconnecting...', error);
        setTimeout(connectSSE, 3000);
    };
}

function renderPendingAttachments() {
    const container = document.getElementById('pending-attachments');
    container.classList.toggle('hidden', pendingAttachments.length === 0);
    container.innerHTML = pendingAttachments.map((att, i) => `
        <span class="attachment-chip">📎 ${escapeHtml(att.name)} <button data-index="${i}" title="Remove">✕</button></span>
    `).join('');
    container.querySelectorAll('button[data-index]').forEach(btn => {
        btn.addEventListener('click', () => {
            pendingAttachments.splice(parseInt(btn.dataset.index), 1);
            renderPendingAttachments();
        });
    });
}

async function handleFileSelect(event) {
    const files = Array.from(event.target.files || []);
    event.target.value = ''; // allow re-selecting the same file
    if (!files.length || !currentSessionId) return;

    for (const file of files) {
        const formData = new FormData();
        formData.append('file', file);
        try {
            const response = await fetch(`/api/v1/chat/sessions/${currentSessionId}/attachments`, {
                method: 'POST',
                body: formData
            });
            const data = await response.json();
            if (!response.ok) {
                alert(`Attachment rejected (${file.name}): ${data.error || response.status}`);
                continue;
            }
            pendingAttachments.push({path: data.path, name: data.name});
        } catch (e) {
            console.error('attachment upload error:', e);
            alert(`Failed to upload ${file.name}`);
        }
    }
    renderPendingAttachments();
}

async function sendMessage() {
    const input = document.getElementById('message-input');
    const message = input.value.trim();

    if ((!message && pendingAttachments.length === 0) || !currentSessionId) {
        console.log('sendMessage: empty message or no session');
        return;
    }

    input.value = '';
    const attachments = pendingAttachments.map(a => a.path);
    const attachedNames = pendingAttachments.map(a => a.name);
    pendingAttachments = [];
    renderPendingAttachments();

    // Reset streaming state for new response
    streamingBubble = null;
    thinkingBubble = null;

    const messagesDiv = document.getElementById('messages');
    const attachmentsLine = attachedNames.length
        ? `<div class="message-attachments">${attachedNames.map(n => `📎 ${escapeHtml(n)}`).join(' ')}</div>`
        : '';
    messagesDiv.innerHTML += `<div class="message user"><div class="message-content">${escapeHtml(message)}</div>${attachmentsLine}</div>`;
    messagesDiv.scrollTop = messagesDiv.scrollHeight;

    try {
        const response = await fetch(`/api/v1/chat/sessions/${currentSessionId}/messages`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({message, attachments})
        });
        console.log('sendMessage response:', response.status, await response.json());
    } catch (e) {
        console.error('sendMessage error:', e);
    }
}

async function checkApproval() {
    if (!currentSessionId) return;
    
    const response = await fetch(`/api/v1/chat/sessions/${currentSessionId}/approval`);
    const data = await response.json();
    
    console.log('checkApproval response:', JSON.stringify(data));
    
    if (data.pending_approvals.length > 0 || data.is_waiting_for_edit) {
        pendingApproval = data;
        showApprovalPanel(data);
    } else {
        pendingApproval = null;
        hideApprovalPanel();
    }
}

function showApprovalPanel(data) {
    const panel = document.getElementById('approval-panel');
    const content = document.getElementById('approval-content');
    const editPanel = document.getElementById('edit-panel');
    const editArgsInput = document.getElementById('edit-args');
    
    console.log('showApprovalPanel called:', {
        is_waiting_for_edit: data.is_waiting_for_edit,
        editing_args: data.editing_args,
        pending_count: data.pending_approvals.length
    });
    
    if (data.is_waiting_for_edit) {
        content.innerHTML = '<p>Edit the tool arguments and submit:</p>';
        editPanel.classList.remove('hidden');
        // Only populate textarea on first entry into edit mode to avoid overwriting user edits
        if (!isInEditMode && data.editing_args) {
            const jsonStr = JSON.stringify(data.editing_args, null, 2);
            editArgsInput.value = jsonStr;
            isInEditMode = true;
        }
    } else if (data.pending_approvals.length > 0) {
        const approval = data.pending_approvals[0];
        currentApprovalToolCallId = approval.tool_call_id || null;
        content.innerHTML = `
            <p><strong>Tool:</strong> ${approval.tool_name}</p>
            <p><strong>Args:</strong></p>
            <pre>${JSON.stringify(approval.tool_args, null, 2)}</pre>
        `;
        editPanel.classList.add('hidden');
        editArgsInput.value = '';
    }
    
    panel.classList.remove('hidden');
}

function hideApprovalPanel() {
    document.getElementById('approval-panel').classList.add('hidden');
    document.getElementById('edit-panel').classList.add('hidden');
    document.getElementById('edit-args').value = '';
    pendingApproval = null;
    currentApprovalToolCallId = null;
    isInEditMode = false;
}

async function handleApproval(action) {
    if (!currentSessionId) return;
    
    let message;
    let isApprovalAction = false;
    
    if (action === 'edit') {
        const args = document.getElementById('edit-args').value;
        if (args.trim()) {
            try {
                const parsed = JSON.parse(args);
                message = parsed;
                isApprovalAction = true;
            } catch (e) {
                message = args;
                isApprovalAction = true;
            }
        } else {
            message = "edit";
            isApprovalAction = true;
        }
    } else {
        // y, n, or other approval actions
        message = action;
        isApprovalAction = true;
    }
    
    const payload = {message, isApprovalAction: isApprovalAction};
    if (currentApprovalToolCallId) {
        payload.tool_call_id = currentApprovalToolCallId;
    }
    await fetch(`/api/v1/chat/sessions/${currentSessionId}/messages`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
    });
    
    hideApprovalPanel();
}

function pollApproval() {
    setInterval(async () => {
        if (currentSessionId) {
            await checkApproval();
        }
    }, 2000);
}

document.addEventListener('DOMContentLoaded', () => {
    const messagesDiv = document.getElementById('messages');
    messagesDiv.addEventListener('click', (event) => {
        const row = event.target.closest('.message.tool-call.expandable');
        // A drag that selects text is a copy, not a toggle.
        if (row && !window.getSelection().toString()) toggleToolRow(row);
    });
    messagesDiv.addEventListener('keydown', (event) => {
        const row = event.target.closest('.message.tool-call.expandable');
        if (row && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            toggleToolRow(row);
        }
    });
    document.getElementById('new-session-btn').addEventListener('click', createNewSession);
    document.getElementById('back-to-sessions').addEventListener('click', backToSessions);
    document.getElementById('delete-session-btn').addEventListener('click', deleteSession);
    document.getElementById('send-btn').addEventListener('click', sendMessage);
    document.getElementById('approve-btn').addEventListener('click', () => handleApproval('y'));
    document.getElementById('deny-btn').addEventListener('click', () => handleApproval('n'));
    document.getElementById('edit-btn').addEventListener('click', () => handleApproval('edit'));
    document.getElementById('submit-edit-btn').addEventListener('click', () => handleApproval('edit'));
    document.getElementById('attach-btn').addEventListener('click', () => {
        document.getElementById('attachment-input').click();
    });
    document.getElementById('attachment-input').addEventListener('change', handleFileSelect);

    const input = document.getElementById('message-input');
    input.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendMessage();
        }
    });
    
    loadSessions();
});
