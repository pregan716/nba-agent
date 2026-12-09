export const teamIds = {
  BOS: "1610612738",
  DEN: "1610612743",
  LAL: "1610612747",
  MEM: "1610612763",
  NYK: "1610612752",
  OKC: "1610612760",
  ORL: "1610612753",
  SAC: "1610612758",
  WAS: "1610612764",
} as const;
export const teamNames = {
  BOS: "Boston Celtics",
  DEN: "Denver Nuggets",
  LAL: "Los Angeles Lakers",
  MEM: "Memphis Grizzlies",
  NYK: "New York Knicks",
  OKC: "Oklahoma City Thunder",
  ORL: "Orlando Magic",
  SAC: "Sacramento Kings",
  WAS: "Washington Wizards",
} as const;
export type Team = keyof typeof teamIds;
export const developmentTeams: Team[] = ["BOS", "OKC", "WAS"];
export const expansionTeams: Team[] = ["LAL", "NYK", "SAC", "ORL"];
export const teams = Object.keys(teamIds) as Team[];
export function teamCode(id: string) {
  const team = teams.find((t) => teamIds[t] === id);
  if (!team) throw Error("Unknown experiment team: " + id);
  return team;
}
