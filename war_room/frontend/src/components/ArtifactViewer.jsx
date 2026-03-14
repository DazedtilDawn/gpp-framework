import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import SimulationView from "./SimulationView";

const MARKDOWN_NAMES = new Set(["slate_brief.md", "portfolio_view.md", "late_swap_report.md", "late_swap_inventory.md"]);
const PRIORITY = ["slate_brief.md", "portfolio_view.md", "late_swap_report.md"];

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

export function pickDefaultArtifact(run) {
  const artifactNames = (run?.artifactList || []).map((artifact) => artifact.name);
  for (const name of PRIORITY) {
    if (artifactNames.includes(name)) {
      return name;
    }
  }
  return artifactNames[0] || null;
}

function parseSimulationArtifact(artifact, content) {
  if (!artifact?.name?.endsWith(".json") || !content) {
    return null;
  }
  try {
    const parsed = JSON.parse(content);
    if (!Array.isArray(parsed?.player_cards) || !Array.isArray(parsed?.lineups)) {
      return null;
    }
    return parsed;
  } catch (error) {
    return null;
  }
}

function renderContent(artifact, content) {
  if (!artifact) {
    return <div className="empty-state">No artifact selected.</div>;
  }
  if (!content) {
    return <div className="empty-state">Artifact is empty.</div>;
  }
  if (MARKDOWN_NAMES.has(artifact.name) || artifact.name.endsWith(".md")) {
    return (
      <div className="markdown-body">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
      </div>
    );
  }
  if (artifact.name.endsWith(".json")) {
    try {
      const pretty = JSON.stringify(JSON.parse(content), null, 2);
      return <pre className="artifact-pre">{pretty}</pre>;
    } catch (error) {
      return <pre className="artifact-pre">{content}</pre>;
    }
  }
  return <pre className="artifact-pre">{content}</pre>;
}

export default function ArtifactViewer({
  run,
  artifactName,
  onArtifactChange,
  artifactContent,
  loading,
  error,
}) {
  const bodyRef = useRef(null);
  const [viewMode, setViewMode] = useState("rendered");
  const artifacts = run?.artifactList || [];
  const selectedArtifact = artifacts.find((artifact) => artifact.name === artifactName) || artifacts[0] || null;
  const simulationResearch = parseSimulationArtifact(selectedArtifact, artifactContent);
  const canRenderSimulation = Boolean(simulationResearch);

  useEffect(() => {
    setViewMode("rendered");
  }, [selectedArtifact?.name]);

  if (!run) {
    return <div className="panel panel--center artifact-viewer empty-state">Select a run to inspect its artifacts.</div>;
  }

  const contentNode =
    canRenderSimulation && viewMode === "rendered"
      ? <SimulationView research={simulationResearch} />
      : renderContent(selectedArtifact, artifactContent);

  return (
    <section className="panel panel--center artifact-viewer" onWheelCapture={(event) => forwardWheelToBody(bodyRef.current, event)}>
      <header className="panel-header artifact-viewer__header">
        <div>
          <div className="eyebrow">Artifact Viewer</div>
          <h1>{run.label}</h1>
          <div className="panel-meta">
            <span>{run.id}</span>
            <span>{run.sourceType}</span>
            <span>{run.status}</span>
            {run.draftgroupId ? <span>DG {run.draftgroupId}</span> : null}
          </div>
        </div>
        <div className="artifact-viewer__controls">
          {canRenderSimulation ? (
            <div className="navigator-switcher artifact-viewer__mode-switcher" role="tablist" aria-label="Artifact view mode">
              <button
                type="button"
                className={`navigator-switcher__button ${viewMode === "rendered" ? "navigator-switcher__button--active" : ""}`}
                onClick={() => setViewMode("rendered")}
              >
                Sim View
              </button>
              <button
                type="button"
                className={`navigator-switcher__button ${viewMode === "raw" ? "navigator-switcher__button--active" : ""}`}
                onClick={() => setViewMode("raw")}
              >
                Raw JSON
              </button>
            </div>
          ) : null}
          <label className="artifact-select">
            <span>Artifact</span>
            <select value={artifactName || ""} onChange={(event) => onArtifactChange(event.target.value)}>
              {artifacts.map((artifact) => (
                <option key={artifact.name} value={artifact.name}>
                  {artifact.name}
                </option>
              ))}
            </select>
          </label>
        </div>
      </header>

      <div className="panel-subheader artifact-viewer__meta">
        <span>{run.artifactDir}</span>
        {selectedArtifact ? <span>{selectedArtifact.modifiedAt}</span> : null}
      </div>

      <div className="artifact-viewer__body" ref={bodyRef}>
        {loading ? <div className="loading-block">Loading artifact…</div> : null}
        {error ? <div className="error-block">{error}</div> : null}
        {!loading && !error ? contentNode : null}
      </div>
    </section>
  );
}
