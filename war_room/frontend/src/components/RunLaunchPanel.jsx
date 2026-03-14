function slateLabel(slate) {
  if (!slate) {
    return "";
  }
  return `${slate.label} · ${slate.gameCount}g · ${slate.startTimeEt}`;
}

function launchBadge(activeLaunch, pendingLaunch, launchLoading) {
  if (launchLoading && pendingLaunch && !activeLaunch) {
    return "requesting";
  }
  return activeLaunch?.status || "";
}

export default function RunLaunchPanel({
  slates,
  selectedSlateId,
  onSelect,
  onRefresh,
  onLaunch,
  pendingLaunch,
  launchLoading,
  slatesLoading,
  error,
  activeLaunch,
  onFocusRun,
  onBrowseRuns,
  launchRunDetail,
  nextActions,
  onOpenArtifact,
}) {
  const selectedSlate = slates.find((slate) => slate.id === selectedSlateId) || slates[0] || null;
  const progress = activeLaunch?.progress || null;
  const terminal = Boolean(activeLaunch && ["completed_entry_safe", "completed_but_quarantined", "failed"].includes(activeLaunch.status));
  const showProcessing = Boolean(
    (launchLoading && pendingLaunch) || (activeLaunch && !terminal),
  );
  const hasLaunchDetails = Boolean(
    progress?.steps?.length
      || progress?.logTail?.length
      || activeLaunch?.bridgePath
      || activeLaunch?.provenancePath,
  );

  return (
    <div className="launch-panel">
      <div className="launch-panel__header">
        <div>
          <div className="eyebrow">Launch</div>
          <h3>Run Slate</h3>
        </div>
        <div className="launch-panel__actions">
          <button type="button" onClick={onRefresh} disabled={slatesLoading || launchLoading}>
            Refresh
          </button>
          <button type="button" onClick={onLaunch} disabled={!selectedSlate || launchLoading}>
            {launchLoading ? "Launching..." : "Launch V3"}
          </button>
        </div>
      </div>

      <label className="launch-panel__select">
        <span>Slate</span>
        <select value={selectedSlateId} onChange={(event) => onSelect(event.target.value)} disabled={!slates.length || launchLoading}>
          {slates.map((slate) => (
            <option key={slate.id} value={slate.id}>
              {slateLabel(slate)}
            </option>
          ))}
        </select>
      </label>

      {selectedSlate ? (
        <div className="launch-panel__summary">
          <div>DraftGroup: <strong>{selectedSlate.draftgroupId}</strong></div>
          <div>Period: <strong>{selectedSlate.periodId || "n/a"}</strong></div>
          <div>Bucket: <strong>{selectedSlate.slateBucket}</strong></div>
          <div>Defaults: <strong>V3 · 200 sims · 3 lineups</strong></div>
        </div>
      ) : (
        <div className="empty-state">No launchable classic slates discovered.</div>
      )}

      {error ? <div className="error-block">{error}</div> : null}

      {launchLoading && pendingLaunch && !activeLaunch ? (
        <div className="launch-panel__status">
          <div className="list-card__title-row">
            <span className="list-card__title">{pendingLaunch.label}</span>
            <span className={`status-pill status-pill--${launchBadge(activeLaunch, pendingLaunch, launchLoading)}`}>requesting</span>
          </div>
          <div className="launch-panel__processing">
            <div className="launch-spinner" aria-hidden="true" />
            <div>
              <strong>Submitting Launch V3</strong>
              <div className="list-card__meta">Provisioning the run and pulling the live slate contract.</div>
            </div>
          </div>
        </div>
      ) : null}

      {activeLaunch ? (
        <div className="launch-panel__status">
          <div className="list-card__title-row">
            <span className="list-card__title">{activeLaunch.label}</span>
            <span className={`status-pill status-pill--${activeLaunch.status}`}>{activeLaunch.status}</span>
          </div>
          <div className="list-card__meta">{activeLaunch.id}</div>
          {progress ? (
            <div className="launch-panel__processing">
              {showProcessing ? <div className="launch-spinner" aria-hidden="true" /> : null}
              <div>
                <strong>{progress.currentLabel}</strong>
                <div className="list-card__meta">{progress.currentMessage}</div>
              </div>
            </div>
          ) : null}
          {progress?.steps?.length && !terminal ? (
            <div className="launch-progress">
              {progress.steps.map((step) => (
                <div key={step.key} className={`launch-progress__step launch-progress__step--${step.state}`}>
                  <div className="launch-progress__marker" aria-hidden="true" />
                  <div>
                    <div className="launch-progress__label">{step.label}</div>
                    {step.detail ? <div className="list-card__meta">{step.detail}</div> : null}
                  </div>
                </div>
              ))}
            </div>
          ) : null}
          {typeof activeLaunch.entrySafe === "boolean" ? (
            <div className={`launch-panel__trust ${activeLaunch.entrySafe ? "launch-panel__trust--safe" : "launch-panel__trust--quarantined"}`}>
              {activeLaunch.entrySafe ? "Entry-safe" : "Quarantined"}
            </div>
          ) : null}
          {activeLaunch.readiness?.signalQuality ? (
            <div className="list-card__meta">
              Signal quality: {activeLaunch.readiness.signalQuality} ({activeLaunch.readiness.runQualityLevel || "n/a"})
            </div>
          ) : null}
          {activeLaunch.readiness?.runQualityBanner ? (
            <div className="list-card__meta">{activeLaunch.readiness.runQualityBanner}</div>
          ) : null}
          {activeLaunch.readiness?.reasonCodes?.length ? (
            <div className="list-card__meta">Reasons: {activeLaunch.readiness.reasonCodes.join(", ")}</div>
          ) : null}
          {activeLaunch.error ? <div className="error-block">{activeLaunch.error}</div> : null}
          {terminal ? (
            <div className="launch-panel__next">
              <div>
                <div className="eyebrow">Next Step</div>
                <strong>
                  {nextActions?.[0]?.label === "Open Brief"
                    ? "Start with the slate brief."
                    : nextActions?.length
                      ? "Open the finished run artifacts."
                      : "Refreshing the finished run artifacts."}
                </strong>
                <div className="list-card__meta">
                  {launchRunDetail?.artifactList?.length
                    ? `${launchRunDetail.artifactList.length} indexed artifacts are ready.`
                    : "The launch is complete. War Room is syncing the artifact set now."}
                </div>
              </div>
              {nextActions?.length ? (
                <div className="launch-panel__next-actions">
                  {nextActions.map((action) => (
                    <button key={action.artifactName} type="button" onClick={() => onOpenArtifact(activeLaunch.id, action.artifactName)}>
                      {action.label}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
          {hasLaunchDetails ? (
            <details className="launch-log" open={!terminal}>
              <summary>{terminal ? "Launch details" : "Launch activity"}</summary>
              {progress?.steps?.length ? (
                <div className="launch-progress launch-log__progress">
                  {progress.steps.map((step) => (
                    <div key={step.key} className={`launch-progress__step launch-progress__step--${step.state}`}>
                      <div className="launch-progress__marker" aria-hidden="true" />
                      <div>
                        <div className="launch-progress__label">{step.label}</div>
                        {step.detail ? <div className="list-card__meta">{step.detail}</div> : null}
                      </div>
                    </div>
                  ))}
                </div>
              ) : null}
              {activeLaunch.bridgePath ? <div className="list-card__meta">Bridge: {activeLaunch.bridgePath}</div> : null}
              {activeLaunch.provenancePath ? <div className="list-card__meta">Provenance: {activeLaunch.provenancePath}</div> : null}
              {progress?.logTail?.length ? (
                <pre className="artifact-pre launch-log__body">{progress.logTail.join("\n")}</pre>
              ) : null}
            </details>
          ) : null}
          <div className="launch-panel__footer">
            <button type="button" onClick={() => onFocusRun(activeLaunch.id)}>
              Open Run
            </button>
            {terminal ? (
              <button type="button" onClick={onBrowseRuns}>
                Browse Runs
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
