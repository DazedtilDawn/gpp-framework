import { useRef } from "react";

function DiffRow({ item }) {
  return (
    <tr>
      <td>{item.field}</td>
      <td>{String(item.reviewed ?? "—")}</td>
      <td>{String(item.live ?? "—")}</td>
      <td>{item.matches ? "match" : "drift"}</td>
    </tr>
  );
}

function CheckRow({ item }) {
  return (
    <tr>
      <td>{item.name}</td>
      <td>{String(item.expected ?? "—")}</td>
      <td>{String(item.actual ?? "—")}</td>
      <td>{item.passed ? "pass" : "fail"}</td>
    </tr>
  );
}

function TimelineEvent({ event }) {
  return (
    <div className="timeline-event">
      <div className="timeline-event__header">
        <strong>{event.title}</strong>
        <span>{event.timestamp || "unknown time"}</span>
      </div>
      <div className="timeline-event__summary">{event.summary}</div>
      <div className="timeline-event__type">{event.type}</div>
    </div>
  );
}

function humanizeReason(reason) {
  return String(reason || "unclassified").replaceAll("_", " ");
}

function forwardWheelToBody(body, event) {
  if (!body || Math.abs(event.deltaY) < Math.abs(event.deltaX)) {
    return;
  }
  if (body.scrollHeight <= body.clientHeight) {
    return;
  }
  const target = event.target;
  if (!(target instanceof HTMLElement)) {
    return;
  }
  if (target.closest("select, textarea, input, button")) {
    return;
  }
  const maxScroll = Math.max(body.scrollHeight - body.clientHeight, 0);
  const nextTop = Math.min(Math.max(body.scrollTop + event.deltaY, 0), maxScroll);
  if (nextTop !== body.scrollTop) {
    body.scrollTop = nextTop;
    event.preventDefault();
  }
}

