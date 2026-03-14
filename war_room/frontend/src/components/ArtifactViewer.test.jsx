import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import ArtifactViewer, { pickDefaultArtifact } from "./ArtifactViewer";

function visiblePlayersValue() {
  return screen.getByText("Visible players").closest(".simulation-stat")?.querySelector("strong")?.textContent;
}

describe("pickDefaultArtifact", () => {
  it("prefers slate brief over lower-priority artifacts", () => {
    expect(
      pickDefaultArtifact({
        artifactList: [
          { name: "latest_research.json" },
          { name: "portfolio_view.md" },
          { name: "slate_brief.md" },
        ],
      }),
    ).toBe("slate_brief.md");
  });

  it("falls back to the first available artifact", () => {
    expect(
      pickDefaultArtifact({
        artifactList: [{ name: "latest_research.json" }],
      }),
    ).toBe("latest_research.json");
  });

  it("forwards wheel scrolling to the artifact body", () => {
    const { container } = render(
      <ArtifactViewer
        run={{
          id: "run-1",
          label: "Night Slate",
          sourceType: "legacy",
          status: "complete",
          artifactDir: "/tmp/run-1",
          artifactList: [
            {
              name: "slate_brief.md",
              modifiedAt: "2026-03-11T23:00:00Z",
            },
          ],
        }}
        artifactName="slate_brief.md"
        onArtifactChange={() => {}}
        artifactContent={"# Slate Brief\n\n" + "Line\n".repeat(120)}
        loading={false}
        error=""
      />,
    );

    const panel = container.querySelector(".artifact-viewer");
    const body = container.querySelector(".artifact-viewer__body");
    expect(panel).not.toBeNull();
    expect(body).not.toBeNull();

    Object.defineProperty(body, "scrollHeight", { value: 1200, configurable: true });
    Object.defineProperty(body, "clientHeight", { value: 300, configurable: true });
    Object.defineProperty(body, "scrollTop", { value: 0, writable: true, configurable: true });

    fireEvent.wheel(panel, { deltaY: 180, deltaX: 0 });

    expect(body.scrollTop).toBe(180);
  });

  it("renders latest research as a simulation dashboard with raw fallback", () => {
    const research = {
      slate_type: "full",
      sim_count: 500,
      player_cards: [
        {
          name: "Nikola Jokic",
          team: "DEN",
          position: "C",
          base_positions: ["C"],
          salary: 12500,
          sim_mean: 57.3,
          p10: 44.6,
          p90: 70.8,
          boom_pct: 7,
          bust_pct: 18.5,
          optimal_pct: 28.9,
          proj_own: 22.1,
          leverage: 7.3,
        },
        {
          name: "Jamal Murray",
          team: "DEN",
          position: "PG",
          base_positions: ["PG"],
          salary: 8400,
          sim_mean: 42.1,
          p10: 29.2,
          p90: 54.7,
          boom_pct: 8.4,
          bust_pct: 21.2,
          optimal_pct: 19.4,
          proj_own: 16.7,
          leverage: 5.4,
        },
        {
          name: "Sam Hauser",
          team: "BOS",
          position: "SF/PF",
          base_positions: ["SF", "PF"],
          salary: 3900,
          sim_mean: 22.8,
          p10: 10.4,
          p90: 33.1,
          boom_pct: 4.2,
          bust_pct: 29.5,
          optimal_pct: 8.1,
          proj_own: 12.4,
          leverage: 2.3,
        },
      ],
      lineups: [
        {
          archetype: "PRIMARY",
          stack: "2 DEN + 1 BOS",
          players: ["Nikola Jokic", "Jamal Murray"],
          slot_assignment: {
            PG: "Jamal Murray",
            C: "Nikola Jokic",
          },
          salary: 49800,
          gpp_score: 287.2,
          p_gt_300: 18.5,
        },
      ],
    };

    render(
      <ArtifactViewer
        run={{
          id: "run-1",
          label: "Night Slate",
          sourceType: "legacy",
          status: "complete",
          artifactDir: "/tmp/run-1",
          artifactList: [
            {
              name: "latest_research.json",
              modifiedAt: "2026-03-11T23:00:00Z",
            },
          ],
        }}
        artifactName="latest_research.json"
        onArtifactChange={() => {}}
        artifactContent={JSON.stringify(research)}
        loading={false}
        error=""
      />,
    );

    expect(screen.getByText("Rank and filter the board without leaving Sim View.")).toBeTruthy();
    expect(screen.getByText("See the shell, the upside, and the weak link in one pass.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Raw JSON" })).toBeTruthy();
    expect(screen.getByText("Sam Hauser")).toBeTruthy();
    expect(visiblePlayersValue()).toBe("3");

    fireEvent.change(screen.getByLabelText("Position"), { target: { value: "C" } });
    expect(visiblePlayersValue()).toBe("1");

    fireEvent.change(screen.getByLabelText("Position"), { target: { value: "ALL" } });
    fireEvent.change(screen.getByLabelText("Salary"), { target: { value: "elite" } });
    expect(visiblePlayersValue()).toBe("1");

    fireEvent.change(screen.getByLabelText("Salary"), { target: { value: "all" } });
    fireEvent.change(screen.getByLabelText("Search"), { target: { value: "sam" } });
    expect(visiblePlayersValue()).toBe("1");

    fireEvent.click(screen.getByRole("button", { name: "Raw JSON" }));

    expect(screen.getByText(/"player_cards"/)).toBeTruthy();
  });
});
