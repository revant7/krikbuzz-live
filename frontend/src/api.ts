export type JsonObject = Record<string, unknown>

export type Match = {
  id: string | number
  status?: string
  team1?: string
  team2?: string
  team1Short?: string
  team2Short?: string
  score1?: string
  score2?: string
  overs?: string
  venue?: string
  description?: string
  [key: string]: unknown
}

export type Ball = {
  seq: number
  innings?: number
  over?: number
  ball?: number
  batter?: string
  bowler?: string
  runs?: number
  runs_bat?: number
  extras?: number
  wicket?: boolean
  legal?: boolean
  wickets?: number
  commentary?: string
  [key: string]: unknown
}

declare global {
  interface Window {
    KRIKBUZZ_CONFIG?: {
      apiBaseUrl?: string
      wsBaseUrl?: string
    }
  }
}

const runtimeConfig = typeof window === 'undefined' ? undefined : window.KRIKBUZZ_CONFIG
export const API_BASE = (runtimeConfig?.apiBaseUrl || import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')
export const WS_BASE = (runtimeConfig?.wsBaseUrl || import.meta.env.VITE_WS_BASE_URL || API_BASE.replace(/^http/, 'ws')).replace(/\/$/, '')

const tokenKey = 'krikbuzz-token'

function getToken() {
  return localStorage.getItem(tokenKey)
}

export function saveToken(token: string) {
  localStorage.setItem(tokenKey, token)
}

export function clearToken() {
  localStorage.removeItem(tokenKey)
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, { ...options, headers })
  } catch {
    throw new Error('Cannot reach Krikbuzz. Check your connection and API URL.')
  }
  if (!response.ok) {
    let message = `Request failed (${response.status})`
    try {
      const data = await response.json() as JsonObject
      message = String(data.detail ?? data.message ?? message)
    } catch {
      // Keep the status fallback for non-JSON error responses.
    }
    throw new Error(message)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export async function getMatches() {
  const data = await request<unknown>('/api/matches')
  if (Array.isArray(data)) return data as Match[]
  if (data && typeof data === 'object') {
    const items = (data as JsonObject).matches ?? (data as JsonObject).items
    if (Array.isArray(items)) return items as Match[]
  }
  return []
}

export async function getBalls(matchId: string | number, since: number) {
  const data = await request<unknown>(`/api/matches/${encodeURIComponent(matchId)}/balls?since=${since}`)
  if (Array.isArray(data)) return data as Ball[]
  if (data && typeof data === 'object') {
    const items = (data as JsonObject).balls ?? (data as JsonObject).items
    if (Array.isArray(items)) return items as Ball[]
  }
  return []
}

export function matchText(match: Match, ...keys: string[]) {
  for (const key of keys) {
    const value = match[key]
    if (typeof value === 'string' || typeof value === 'number') return String(value)
  }
  return ''
}

export function teamNames(match: Match): [string, string] {
  const label = (value: unknown) => {
    if (value && typeof value === 'object') {
      const team = value as JsonObject
      return String(team.name ?? team.short_name ?? team.shortName ?? 'Team')
    }
    return String(value || '')
  }
  const home = match.home_team ?? match.team1 ?? match.team_a ?? match.teamA ?? match.first_innings_team ?? match.team1_name
  const away = match.away_team ?? match.team2 ?? match.team_b ?? match.teamB ?? match.second_innings_team ?? match.team2_name
  return [label(home) || 'Team One', label(away) || 'Team Two']
}

export function scoreText(match: Match, balls: Ball[], innings: number) {
  const inningBalls = balls.filter(ball => (ball.innings ?? 1) === innings)
  const latestBall = inningBalls[inningBalls.length - 1]
  if (latestBall && typeof latestBall.score === 'number') {
    const wickets = Number(latestBall.wickets ?? 0)
    const legalBalls = Number(latestBall.legal_balls ?? 0)
    return `${latestBall.score}/${wickets} (${Math.floor(legalBalls / 6)}.${legalBalls % 6})`
  }
  const inningsScores = match.innings_scores
  if (Array.isArray(inningsScores)) {
    const saved = inningsScores.find(value =>
      value && typeof value === 'object' && Number((value as JsonObject).innings) === innings,
    ) as JsonObject | undefined
    if (saved && (typeof saved.score === 'number' || typeof saved.score === 'string')) {
      const overs = typeof saved.overs === 'string' ? ` (${saved.overs})` : ''
      return `${saved.score}/${saved.wickets ?? 0}${overs}`
    }
  }
  const direct = match[`score${innings}`] ?? match[`team${innings}_score`] ?? match[`innings${innings}_score`]
  if (typeof direct === 'string' || typeof direct === 'number') return String(direct)
  if (direct && typeof direct === 'object') {
    const score = direct as JsonObject
    const runs = score.runs ?? score.total_runs
    const wickets = score.wickets ?? score.total_wickets
    const overs = score.overs ?? score.over
    if (runs !== undefined) return `${runs}/${wickets ?? 0}${overs !== undefined ? ` (${overs})` : ''}`
  }
  if (!inningBalls.length) return '—'
  const runs = inningBalls.reduce((sum, ball) => sum + (Number(ball.runs ?? Number(ball.runs_bat ?? 0) + Number(ball.extras ?? 0)) || 0), 0)
  const wickets = inningBalls.reduce((sum, ball) => sum + Number(ball.wicket === true), 0)
  const legal = inningBalls.filter(ball => typeof ball.legal === 'boolean'
    ? ball.legal
    : !ball.extra && !ball.is_extra && !['wide', 'no_ball'].includes(String(ball.extra_type)),
  ).length
  return `${runs}/${wickets} (${Math.floor(legal / 6)}.${legal % 6})`
}

export function asBall(value: unknown): Ball | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as JsonObject
  const envelope = raw.data && typeof raw.data === 'object' ? raw.data as JsonObject : raw
  const source = (envelope.ball && typeof envelope.ball === 'object' ? envelope.ball : envelope) as JsonObject
  const sequence = Number(source.seq ?? source.sequence ?? source.id)
  if (!Number.isFinite(sequence)) return null
  return { ...source, seq: sequence } as Ball
}

export function cacheKey(matchId: string | number) {
  return `krikbuzz-scorecard-${matchId}`
}