export default function DecisionConsole({
  item,
  timeline,
  loading,
  error,
  previewState,
  previewLoading,
  refreshLoading,
  applyLoading,
  decisionReason,
  onDecisionReason,
  onPreviewAction,
  onRefreshReview,
  onApplyDecision,
  applyFlash,
}) {
  const bodyRef = useRef(null);

  if (loading) {
    return <section className="panel panel--center"><div className="loading-block">Loading inbox item…</div></section>;
  }

  if (!item) {
    return <section className="panel panel--center empty-state">Select a learning inbox item to review it.</section>;
  }

  const legalActions = item.legalActions || [];
  const canApply =
    Boolean(previewState) &&
    previewState.resultCode === "preview_ready" &&
    previewState.validated &&
    !previewState.staleReview &&
    decisionReason.trim().length > 0;

  return (
    <section className="panel panel--center decision-console" onWheelCapture={(event) => forwardWheelToBody(bodyRef.current, event)}>
      <header className="panel-header">
        <div>
          <div className="eyebrow">Decision Console</div>
          <h1>{item.claim}</h1>
          <div className="panel-meta">
            <span>{item.id}</span>
            <span>{item.lane}</span>
            <span>{item.category}</span>
            <span>{item.bucket}</span>
          </div>
        </div>
      </header>

      <div className="panel-subheader">
        <span>{humanizeReason(item.dispositionReason)}</span>
        <span>{item.occurrenceCount} occurrences</span>
        <span>{item.distinctSlateDateCount} slate dates</span>
      </div>

      <div className="decision-console__body" ref={bodyRef}>
        {error ? <div className="error-block">{error}</div> : null}
        {applyFlash ? (
          <div className="success-block">
            Applied {applyFlash.targetStatus} · {applyFlash.statusEventId || "no event id"} · {applyFlash.decisionArtifactPath || "no artifact path"}
          </div>
        ) : null}

        <div className="decision-grid">
          <div className="decision-card">
            <div className="label">Operational State</div>
            <div className="tag-list">
              <span className="tag">{item.bucket}</span>
              <span className="tag">{item.currentStatus}</span>
              <span className="tag">{item.recommendation}</span>
            </div>
            <div className="muted decision-note">Reason: {humanizeReason(item.dispositionReason)}</div>
            {item.staleReason ? <div className="muted decision-note">Stale reason: {humanizeReason(item.staleReason)}</div> : null}
            {item.aging?.lastReviewedAt ? <div className="muted decision-note">Last reviewed: {item.aging.lastReviewedAt}</div> : null}
            {item.aging?.timeInCurrentStatusLabel ? (
              <div className="muted decision-note">Time in current status: {item.aging.timeInCurrentStatusLabel}</div>
            ) : null}
            {item.aging?.timeSinceActionableLabel ? (
              <div className="muted decision-note">Actionable for: {item.aging.timeSinceActionableLabel}</div>
            ) : null}
          </div>

          <div className="decision-card">
            <div className="label">Actions</div>
            <div className="decision-actions">
              {item.bucket === "needs_refresh" ? (
                <button type="button" onClick={onRefreshReview} disabled={refreshLoading || applyLoading}>
                  {refreshLoading ? "Refreshing…" : "Refresh Review"}
                </button>
              ) : null}
              {legalActions.length ? (
                legalActions.map((action) => (
                  <button
                    key={action.targetStatus}
                    type="button"
                    onClick={() => onPreviewAction(action.targetStatus)}
                    disabled={previewLoading || applyLoading || refreshLoading}
                  >
                    {item.bucket === "needs_refresh" ? `Preview ${action.targetStatus}` : action.label}
                  </button>
                ))
              ) : (
                <div className="muted">No backend-approved action is currently available for this item.</div>
              )}
            </div>
            <div className="muted decision-note">Legal actions and disposition come from the backend inbox model.</div>
          </div>
        </div>

        {previewLoading || refreshLoading ? <div className="loading-block">Recomputing live validation…</div> : null}

        {previewState ? (
          <div className="decision-preview">
            <div className={`decision-banner ${previewState.staleReview ? "decision-banner--stale" : "decision-banner--ready"}`}>
              <strong>{previewState.staleReview ? "STALE REVIEW" : previewState.resultCode}</strong>
              <span>{previewState.resultMessage}</span>
            </div>

            <div className="decision-grid">
              <div className="decision-card">
                <div className="label">Validation Diff</div>
                {previewState.validationDiff.length ? (
                  <table className="decision-table">
                    <thead>
                      <tr>
                        <th>Field</th>
                        <th>Reviewed</th>
                        <th>Live</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {previewState.validationDiff.map((diff) => (
                        <DiffRow key={diff.field} item={diff} />
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <div className="muted">No reviewed/live diff fields were supplied.</div>
                )}
              </div>

              <div className="decision-card">
                <div className="label">Validation Checks</div>
                <table className="decision-table">
                  <thead>
                    <tr>
                      <th>Check</th>
                      <th>Expected</th>
                      <th>Actual</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {previewState.validationChecks.map((check) => (
                      <CheckRow key={check.name} item={check} />
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="decision-card">
              <div className="label">Apply Decision</div>
              <textarea
                value={decisionReason}
                onChange={(event) => onDecisionReason(event.target.value)}
                placeholder="State why this transition is being applied."
                disabled={applyLoading}
              />
              <div className="decision-actions">
                <button type="button" onClick={onApplyDecision} disabled={!canApply || applyLoading}>
                  {applyLoading ? "Applying…" : "Confirm Apply"}
                </button>
              </div>
              {!canApply ? (
                <div className="muted decision-note">
                  {previewState.staleReview
                    ? "Refresh review before applying. Stale reviews cannot be submitted."
                    : "Preview must validate cleanly and include a reason before apply is enabled."}
                </div>
              ) : null}
            </div>
          </div>
        ) : null}

        <div className="decision-card decision-card--timeline">
          <div className="label">Timeline</div>
          {timeline?.length ? (
            <div className="timeline-list">
              {timeline.map((event) => (
                <TimelineEvent key={`${event.type}-${event.id}`} event={event} />
              ))}
            </div>
          ) : (
            <div className="muted">No timeline events recorded yet.</div>
          )}
        </div>
      </div>
    </section>
  );
}
