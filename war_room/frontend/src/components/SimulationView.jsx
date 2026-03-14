import { useState } from "react";

const PLAYER_SORT_OPTIONS = [
  { value: "sim_mean", label: "Sim mean" },
  { value: "leverage", label: "Leverage" },
  { value: "boom_pct", label: "Boom%" },
  { value: "optimal_pct", label: "Optimal%" },
  { value: "p90", label: "P90" },
  { value: "ceiling", label: "Ceiling" },
  { value: "bust_pct", label: "Bust%" },
  { value: "proj_own", label: "Own%" },
  { value: "salary", label: "Salary" },
];

const LINEUP_SORT_OPTIONS = [
  { value: "gpp_score", label: "GPP score" },
  { value: "sim_mean", label: "Sim mean" },
  { value: "p_gt_300", label: "P(300+)" },
  { value: "salary", label: "Salary" },
];

const SALARY_BANDS = [
  { value: "all", label: "All salaries", matches: () => true },
  { value: "value", label: "< $4k", matches: (salary) => salary < 4000 },
  { value: "mid", label: "$4k-$6k", matches: (salary) => salary >= 4000 && salary < 6000 },
  { value: "upper_mid", label: "$6k-$8k", matches: (salary) => salary >= 6000 && salary < 8000 },
  { value: "premium", label: "$8k-$10k", matches: (salary) => salary >= 8000 && salary < 10000 },
  { value: "elite", label: "$10k+", matches: (salary) => salary >= 10000 },
];

function asNumber(value) {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : 0;
}

function compareValues(left, right, key, direction) {
  const base = asNumber(left[key]) - asNumber(right[key]);
  const delta = direction === "asc" ? base : -base;
  if (delta !== 0) {
    return delta;
  }
  return String(left.name || left.archetype || "").localeCompare(String(right.name || right.archetype || ""));
}

function formatPoints(value) {
  return asNumber(value).toFixed(1);
}

function formatPercent(value) {
  return `${asNumber(value).toFixed(1)}%`;
}

function formatOwn(value) {
  return `${asNumber(value).toFixed(1)}%`;
}

function formatSalary(value) {
  return `$${Math.round(asNumber(value)).toLocaleString()}`;
}

function formatRange(low, high) {
  return `${formatPoints(low)} to ${formatPoints(high)}`;
}

function normalizeText(value) {
  return String(value || "").trim().toLowerCase();
}

function playerPositions(player) {
  if (Array.isArray(player?.base_positions) && player.base_positions.length) {
    return player.base_positions.map((position) => String(position).toUpperCase());
  }
  return String(player?.position || "")
    .split("/")
    .map((position) => position.trim().toUpperCase())
    .filter(Boolean);
}

function buildPositionOptions(playerCards) {
  const seen = new Set();
  for (const player of playerCards) {
    for (const position of playerPositions(player)) {
      seen.add(position);
    }
  }
  return ["ALL", ...Array.from(seen).sort()];
}

function buildTeamOptions(playerCards) {
  const seen = new Set();
  for (const player of playerCards) {
    if (player.team) {
      seen.add(String(player.team).toUpperCase());
    }
  }
  return ["ALL", ...Array.from(seen).sort()];
}

function buildPlayerMap(playerCards) {
  return new Map(playerCards.map((card) => [card.name, card]));
}

function summariseLineup(lineup, playerMap, index) {
  const playerDetails = (lineup.players || []).map((name) => playerMap.get(name)).filter(Boolean);
  const metrics = playerDetails.reduce(
    (accumulator, player) => ({
      simMean: accumulator.simMean + asNumber(player.sim_mean),
      p10: accumulator.p10 + asNumber(player.p10),
      p90: accumulator.p90 + asNumber(player.p90),
      leverage: accumulator.leverage + asNumber(player.leverage),
      boom: accumulator.boom + asNumber(player.boom_pct),
      bust: accumulator.bust + asNumber(player.bust_pct),
      own: accumulator.own + asNumber(player.proj_own),
    }),
    { simMean: 0, p10: 0, p90: 0, leverage: 0, boom: 0, bust: 0, own: 0 },
  );

  const playerCount = playerDetails.length || 1;
  const sortedByLeverage = [...playerDetails].sort((left, right) => compareValues(left, right, "leverage", "desc"));
  const sortedByBust = [...playerDetails].sort((left, right) => compareValues(left, right, "bust_pct", "desc"));

  return {
    ...lineup,
    id: `${lineup.archetype || "lineup"}-${index}`,
    playerDetails,
    sim_mean: metrics.simMean,
    range_low: metrics.p10,
    range_high: metrics.p90,
    leverage_avg: metrics.leverage / playerCount,
    boom_avg: metrics.boom / playerCount,
    bust_avg: metrics.bust / playerCount,
    own_avg: metrics.own / playerCount,
    salary_left: 50000 - asNumber(lineup.salary),
    topSignal: sortedByLeverage[0] ? `${sortedByLeverage[0].name} leverage` : "Stack coherence",
    weakLink: sortedByBust[0] ? `${sortedByBust[0].name} bust risk` : "No major bust node",
  };
}

