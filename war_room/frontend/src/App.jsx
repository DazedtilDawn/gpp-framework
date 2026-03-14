import { useEffect, useRef, useState } from "react";
import {
  applyDecision,
  attachRun,
  createLaunchRun,
  createSession,
  forkSession,
  getLearningInboxItem,
  getLaunchRun,
  getLearningOperationsSummary,
  getRun,
  getRunArtifact,
  getSession,
  getSystemStatus,
  listLaunchSlates,
  listLearningInbox,
  listRuns,
  listSessions,
  previewDecision,
  refreshLearningOperationsSweep,
  refreshReview,
  sendSessionMessage,
} from "./api";
import ArtifactViewer, { pickDefaultArtifact } from "./components/ArtifactViewer";
import DecisionConsole from "./components/DecisionConsole";
import DecisionInbox from "./components/DecisionInbox";
import DecisionOperationsPanel from "./components/DecisionOperationsPanel";
import RunLaunchPanel from "./components/RunLaunchPanel";
import RunList from "./components/RunList";
import SessionList from "./components/SessionList";
import SessionPane from "./components/SessionPane";
import StatusStrip from "./components/StatusStrip";

function getMessage(error, fallback) {
  return error instanceof Error ? error.message : fallback;
}

const SIDEBAR_WIDTHS = {
  compact: "292px",
  default: "340px",
  wide: "430px",
};

const SESSION_WIDTHS = {
  compact: "360px",
  default: "430px",
  wide: "560px",
};

function readRailMode(storageKey) {
  if (typeof window === "undefined") {
    return "default";
  }
  const stored = window.localStorage.getItem(storageKey);
  return stored && ["compact", "default", "wide"].includes(stored) ? stored : "default";
}

const META_ARTIFACT_NAMES = new Set(["run.json", "launch_status.json", "launch_provenance.json", "run.log", "stdout.log", "timeline.jsonl"]);

function chooseArtifactForRun(run, currentArtifactName, previousRunId) {
  if (!run) {
    return "";
  }
  const artifactNames = (run.artifactList || []).map((artifact) => artifact.name);
  const defaultArtifact = pickDefaultArtifact(run) || artifactNames[0] || "";
  const runChanged = Boolean(previousRunId && previousRunId !== run.id);

  if (!currentArtifactName || runChanged) {
    return defaultArtifact;
  }
  if (!artifactNames.includes(currentArtifactName)) {
    return defaultArtifact;
  }
  if (META_ARTIFACT_NAMES.has(currentArtifactName) && defaultArtifact && currentArtifactName !== defaultArtifact) {
    return defaultArtifact;
  }
  return currentArtifactName;
}

function buildLaunchNextActions(run) {
  if (!run?.artifactList?.length) {
    return [];
  }
  const names = new Set(run.artifactList.map((artifact) => artifact.name));
  const actions = [];
  if (names.has("slate_brief.md")) {
    actions.push({ artifactName: "slate_brief.md", label: "Open Brief", note: "Start with the slate thesis and top shell." });
  }
  if (names.has("portfolio_view.md")) {
    actions.push({ artifactName: "portfolio_view.md", label: "Open Portfolio", note: "Check exposures, overlap, and diversity." });
  }
  if (names.has("run_compare.md")) {
    actions.push({ artifactName: "run_compare.md", label: "Open Compare", note: "See what changed vs the previous matching run." });
  }
  if (names.has("latest_research.json")) {
    actions.push({ artifactName: "latest_research.json", label: "Open Sims", note: "Inspect player and lineup simulation output." });
  }
  if (names.has("launch_provenance.json")) {
    actions.push({ artifactName: "launch_provenance.json", label: "Open Provenance", note: "Review bridge inputs and data sources." });
  }
  return actions;
}

