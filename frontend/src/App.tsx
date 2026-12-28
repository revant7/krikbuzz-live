import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity, ArrowDown, ArrowUpRight, AudioLines, BadgeCheck, Bell, ChevronDown,
  CircleHelp, Clock3, Flame, Globe2, LoaderCircle, LockKeyhole, MessageCircle,
  Mic, MicOff, Radio, Send, Shield, Sparkles, Trophy, UserRound, Volume2, Wifi,
  WifiOff, X,
} from 'lucide-react'
import {
  asBall, Ball, cacheKey, clearToken, getBalls, getMatches, Match, matchText,
  request, saveToken, scoreText, teamNames, WS_BASE,
} from './api'

type Tab = 'live' | 'scorecard' | 'fans'
type Notice = { kind: 'error' | 'success'; text: string } | null
type ChatLine = { name: string; text: string; own?: boolean }
type LeaderboardRow = { rank: number; user_id: number; name: string; points: number }
type PredictionBucket = '0-5' | '6-10' | '11+'
type SpeechRecognitionLike = {
  start: () => void
  stop: () => void
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null
  onerror: (() => void) | null
  onend: (() => void) | null
}

const CACHE_KEY = 'krikbuzz-match-list'

function shortName(name: string) {
  const parts = name.trim().split(/\s+/)
  return parts.length > 1 ? parts.map(part => part[0]).join('').slice(0, 3).toUpperCase() : name.slice(0, 3).toUpperCase()
}

function ballLabel(ball: Ball) {
  const over = Number(ball.over ?? 0)
  const delivery = Number(ball.ball ?? 0)
  return Number.isFinite(over) && Number.isFinite(delivery) ? `${over}.${delivery}` : '—'
}

function safeBallText(ball: Ball) {
  const commentary = ball.commentary as unknown
  if (commentary && typeof commentary === 'object') {
    const detail = commentary as Record<string, unknown>
    return String(detail.text ?? detail.commentary ?? detail.description ?? detail.message ?? 'Ball update')
  }
  return String(commentary ?? ball.commentary_text ?? ball.description ?? ball.event ?? ball.note ?? `${ball.batter || 'Batter'} scored ${ball.runs ?? 0}`)
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}

function tokenRole(token: string) {
  try {
    const payload = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))) as Record<string, unknown>
    return String(payload.role ?? payload.user_role ?? '')
  } catch {
    return ''
  }
}

