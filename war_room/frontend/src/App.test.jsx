import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

function envelope(data) {
  return {
    ok: true,
    version: "v1",
    data,
    meta: {},
  };
}

function jsonResponse(data) {
  return new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function baseInboxItem(overrides = {}) {
  return {
    id: "learning-1",
    claim: "Repeated fragility signal.",
    lane: "engine",
    category: "fragility",
    type: "engine_candidate",
    currentStatus: "observe",
    currentStatusReason: "Initial observe.",
    recommendation: "promote_validate",
    recommendationReason: "Promote to validate.",
    recommendationFingerprint: "reco-1234",
    occurrenceCount: 2,
    distinctSlateDateCount: 2,
    sourceConfidenceCounts: { high: 1, medium: 1, low: 0 },
    learningConfidenceCounts: { high: 0, medium: 2, low: 0 },
    firstSeenAt: "2026-03-10T20:00:00Z",
    lastSeenAt: "2026-03-10T22:00:00Z",
    statusHistory: [],
    evidenceExamples: [],
    actionable: true,
    legalActions: [
      {
        targetStatus: "validate",
        label: "Apply validate",
        recommended: true,
        recommendation: "promote_validate",
        recommendationReason: "Promote to validate.",
      },
    ],
    reviewContext: {
      learningId: "learning-1",
      sourceReportPath: "/tmp/upgrade_candidate_report.json",
      reviewedAt: "2026-03-10T23:00:00Z",
      expectedFingerprint: "reco-1234",
      expectedCurrentStatus: "observe",
      expectedRecommendation: "promote_validate",
      expectedOccurrences: 2,
      expectedDistinctSlateDates: 2,
    },
    bucket: "ready_now",
    dispositionReason: "ready_recommendation_supported",
    staleReason: null,
    lastReview: null,
    latestPreview: null,
    latestDecision: null,
    recentChangeAt: null,
    followUpRequired: true,
    aging: {
      firstSeenAt: "2026-03-10T20:00:00Z",
      lastReviewedAt: "",
      currentStatusStartedAt: "2026-03-10T20:00:00Z",
      actionableSince: "2026-03-10T23:00:00Z",
      timeInCurrentStatusSeconds: 7200,
      timeInCurrentStatusLabel: "2h",
      timeSinceActionableSeconds: 3600,
      timeSinceActionableLabel: "1h",
      staleAgeSeconds: null,
      staleAgeLabel: null,
    },
    ...overrides,
  };
}

describe("App", () => {
  let state;
  let launchedRunDetailHits;

  beforeEach(() => {
    launchedRunDetailHits = 0;
    state = {
      run: {
        id: "run-1",
        label: "Night Slate",
        sourceType: "legacy",
        kind: "dfs-slate-run",
        status: "complete",
        artifactDir: "/tmp/run-1",
        manifestPath: null,
        createdAt: "2026-03-10T23:00:00Z",
        updatedAt: "2026-03-10T23:05:00Z",
        draftgroupId: "143560",
        slatePath: "/tmp/slate.csv",
        dbPath: "/tmp/backtest.db",
        artifacts: {
          manifest: false,
          latestResearch: true,
          slateBrief: true,
          portfolioViewMd: true,
          portfolioViewJson: false,
          lateSwapReport: false,
          lateSwapInventory: false,
        },
        summary: {
          lineupCount: 3,
          primaryRole: "primary",
          avgConfidence: 62.3,
          avgFragility: 71.4,
        },
        issues: [],
      },
      launchSlate: {
        id: "launch-slate-143648",
        draftgroupId: 143648,
        periodId: 2525,
        label: "Late Swap, Main",
        slateBucket: "main",
        gameCount: 6,
        playerCount: 212,
        startTime: "2026-03-12T00:00:00Z",
        startTimeEt: "2026-03-11 08:00 PM EDT",
        slateDate: "2026-03-11",
        launchable: true,
        issues: [],
        warnings: [],
        metadata: {
          linestarMatched: true,
          linestarPeriodName: "Mar 11, 2026",
          linestarSlateName: "Late Swap, Main",
        },
      },
      launch: null,
      session: {
        id: "session-1",
        openclawSessionId: "session-1",
        openclawKey: "agent:main:main",
        agentId: "Axiom",
        label: "Tonight slate",
        sessionType: "war-room",
        status: "live",
        createdAt: "2026-03-10T23:00:00Z",
        updatedAt: "2026-03-10T23:05:00Z",
        attachedRunIds: [],
        parentSessionId: null,
      },
      messages: [
        {
          id: "msg-0",
          role: "assistant",
          text: "Ready for the slate.",
          timestamp: "2026-03-10T23:05:00Z",
          source: "openclaw",
        },
      ],
      inboxItem: baseInboxItem(),
      timeline: [
        {
          id: "snap-1",
          type: "recommendation_snapshot",
          title: "Recommendation snapshot: promote_validate",
          summary: "Status observe · 2 occurrences · 2 slate dates",
          timestamp: "2026-03-10T23:00:00Z",
        },
        ],
      };
      state.runs = [state.run];
      state.launchedRun = null;

      global.fetch = vi.fn(async (url, options = {}) => {
      const method = options.method || "GET";
      const parsedUrl = new URL(url);
      const pathname = parsedUrl.pathname;

      if (method === "GET" && pathname === "/api/v1/system/status") {
        return jsonResponse(
          envelope({
            backend: { ok: true },
            openclaw: { ok: true },
            learning: { ok: true, inboxSummary: { byBucket: { ready_now: 1, needs_refresh: 0, recently_changed: 0, blocked: 0 } } },
            registry: { runCount: 1, sessionCount: 1 },
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/runs") {
        return jsonResponse(envelope({ runs: state.runs }));
      }

      if (method === "GET" && pathname === "/api/v1/launch/slates") {
        return jsonResponse(envelope({ slates: [state.launchSlate], fetchedAt: "2026-03-10T23:00:00Z" }));
      }

      if (method === "POST" && pathname === "/api/v1/launch/runs") {
        state.launch = {
          id: "run-launch-1",
          runId: "run-launch-1",
          status: "completed_entry_safe",
          label: "Late Swap, Main",
          createdAt: "2026-03-10T23:10:00Z",
          updatedAt: "2026-03-10T23:10:00Z",
          draftgroupId: 143648,
          periodId: 2525,
          slateBucket: "main",
          slateDate: "2026-03-11",
          artifactDir: "/tmp/run-launch-1",
          manifestPath: "/tmp/run-launch-1/run.json",
          logPath: "/tmp/run-launch-1/run.log",
          bridgePath: "/tmp/run-launch-1/launch_bridge.csv",
          provenancePath: "/tmp/run-launch-1/launch_provenance.json",
          launchable: true,
          entrySafe: true,
          error: null,
          warnings: [],
          readiness: {
            entrySafe: true,
            quarantined: false,
            reasonCodes: [],
            checks: [],
            warnings: [],
          },
          progress: {
            currentPhase: "complete",
            currentLabel: "Launch complete",
            currentMessage: "Launch completed and the lineup shells are entry-safe.",
            active: false,
            terminal: true,
            steps: [
              { key: "discover", label: "Discover live slate", state: "complete", detail: "discover" },
              { key: "bridge", label: "Build active-player bridge", state: "complete", detail: "bridge" },
              { key: "harmony", label: "Run Harmony V3", state: "complete", detail: "harmony" },
              { key: "portfolio", label: "Build portfolio view", state: "complete", detail: "portfolio" },
              { key: "validate", label: "Validate entry-safe output", state: "complete", detail: "validate" },
              { key: "complete", label: "Launch complete", state: "complete", detail: "complete" },
            ],
            logTail: [
              "2026-03-10T23:10:00Z [discover] Draftgroup 143648",
              "2026-03-10T23:10:02Z [bridge] Wrote launch bridge",
              "2026-03-10T23:10:05Z [complete] status=completed_entry_safe",
            ],
          },
        };
        state.launchedRun = {
          ...state.run,
          id: "run-launch-1",
          label: "Late Swap, Main",
          status: "completed_entry_safe",
          artifactDir: "/tmp/run-launch-1",
          manifestPath: "/tmp/run-launch-1/run.json",
        };
        state.runs = [state.launchedRun, state.run];
        return jsonResponse(envelope({ launch: state.launch, run: state.launchedRun }));
      }

      if (method === "GET" && pathname === "/api/v1/launch/runs/run-launch-1") {
        return jsonResponse(envelope({ launch: state.launch, run: state.launchedRun }));
      }

      if (method === "GET" && pathname === "/api/v1/runs/run-1") {
        return jsonResponse(
          envelope({
            run: {
              ...state.run,
              artifactList: [
                {
                  name: "latest_research.json",
                  path: "/tmp/run-1/latest_research.json",
                  kind: "json",
                  sizeBytes: 123,
                  modifiedAt: "2026-03-10T23:05:00Z",
                },
                {
                  name: "slate_brief.md",
                  path: "/tmp/run-1/slate_brief.md",
                  kind: "markdown",
                  sizeBytes: 456,
                  modifiedAt: "2026-03-10T23:05:00Z",
                },
              ],
            },
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/runs/run-launch-1") {
        launchedRunDetailHits += 1;
        return jsonResponse(
          envelope({
            run: {
              ...state.launchedRun,
              artifactList: [
                ...(launchedRunDetailHits === 1
                  ? [
                      {
                        name: "run.json",
                        path: "/tmp/run-launch-1/run.json",
                        kind: "json",
                        sizeBytes: 98,
                        modifiedAt: "2026-03-10T23:10:00Z",
                      },
                    ]
                  : [
                      {
                        name: "latest_research.json",
                        path: "/tmp/run-launch-1/latest_research.json",
                        kind: "json",
                        sizeBytes: 123,
                        modifiedAt: "2026-03-10T23:10:00Z",
                      },
                      {
                        name: "slate_brief.md",
                        path: "/tmp/run-launch-1/slate_brief.md",
                        kind: "markdown",
                        sizeBytes: 456,
                        modifiedAt: "2026-03-10T23:10:00Z",
                      },
                    ]),
              ],
            },
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/runs/run-1/artifact") {
        return jsonResponse(
          envelope({
            artifact: {
              name: parsedUrl.searchParams.get("name"),
              content: "# Slate Brief\n\nPrimary path.",
            },
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/runs/run-launch-1/artifact") {
        return jsonResponse(
          envelope({
            artifact: {
              name: parsedUrl.searchParams.get("name"),
              content: "# Slate Brief\n\nLaunch path.",
            },
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/sessions") {
        return jsonResponse(envelope({ sessions: [state.session] }));
      }

      if (method === "GET" && pathname === "/api/v1/sessions/session-1") {
        return jsonResponse(
          envelope({
            session: state.session,
            messages: state.messages,
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/learning/inbox") {
        return jsonResponse(
          envelope({
            summary: {
              byBucket: {
                ready_now: state.inboxItem.bucket === "ready_now" ? 1 : 0,
                needs_refresh: state.inboxItem.bucket === "needs_refresh" ? 1 : 0,
                recently_changed: state.inboxItem.bucket === "recently_changed" ? 1 : 0,
                blocked: state.inboxItem.bucket === "blocked" ? 1 : 0,
              },
              byLane: { engine: 1 },
              byDispositionReason: { [state.inboxItem.dispositionReason]: 1 },
            },
            items: [state.inboxItem],
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/learning/operations/summary") {
        const escalations = state.inboxItem.bucket === "ready_now"
          ? [
              {
                id: "esc-1",
                severity: "high",
                reasonCode: "ready_high_priority_lane",
                title: "Swap learning is ready now",
                summary: "Repeated fragility signal. is actionable in the swap lane and should be reviewed now.",
              },
            ]
          : [];
        const followUps = state.inboxItem.bucket === "needs_refresh"
          ? [
              {
                id: "follow-1",
                title: "Refresh stale review",
                summary: "Refresh this review against live state.",
                priority: "high",
              },
            ]
          : [
              {
                id: "follow-1",
                title: "Apply validate",
                summary: "Repeated fragility signal. is ready for a validate decision.",
                priority: "medium",
              },
            ];
        return jsonResponse(
          envelope({
            queueHealth: {
              byBucket: {
                ready_now: state.inboxItem.bucket === "ready_now" ? 1 : 0,
                needs_refresh: state.inboxItem.bucket === "needs_refresh" ? 1 : 0,
                recently_changed: state.inboxItem.bucket === "recently_changed" ? 1 : 0,
                blocked: state.inboxItem.bucket === "blocked" ? 1 : 0,
              },
              staleRate: state.inboxItem.bucket === "needs_refresh" ? 1 : 0,
              aging: {
                readyNow: { averageLabel: "1h", maxLabel: "1h" },
                needsRefresh: { averageLabel: "30m", maxLabel: "30m" },
              },
              throughput: {
                recentDecisionsApplied: state.inboxItem.bucket === "recently_changed" ? 1 : 0,
                recentRefreshReviews: state.inboxItem.bucket === "needs_refresh" ? 1 : 0,
              },
            },
            escalations,
            followUps,
            health: {
              ok: true,
              status: "ok",
              checks: [{ name: "snapshot_alignment", ok: true, issueCount: 0 }],
              issues: [],
            },
          }),
        );
      }

      if (method === "GET" && pathname === "/api/v1/learning/inbox/learning-1") {
        return jsonResponse(
          envelope({
            item: state.inboxItem,
            timeline: state.timeline,
          }),
        );
      }

      if (method === "POST" && pathname === "/api/v1/sessions/session-1/attach-run") {
        state.session = {
          ...state.session,
          attachedRunIds: ["run-1"],
        };
        return jsonResponse(envelope({ session: state.session }));
      }

      if (method === "POST" && pathname === "/api/v1/sessions/session-1/message") {
        const body = JSON.parse(options.body);
        state.messages = [
          ...state.messages,
          {
            id: "msg-user",
            role: "user",
            text: body.message,
            timestamp: "2026-03-10T23:06:00Z",
            source: "openclaw",
          },
          {
            id: "msg-assistant",
            role: "assistant",
            text: "Use the primary shell.",
            timestamp: "2026-03-10T23:06:30Z",
            source: "openclaw",
          },
        ];
        state.session = {
          ...state.session,
          updatedAt: "2026-03-10T23:06:30Z",
        };
        return jsonResponse(
          envelope({
            session: state.session,
            reply: { text: "Use the primary shell." },
          }),
        );
      }

      if (method === "POST" && pathname === "/api/v1/learning/preview-decision") {
        const body = JSON.parse(options.body);
        return jsonResponse(
          envelope({
            timestamp: "2026-03-10T23:07:00Z",
            decisionId: "decision-1",
            resultCode: "preview_ready",
            resultMessage: "Live ledger matches the reviewed state. Decision can be applied.",
            validated: true,
            applied: false,
            idempotentReplay: false,
            staleReview: false,
            statusEventId: null,
            decisionArtifactPath: null,
            decisionContract: body.decisionContract,
            reviewedSnapshot: {
              learningId: "learning-1",
              currentStatus: "observe",
              recommendation: "promote_validate",
              occurrenceCount: 2,
              distinctSlateDateCount: 2,
              recommendationFingerprint: "reco-1234",
            },
            liveSnapshot: {
              learningId: "learning-1",
              currentStatus: state.inboxItem.currentStatus,
              recommendation: state.inboxItem.recommendation,
              occurrenceCount: state.inboxItem.occurrenceCount,
              distinctSlateDateCount: state.inboxItem.distinctSlateDateCount,
              recommendationFingerprint: state.inboxItem.recommendationFingerprint,
            },
            validationChecks: [
              { name: "expected_fingerprint", expected: "reco-1234", actual: "reco-1234", passed: true },
            ],
            validationDiff: [
              { field: "recommendationFingerprint", reviewed: "reco-1234", live: state.inboxItem.recommendationFingerprint, matches: true },
            ],
            legalActions: state.inboxItem.legalActions,
          }),
        );
      }

      if (method === "POST" && pathname === "/api/v1/learning/refresh-review") {
        state.inboxItem = baseInboxItem({
          bucket: "ready_now",
          dispositionReason: "ready_recommendation_supported",
          staleReason: null,
          aging: {
            ...state.inboxItem.aging,
            lastReviewedAt: "2026-03-10T23:08:00Z",
            staleAgeSeconds: null,
            staleAgeLabel: null,
          },
        });
        state.timeline = [
          {
            id: "review-1",
            type: "review_preview",
            title: "Review refreshed",
            summary: "Live ledger matches the reviewed state. Decision can be applied.",
            timestamp: "2026-03-10T23:08:00Z",
          },
          ...state.timeline,
        ];
        return jsonResponse(
          envelope({
            refreshed: true,
            resultCode: "preview_ready",
            preview: {
              timestamp: "2026-03-10T23:08:00Z",
              decisionId: "decision-refresh",
              resultCode: "preview_ready",
              resultMessage: "Live ledger matches the reviewed state. Decision can be applied.",
              validated: true,
              applied: false,
              idempotentReplay: false,
              staleReview: false,
              statusEventId: null,
              decisionArtifactPath: null,
              decisionContract: {
                ...state.inboxItem.reviewContext,
                learningId: "learning-1",
                targetStatus: "validate",
              },
              reviewedSnapshot: null,
              liveSnapshot: null,
              validationChecks: [],
              validationDiff: [],
              legalActions: state.inboxItem.legalActions,
            },
            item: state.inboxItem,
            timeline: state.timeline,
          }),
        );
      }

      if (method === "POST" && pathname === "/api/v1/learning/operations/refresh-stale") {
        state.inboxItem = baseInboxItem({
          bucket: "ready_now",
          dispositionReason: "ready_recommendation_supported",
          staleReason: null,
        });
        state.timeline = [
          {
            id: "review-sweep",
            type: "review_preview",
            title: "Review refreshed",
            summary: "Sweep recovered the item into the ready queue.",
            timestamp: "2026-03-10T23:08:30Z",
          },
          ...state.timeline,
        ];
        return jsonResponse(
          envelope({
            changedCount: 1,
            unchangedCount: 0,
            skippedCount: 0,
            results: [
              {
                learningId: "learning-1",
                previousBucket: "needs_refresh",
                currentBucket: "ready_now",
              },
            ],
            inbox: {
              items: [state.inboxItem],
            },
          }),
        );
      }

      if (method === "POST" && pathname === "/api/v1/learning/apply-decision") {
        const body = JSON.parse(options.body);
        state.inboxItem = baseInboxItem({
          currentStatus: "validate",
          currentStatusReason: body.reason,
          recommendation: "watch",
          recommendationReason: "Watch: more repeated evidence is needed before promotion.",
          bucket: "recently_changed",
          dispositionReason: "recent_decision_applied",
          legalActions: [],
          actionable: false,
          latestDecision: {
            resultCode: "applied",
            targetStatus: "validate",
          },
          reviewContext: {
            ...state.inboxItem.reviewContext,
            expectedCurrentStatus: "validate",
            expectedRecommendation: "watch",
          },
        });
        state.timeline = [
          {
            id: "decision-1",
            type: "decision_artifact",
            title: "Decision applied",
            summary: "Decision applied and status_changed event appended.",
            timestamp: "2026-03-10T23:09:00Z",
          },
          {
            id: "status-1",
            type: "status_changed",
            title: "Status changed to validate",
            summary: body.reason,
            timestamp: "2026-03-10T23:09:00Z",
          },
          ...state.timeline,
        ];
        return jsonResponse(
          envelope({
            timestamp: "2026-03-10T23:09:00Z",
            decisionId: "decision-1",
            resultCode: "applied",
            resultMessage: "Decision applied and status_changed event appended.",
            validated: true,
            applied: true,
            idempotentReplay: false,
            staleReview: false,
            statusEventId: "status-1",
            decisionArtifactPath: "/tmp/decision-1.json",
            decisionContract: body.decisionContract,
            recommendation: state.inboxItem,
            timeline: state.timeline,
            validationChecks: [],
            validationDiff: [],
            legalActions: [],
          }),
        );
      }

      throw new Error(`Unhandled request: ${method} ${url}`);
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("loads runs, sessions, inbox sections, and the default artifact view", async () => {
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Run Slate" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Tonight slate" })).toBeInTheDocument();
    expect((await screen.findAllByText("Night Slate")).length).toBeGreaterThan(0);
    expect(await screen.findByText("Primary path.")).toBeInTheDocument();
    expect(await screen.findByText("Ready for the slate.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Learn" }));
    fireEvent.click(screen.getByRole("button", { name: /Decision Room/i }));

    expect((await screen.findAllByText("Repeated fragility signal.")).length).toBeGreaterThan(0);
    expect(await screen.findByText("Queue Health")).toBeInTheDocument();
    expect(await screen.findByText("Ready Now")).toBeInTheDocument();
    expect(await screen.findByText("Recommendation snapshot: promote_validate")).toBeInTheDocument();
  });

  it("launches a slate through the backend and selects the resulting run", async () => {
    render(<App />);

    await screen.findByRole("heading", { name: "Run Slate" });
    fireEvent.click(screen.getByRole("button", { name: "Launch V3" }));

    expect(await screen.findByText("Entry-safe")).toBeInTheDocument();
    expect(await screen.findByText("Launch completed and the lineup shells are entry-safe.")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Open Run" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Browse Runs" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Open Brief" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Open Sims" })).toBeInTheDocument();
    await waitFor(() => {
      expect(state.launchedRun?.id).toBe("run-launch-1");
    });
    expect(await screen.findByText("Launch path.")).toBeInTheDocument();

    const sidebar = document.querySelector(".sidebar-section--navigator");
    expect(sidebar).not.toBeNull();
    fireEvent.click(within(sidebar).getByRole("button", { name: /Night Slate/i }));
    expect(await screen.findByText("Primary path.")).toBeInTheDocument();
  });

  it("lets the operator widen both side rails without losing context", async () => {
    render(<App />);

    await screen.findByText("Primary path.");
    const shell = document.querySelector(".app-shell");
    expect(shell).not.toBeNull();

    fireEvent.click(within(screen.getByRole("group", { name: "Left rail width" })).getByRole("button", { name: "Wide" }));
    fireEvent.click(within(screen.getByRole("group", { name: "Agent dock width" })).getByRole("button", { name: "Wide" }));

    expect(shell.style.getPropertyValue("--sidebar-width")).toBe("430px");
    expect(shell.style.getPropertyValue("--session-width")).toBe("560px");
    expect(await screen.findByText("Ready for the slate.")).toBeInTheDocument();
  });

  it("attaches the selected run and sends chat through the backend", async () => {
    render(<App />);

    await screen.findByText("Primary path.");

    fireEvent.click(screen.getByRole("button", { name: /Attach Selected Run/i }));
    await waitFor(() => {
      expect(state.session.attachedRunIds).toEqual(["run-1"]);
    });

    fireEvent.change(screen.getByPlaceholderText("Ask this session about the selected run…"), {
      target: { value: "What is the leverage angle?" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText("Use the primary shell.")).toBeInTheDocument();
    expect(state.messages.at(-2)?.text).toBe("What is the leverage angle?");
  });

  it("previews and applies a learning decision through the backend contract", async () => {
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Learn" }));
    fireEvent.click(screen.getByRole("button", { name: /Decision Room/i }));

    expect((await screen.findAllByText("Repeated fragility signal.")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Apply validate" }));

    expect(await screen.findByText("Live ledger matches the reviewed state. Decision can be applied.")).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText("State why this transition is being applied."), {
      target: { value: "Reviewed and approved for validation work." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm Apply" }));

    expect(await screen.findByText(/Applied validate/i)).toBeInTheDocument();
    await waitFor(() => {
      expect(state.inboxItem.currentStatus).toBe("validate");
      expect(state.inboxItem.bucket).toBe("recently_changed");
    });
    expect(await screen.findByText("Decision applied")).toBeInTheDocument();
  });

  it("refreshes a stale review back into the ready queue", async () => {
    state.inboxItem = baseInboxItem({
      bucket: "needs_refresh",
      dispositionReason: "stale_occurrence_count_changed",
      staleReason: "stale_occurrence_count_changed",
      aging: {
        ...baseInboxItem().aging,
        lastReviewedAt: "2026-03-10T22:30:00Z",
        staleAgeSeconds: 1800,
        staleAgeLabel: "30m",
      },
    });

    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Learn" }));
    fireEvent.click(screen.getByRole("button", { name: /Decision Room/i }));

    expect(await screen.findByText("Needs Refresh")).toBeInTheDocument();
    expect((await screen.findAllByText("stale occurrence count changed")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Refresh Review" }));

    expect(await screen.findByText("Review refreshed")).toBeInTheDocument();
    await waitFor(() => {
      expect(state.inboxItem.bucket).toBe("ready_now");
    });
  });

  it("runs the backend stale sweep and refreshes the operations panel", async () => {
    state.inboxItem = baseInboxItem({
      bucket: "needs_refresh",
      dispositionReason: "stale_occurrence_count_changed",
      staleReason: "stale_occurrence_count_changed",
    });

    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: /Decision Room/i }));

    expect(await screen.findByText("Sweep Stale")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sweep Stale" }));

    expect(await screen.findByText(/Sweep: 1 changed/i)).toBeInTheDocument();
    await waitFor(() => {
      expect(state.inboxItem.bucket).toBe("ready_now");
    });
  });
});
