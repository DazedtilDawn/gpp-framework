const BUCKETS = [
  { id: "ready_now", title: "Ready Now" },
  { id: "needs_refresh", title: "Needs Refresh" },
  { id: "recently_changed", title: "Recently Changed" },
  { id: "blocked", title: "Blocked / Watch" },
];

const LANES = [
  { id: "all", label: "All" },
  { id: "engine", label: "Engine" },
  { id: "swap", label: "Swap" },
  { id: "process", label: "Process" },
];

function humanizeReason(reason) {
  return String(reason || "unclassified").replaceAll("_", " ");
}

export default function DecisionInbox({
  items,
  selectedLearningId,
  onSelect,
  activeLane,
  onLane,
  summary,
}) {
  if (!items.length) {
    return <div className="empty-state">No learning inbox items available yet.</div>;
  }

  const filtered = activeLane === "all" ? items : items.filter((item) => item.lane === activeLane);

  return (
    <div className="decision-inbox">
      <div className="decision-inbox__summary">
        <span className="tag">ready {summary?.byBucket?.ready_now || 0}</span>
        <span className="tag">refresh {summary?.byBucket?.needs_refresh || 0}</span>
        <span className="tag">recent {summary?.byBucket?.recently_changed || 0}</span>
        <span className="tag">blocked {summary?.byBucket?.blocked || 0}</span>
      </div>

      <div className="decision-inbox__filters">
        {LANES.map((lane) => (
          <button
            key={lane.id}
            type="button"
            className={`filter-chip ${lane.id === activeLane ? "filter-chip--active" : ""}`}
            onClick={() => onLane(lane.id)}
          >
            {lane.label}
          </button>
        ))}
      </div>

      <div className="stack-list">
        {BUCKETS.map((bucket) => {
          const bucketItems = filtered.filter((item) => item.bucket === bucket.id);
          return (
            <section key={bucket.id} className="decision-inbox__section">
              <div className="decision-inbox__section-header">
                <h3>{bucket.title}</h3>
                <span className="status-pill">{bucketItems.length}</span>
              </div>
              {bucketItems.length ? (
                bucketItems.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`list-card ${item.id === selectedLearningId ? "selected" : ""}`}
                    onClick={() => onSelect(item.id)}
                  >
                    <div className="list-card__title-row">
                      <div className="list-card__title">{item.claim}</div>
                      <span className={`status-pill status-pill--${bucket.id === "ready_now" ? "complete" : bucket.id === "needs_refresh" ? "failed" : "live"}`}>
                        {item.recommendation}
                      </span>
                    </div>
                    <div className="list-card__meta">
                      {item.lane} · {item.category}
                    </div>
                    <div className="list-card__meta list-card__meta--accent">{humanizeReason(item.dispositionReason)}</div>
                    <div className="list-card__meta">
                      status {item.currentStatus} · {item.occurrenceCount}x / {item.distinctSlateDateCount} slate dates
                    </div>
                  </button>
                ))
              ) : (
                <div className="muted">No items in this section.</div>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}