function renderSignalSummary(playerCards, lineups) {
  if (!playerCards.length) {
    return null;
  }
  const bySimMean = [...playerCards].sort((left, right) => compareValues(left, right, "sim_mean", "desc"));
  const byLeverage = [...playerCards].sort((left, right) => compareValues(left, right, "leverage", "desc"));
  const byOptimal = [...playerCards].sort((left, right) => compareValues(left, right, "optimal_pct", "desc"));
  const topLineup = lineups[0] || null;

  const cards = [
    {
      label: "Top median engine",
      title: bySimMean[0]?.name || "No player data",
      value: bySimMean[0] ? `${formatPoints(bySimMean[0].sim_mean)} sim mean` : "n/a",
      meta: bySimMean[0] ? `${bySimMean[0].team} · ${bySimMean[0].position}` : "No player cards",
    },
    {
      label: "Best leverage pull",
      title: byLeverage[0]?.name || "No leverage edge",
      value: byLeverage[0] ? `${formatPoints(byLeverage[0].leverage)} leverage` : "n/a",
      meta: byLeverage[0] ? `${formatOwn(byLeverage[0].proj_own)} own · ${formatPercent(byLeverage[0].boom_pct)} boom` : "No player cards",
    },
    {
      label: "Most optimal piece",
      title: byOptimal[0]?.name || "No optimal rate",
      value: byOptimal[0] ? `${formatPercent(byOptimal[0].optimal_pct)} optimal` : "n/a",
      meta: byOptimal[0] ? `${formatSalary(byOptimal[0].salary)} salary` : "No player cards",
    },
    {
      label: "Top lineup shell",
      title: topLineup?.archetype || "No lineup output",
      value: topLineup ? `${formatPoints(topLineup.gpp_score)} GPP · ${formatPoints(topLineup.sim_mean)} sim mean` : "n/a",
      meta: topLineup ? topLineup.stack || "No stack noted" : "No lineups saved",
    },
  ];

  return (
    <div className="simulation-hero-grid">
      {cards.map((card) => (
        <article key={card.label} className="simulation-hero-card">
          <div className="eyebrow">{card.label}</div>
          <h3>{card.title}</h3>
          <div className="simulation-hero-card__value">{card.value}</div>
          <p>{card.meta}</p>
        </article>
      ))}
    </div>
  );
}