export default function App() {
  const [matches, setMatches] = useState<Match[]>(() => {
    try {
      const stored = localStorage.getItem(CACHE_KEY)
      return stored ? JSON.parse(stored) as Match[] : []
    } catch {
      return []
    }
  })
  const [selectedId, setSelectedId] = useState<string | number | null>(() => matches[0]?.id ?? null)
  const [balls, setBalls] = useState<Ball[]>([])
  const [ballSyncVersion, setBallSyncVersion] = useState(0)
  const [tab, setTab] = useState<Tab>('live')
  const [scorecardInnings, setScorecardInnings] = useState(1)
  const [loadingMatches, setLoadingMatches] = useState(!matches.length)
  const [loadingBalls, setLoadingBalls] = useState(false)
  const [ballsError, setBallsError] = useState('')
  const [connected, setConnected] = useState(false)
  const [offline, setOffline] = useState(!navigator.onLine)
  const [notice, setNotice] = useState<Notice>(null)
  const [authOpen, setAuthOpen] = useState(false)
  const [authMode, setAuthMode] = useState<'login' | 'signup'>('login')
  const [userName, setUserName] = useState(localStorage.getItem('krikbuzz-user') || '')
  const [userRole, setUserRole] = useState(localStorage.getItem('krikbuzz-role') || '')
  const [authBusy, setAuthBusy] = useState(false)
  const [predictionBucket, setPredictionBucket] = useState<PredictionBucket>('6-10')
  const [predictionBusy, setPredictionBusy] = useState(false)
  const [predictionMessage, setPredictionMessage] = useState('')
  const [leaderboard, setLeaderboard] = useState<LeaderboardRow[] | null>(null)
  const [leaderboardBusy, setLeaderboardBusy] = useState(false)
  const [leaderboardError, setLeaderboardError] = useState('')
  const [chatInput, setChatInput] = useState('')
  const [chatMessages, setChatMessages] = useState<ChatLine[]>([])
  const [chatBusy, setChatBusy] = useState(false)
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState('')
  const [askBusy, setAskBusy] = useState(false)
  const [simulateBusy, setSimulateBusy] = useState(false)
  const [listening, setListening] = useState(false)
  const [activeVoice, setActiveVoice] = useState<'chat' | 'ask' | null>(null)
  const socketRef = useRef<WebSocket | null>(null)
  const ballsRef = useRef<Ball[]>([])
  const retryDelayRef = useRef(1000)
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null)

  const match = matches.find(item => String(item.id) === String(selectedId)) || matches[0]
  const [teamOne, teamTwo] = match ? teamNames(match) : ['Team One', 'Team Two']
  const latestSequence = useMemo(() => balls.reduce((highest, ball) => Math.max(highest, ball.seq), 0), [balls])
  const overText = match ? matchText(match, 'overs', 'over', 'current_over') : ''
  const matchState = match ? matchText(match, 'status', 'state', 'match_status') : ''
  const reportedInnings = Number(match?.innings ?? match?.current_innings ?? 1)
  const latestBallInnings = Number(balls[balls.length - 1]?.innings ?? 1)
  const activeInnings = Math.max(
    Number.isFinite(reportedInnings) ? reportedInnings : 1,
    Number.isFinite(latestBallInnings) ? latestBallInnings : 1,
  )
  const activeInningsBalls = balls.filter(ball => (ball.innings ?? 1) === activeInnings)
  const selectedInningsBalls = balls.filter(ball => (ball.innings ?? 1) === scorecardInnings)
  const lastInningsBall = activeInningsBalls[activeInningsBalls.length - 1]
  const inningsRecords = Array.isArray(match?.innings_scores)
    ? match.innings_scores as Array<Record<string, unknown>>
    : []
  const inningsStats = Array.isArray(match?.innings_scores)
    ? match.innings_scores.find(value =>
      value && typeof value === 'object' && Number((value as Record<string, unknown>).innings) === activeInnings,
    ) as Record<string, unknown> | undefined
    : undefined
  const firstInningsRecord = inningsRecords.find(value => Number(value.innings) === 1)
  const secondInningsRecord = inningsRecords.find(value => Number(value.innings) === 2)
  const recordedLegalBalls = Number(inningsStats?.legal_balls ?? 0)
  const predictionOver = lastInningsBall
    ? Number(lastInningsBall.over ?? 1) + 1
    : recordedLegalBalls > 0 ? Math.floor((recordedLegalBalls - 1) / 6) + 2 : 1
  const isAdmin = userRole.toLowerCase() === 'admin'

  const notify = useCallback((kind: 'error' | 'success', text: string) => {
    setNotice({ kind, text })
    window.setTimeout(() => setNotice(null), 4500)
  }, [])

  const appendChat = useCallback((line: ChatLine) => {
    setChatMessages(current => {
      const duplicate = current.slice(-4).some(item => item.name === line.name && item.text === line.text)
      return duplicate ? current : [...current, line].slice(-20)
    })
  }, [])

  useEffect(() => {
    const online = () => setOffline(false)
    const offlineEvent = () => setOffline(true)
    window.addEventListener('online', online)
    window.addEventListener('offline', offlineEvent)
    return () => {
      window.removeEventListener('online', online)
      window.removeEventListener('offline', offlineEvent)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    let lastError = ''
    const refreshMatches = () => {
      getMatches().then(data => {
        if (cancelled) return
        setMatches(data)
        localStorage.setItem(CACHE_KEY, JSON.stringify(data))
        setSelectedId(current => current !== null && data.some(item => String(item.id) === String(current)) ? current : data[0]?.id ?? null)
        const staleCacheIds = data.filter(item => {
          const serverSequence = Number(item.last_seq)
          if (!Number.isFinite(serverSequence)) return false
          try {
            const saved = localStorage.getItem(cacheKey(item.id))
            const cachedBalls = saved ? JSON.parse(saved) as Ball[] : []
            const cachedSequence = cachedBalls.reduce((max, ball) => Math.max(max, ball.seq), 0)
            return cachedSequence > serverSequence
          } catch {
            return false
          }
        }).map(item => String(item.id))
        staleCacheIds.forEach(id => {
          const staleMatch = data.find(item => String(item.id) === id)
          if (staleMatch) localStorage.removeItem(cacheKey(staleMatch.id))
        })
        const activeMatchId = selectedId !== null && data.some(item => String(item.id) === String(selectedId))
          ? String(selectedId)
          : String(data[0]?.id ?? '')
        if (staleCacheIds.includes(activeMatchId)) {
          ballsRef.current = []
          setBalls([])
          setBallSyncVersion(version => version + 1)
        }
        setLoadingMatches(false)
        lastError = ''
      }).catch(error => {
        if (!cancelled) {
          setLoadingMatches(false)
          const message = errorText(error)
          if (message !== lastError) notify('error', message)
          lastError = message
        }
      })
    }
    refreshMatches()
    const refreshTimer = window.setInterval(refreshMatches, 10000)
    return () => {
      cancelled = true
      window.clearInterval(refreshTimer)
    }
  }, [notify, selectedId])

  useEffect(() => {
    if (!match) {
      setBalls([])
      return
    }
    setLeaderboard(null)
    setBallsError('')
    const key = cacheKey(match.id)
    let cancelled = false
    try {
      const saved = localStorage.getItem(key)
      const parsed = saved ? JSON.parse(saved) as Ball[] : []
      ballsRef.current = parsed
      setBalls(parsed)
    } catch {
      ballsRef.current = []
      setBalls([])
    }
    setLoadingBalls(true)
    let retryTimer: number | null = null
    let pollTimer: number | null = null
    let currentSocket: WebSocket | null = null
    const cachedSequence = ballsRef.current.reduce((max, ball) => Math.max(max, ball.seq), 0)
    const serverSequence = Number(match.last_seq)
    const initialSince = cachedSequence > 0
      ? cachedSequence
      : Number.isFinite(serverSequence) ? Math.max(0, serverSequence - 120) : 0

    const applyIncoming = (rawBalls: Ball[]) => {
      if (!rawBalls.length) return
      setBalls(previous => {
        const bySequence = new Map(previous.map(ball => [ball.seq, ball]))
        rawBalls.forEach(ball => bySequence.set(ball.seq, ball))
        const next = [...bySequence.values()].sort((a, b) => a.seq - b.seq).slice(-120)
        ballsRef.current = next
        try { localStorage.setItem(key, JSON.stringify(next)) } catch { /* Storage may be full. */ }
        return next
      })
    }

    const refreshBalls = () => {
      const since = Math.max(initialSince, ballsRef.current.reduce((max, ball) => Math.max(max, ball.seq), 0))
      getBalls(match.id, since)
        .then(data => {
          if (!cancelled) {
            applyIncoming(data)
            setBallsError('')
            setLoadingBalls(false)
          }
        })
        .catch(error => { if (!cancelled) { setBallsError(errorText(error)); setLoadingBalls(false) } })
    }

    const connect = () => {
      if (cancelled) return
      const since = Math.max(initialSince, ballsRef.current.reduce((max, ball) => Math.max(max, ball.seq), 0))
      const socket = new WebSocket(`${WS_BASE}/ws?matchId=${encodeURIComponent(String(match.id))}&since=${since}`)
      currentSocket = socket
      socketRef.current = socket
      socket.onopen = () => {
        if (cancelled) return socket.close()
        setConnected(true)
        retryDelayRef.current = 1000
      }
      socket.onmessage = event => {
        try {
          const data: unknown = JSON.parse(String(event.data))
          if (!data || typeof data !== 'object') return
          const envelope = data as Record<string, unknown>
          const payload = envelope.data && typeof envelope.data === 'object'
            ? envelope.data as Record<string, unknown>
            : envelope
          const type = String(envelope.type ?? payload.type ?? '')
          if (type === 'ball' || (!type && ('seq' in payload || 'sequence' in payload))) {
            const ball = asBall(data)
            if (ball) applyIncoming([ball])
            return
          }
          if (type === 'commentary') {
            const sequence = Number(payload.ball_seq ?? payload.seq ?? payload.sequence)
            const rawCommentary = payload.commentary ?? payload.text ?? payload.message
            const commentary = rawCommentary && typeof rawCommentary === 'object'
              ? String((rawCommentary as Record<string, unknown>).text ?? (rawCommentary as Record<string, unknown>).commentary ?? (rawCommentary as Record<string, unknown>).message ?? 'Ball update')
              : rawCommentary
            if (Number.isFinite(sequence) && commentary !== undefined) {
              const existing = ballsRef.current.find(item => item.seq === sequence)
              if (existing) applyIncoming([{ ...existing, commentary: String(commentary) }])
            }
            return
          }
          if (type === 'chat') {
            const nestedMessage = payload.chat ?? (typeof payload.message === 'object' ? payload.message : undefined)
            const message = nestedMessage && typeof nestedMessage === 'object'
              ? nestedMessage as Record<string, unknown>
              : payload
            const user = message.user && typeof message.user === 'object'
              ? message.user as Record<string, unknown>
              : {}
            const text = message.text ?? (typeof message.message === 'string' ? message.message : undefined) ?? (typeof payload.message === 'string' ? payload.message : undefined)
            if (typeof text === 'string' && text.trim()) {
              const name = String(message.name ?? message.user_name ?? message.username ?? user.name ?? 'Fan')
              appendChat({
                name,
                text,
                own: Boolean(userName && name === userName),
              })
            }
          }
        } catch {
          // Ignore malformed messages and keep the stream available.
        }
      }
      socket.onerror = () => socket.close()
      socket.onclose = () => {
        if (socketRef.current === socket) socketRef.current = null
        if (cancelled) return
        setConnected(false)
        const delay = retryDelayRef.current
        retryDelayRef.current = Math.min(delay * 2, 30000)
        retryTimer = window.setTimeout(connect, delay)
      }
    }

    refreshBalls()
    connect()
    pollTimer = window.setInterval(refreshBalls, 15000)
    return () => {
      cancelled = true
      if (retryTimer) window.clearTimeout(retryTimer)
      if (pollTimer) window.clearInterval(pollTimer)
      currentSocket?.close()
      if (socketRef.current === currentSocket) socketRef.current = null
      setConnected(false)
    }
  }, [appendChat, ballSyncVersion, match?.id, userName])

  useEffect(() => {
    if (!match) {
      setChatMessages([])
      return
    }
    let cancelled = false
    setChatMessages([])
    request<unknown>(`/api/matches/${encodeURIComponent(String(match.id))}/chat`)
      .then(data => {
        if (!cancelled && Array.isArray(data)) {
          data.forEach(item => {
            if (item && typeof item === 'object') {
              const line = item as Record<string, unknown>
              if (typeof line.text === 'string') {
                appendChat({ name: String(line.name ?? 'Fan'), text: line.text })
              }
            }
          })
        }
      })
      .catch(error => {
        if (!cancelled) notify('error', errorText(error))
      })
    return () => { cancelled = true }
  }, [appendChat, match?.id, notify])

  useEffect(() => () => {
    recognitionRef.current?.stop()
  }, [])

  useEffect(() => {
    if (!authOpen) return
    const previousFocus = document.activeElement as HTMLElement | null
    const firstInput = document.querySelector<HTMLInputElement>('.auth-modal input')
    firstInput?.focus()
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setAuthOpen(false)
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      previousFocus?.focus()
    }
  }, [authOpen])

  const handleAuth = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setAuthBusy(true)
    const form = new FormData(event.currentTarget)
    const name = String(form.get('name') || '')
    const email = String(form.get('email') || '')
    const password = String(form.get('password') || '')
    try {
      const path = authMode === 'signup' ? '/api/auth/signup' : '/api/auth/login'
      const response = await request<Record<string, any>>(path, {
        method: 'POST',
        body: JSON.stringify(authMode === 'signup' ? { name, email, password } : { email, password }),
      })
      const token = response.access_token ?? response.token
      if (typeof token !== 'string') throw new Error('The server did not return an access token.')
      saveToken(token)
      const account = response.user && typeof response.user === 'object' ? response.user : response
      const displayName = String(account.name ?? account.username ?? email.split('@')[0])
      const role = String(account.role ?? response.role ?? tokenRole(token))
      localStorage.setItem('krikbuzz-user', displayName)
      localStorage.setItem('krikbuzz-role', role)
      setUserName(displayName)
      setUserRole(role)
      setAuthOpen(false)
      notify('success', authMode === 'signup' ? 'Your account is ready.' : 'You’re signed in.')
    } catch (error) {
      notify('error', errorText(error))
    } finally {
      setAuthBusy(false)
    }
  }

  const submitPrediction = async () => {
    if (!match) return
    if (!userName) { setAuthMode('login'); setAuthOpen(true); return }
    setPredictionBusy(true)
    setPredictionMessage('')
    try {
      const response = await request<Record<string, unknown>>(`/api/matches/${encodeURIComponent(String(match.id))}/predictions`, {
        method: 'POST',
        body: JSON.stringify({ innings: activeInnings, over: predictionOver, bucket: predictionBucket }),
      })
      setPredictionMessage(String(response.message ?? response.detail ?? 'Prediction locked in. Good luck!'))
    } catch (error) {
      setPredictionMessage(errorText(error))
    } finally {
      setPredictionBusy(false)
    }
  }

  const submitChat = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!match || !chatInput.trim()) return
    if (!userName) { setAuthMode('login'); setAuthOpen(true); return }
    setChatBusy(true)
    const text = chatInput.trim()
    try {
      const response = await request<Record<string, unknown>>(`/api/matches/${encodeURIComponent(String(match.id))}/chat`, {
        method: 'POST',
        body: JSON.stringify({ text }),
      })
      appendChat({ name: userName, text: String(response.text ?? response.message ?? text), own: true })
      setChatInput('')
    } catch (error) {
      notify('error', errorText(error))
    } finally {
      setChatBusy(false)
    }
  }

  const submitQuestion = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!match || !question.trim()) return
    setAskBusy(true)
    setAnswer('')
    try {
      const response = await request<Record<string, unknown>>(`/api/matches/${encodeURIComponent(String(match.id))}/ask`, {
        method: 'POST',
        body: JSON.stringify({ question: question.trim() }),
      })
      setAnswer(String(response.answer ?? response.response ?? response.message ?? 'No answer was returned.'))
    } catch (error) {
      setAnswer(errorText(error))
    } finally {
      setAskBusy(false)
    }
  }

  const simulateBall = async () => {
    if (!match) return
    setSimulateBusy(true)
    try {
      await request(`/api/matches/${encodeURIComponent(String(match.id))}/simulate`, {
        method: 'POST',
      })
      notify('success', 'Match simulation triggered.')
    } catch (error) {
      notify('error', errorText(error))
    } finally {
      setSimulateBusy(false)
    }
  }

  const showLeaderboard = async () => {
    if (!match) return
    setLeaderboardBusy(true)
    setLeaderboardError('')
    try {
      const data = await request<unknown>(`/api/matches/${encodeURIComponent(String(match.id))}/leaderboard`)
      if (!Array.isArray(data)) throw new Error('The server returned an invalid leaderboard.')
      setLeaderboard(data as LeaderboardRow[])
    } catch (error) {
      setLeaderboardError(errorText(error))
      setLeaderboard(null)
    } finally {
      setLeaderboardBusy(false)
    }
  }

  const startVoice = (target: 'chat' | 'ask') => {
    const speechWindow = window as Window & {
      SpeechRecognition?: new () => SpeechRecognitionLike
      webkitSpeechRecognition?: new () => SpeechRecognitionLike
    }
    const SpeechRecognition = speechWindow.SpeechRecognition ?? speechWindow.webkitSpeechRecognition
    if (!SpeechRecognition) {
      notify('error', 'Voice input is not supported in this browser.')
      return
    }
    if (recognitionRef.current) recognitionRef.current.stop()
    const recognition = new SpeechRecognition()
    recognitionRef.current = recognition
    setActiveVoice(target)
    setListening(true)
    recognition.onresult = event => {
      const transcript = event.results?.[0]?.[0]?.transcript
      if (typeof transcript === 'string') target === 'chat' ? setChatInput(current => `${current}${current ? ' ' : ''}${transcript}`) : setQuestion(current => `${current}${current ? ' ' : ''}${transcript}`)
    }
    recognition.onerror = () => setListening(false)
    recognition.onend = () => { setListening(false); setActiveVoice(null) }
    recognition.start()
  }

  const stopVoice = () => recognitionRef.current?.stop()
  const currentBalls = selectedInningsBalls.slice().reverse()
  const liveBalls = activeInningsBalls.slice().reverse()
  const recentBalls = balls.slice(-6).reverse()
  const isLive = /live|in.?progress|playing|started|ongoing/i.test(matchState) || Boolean(match && !matchState)

  return (
    <div className="app-shell min-h-screen bg-[#08121e] text-[#e9eef2]">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Krikbuzz Live home">
          <span className="brand-mark">K</span><span>KRIK<span className="brand-muted">BUZZ</span></span><span className="brand-live"><span /> LIVE</span>
        </a>
        <div className="topbar-center"><Globe2 size={15} /><span>THE WORLD'S GAME, BALL BY BALL</span></div>
        <div className="header-actions">
          <button className="icon-button notification-button" aria-label="Notifications" onClick={() => notify('success', 'You’re all caught up.') }><Bell size={18} /><i /></button>
          {userName ? (
            <button className="profile-button" onClick={() => { clearToken(); localStorage.removeItem('krikbuzz-user'); localStorage.removeItem('krikbuzz-role'); setUserName(''); setUserRole(''); notify('success', 'You are signed out.') }}>
              <span className="avatar">{userName.slice(0, 1).toUpperCase()}</span><span className="profile-name">{userName}</span><ChevronDown size={14} />
            </button>
          ) : <button className="sign-in-button" onClick={() => { setAuthMode('login'); setAuthOpen(true) }}><UserRound size={16} /> Sign in</button>}
        </div>
      </header>

      <main className="page-wrap">
        <section className="match-switcher" aria-label="Match selection">
          <div className="section-eyebrow"><span className="eyebrow-line" /> MATCH CENTRE</div>
          <div className="match-switcher-row">
            <div className="switcher-title">
              <h1>Match centre</h1><span className="switcher-count">{matches.length.toString().padStart(2, '0')} MATCHES</span>
            </div>
            <label className="match-select-wrap">
              <span className="sr-only">Choose a match</span>
              <select value={selectedId ?? ''} onChange={event => setSelectedId(event.target.value)} disabled={!matches.length}>
                {matches.length ? matches.map(item => {
                  const [one, two] = teamNames(item)
                  return <option value={item.id} key={item.id}>{one} vs {two}</option>
                }) : <option value="">{loadingMatches ? 'Loading matches…' : 'No matches available'}</option>}
              </select>
              <ChevronDown size={16} />
            </label>
          </div>
        </section>

        {notice && <div className={`notice ${notice.kind}`} role="status"><span>{notice.text}</span><button onClick={() => setNotice(null)} aria-label="Dismiss"><X size={15} /></button></div>}
        {offline && <div className="offline-banner"><WifiOff size={15} /> You’re offline. Showing the last saved scorecard where available.</div>}

        {loadingMatches && !match ? <section className="state-card" aria-live="polite"><LoaderCircle className="spin" size={25} /><h2>Finding your match</h2><p>Connecting to the live centre…</p></section> :
          !match ? <section className="state-card empty-state"><div className="state-icon"><Trophy size={23} /></div><h2>No matches just yet</h2><p>There aren’t any matches on the board right now. Check back soon for live cricket.</p><button className="outline-button" onClick={() => { setLoadingMatches(true); getMatches().then(data => { setMatches(data); setSelectedId(data[0]?.id ?? null) }).catch(error => notify('error', errorText(error))).finally(() => setLoadingMatches(false)) }}>Refresh matches <ArrowUpRight size={15} /></button></section> :
          <>
            <section className="match-hero">
              <div className="hero-topline">
                <div className={`match-state ${isLive ? 'is-live' : ''}`}><span className="pulse-dot" />{isLive ? 'LIVE NOW' : (matchState || 'MATCH CENTRE').toUpperCase()}</div>
                <div className="hero-meta"><span><Radio size={14} /> {matchText(match, 'format', 'match_type') || 'T20 INTERNATIONAL'}</span><span className="meta-divider" /><span><Globe2 size={14} /> {matchText(match, 'venue', 'ground') || 'MATCH CENTRE'}</span></div>
              </div>
              <div className="scoreboard">
                <div className="team-block team-left">
                  <div className="team-badge badge-amber">{shortName(teamOne)}</div>
                  <div className="team-name">{teamOne}</div>
                  <div className="team-score">{scoreText(match, balls, 1)}</div>
                  <div className="team-overs">{firstInningsRecord ? `${firstInningsRecord.overs} overs` : activeInnings === 1 && overText ? `${overText} overs` : '1st innings'}</div>
                </div>
                <div className="score-vs">
                  <span>VS</span><i />
                </div>
                <div className="team-block team-right">
                  <div className="team-badge badge-blue">{shortName(teamTwo)}</div>
                  <div className="team-name">{teamTwo}</div>
                  <div className="team-score">{scoreText(match, balls, 2)}</div>
                  <div className="team-overs">{secondInningsRecord ? `${secondInningsRecord.overs} overs` : activeInnings === 2 && overText ? `${overText} overs` : activeInnings > 2 ? '2nd innings' : 'Yet to bat'}</div>
                </div>
              </div>
              <div className="hero-footer">
                <div className="match-note"><span className="note-star">✦</span>{matchText(match, 'result', 'description') || (isLive ? `${activeInnings % 2 === 1 ? teamOne : teamTwo} batting · ${overText ? `Over ${overText}` : 'play in progress'}` : 'Follow all the action, ball by ball.')}</div>
                <div className="live-status">{connected ? <><Wifi size={14} /><span>REAL-TIME</span></> : <><WifiOff size={14} /><span>RECONNECTING</span></>}</div>
              </div>
            </section>

            <nav className="content-tabs" aria-label="Match centre sections">
              <button className={tab === 'live' ? 'active' : ''} onClick={() => setTab('live')}><Radio size={15} /> LIVE FEED</button>
              <button className={tab === 'scorecard' ? 'active' : ''} onClick={() => setTab('scorecard')}><Activity size={15} /> SCORECARD</button>
              <button className={tab === 'fans' ? 'active' : ''} onClick={() => setTab('fans')}><MessageCircle size={15} /> FAN ZONE</button>
              <span className="tabs-spacer" />
              <span className={`stream-label ${connected ? 'stream-online' : ''}`}><span /> {connected ? 'STREAMING LIVE' : 'CONNECTING'}</span>
            </nav>

            <div className={`dashboard ${tab === 'fans' ? 'fans-mode' : ''}`}>
              <div className="main-column">
                {tab !== 'fans' && <section className="panel commentary-panel">
                  <div className="panel-heading"><div><span className="heading-icon lime"><AudioLines size={16} /></span><div><h2>Ball by ball</h2><p>Every moment, as it happens</p></div></div><span className="live-feed-pill"><span /> LIVE FEED</span></div>
                  <div className="over-strip">
                    <div className="over-strip-label"><span>THIS OVER</span><ChevronDown size={14} /></div>
                    {recentBalls.length ? <div className="ball-chips">{recentBalls.map(ball => {
                      const runs = Number(ball.runs ?? 0)
                      const wicket = ball.wicket === true
                      return <span className={`ball-chip ${wicket ? 'wicket' : runs === 4 || runs === 6 ? 'boundary' : ''}`} key={ball.seq} title={safeBallText(ball)}>{wicket ? 'W' : runs === 0 ? '•' : runs}</span>
                    })}</div> : <div className="empty-over">Waiting for the first delivery</div>}
                    {recentBalls.length > 0 && <span className="over-score">{recentBalls.reduce((sum, ball) => sum + (Number(ball.runs) || 0), 0)} runs</span>}
                  </div>
                  <div className="commentary-list" aria-live="polite" aria-relevant="additions">
                    {loadingBalls && !balls.length ? <div className="inline-state"><LoaderCircle className="spin" size={17} />Loading ball-by-ball updates…</div> :
                      liveBalls.length ? liveBalls.slice(0, 8).map((ball, index) => (
                        <article className={`commentary-item ${index === 0 ? 'latest' : ''}`} key={ball.seq}>
                          <div className="delivery-marker"><span>{ballLabel(ball)}</span><i /></div>
                          <div className="commentary-copy"><div className="commentary-tags">{ball.wicket === true && <span className="tag tag-wicket">WICKET</span>}{Number(ball.runs ?? 0) === 4 && <span className="tag tag-four">FOUR</span>}{Number(ball.runs ?? 0) === 6 && <span className="tag tag-six">SIX</span>}{index === 0 && <span className="tag tag-latest">LATEST</span>}</div><p>{safeBallText(ball)}</p><span className="player-line">{ball.batter ? `${ball.batter} batting` : ''}{ball.batter && ball.bowler ? ' · ' : ''}{ball.bowler ? `${ball.bowler} bowling` : ''}</span></div>
                          {ball.wicket === true ? <span className="commentary-result result-wicket">W</span> : <span className={`commentary-result ${Number(ball.runs ?? 0) >= 4 ? 'result-boundary' : ''}`}>{Number(ball.runs ?? 0)}</span>}
                        </article>
                      )) : <div className="empty-feed"><div className="empty-feed-icon">{ballsError ? <WifiOff size={19} /> : <AudioLines size={19} />}</div><strong>{ballsError ? 'Could not load the scorecard' : 'No ball updates yet'}</strong><span>{ballsError || 'Commentary will appear here as the match unfolds.'}</span>{ballsError && <button className="text-link" onClick={() => { setLoadingBalls(true); getBalls(match.id, latestSequence).then(data => { if (data.length) { const merged = new Map(ballsRef.current.map(ball => [ball.seq, ball])); data.forEach(ball => merged.set(ball.seq, ball)); const next = [...merged.values()].sort((a, b) => a.seq - b.seq).slice(-120); ballsRef.current = next; setBalls(next); localStorage.setItem(cacheKey(match.id), JSON.stringify(next)) } setBallsError('') }).catch(error => setBallsError(errorText(error))).finally(() => setLoadingBalls(false)) }}>Try again <ArrowUpRight size={13} /></button>}</div>}
                  </div>
                  <div className="panel-footer"><span><Clock3 size={13} /> Updates arrive automatically</span><span>SEQ #{latestSequence.toString().padStart(4, '0')}</span></div>
                </section>}

                {tab === 'scorecard' && <section className="panel innings-panel">
                  <div className="panel-heading"><div><span className="heading-icon blue"><Activity size={16} /></span><div><h2>Match scorecard</h2><p>Innings summary</p></div></div><button className="text-link" onClick={() => setTab('live')}>View live <ArrowUpRight size={14} /></button></div>
                  <div className="innings-select"><button className={scorecardInnings === 1 ? 'selected' : ''} onClick={() => setScorecardInnings(1)}>1ST INNINGS</button><button className={scorecardInnings === 2 ? 'selected' : ''} onClick={() => setScorecardInnings(2)}>2ND INNINGS</button></div>
                  <div className="scorecard-team"><span className={`team-badge mini ${scorecardInnings === 1 ? 'badge-amber' : 'badge-blue'}`}>{shortName(scorecardInnings === 1 ? teamOne : teamTwo)}</span><div><strong>{scorecardInnings === 1 ? teamOne : teamTwo}</strong><span>{scorecardInnings === 1 ? 'Batting innings' : 'Chasing innings'}</span></div><b>{scoreText(match, balls, scorecardInnings)}</b></div>
                  <div className="scorecard-table"><div><span>OVER</span><span>BATTER</span><span>RUNS</span></div>{currentBalls.length ? currentBalls.map(ball => <div key={ball.seq}><span>{ballLabel(ball)}</span><span>{ball.batter || '—'}</span><b>{ball.runs ?? 0}{ball.wicket === true ? ' W' : ''}</b></div>) : <p className="table-empty">Ball scorecard will appear when play begins.</p>}</div>
                </section>}

                {tab !== 'fans' && <section className="panel ask-panel">
                  <div className="panel-heading"><div><span className="heading-icon violet"><Sparkles size={16} /></span><div><h2>Ask the match</h2><p>Answers grounded in this match</p></div></div><span className="ai-badge"><span /> MATCH AI</span></div>
                  <form className="ask-form" onSubmit={submitQuestion}>
                    <label className="sr-only" htmlFor="match-question">Ask a question about the match</label>
                    <input id="match-question" value={question} onChange={event => setQuestion(event.target.value)} placeholder="Ask about the score, overs, or latest ball…" />
                    <button type="button" className={`voice-button ${activeVoice === 'ask' && listening ? 'listening' : ''}`} aria-label={activeVoice === 'ask' && listening ? 'Stop voice input' : 'Use voice input'} onClick={() => activeVoice === 'ask' && listening ? stopVoice() : startVoice('ask')}>{activeVoice === 'ask' && listening ? <MicOff size={17} /> : <Mic size={17} />}</button>
                    <button type="submit" className="send-button" disabled={askBusy || !question.trim()} aria-label="Ask"><ArrowUpRight size={17} /></button>
                  </form>
                  {askBusy && <div className="answer-state"><LoaderCircle className="spin" size={14} />Checking match context…</div>}
                  {answer && <div className="answer-card"><CircleHelp size={16} /><p>{answer}</p></div>}
                  <div className="suggested-prompts"><span>TRY ASKING</span><button onClick={() => setQuestion('Who is batting right now?')}>Who's batting?</button><button onClick={() => setQuestion('What happened in the last over?')}>Last over?</button></div>
                </section>}

                {tab === 'fans' && <section className="panel fan-welcome"><div className="fan-welcome-icon"><Flame size={25} /></div><span className="section-eyebrow">THE FAN ZONE</span><h2>Good cricket.<br /><em>Better company.</em></h2><p>Make your call, find your people, and ride every moment together.</p><button className="outline-button" onClick={() => { setTab('live'); setTimeout(() => document.getElementById('chat-composer')?.focus(), 0) }}>Join the conversation <MessageCircle size={15} /></button></section>}
              </div>

              <aside className="side-column">
                {tab !== 'scorecard' && <section className="panel prediction-panel">
                  <div className="panel-heading"><div><span className="heading-icon coral"><Trophy size={16} /></span><div><h2>Over predictor</h2><p>Call the next over</p></div></div><span className="prize-badge"><Trophy size={12} /> PREDICT</span></div>
                  <div className="prediction-prompt"><span className="prediction-burst"><Flame size={18} /></span><p>How many runs in<br /><strong>over {predictionOver}?</strong></p><span className="prediction-lock"><LockKeyhole size={12} /> LOCKS AT START</span></div>
                  <div className="bucket-label">PICK YOUR RUNS BUCKET</div>
                  <div className="bucket-picker" role="group" aria-label="Predicted runs bucket">{([
                    { value: '0-5', caption: '0–5' },
                    { value: '6-10', caption: '6–10' },
                    { value: '11+', caption: '11+' },
                  ] as const).map(option => <button type="button" key={option.value} className={`bucket-option ${predictionBucket === option.value ? 'selected' : ''}`} onClick={() => setPredictionBucket(option.value)} aria-pressed={predictionBucket === option.value}><strong>{option.caption}</strong><span>RUNS</span></button>)}</div>
                  <button className="predict-button" disabled={predictionBusy} onClick={submitPrediction}>{predictionBusy ? <LoaderCircle className="spin" size={15} /> : <><span>Lock in prediction</span><ArrowUpRight size={16} /></>}</button>
                  {predictionMessage && <p className="prediction-feedback" role="status">{predictionMessage}</p>}
                  <button className="leaderboard-link" onClick={showLeaderboard}><Trophy size={14} /> View leaderboard <ArrowDown size={14} /></button>
                </section>}
                {(leaderboardBusy || leaderboardError || leaderboard !== null) && <section className="panel leaderboard-panel" aria-live="polite">
                  <div className="panel-heading"><div><span className="heading-icon coral"><Trophy size={16} /></span><div><h2>Leaderboard</h2><p>Prediction points for this match</p></div></div><button className="text-link" onClick={() => setLeaderboard(null)} aria-label="Close leaderboard"><X size={15} /></button></div>
                  {leaderboardBusy ? <div className="inline-state"><LoaderCircle className="spin" size={16} />Loading leaderboard…</div> :
                    leaderboardError ? <div className="inline-state leaderboard-error" role="alert">{leaderboardError}</div> :
                      leaderboard?.length ? leaderboard.map(row => <div className="leaderboard-row" key={row.user_id}><span>#{row.rank}</span><strong>{row.name}</strong><b>{row.points} pts</b></div>) :
                        <div className="inline-state">No scored predictions yet.</div>}
                </section>}
                {tab !== 'scorecard' && <section className="panel chat-panel">
                  <div className="panel-heading"><div><span className="heading-icon chat"><MessageCircle size={16} /></span><div><h2>Match chat</h2><p>Talk cricket with the crowd</p></div></div><span className="crowd-count"><span /> {chatMessages.length + 48}</span></div>
                  <div className="chat-window" aria-live="polite">
                    {!chatMessages.length && <div className="chat-welcome"><span className="chat-emoji">🏏</span><p><strong>Welcome to the stands.</strong><br />Keep it fun, keep it cricket.</p></div>}
                    {chatMessages.map((message, index) => <div className={`chat-line ${message.own ? 'own' : ''}`} key={`${message.name}-${index}`}><span className="chat-avatar">{message.name.slice(0, 1).toUpperCase()}</span><div><strong>{message.name}</strong><p>{message.text}</p></div></div>)}
                  </div>
                  <form className="chat-composer" onSubmit={submitChat}>
                    <label className="sr-only" htmlFor="chat-composer">Write a message</label>
                    <input id="chat-composer" value={chatInput} onChange={event => setChatInput(event.target.value)} placeholder="Say something about the game…" />
                    <button type="button" className={`voice-button ${activeVoice === 'chat' && listening ? 'listening' : ''}`} aria-label={activeVoice === 'chat' && listening ? 'Stop voice input' : 'Use voice input'} onClick={() => activeVoice === 'chat' && listening ? stopVoice() : startVoice('chat')}>{activeVoice === 'chat' && listening ? <MicOff size={16} /> : <Mic size={16} />}</button>
                    <button type="submit" className="chat-send" aria-label="Send message" disabled={chatBusy || !chatInput.trim()}>{chatBusy ? <LoaderCircle className="spin" size={15} /> : <Send size={15} />}</button>
                  </form>
                  <div className="chat-safety"><Shield size={12} /> Be kind. Keep it clean. Every voice matters.</div>
                </section>}
                {tab === 'scorecard' && <section className="panel match-info-panel"><span className="section-eyebrow">MATCH DETAILS</span><div className="info-row"><span>FORMAT</span><strong>{matchText(match, 'format', 'match_type') || 'T20'}</strong></div><div className="info-row"><span>VENUE</span><strong>{matchText(match, 'venue', 'ground') || '—'}</strong></div><div className="info-row"><span>STATUS</span><strong className="status-value">{matchState || 'In progress'}</strong></div><button className="leaderboard-link" onClick={showLeaderboard}><Trophy size={14} /> Open leaderboard <ArrowDown size={14} /></button></section>}
                {isAdmin && <section className="admin-panel"><span><BadgeCheck size={14} /> ADMIN TOOLS</span><button onClick={simulateBall} disabled={simulateBusy}>{simulateBusy ? <LoaderCircle className="spin" size={14} /> : <Volume2 size={14} />} Simulate next ball</button></section>}
              </aside>
            </div>
          </>}

        <footer className="site-footer"><a className="brand footer-brand" href="/"><span className="brand-mark">K</span><span>KRIK<span className="brand-muted">BUZZ</span></span></a><span>Cricket is better together. <span className="footer-heart">♥</span></span><span className="footer-right">BUILT FOR THE LOVE OF THE GAME <span>·</span> v1.0</span></footer>
      </main>

      {authOpen && <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setAuthOpen(false) }}>
        <section className="auth-modal" role="dialog" aria-modal="true" aria-labelledby="auth-title">
          <button className="modal-close icon-button" aria-label="Close sign in dialog" onClick={() => setAuthOpen(false)}><X size={18} /></button>
          <span className="auth-mark"><span className="brand-mark">K</span></span><span className="section-eyebrow">YOUR PLACE IN THE STANDS</span>
          <h2 id="auth-title">{authMode === 'login' ? 'Welcome back.' : 'Join the crowd.'}</h2><p className="auth-subtitle">{authMode === 'login' ? 'Sign in to predict, chat, and be part of every moment.' : 'Create an account to get closer to the game.'}</p>
          <form className="auth-form" onSubmit={handleAuth}>
            {authMode === 'signup' && <label>Your name<input name="name" autoComplete="name" required placeholder="Alex Morgan" /></label>}
            <label>Email address<input type="email" name="email" autoComplete="email" required placeholder="you@example.com" /></label>
            <label>Password<input type="password" name="password" autoComplete={authMode === 'login' ? 'current-password' : 'new-password'} minLength={6} required placeholder="At least 6 characters" /></label>
            <button className="predict-button" disabled={authBusy}>{authBusy ? <LoaderCircle className="spin" size={16} /> : <>{authMode === 'login' ? 'Sign in' : 'Create account'} <ArrowUpRight size={16} /></>}</button>
          </form>
          <p className="auth-switch">{authMode === 'login' ? 'New to Krikbuzz?' : 'Already a member?'} <button onClick={() => setAuthMode(authMode === 'login' ? 'signup' : 'login')}>{authMode === 'login' ? 'Create account' : 'Sign in'}</button></p>
        </section>
      </div>}
    </div>
  )
}
