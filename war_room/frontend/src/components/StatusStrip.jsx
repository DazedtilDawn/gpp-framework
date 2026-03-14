function HealthDot({ ok }) {
  return <span className={`health-dot ${ok ? "health-dot--ok" : "health-dot--bad"}`} />;
}

export default function StatusStrip({ status, statusError, selectedRunId, selectedSession, selectedLearningId }) {
  return (
    <footer className="status-strip">
      <div className="status-strip__item">
        <HealthDot ok={Boolean(status?.backend?.ok)} />
        <span>Backend</span>
      </div>
      <div className="status-strip__item">
        <HealthDot ok={Boolean(status?.openclaw?.ok)} />
        <span>OpenClaw</span>
      </div>
      <div className="status-strip__item">
        <HealthDot ok={Boolean(status?.learning?.ok)} />
        <span>Learning</span>
      </div>
      <div className="status-strip__item">
        <span>Run</span>
        <strong>{selectedRunId || "none"}</strong>
      </div>
      <div className="status-strip__item">
        <span>Learning</span>
        <strong>{selectedLearningId || "none"}</strong>
      </div>
      <div className="status-strip__item">
        <span>Session</span>
        <strong>{selectedSession?.label || "none"}</strong>
      </div>
      {statusError ? <div className="status-strip__item status-strip__item--error">{statusError}</div> : null}
    </footer>
  );
}