export default function SimulationView({ research }) {
  const [playerSort, setPlayerSort] = useState("sim_mean");
  const [playerDirection, setPlayerDirection] = useState("desc");
  const [playerLimit, setPlayerLimit] = useState("24");
  const [positionFilter, setPositionFilter] = useState("ALL");
  const [salaryBand, setSalaryBand] = useState("all");
  const [teamFilter, setTeamFilter] = useState("ALL");
  const [nameFilter, setNameFilter] = useState("");
  const [lineupSort, setLineupSort] = useState("gpp_score");
  const [lineupLimit, setLineupLimit] = useState("6");

  const playerCards = Array.isArray(research?.player_cards) ? research.player_cards : [];
  const playerMap = buildPlayerMap(playerCards);
  const lineups = (Array.isArray(research?.lineups) ? research.lineups : []).map((lineup, index) =>
    summariseLineup(lineup, playerMap, index),
  );
  const positionOptions = buildPositionOptions(playerCards);
  const teamOptions = buildTeamOptions(playerCards);
  const salaryRule = SALARY_BANDS.find((band) => band.value === salaryBand) || SALARY_BANDS[0];

  const filteredPlayers = playerCards.filter((player) => {
    const matchesPosition = positionFilter === "ALL" || playerPositions(player).includes(positionFilter);
    const matchesSalary = salaryRule.matches(asNumber(player.salary));
    const matchesTeam = teamFilter === "ALL" || String(player.team).toUpperCase() === teamFilter;
    const matchesName = !nameFilter || normalizeText(player.name).includes(normalizeText(nameFilter));
    return matchesPosition && matchesSalary && matchesTeam && matchesName;
  });

  const sortedPlayers = [...filteredPlayers].sort((left, right) => compareValues(left, right, playerSort, playerDirection));
  const sortedLineups = [...lineups].sort((left, right) => compareValues(left, right, lineupSort, "desc"));

  const visiblePlayers = playerLimit === "all" ? sortedPlayers : sortedPlayers.slice(0, Number(playerLimit));
  const visibleLineups = lineupLimit === "all" ? sortedLineups : sortedLineups.slice(0, Number(lineupLimit));

  return (
    <div className="simulation-view">
      <section className="simulation-summary">
        <div className="simulation-summary__stats">
          <div className="simulation-stat">
            <span className="label">Slate type</span>
            <strong>{research?.slate_type || "Unknown"}</strong>
          </div>
          <div className="simulation-stat">
            <span className="label">Sim count</span>
            <strong>{asNumber(research?.sim_count).toLocaleString()}</strong>
          </div>
          <div className="simulation-stat">
            <span className="label">Player cards</span>
            <strong>{playerCards.length}</strong>
          </div>
          <div className="simulation-stat">
            <span className="label">Visible players</span>
            <strong>{filteredPlayers.length}</strong>
          </div>
        </div>

        {renderSignalSummary(playerCards, sortedLineups)}
      </section>

      <section className="simulation-section">
        <div className="simulation-section__header">
          <div>
            <div className="eyebrow">Player Sims</div>
            <h2>Rank and filter the board without leaving Sim View.</h2>
          </div>
          <div className="simulation-toolbar">
            <label className="simulation-toolbar__field">
              <span>Sort players</span>
              <select value={playerSort} onChange={(event) => setPlayerSort(event.target.value)}>
                {PLAYER_SORT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="simulation-toolbar__field">
              <span>Order</span>
              <select value={playerDirection} onChange={(event) => setPlayerDirection(event.target.value)}>
                <option value="desc">High to low</option>
                <option value="asc">Low to high</option>
              </select>
            </label>
            <label className="simulation-toolbar__field">
              <span>Position</span>
              <select value={positionFilter} onChange={(event) => setPositionFilter(event.target.value)}>
                {positionOptions.map((position) => (
                  <option key={position} value={position}>
                    {position === "ALL" ? "All positions" : position}
                  </option>
                ))}
              </select>
            </label>
            <label className="simulation-toolbar__field">
              <span>Salary</span>
              <select value={salaryBand} onChange={(event) => setSalaryBand(event.target.value)}>
                {SALARY_BANDS.map((band) => (
                  <option key={band.value} value={band.value}>
                    {band.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="simulation-toolbar__field">
              <span>Team</span>
              <select value={teamFilter} onChange={(event) => setTeamFilter(event.target.value)}>
                {teamOptions.map((team) => (
                  <option key={team} value={team}>
                    {team === "ALL" ? "All teams" : team}
                  </option>
                ))}
              </select>
            </label>
            <label className="simulation-toolbar__field">
              <span>Search</span>
              <input value={nameFilter} onChange={(event) => setNameFilter(event.target.value)} placeholder="Player name" />
            </label>
            <label className="simulation-toolbar__field">
              <span>Show</span>
              <select value={playerLimit} onChange={(event) => setPlayerLimit(event.target.value)}>
                <option value="24">Top 24</option>
                <option value="50">Top 50</option>
                <option value="all">All players</option>
              </select>
            </label>
          </div>
        </div>

        <div className="simulation-filter-bar">
          <span className="tag">{positionFilter === "ALL" ? "All positions" : positionFilter}</span>
          <span className="tag">{salaryRule.label}</span>
          <span className="tag">{teamFilter === "ALL" ? "All teams" : teamFilter}</span>
          {nameFilter ? <span className="tag">Search {nameFilter}</span> : null}
          <button
            type="button"
            className="filter-chip"
            onClick={() => {
              setPositionFilter("ALL");
              setSalaryBand("all");
              setTeamFilter("ALL");
              setNameFilter("");
              setPlayerDirection("desc");
              setPlayerSort("sim_mean");
            }}
          >
            Reset filters
          </button>
        </div>

        <div className="simulation-table-wrap">
          <table className="simulation-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Player</th>
                <th>Salary</th>
                <th>Sim Mean</th>
                <th>P10-P90</th>
                <th>Boom</th>
                <th>Bust</th>
                <th>Optimal</th>
                <th>Own</th>
                <th>Leverage</th>
              </tr>
            </thead>
            <tbody>
              {visiblePlayers.length ? (
                visiblePlayers.map((player, index) => (
                  <tr key={player.name}>
                    <td>{index + 1}</td>
                    <td>
                      <div className="simulation-player-cell">
                        <strong>{player.name}</strong>
                        <span>
                          {player.team} · {player.position}
                        </span>
                      </div>
                    </td>
                    <td>{formatSalary(player.salary)}</td>
                    <td>{formatPoints(player.sim_mean)}</td>
                    <td>{formatRange(player.p10, player.p90)}</td>
                    <td>{formatPercent(player.boom_pct)}</td>
                    <td>{formatPercent(player.bust_pct)}</td>
                    <td>{formatPercent(player.optimal_pct)}</td>
                    <td>{formatOwn(player.proj_own)}</td>
                    <td>{formatPoints(player.leverage)}</td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan="10">
                    <div className="empty-state">No players match the current filters.</div>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="simulation-section">
        <div className="simulation-section__header">
          <div>
            <div className="eyebrow">Lineup Sims</div>
            <h2>See the shell, the upside, and the weak link in one pass.</h2>
          </div>
          <div className="simulation-toolbar">
            <label className="simulation-toolbar__field">
              <span>Sort lineups</span>
              <select value={lineupSort} onChange={(event) => setLineupSort(event.target.value)}>
                {LINEUP_SORT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <label className="simulation-toolbar__field">
              <span>Show</span>
              <select value={lineupLimit} onChange={(event) => setLineupLimit(event.target.value)}>
                <option value="3">Top 3</option>
                <option value="6">Top 6</option>
                <option value="all">All lineups</option>
              </select>
            </label>
          </div>
        </div>

        <div className="simulation-lineup-grid">
          {visibleLineups.map((lineup, index) => (
            <article key={lineup.id} className="simulation-lineup-card">
              <header className="simulation-lineup-card__header">
                <div>
                  <div className="eyebrow">Lineup {index + 1}</div>
                  <h3>{lineup.archetype || "Unnamed shell"}</h3>
                  <p>{lineup.stack || "No stack summary recorded."}</p>
                </div>
                <div className="tag-list">
                  <span className="tag">GPP {formatPoints(lineup.gpp_score)}</span>
                  <span className="tag">Mean {formatPoints(lineup.sim_mean)}</span>
                  <span className="tag">300+ {formatPercent(lineup.p_gt_300)}</span>
                </div>
              </header>

              <div className="simulation-lineup-card__metrics">
                <div className="simulation-metric">
                  <span className="label">Range</span>
                  <strong>{formatRange(lineup.range_low, lineup.range_high)}</strong>
                </div>
                <div className="simulation-metric">
                  <span className="label">Salary left</span>
                  <strong>{formatSalary(lineup.salary_left)}</strong>
                </div>
                <div className="simulation-metric">
                  <span className="label">Avg leverage</span>
                  <strong>{formatPoints(lineup.leverage_avg)}</strong>
                </div>
                <div className="simulation-metric">
                  <span className="label">Avg bust</span>
                  <strong>{formatPercent(lineup.bust_avg)}</strong>
                </div>
              </div>

              <div className="simulation-lineup-card__signals">
                <div className="simulation-callout simulation-callout--good">
                  <span className="label">Strongest signal</span>
                  <strong>{lineup.topSignal}</strong>
                </div>
                <div className="simulation-callout simulation-callout--warn">
                  <span className="label">Weakest assumption</span>
                  <strong>{lineup.weakLink}</strong>
                </div>
              </div>

              <div className="simulation-roster">
                {(lineup.slot_assignment ? Object.entries(lineup.slot_assignment) : []).map(([slot, name]) => {
                  const player = playerMap.get(name);
                  return (
                    <div key={`${lineup.id}-${slot}`} className="simulation-roster__slot">
                      <span className="simulation-roster__slot-name">{slot}</span>
                      <strong>{name}</strong>
                      <span>
                        {player ? `${player.team} · ${formatPoints(player.sim_mean)} sim · ${formatPercent(player.boom_pct)} boom` : "Missing player card"}
                      </span>
                    </div>
                  );
                })}
              </div>
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