export default function App() {
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState("");
  const [navigatorView, setNavigatorView] = useState("runs");
  const [workspaceView, setWorkspaceView] = useState("run");
  const [sidebarMode, setSidebarMode] = useState(() => readRailMode("war-room-sidebar-mode"));
  const [sessionMode, setSessionMode] = useState(() => readRailMode("war-room-session-mode"));
  const [launchSlates, setLaunchSlates] = useState([]);
  const [selectedLaunchSlateId, setSelectedLaunchSlateId] = useState("");
  const [launchSlatesError, setLaunchSlatesError] = useState("");
  const [slatesLoading, setSlatesLoading] = useState(false);
  const [activeLaunch, setActiveLaunch] = useState(null);
  const [pendingLaunch, setPendingLaunch] = useState(null);
  const [launchLoading, setLaunchLoading] = useState(false);
  const [runs, setRuns] = useState([]);
  const [runsError, setRunsError] = useState("");
  const [inboxItems, setInboxItems] = useState([]);
  const [inboxSummary, setInboxSummary] = useState(null);
  const [inboxError, setInboxError] = useState("");
  const [operationsSummary, setOperationsSummary] = useState(null);
  const [operationsError, setOperationsError] = useState("");
  const [operationsLoading, setOperationsLoading] = useState(false);
  const [operationsSweepLoading, setOperationsSweepLoading] = useState(false);
  const [operationsFlash, setOperationsFlash] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sessionsError, setSessionsError] = useState("");

  const [selectedRunId, setSelectedRunId] = useState("");
  const [runDetail, setRunDetail] = useState(null);
  const [runDetailError, setRunDetailError] = useState("");
  const [selectedArtifactName, setSelectedArtifactName] = useState("");
  const [artifactContent, setArtifactContent] = useState("");
  const [artifactLoading, setArtifactLoading] = useState(false);
  const [artifactError, setArtifactError] = useState("");

  const [selectedLearningId, setSelectedLearningId] = useState("");
  const [activeLane, setActiveLane] = useState("all");
  const [inboxDetail, setInboxDetail] = useState(null);
  const [learningDetailError, setLearningDetailError] = useState("");
  const [learningLoading, setLearningLoading] = useState(false);
  const [previewState, setPreviewState] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [refreshLoading, setRefreshLoading] = useState(false);
  const [decisionReason, setDecisionReason] = useState("");
  const [applyFlash, setApplyFlash] = useState(null);

  const [selectedSessionId, setSelectedSessionId] = useState("");
  const [sessionDetail, setSessionDetail] = useState(null);
  const [sessionDetailError, setSessionDetailError] = useState("");
  const [sessionLoading, setSessionLoading] = useState(false);
  const [draftMessage, setDraftMessage] = useState("");

  const [createLabel, setCreateLabel] = useState("DFS War Room");
  const [createAgent, setCreateAgent] = useState("main");
  const [busyAction, setBusyAction] = useState("");
  const lastRunIdRef = useRef("");

  useEffect(() => {
    window.localStorage.setItem("war-room-sidebar-mode", sidebarMode);
  }, [sidebarMode]);

  useEffect(() => {
    window.localStorage.setItem("war-room-session-mode", sessionMode);
  }, [sessionMode]);

  async function loadStatus() {
    try {
      const data = await getSystemStatus();
      setStatus(data);
      setStatusError("");
    } catch (error) {
      setStatusError(getMessage(error, "Failed to load backend status"));
    }
  }

  async function loadRuns(preferredRunId) {
    try {
      const data = await listRuns();
      const nextRuns = data.runs || [];
      setRuns(nextRuns);
      setRunsError("");
      setSelectedRunId((current) => {
        const candidates = [preferredRunId, current, nextRuns[0]?.id].filter(Boolean);
        return candidates.find((candidate) => nextRuns.some((run) => run.id === candidate)) || "";
      });
    } catch (error) {
      setRunsError(getMessage(error, "Failed to load runs"));
    }
  }

  async function loadRunDetail(runId) {
    if (!runId) {
      setRunDetail(null);
      return;
    }
    try {
      const data = await getRun(runId);
      setRunDetail(data.run);
      setRunDetailError("");
    } catch (error) {
      setRunDetailError(getMessage(error, "Failed to load run detail"));
    }
  }

  async function loadLaunchSlates(preferredSlateId) {
    setSlatesLoading(true);
    try {
      const data = await listLaunchSlates();
      const nextSlates = data.slates || [];
      setLaunchSlates(nextSlates);
      setLaunchSlatesError("");
      setSelectedLaunchSlateId((current) => {
        const candidates = [preferredSlateId, current, nextSlates[0]?.id].filter(Boolean);
        return candidates.find((candidate) => nextSlates.some((slate) => slate.id === candidate)) || "";
      });
    } catch (error) {
      setLaunchSlatesError(getMessage(error, "Failed to discover launchable slates"));
    } finally {
      setSlatesLoading(false);
    }
  }

  async function loadInbox(preferredLearningId) {
    try {
      const data = await listLearningInbox();
      const nextItems = data.items || [];
      setInboxItems(nextItems);
      setInboxSummary(data.summary || null);
      setInboxError("");
      setSelectedLearningId((current) => {
        const filtered = activeLane === "all" ? nextItems : nextItems.filter((item) => item.lane === activeLane);
        const candidates = [preferredLearningId, current, filtered[0]?.id, nextItems[0]?.id].filter(Boolean);
        return candidates.find((candidate) => nextItems.some((item) => item.id === candidate)) || "";
      });
    } catch (error) {
      setInboxError(getMessage(error, "Failed to load learning inbox"));
    }
  }

  async function loadOperations() {
    setOperationsLoading(true);
    try {
      const data = await getLearningOperationsSummary();
      setOperationsSummary(data);
      setOperationsError("");
    } catch (error) {
      setOperationsError(getMessage(error, "Failed to load decision operations"));
    } finally {
      setOperationsLoading(false);
    }
  }

  async function loadSessions(preferredSessionId) {
    try {
      const data = await listSessions();
      const nextSessions = data.sessions || [];
      setSessions(nextSessions);
      setSessionsError("");
      setSelectedSessionId((current) => {
        const candidates = [preferredSessionId, current, nextSessions[0]?.id].filter(Boolean);
        return candidates.find((candidate) => nextSessions.some((session) => session.id === candidate)) || "";
      });
    } catch (error) {
      setSessionsError(getMessage(error, "Failed to load sessions"));
    }
  }

  useEffect(() => {
    loadStatus();
    loadLaunchSlates();
    loadRuns();
    loadInbox();
    loadOperations();
    loadSessions();
  }, []);

  useEffect(() => {
    if (!activeLaunch) {
      return undefined;
    }
    const terminal = ["completed_entry_safe", "completed_but_quarantined", "failed"];
    if (terminal.includes(activeLaunch.status)) {
      return undefined;
    }
    const timer = window.setTimeout(async () => {
      try {
        const data = await getLaunchRun(activeLaunch.id);
        setActiveLaunch(data.launch);
        if (selectedRunId === data.launch.id) {
          await loadRunDetail(data.launch.id);
        }
        if (terminal.includes(data.launch.status)) {
          await Promise.all([loadRuns(data.launch.id), loadStatus(), loadLaunchSlates(selectedLaunchSlateId), loadRunDetail(data.launch.id)]);
          setSelectedRunId(data.launch.id);
        }
      } catch (error) {
        setLaunchSlatesError(getMessage(error, "Failed to refresh launch status"));
      }
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [activeLaunch, selectedLaunchSlateId, selectedRunId]);

  useEffect(() => {
    const filtered = activeLane === "all" ? inboxItems : inboxItems.filter((item) => item.lane === activeLane);
    if (!filtered.length) {
      return;
    }
    if (!filtered.some((item) => item.id === selectedLearningId)) {
      setSelectedLearningId(filtered[0].id);
    }
  }, [activeLane, inboxItems, selectedLearningId]);

  useEffect(() => {
    if (!selectedRunId) {
      setRunDetail(null);
      return;
    }
    let cancelled = false;
    getRun(selectedRunId)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setRunDetail(data.run);
        setRunDetailError("");
      })
      .catch((error) => {
        if (cancelled) {
          return;
        }
        setRunDetailError(getMessage(error, "Failed to load run detail"));
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRunId]);

  useEffect(() => {
    if (!activeLaunch?.id || selectedRunId !== activeLaunch.id) {
      return;
    }
    let cancelled = false;
    getRun(activeLaunch.id)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setRunDetail(data.run);
        setRunDetailError("");
      })
      .catch((error) => {
        if (cancelled) {
          return;
        }
        setRunDetailError(getMessage(error, "Failed to refresh launched run"));
      });
    return () => {
      cancelled = true;
    };
  }, [activeLaunch?.id, activeLaunch?.status, activeLaunch?.updatedAt, selectedRunId]);

  useEffect(() => {
    if (!runDetail) {
      setSelectedArtifactName("");
      setArtifactContent("");
      return;
    }
    const previousRunId = lastRunIdRef.current;
    setSelectedArtifactName((current) => chooseArtifactForRun(runDetail, current, previousRunId));
    lastRunIdRef.current = runDetail.id;
  }, [runDetail]);

  useEffect(() => {
    if (!selectedRunId || !selectedArtifactName) {
      setArtifactContent("");
      return;
    }
    let cancelled = false;
    setArtifactLoading(true);
    setArtifactError("");
    getRunArtifact(selectedRunId, selectedArtifactName)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setArtifactContent(data.artifact.content || "");
      })
      .catch((error) => {
        if (cancelled) {
          return;
        }
        setArtifactError(getMessage(error, "Failed to load artifact"));
      })
      .finally(() => {
        if (!cancelled) {
          setArtifactLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedRunId, selectedArtifactName]);

  useEffect(() => {
    setPreviewState(null);
    setDecisionReason("");
    setApplyFlash(null);
    if (!selectedLearningId) {
      setInboxDetail(null);
      return;
    }
    let cancelled = false;
    setLearningLoading(true);
    getLearningInboxItem(selectedLearningId)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setInboxDetail(data);
        setLearningDetailError("");
      })
      .catch((error) => {
        if (cancelled) {
          return;
        }
        setLearningDetailError(getMessage(error, "Failed to load inbox detail"));
      })
      .finally(() => {
        if (!cancelled) {
          setLearningLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedLearningId]);

  useEffect(() => {
    if (!selectedSessionId) {
      setSessionDetail(null);
      return;
    }
    let cancelled = false;
    setSessionLoading(true);
    getSession(selectedSessionId)
      .then((data) => {
        if (cancelled) {
          return;
        }
        setSessionDetail(data);
        setSessionDetailError("");
      })
      .catch((error) => {
        if (cancelled) {
          return;
        }
        setSessionDetailError(getMessage(error, "Failed to load session"));
      })
      .finally(() => {
        if (!cancelled) {
          setSessionLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedSessionId]);

  const selectedSession = sessions.find((session) => session.id === selectedSessionId) || sessionDetail?.session || null;
  const selectedItem = inboxItems.find((item) => item.id === selectedLearningId) || inboxDetail?.item || null;
  const learningReadyCount = inboxSummary?.byBucket?.ready_now || 0;
  const learningStaleCount = inboxSummary?.byBucket?.needs_refresh || 0;
  const visibleRunsCount = runs.length;
  const visibleSessionsCount = sessions.length;
  const shellStyle = {
    "--sidebar-width": SIDEBAR_WIDTHS[sidebarMode],
    "--session-width": SESSION_WIDTHS[sessionMode],
  };
  const launchRunDetail = activeLaunch?.id && runDetail?.id === activeLaunch.id ? runDetail : null;
  const launchNextActions = buildLaunchNextActions(launchRunDetail);

  async function handleCreateSession() {
    setBusyAction("create");
    try {
      const data = await createSession({
        agent: createAgent.trim() || "main",
        label: createLabel.trim() || "DFS War Room",
        sessionType: "war-room",
      });
      await loadSessions(data.session.id);
      setNavigatorView("sessions");
      setSelectedSessionId(data.session.id);
    } catch (error) {
      setSessionDetailError(getMessage(error, "Failed to create session"));
    } finally {
      setBusyAction("");
    }
  }

  async function handleForkSession() {
    if (!selectedSessionId) {
      return;
    }
    setBusyAction("fork");
    try {
      const data = await forkSession(selectedSessionId, {
        label: `${selectedSession?.label || "Session"} (Fork)`,
      });
      await loadSessions(data.session.id);
      setNavigatorView("sessions");
      setSelectedSessionId(data.session.id);
    } catch (error) {
      setSessionDetailError(getMessage(error, "Failed to fork session"));
    } finally {
      setBusyAction("");
    }
  }

  async function handleAttachRun() {
    if (!selectedSessionId || !selectedRunId) {
      return;
    }
    setBusyAction("attach");
    try {
      await attachRun(selectedSessionId, selectedRunId);
      await Promise.all([loadSessions(selectedSessionId), getSession(selectedSessionId).then((data) => setSessionDetail(data))]);
      setSessionDetailError("");
    } catch (error) {
      setSessionDetailError(getMessage(error, "Failed to attach run"));
    } finally {
      setBusyAction("");
    }
  }

  async function handleSendMessage() {
    if (!selectedSessionId || !draftMessage.trim()) {
      return;
    }
    setBusyAction("send");
    try {
      await sendSessionMessage(selectedSessionId, { message: draftMessage.trim() });
      setDraftMessage("");
      await Promise.all([loadSessions(selectedSessionId), getSession(selectedSessionId).then((data) => setSessionDetail(data))]);
      setSessionDetailError("");
    } catch (error) {
      setSessionDetailError(getMessage(error, "Failed to send message"));
    } finally {
      setBusyAction("");
    }
  }

  async function handlePreviewAction(targetStatus) {
    if (!selectedItem) {
      return;
    }
    setPreviewLoading(true);
    setApplyFlash(null);
    try {
      const decisionContract = {
        ...(selectedItem.reviewContext || {}),
        learningId: selectedItem.id,
        targetStatus,
      };
      const data = await previewDecision({ decisionContract });
      setPreviewState(data);
      await Promise.all([
        loadInbox(selectedLearningId),
        loadOperations(),
        getLearningInboxItem(selectedLearningId).then((next) => setInboxDetail(next)),
      ]);
      setLearningDetailError("");
    } catch (error) {
      setLearningDetailError(getMessage(error, "Failed to preview decision"));
    } finally {
      setPreviewLoading(false);
    }
  }

  async function handleRefreshReview() {
    if (!selectedItem) {
      return;
    }
    setRefreshLoading(true);
    setApplyFlash(null);
    try {
      const data = await refreshReview({ learningId: selectedItem.id });
      setPreviewState(data.preview || null);
      setInboxDetail({ item: data.item, timeline: data.timeline });
      await Promise.all([loadInbox(selectedLearningId), loadOperations()]);
      setLearningDetailError("");
    } catch (error) {
      setLearningDetailError(getMessage(error, "Failed to refresh review"));
    } finally {
      setRefreshLoading(false);
    }
  }

  async function handleOperationsSweep() {
    setOperationsSweepLoading(true);
    setOperationsFlash(null);
    try {
      const data = await refreshLearningOperationsSweep();
      setOperationsFlash({
        changedCount: data.changedCount || 0,
        unchangedCount: data.unchangedCount || 0,
        skippedCount: data.skippedCount || 0,
      });
      await Promise.all([
        loadOperations(),
        loadInbox(selectedLearningId),
        loadStatus(),
        selectedLearningId ? getLearningInboxItem(selectedLearningId).then((next) => setInboxDetail(next)) : Promise.resolve(),
      ]);
      setLearningDetailError("");
    } catch (error) {
      setOperationsError(getMessage(error, "Failed to run stale refresh sweep"));
    } finally {
      setOperationsSweepLoading(false);
    }
  }

  async function handleApplyDecision() {
    if (!previewState?.decisionContract || !decisionReason.trim()) {
      return;
    }
    setBusyAction("apply-decision");
    try {
      const data = await applyDecision({
        decisionContract: previewState.decisionContract,
        reason: decisionReason.trim(),
        operator: "War Room",
      });
      setApplyFlash({
        targetStatus: data.decisionContract.targetStatus,
        statusEventId: data.statusEventId,
        decisionArtifactPath: data.decisionArtifactPath,
      });
      setPreviewState(data);
      setDecisionReason("");
      setInboxDetail({ item: data.recommendation, timeline: data.timeline });
      await Promise.all([loadInbox(selectedLearningId), loadStatus(), loadOperations()]);
      setLearningDetailError("");
    } catch (error) {
      setLearningDetailError(getMessage(error, "Failed to apply decision"));
    } finally {
      setBusyAction("");
    }
  }

  async function handleLaunchRun() {
    const slate = launchSlates.find((item) => item.id === selectedLaunchSlateId) || launchSlates[0];
    if (!slate) {
      return;
    }
    setLaunchLoading(true);
    setPendingLaunch({
      label: slate.label,
      draftgroupId: slate.draftgroupId,
      periodId: slate.periodId,
      slateBucket: slate.slateBucket,
    });
    setLaunchSlatesError("");
    try {
      const data = await createLaunchRun({
        draftgroupId: slate.draftgroupId,
        periodId: slate.periodId,
        slateBucket: slate.slateBucket,
        label: slate.label,
      });
      setActiveLaunch(data.launch);
      setSelectedArtifactName("");
      await loadRuns(data.launch.id);
      setNavigatorView("runs");
      setWorkspaceView("run");
      setSelectedRunId(data.launch.id);
      if (["completed_entry_safe", "completed_but_quarantined", "failed"].includes(data.launch.status)) {
        await Promise.all([loadRuns(data.launch.id), loadStatus(), loadLaunchSlates(selectedLaunchSlateId), loadRunDetail(data.launch.id)]);
        setNavigatorView("runs");
        setWorkspaceView("run");
        setSelectedRunId(data.launch.id);
      }
    } catch (error) {
      setLaunchSlatesError(getMessage(error, "Failed to launch slate"));
    } finally {
      setPendingLaunch(null);
      setLaunchLoading(false);
    }
  }

  function handleSelectRun(runId) {
    setNavigatorView("runs");
    setWorkspaceView("run");
    setSelectedRunId(runId);
  }

  function handleOpenRunArtifact(runId, artifactName) {
    setNavigatorView("runs");
    setWorkspaceView("run");
    setSelectedRunId(runId);
    setSelectedArtifactName(artifactName);
  }

  function handleSelectLearning(learningId) {
    setNavigatorView("learning");
    setWorkspaceView("learning");
    setSelectedLearningId(learningId);
  }

  function handleSelectSession(sessionId) {
    setNavigatorView("sessions");
    setSelectedSessionId(sessionId);
  }

  return (
    <div className="app-shell" style={shellStyle}>
      <header className="panel app-header">
        <div className="app-header__intro">
          <div className="eyebrow">DFS War Room</div>
          <h1>Operate the slate. Keep the chat live.</h1>
          <p>
            Launch, inspect, decide, and brief from one control surface instead of chasing artifacts down a page.
          </p>
        </div>

        <div className="app-header__controls">
          <div className="workspace-switcher">
            <button
              type="button"
              className={`workspace-switcher__button ${workspaceView === "run" ? "workspace-switcher__button--active" : ""}`}
              onClick={() => setWorkspaceView("run")}
            >
              <span className="workspace-switcher__label">Run Room</span>
              <span className="workspace-switcher__meta">{runDetail?.label || selectedRunId || "Select a run"}</span>
            </button>
            <button
              type="button"
              className={`workspace-switcher__button ${workspaceView === "learning" ? "workspace-switcher__button--active" : ""}`}
              onClick={() => setWorkspaceView("learning")}
            >
              <span className="workspace-switcher__label">Decision Room</span>
              <span className="workspace-switcher__meta">{selectedItem?.recommendation || "Select a learning item"}</span>
            </button>
          </div>

          <div className="app-header__summary">
            <span className="tag">runs {visibleRunsCount}</span>
            <span className="tag">ready {learningReadyCount}</span>
            <span className="tag">stale {learningStaleCount}</span>
            <span className="tag">sessions {visibleSessionsCount}</span>
          </div>
        </div>
      </header>

      <aside className="sidebar">
        <section className="sidebar-section sidebar-section--launch">
          <div className="sidebar-section__header">
            <div>
              <div className="eyebrow">Launch Control</div>
              <h2>Tonight&apos;s slate</h2>
            </div>
            <div className="panel-size-switcher" role="group" aria-label="Left rail width">
              {["compact", "default", "wide"].map((mode) => (
                <button
                  key={mode}
                  type="button"
                  className={`panel-size-switcher__button ${sidebarMode === mode ? "panel-size-switcher__button--active" : ""}`}
                  onClick={() => setSidebarMode(mode)}
                >
                  {mode === "compact" ? "Slim" : mode === "default" ? "Std" : "Wide"}
                </button>
              ))}
            </div>
          </div>
          <RunLaunchPanel
            slates={launchSlates}
            selectedSlateId={selectedLaunchSlateId}
            onSelect={setSelectedLaunchSlateId}
            onRefresh={() => loadLaunchSlates(selectedLaunchSlateId)}
            onLaunch={handleLaunchRun}
            pendingLaunch={pendingLaunch}
            launchLoading={launchLoading}
            slatesLoading={slatesLoading}
            error={launchSlatesError}
            activeLaunch={activeLaunch}
            onFocusRun={handleSelectRun}
            onBrowseRuns={() => {
              setNavigatorView("runs");
              setWorkspaceView("run");
            }}
            launchRunDetail={launchRunDetail}
            nextActions={launchNextActions}
            onOpenArtifact={handleOpenRunArtifact}
          />
        </section>

        <section className="sidebar-section sidebar-section--navigator">
          <div className="sidebar-section__header">
            <div>
              <div className="eyebrow">Navigator</div>
              <h2>
                {navigatorView === "runs" ? "Runs" : navigatorView === "learning" ? "Learning queue" : "Sessions"}
              </h2>
            </div>
            <div className="navigator-switcher" role="tablist" aria-label="War Room navigator">
              <button
                type="button"
                className={`navigator-switcher__button ${navigatorView === "runs" ? "navigator-switcher__button--active" : ""}`}
                onClick={() => setNavigatorView("runs")}
              >
                Runs
              </button>
              <button
                type="button"
                className={`navigator-switcher__button ${navigatorView === "learning" ? "navigator-switcher__button--active" : ""}`}
                onClick={() => setNavigatorView("learning")}
              >
                Learn
              </button>
              <button
                type="button"
                className={`navigator-switcher__button ${navigatorView === "sessions" ? "navigator-switcher__button--active" : ""}`}
                onClick={() => setNavigatorView("sessions")}
              >
                Agents
              </button>
            </div>
          </div>
          <div className="sidebar-section__body">
            {navigatorView === "runs" ? (
              <>
                {runsError ? <div className="error-block">{runsError}</div> : null}
                <RunList runs={runs} selectedRunId={selectedRunId} onSelect={handleSelectRun} />
              </>
            ) : null}

            {navigatorView === "learning" ? (
              <>
                {inboxError ? <div className="error-block">{inboxError}</div> : null}
                <DecisionInbox
                  items={inboxItems}
                  selectedLearningId={selectedLearningId}
                  onSelect={handleSelectLearning}
                  activeLane={activeLane}
                  onLane={setActiveLane}
                  summary={inboxSummary}
                />
              </>
            ) : null}

            {navigatorView === "sessions" ? (
              <>
                {sessionsError ? <div className="error-block">{sessionsError}</div> : null}
                <SessionList sessions={sessions} selectedSessionId={selectedSessionId} onSelect={handleSelectSession} />
              </>
            ) : null}
          </div>
        </section>
      </aside>

      <main className="main-pane">
        {runDetailError ? <div className="error-block error-block--floating">{runDetailError}</div> : null}
        <section className="panel workspace-frame">
          <header className="workspace-frame__header">
            <div>
              <div className="eyebrow">{workspaceView === "run" ? "Run Workspace" : "Decision Workspace"}</div>
              <h2>{workspaceView === "run" ? (runDetail?.label || "Run Room") : (selectedItem?.claim || "Decision Room")}</h2>
              <div className="panel-meta">
                {workspaceView === "run" ? (
                  <>
                    <span>{selectedRunId || "No run selected"}</span>
                    {runDetail?.status ? <span>{runDetail.status}</span> : null}
                    {runDetail?.draftgroupId ? <span>DG {runDetail.draftgroupId}</span> : null}
                  </>
                ) : (
                  <>
                    <span>{selectedLearningId || "No learning selected"}</span>
                    {selectedItem?.recommendation ? <span>{selectedItem.recommendation}</span> : null}
                    {selectedItem?.bucket ? <span>{selectedItem.bucket}</span> : null}
                  </>
                )}
              </div>
            </div>
            <div className="workspace-frame__summary">
              {selectedSession ? <span className="tag tag--accent">chat {selectedSession.label}</span> : null}
              {workspaceView === "run" && runDetail?.artifactList?.length ? (
                <span className="tag">{runDetail.artifactList.length} artifacts</span>
              ) : null}
              {workspaceView === "learning" && selectedItem?.occurrenceCount ? (
                <span className="tag">{selectedItem.occurrenceCount} evidence events</span>
              ) : null}
            </div>
          </header>

          <div className={`workspace-stage workspace-stage--${workspaceView}`}>
            {workspaceView === "run" ? (
              <ArtifactViewer
                run={runDetail}
                artifactName={selectedArtifactName}
                onArtifactChange={setSelectedArtifactName}
                artifactContent={artifactContent}
                loading={artifactLoading}
                error={artifactError}
              />
            ) : (
              <>
                <DecisionConsole
                  item={inboxDetail?.item || selectedItem}
                  timeline={inboxDetail?.timeline || []}
                  loading={learningLoading}
                  error={learningDetailError}
                  previewState={previewState}
                  previewLoading={previewLoading}
                  refreshLoading={refreshLoading}
                  applyLoading={busyAction === "apply-decision"}
                  decisionReason={decisionReason}
                  onDecisionReason={setDecisionReason}
                  onPreviewAction={handlePreviewAction}
                  onRefreshReview={handleRefreshReview}
                  onApplyDecision={handleApplyDecision}
                  applyFlash={applyFlash}
                />
                <section className="panel workspace-support">
                  <div className="workspace-support__header">
                    <div className="eyebrow">Operations</div>
                    <h3>Queue health</h3>
                  </div>
                  <DecisionOperationsPanel
                    summary={operationsSummary}
                    loading={operationsLoading}
                    error={operationsError}
                    sweepLoading={operationsSweepLoading}
                    onSweep={handleOperationsSweep}
                    sweepFlash={operationsFlash}
                  />
                </section>
              </>
            )}
          </div>
        </section>
      </main>

      <SessionPane
        session={selectedSession}
        sessionDetail={sessionDetail}
        loading={sessionLoading}
        error={sessionDetailError}
        draftMessage={draftMessage}
        onDraftMessage={setDraftMessage}
        onSendMessage={handleSendMessage}
        createLabel={createLabel}
        onCreateLabel={setCreateLabel}
        createAgent={createAgent}
        onCreateAgent={setCreateAgent}
        onCreateSession={handleCreateSession}
        onForkSession={handleForkSession}
        onAttachRun={handleAttachRun}
        selectedRunId={selectedRunId}
        busyAction={busyAction}
        dockMode={sessionMode}
        onDockMode={setSessionMode}
      />

      <StatusStrip
        status={status}
        statusError={statusError}
        selectedRunId={selectedRunId}
        selectedSession={selectedSession}
        selectedLearningId={selectedLearningId}
      />
    </div>
  );
}
