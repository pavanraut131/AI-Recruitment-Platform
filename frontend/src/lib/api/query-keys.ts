import type { QueryParams } from "./client"

/**
 * TanStack Query keys, one factory per resource (ADR 0007).
 *
 * Keys are hierarchical arrays, so a prefix invalidates everything below it:
 * `campaigns.all` → every campaign query, `campaigns.detail(id)` → that
 * campaign and its stats, `applications.campaignLists(campaignId)` →
 * every filtered page of one campaign's applications. List params are the request's query
 * parameters, kept as one object at the end of the key: Query hashes keys
 * structurally, so `{page: 2, q: "a"}` and `{q: "a", page: 2}` are the same key.
 *
 * Use these everywhere (queries, `setQueryData`, invalidation); never write a
 * key by hand.
 */

export type CampaignListParams = QueryParams<"listCampaigns">
export type ApplicationListParams = QueryParams<"listCampaignApplications">
export type ResumeListParams = QueryParams<"listCampaignResumes">
export type PeopleListParams = QueryParams<"listPeople">
export type TalentSearchParams = QueryParams<"searchTalent">
export type HomeParams = QueryParams<"getHome">
export type StatsParams = QueryParams<"getStats">
export type ClientListParams = QueryParams<"listClients">
export type TeamPageParams = QueryParams<"listMembers">
export type AgentRunListParams = QueryParams<"listAgentRuns">
export type DecisionLogParams = QueryParams<"getDecisionLog">

// Each factory spreads its own root constant (not `campaigns.all`), so the
// object's type does not depend on itself.
const CAMPAIGNS = ["campaigns"] as const
const campaigns = {
  all: CAMPAIGNS,
  lists: () => [...CAMPAIGNS, "list"] as const,
  list: (params: CampaignListParams = {}) => [...CAMPAIGNS, "list", params] as const,
  details: () => [...CAMPAIGNS, "detail"] as const,
  detail: (campaignId: string) => [...CAMPAIGNS, "detail", campaignId] as const,
  /** Below the campaign's detail key: invalidating the campaign refreshes its stats too. */
  stats: (campaignId: string) => [...CAMPAIGNS, "detail", campaignId, "stats"] as const,
  /** What the campaign's candidates are judged on (its brief), also below the detail key. */
  brief: (campaignId: string) => [...CAMPAIGNS, "detail", campaignId, "brief"] as const,
}

const APPLICATIONS = ["applications"] as const
const applications = {
  all: APPLICATIONS,
  /** Every list (any campaign, any filters). */
  lists: () => [...APPLICATIONS, "list"] as const,
  /** Every list of one campaign, whatever its filters. */
  campaignLists: (campaignId: string) => [...APPLICATIONS, "list", campaignId] as const,
  list: (campaignId: string, params: ApplicationListParams = {}) =>
    [...APPLICATIONS, "list", campaignId, params] as const,
  details: () => [...APPLICATIONS, "detail"] as const,
  detail: (applicationId: string) => [...APPLICATIONS, "detail", applicationId] as const,
  /** What a campaign's rescore would do (E7-05): every selection of one campaign. */
  rescores: (campaignId: string) => [...APPLICATIONS, "rescore", campaignId] as const,
  rescore: (campaignId: string, ids: readonly string[] = []) => [...APPLICATIONS, "rescore", campaignId, ids] as const,
}

const RESUMES = ["resumes"] as const
const resumes = {
  all: RESUMES,
  lists: () => [...RESUMES, "list"] as const,
  campaignLists: (campaignId: string) => [...RESUMES, "list", campaignId] as const,
  list: (campaignId: string, params: ResumeListParams = {}) => [...RESUMES, "list", campaignId, params] as const,
}

const PEOPLE = ["people"] as const
const people = {
  all: PEOPLE,
  lists: () => [...PEOPLE, "list"] as const,
  list: (params: PeopleListParams = {}) => [...PEOPLE, "list", params] as const,
  /** `GET /talent/search` (E6-06): below `people`, so whatever refreshes the people refreshes a search too. */
  search: (params: TalentSearchParams) => [...PEOPLE, "search", params] as const,
  details: () => [...PEOPLE, "detail"] as const,
  detail: (personId: string) => [...PEOPLE, "detail", personId] as const,
}

/** `GET /home`: the Home screen's aggregate, for all clients or the chosen one (`client_id`, E2-10). */
const HOME = ["home"] as const
const home = {
  all: HOME,
  detail: (params: HomeParams = {}) => [...HOME, params] as const,
}

/** `GET /stats`: workspace-wide counts, for all clients or the chosen one (`client_id`, E2-10). */
const STATS = ["stats"] as const
const stats = {
  all: STATS,
  detail: (params: StatsParams = {}) => [...STATS, params] as const,
}

/**
 * `GET /clients` (E2-06): the agency's clients the user may see. The pickers
 * (the shell's switcher, the campaign forms) read one list of every client;
 * Settings → Clients pages through its own filtered lists.
 */
const CLIENTS = ["clients"] as const
const clients = {
  all: CLIENTS,
  lists: () => [...CLIENTS, "list"] as const,
  list: (params: ClientListParams = {}) => [...CLIENTS, "list", params] as const,
}

/** `GET /team/members` and `GET /team/invitations` (E2-07): Settings → Team. */
const TEAM = ["team"] as const
const team = {
  all: TEAM,
  members: (params: TeamPageParams = {}) => [...TEAM, "members", params] as const,
  invitations: (params: TeamPageParams = {}) => [...TEAM, "invitations", params] as const,
}

/**
 * The rediscovery agent's runs (EPIC-06-08 §9, E8-06): a campaign's runs
 * (`GET /campaigns/{id}/agent-runs`) and one run's detail
 * (`GET /agent-runs/{id}`). `progress` holds the last `agent_run_update` of a
 * run (the candidates being checked, which the run itself does not carry);
 * nothing fetches it, the campaign's event stream writes it.
 */
const AGENT_RUNS = ["agent-runs"] as const
const agentRuns = {
  all: AGENT_RUNS,
  campaignLists: (campaignId: string) => [...AGENT_RUNS, "list", campaignId] as const,
  list: (campaignId: string, params: AgentRunListParams = {}) => [...AGENT_RUNS, "list", campaignId, params] as const,
  details: () => [...AGENT_RUNS, "detail"] as const,
  detail: (runId: string) => [...AGENT_RUNS, "detail", runId] as const,
  progress: (runId: string) => [...AGENT_RUNS, "progress", runId] as const,
}

/** `GET /decision-log` (E7-07): Settings → Decision log, a page of it per filter. */
const DECISION_LOG = ["decision-log"] as const
const decisionLog = {
  all: DECISION_LOG,
  list: (params: DecisionLogParams = {}) => [...DECISION_LOG, params] as const,
}

/** `GET /agency`: the active agency's name and slug (Settings → Agency). */
const agency = {
  all: ["agency"] as const,
}

/**
 * `GET /me`: the signed-in user, their agencies and the active one (EPIC-02
 * §9.4). The auth gate loads it; signing in, out or switching agency clears
 * the whole cache instead of invalidating it.
 */
const me = {
  all: ["me"] as const,
}

/** `GET /auth/providers`: the Google / Microsoft sign-in this deployment offers (E2-08). */
const authProviders = {
  all: ["auth-providers"] as const,
}

export const queryKeys = {
  campaigns,
  applications,
  resumes,
  people,
  home,
  stats,
  clients,
  team,
  agentRuns,
  decisionLog,
  agency,
  me,
  authProviders,
} as const
