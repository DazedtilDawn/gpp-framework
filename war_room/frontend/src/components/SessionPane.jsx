function MessageBubble({ message }) {
  return (
    <article className={`message-bubble message-bubble--${message.role}`}>
      <div className="message-bubble__meta">
        <span>{message.role}</span>
        <span>{new Date(message.timestamp).toLocaleString()}</span>
      </div>
      <div className="message-bubble__text">{message.text}</div>
    </article>
  );
}

export default function SessionPane({
  session,
  sessionDetail,
  loading,
  error,
  draftMessage,
  onDraftMessage,
  onSendMessage,
  createLabel,
  onCreateLabel,
  createAgent,
  onCreateAgent,
  onCreateSession,
  onForkSession,
  onAttachRun,
  selectedRunId,
  busyAction,
  dockMode,
  onDockMode,
}) {
  const attachedRuns = session?.attachedRunIds || [];
  const messages = sessionDetail?.messages || [];

  return (
    <section className="panel panel--right session-pane">
      <header className="panel-header session-pane__header">
        <div>
          <div className="eyebrow">Agent Dock</div>
          <h2>{session?.label || "No session selected"}</h2>
          <div className="panel-meta">
            {session ? <span>{session.agentId}</span> : null}
            {session ? <span>{session.id}</span> : null}
            {session ? <span>{session.sessionType}</span> : null}
          </div>
        </div>
        <div className="session-pane__focus">
          <div>
            <span className="label">Focused run</span>
            {selectedRunId ? <span className="tag tag--accent">{selectedRunId}</span> : <span className="muted">No run selected</span>}
          </div>
          <div className="panel-size-switcher" role="group" aria-label="Agent dock width">
            {["compact", "default", "wide"].map((mode) => (
              <button
                key={mode}
                type="button"
                className={`panel-size-switcher__button ${dockMode === mode ? "panel-size-switcher__button--active" : ""}`}
                onClick={() => onDockMode(mode)}
              >
                {mode === "compact" ? "Slim" : mode === "default" ? "Std" : "Wide"}
              </button>
            ))}
          </div>
        </div>
      </header>

      <div className="session-toolbar session-pane__toolbar">
        <label>
          <span>Label</span>
          <input value={createLabel} onChange={(event) => onCreateLabel(event.target.value)} placeholder="DFS War Room" />
        </label>
        <label>
          <span>Agent</span>
          <input value={createAgent} onChange={(event) => onCreateAgent(event.target.value)} placeholder="main" />
        </label>
        <div className="session-toolbar__actions">
          <button type="button" onClick={onCreateSession} disabled={busyAction === "create"}>
            New
          </button>
          <button type="button" onClick={onForkSession} disabled={!session || busyAction === "fork"}>
            Fork
          </button>
          <button type="button" onClick={onAttachRun} disabled={!session || !selectedRunId || busyAction === "attach"}>
            Attach Selected Run
          </button>
        </div>
      </div>

      <div className="session-meta-block session-pane__meta-block">
        <div>
          <span className="label">Attached Runs</span>
          <div className="tag-list">
            {attachedRuns.length ? attachedRuns.map((runId) => <span key={runId} className="tag">{runId}</span>) : <span className="muted">None</span>}
          </div>
        </div>
        <div>
          <span className="label">Prompting posture</span>
          <div className="muted">Pinned dock. Transcript scrolls. Composer stays in view.</div>
        </div>
      </div>

      {loading ? <div className="loading-block">Loading session transcript…</div> : null}
      {error ? <div className="error-block">{error}</div> : null}

      <div className="transcript session-pane__transcript">
        {messages.length ? messages.map((message) => <MessageBubble key={message.id} message={message} />) : <div className="empty-state">No visible transcript yet.</div>}
      </div>

      <div className="composer session-pane__composer">
        <textarea
          value={draftMessage}
          onChange={(event) => onDraftMessage(event.target.value)}
          placeholder={session ? "Ask this session about the selected run…" : "Select a session before sending a message."}
          disabled={!session || busyAction === "send"}
        />
        <button type="button" onClick={onSendMessage} disabled={!session || !draftMessage.trim() || busyAction === "send"}>
          Send
        </button>
      </div>
    </section>
  );
}
