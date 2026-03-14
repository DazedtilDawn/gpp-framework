export default function LearningList({ recommendations, selectedLearningId, onSelect }) {
  if (!recommendations.length) {
    return <div className="empty-state">No learning recommendations available yet.</div>;
  }

  return (
    <div className="stack-list">
      {recommendations.map((learning) => (
        <button
          key={learning.id}
          type="button"
          className={`list-card ${learning.id === selectedLearningId ? "selected" : ""}`}
          onClick={() => onSelect(learning.id)}
        >
          <div className="list-card__title-row">
            <div className="list-card__title">{learning.claim}</div>
            <span className={`status-pill status-pill--${learning.actionable ? "complete" : "missing"}`}>
              {learning.recommendation}
            </span>
          </div>
          <div className="list-card__meta">
            {learning.lane} · {learning.category}
          </div>
          <div className="list-card__meta">
            status {learning.currentStatus} · {learning.occurrenceCount}x / {learning.distinctSlateDateCount} slate dates
          </div>
        </button>
      ))}
    </div>
  );
}
