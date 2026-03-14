function summaryLine(run) {
  const parts = [];
  if (run.summary?.primaryRole) {
    parts.push(run.summary.primaryRole);
  }
  if (typeof run.summary?.avgConfidence === "number") {
    parts.push(`C ${run.summary.avgConfidence.toFixed(1)}`);
  }
  if (typeof run.summary?.avgFragility === "number") {
    parts.push(`F ${run.summary.avgFragility.toFixed(1)}`);
  }
  return parts.join(" · ");
}

export default function RunList({ runs, selectedRunId, onSelect }) {
  if (!runs.length) {
    return <div className="empty-state">No indexed runs yet.</div>;
  }

  return (
    <div className="stack-list">
      {runs.map((run) => (
        <button
          type="button"
          key={run.id}
          className={`list-card ${selectedRunId === run.id ? "selected" : ""}`}
          onClick={() => onSelect(run.id)}
        >
          <div className="list-card__title-row">
            <span className="list-card__title">{run.label}</span>
            <span className={`status-pill status-pill--${run.status}`}>{run.status}</span>
          </div>
          <div className="list-card__meta">{run.id}</div>
          <div className="list-card__meta">{new Date(run.createdAt).toLocaleString()}</div>
          {summaryLine(run) ? <div className="list-card__meta list-card__meta--accent">{summaryLine(run)}</div> : null}
        </button>
      ))}
    </div>
  );
}
