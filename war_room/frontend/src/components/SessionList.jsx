export default function SessionList({ sessions, selectedSessionId, onSelect }) {
  if (!sessions.length) {
    return <div className="empty-state">No sessions registered yet.</div>;
  }

  return (
    <div className="stack-list">
      {sessions.map((session) => (
        <button
          type="button"
          key={session.id}
          className={`list-card ${selectedSessionId === session.id ? "selected" : ""}`}
          onClick={() => onSelect(session.id)}
        >
          <div className="list-card__title-row">
            <span className="list-card__title">{session.label}</span>
            <span className={`status-pill status-pill--${session.status}`}>{session.status}</span>
          </div>
          <div className="list-card__meta">{session.agentId}</div>
          <div className="list-card__meta">{new Date(session.updatedAt).toLocaleString()}</div>
          <div className="list-card__meta list-card__meta--accent">
            {session.attachedRunIds.length} attached run{session.attachedRunIds.length === 1 ? "" : "s"}
          </div>
        </button>
      ))}
    </div>
  );
}
