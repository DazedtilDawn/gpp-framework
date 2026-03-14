function humanizeReason(reason) {
  return String(reason || "unclassified").replaceAll("_", " ");
}

function HealthCheck({ check }) {
  return (
    <div className="operations-health-check">
      <strong>{check.name}</strong>
      <span>{check.ok ? "ok" : `${check.issueCount} issue(s)`}</span>
    </div>
  );
}

export default function DecisionOperationsPanel({
  summary,
  loading,
  error,
  sweepLoading,
  onSweep,
  sweepFlash,
}) {
  if (loading) {
    return <div className="loading-block">Loading decision operations…</div>;
  }

  if (error) {
    return <div className="error-block">{error}</div>;
  }

  if (!summary) {
    return <div className="empty-state">Decision operations are not available yet.</div>;
  }

  const queue = summary.queueHealth || {};
  const escalations = summary.escalations || [];
  const followUps = summary.followUps || [];
  const health = summary.health || {};

  return (
    <div className="decision-operations">
      <div className="decision-operations__header">
        <div className="tag-list">
          <span className="tag">ready {queue.byBucket?.ready_now || 0}</span>
          <span className="tag">stale {queue.byBucket?.needs_refresh || 0}</span>
          <span className="tag">escalations {escalations.length}</span>
          <span className={`tag ${health.ok ? "" : "tag--accent"}`}>health {health.status || "unknown"}</span>
        </div>
        <button type="button" onClick={onSweep} disabled={sweepLoading}>
          {sweepLoading ? "Refreshing…" : "Sweep Stale"}
        </button>
      </div>

      {sweepFlash ? (
        <div className="success-block">
          Sweep: {sweepFlash.changedCount} changed · {sweepFlash.unchangedCount} unchanged · {sweepFlash.skippedCount} skipped
        </div>
      ) : null}

      <div className="decision-operations__grid">
        <div className="decision-card">
          <div className="label">Queue Health</div>
          <div className="muted decision-note">Stale rate {(Number(queue.staleRate || 0) * 100).toFixed(0)}%</div>
          <div className="muted decision-note">
            Ready avg age {queue.aging?.readyNow?.averageLabel || "—"} · max {queue.aging?.readyNow?.maxLabel || "—"}
          </div>
          <div className="muted decision-note">
            Stale avg age {queue.aging?.needsRefresh?.averageLabel || "—"} · max {queue.aging?.needsRefresh?.maxLabel || "—"}
          </div>
          <div className="muted decision-note">
            Throughput {queue.throughput?.recentDecisionsApplied || 0} applied / {queue.throughput?.recentRefreshReviews || 0} refreshes
          </div>
        </div>

        <div className="decision-card">
          <div className="label">Escalations</div>
          {escalations.length ? (
            <div className="operations-list">
              {escalations.slice(0, 4).map((item) => (
                <div key={item.id} className="operations-item">
                  <div className="operations-item__title">
                    <strong>{item.title}</strong>
                    <span className={`status-pill status-pill--${item.severity === "high" ? "failed" : item.severity === "medium" ? "live" : "missing"}`}>
                      {item.severity}
                    </span>
                  </div>
                  <div className="muted">{item.summary}</div>
                  <div className="muted operations-item__meta">{humanizeReason(item.reasonCode)}</div>
                </div>
              ))}
            </div>
          ) : (
            <div className="muted">No escalations are currently active.</div>
          )}
        </div>
      </div>

      <div className="decision-operations__grid">
        <div className="decision-card">
          <div className="label">Follow-Ups</div>
          {followUps.length ? (
            <div className="operations-list">
              {followUps.slice(0, 4).map((item) => (
                <div key={item.id} className="operations-item">
                  <div className="operations-item__title">
                    <strong>{item.title}</strong>
                    <span className="status-pill">{item.priority}</span>
                  </div>
                  <div className="muted">{item.summary}</div>
                </div>
              ))}
            </div>
          ) : (
            <div className="muted">No follow-up hooks are active.</div>
          )}
        </div>

        <div className="decision-card">
          <div className="label">Projection Health</div>
          {health.checks?.length ? (
            <div className="operations-list">
              {health.checks.map((check) => (
                <HealthCheck key={check.name} check={check} />
              ))}
            </div>
          ) : (
            <div className="muted">No health checks available.</div>
          )}
          {health.issues?.length ? (
            <div className="muted decision-note">{health.issues[0].summary}</div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
