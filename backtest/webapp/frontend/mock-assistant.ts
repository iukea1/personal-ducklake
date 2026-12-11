/**
 * Dev-only mock of /api/assistant/* written from API.md, for building the UI before the backend lands.
 * Enabled by `MOCK_ASSISTANT=unavailable|available|cap npm run dev`; never part of the production build.
 * Variant run ids are real saved runs fetched from the API server, so "Open run" and "Apply" work.
 */
import type { IncomingMessage, ServerResponse } from 'node:http'
import type { Plugin } from 'vite'

type J = Record<string, unknown>
type Q = { field: string; question: string; options: { label: string; value: unknown }[]; default: unknown }

const API = 'http://localhost:8600'

const Q_OPT: Record<string, Q> = {
  ticker: { field: 'ticker', question: 'Which underlying?', options: [{ label: 'SPY', value: 'SPY' }, { label: 'QQQ', value: 'QQQ' }, { label: 'IWM', value: 'IWM' }], default: 'SPY' },
  structure: {
    field: 'structure',
    question: 'Which option structure?',
    options: ['Short put', 'Put credit spread', 'Short strangle', 'Iron condor'].map((s) => ({ label: s, value: s })),
    default: 'Short put',
  },
  put_delta: { field: 'put_delta', question: 'How far out of the money (put delta)?', options: [{ label: '16Δ', value: 0.16 }, { label: '20Δ', value: 0.2 }, { label: '30Δ', value: 0.3 }], default: 0.3 },
  target_dte: { field: 'target_dte', question: 'How many days to expiry at entry?', options: [{ label: '30 days', value: 30 }, { label: '45 days', value: 45 }, { label: '60 days', value: 60 }], default: 30 },
  bp_pct: { field: 'bp_pct', question: 'How much buying power per trade?', options: [{ label: '10%', value: 0.1 }, { label: '30%', value: 0.3 }, { label: '50%', value: 0.5 }], default: 0.3 },
  capital: { field: 'capital', question: 'Starting capital?', options: [{ label: '$50k', value: 50000 }, { label: '$150k', value: 150000 }, { label: '$500k', value: 500000 }], default: 150000 },
  start: { field: 'start', question: 'Backtest from?', options: [{ label: 'Feb 2024 (all option data)', value: '2024-02-01' }, { label: 'Nov 2024 (2 years)', value: '2024-11-08' }, { label: 'Nov 2025 (1 year)', value: '2025-11-07' }], default: '2024-11-08' },
}
const Q_PF: Record<string, Q> = {
  'portfolio.holdings': {
    field: 'portfolio.holdings',
    question: 'What does the portfolio hold?',
    options: [
      { label: '100% SPY', value: [{ symbol: 'SPY', weight: 1 }] },
      { label: '60/40 SPY/IEF', value: [{ symbol: 'SPY', weight: 0.6 }, { symbol: 'IEF', weight: 0.4 }] },
      { label: 'All-weather-ish', value: [{ symbol: 'VTI', weight: 0.4 }, { symbol: 'TLT', weight: 0.3 }, { symbol: 'IEF', weight: 0.15 }, { symbol: 'GLD', weight: 0.15 }] },
    ],
    default: [{ symbol: 'SPY', weight: 1 }],
  },
  'portfolio.rebalance': {
    field: 'portfolio.rebalance',
    question: 'How often to rebalance?',
    options: ['none', 'monthly', 'quarterly', 'yearly'].map((v) => ({ label: v[0].toUpperCase() + v.slice(1), value: v })),
    default: 'quarterly',
  },
  'portfolio.leverage': { field: 'portfolio.leverage', question: 'Leverage on the stock side?', options: [{ label: '1.0×', value: 1 }, { label: '1.2×', value: 1.2 }, { label: '1.5×', value: 1.5 }], default: 1 },
  overlay: { field: 'overlay', question: 'Add an options overlay on the margin excess?', options: [{ label: 'No overlay', value: false }, { label: 'Yes, sell options', value: true }], default: false },
  'options.structure': { ...Q_OPT.structure, field: 'options.structure', question: 'Which overlay structure?' },
  'options.put_delta': { ...Q_OPT.put_delta, field: 'options.put_delta', question: 'Overlay put delta?' },
}

function questionsFor(mode: string, draft: J): Q[] {
  const o = (draft.options ?? {}) as J
  const p = (draft.portfolio ?? {}) as J
  if (mode === 'portfolio') {
    const out: Q[] = []
    for (const k of ['holdings', 'rebalance', 'leverage']) if (!(k in p)) out.push(Q_PF[`portfolio.${k}`])
    if (!('overlay' in draft)) out.push(Q_PF.overlay)
    else if (draft.overlay) {
      if (!('structure' in o)) out.push(Q_PF['options.structure'])
      if (!('put_delta' in o)) out.push(Q_PF['options.put_delta'])
    }
    return out
  }
  return Object.keys(Q_OPT)
    .filter((k) => !(k in o))
    .map((k) => Q_OPT[k])
}

function respond(mode: string, draft: J, filled: string[], usage: J | null) {
  const qs = questionsFor(mode, draft)
  const o = (draft.options ?? {}) as J
  const assumed =
    mode === 'portfolio'
      ? ['portfolio.capital', 'portfolio.margin_model', 'portfolio.start'].filter((f) => !filled.includes(f))
      : ['entry_freq', 'margin_model', 'end'].filter((k) => !(k in o))
  const outDraft = { options: mode === 'portfolio' && !draft.overlay ? null : o, portfolio: draft.portfolio ?? {}, overlay: draft.overlay }
  return { mode, draft: outDraft, filled, assumed, questions: qs, usage }
}

function heuristicParse(text: string, mode: string) {
  const t = text.toLowerCase()
  const o: J = {}
  const p: J = {}
  const filled: string[] = []
  const pf = /portfolio|60\/40|rebalanc|equal-weight|leverage/.test(t) ? 'portfolio' : mode
  const tick = /\b(spy|qqq|iwm)\b/.exec(t)
  if (tick) {
    o.ticker = tick[1].toUpperCase()
    filled.push(pf === 'portfolio' ? 'options.ticker' : 'ticker')
  }
  const d = /(\d{1,2})[- ]?delta/.exec(t)
  if (d) {
    o.put_delta = Number(d[1]) / 100
    filled.push(pf === 'portfolio' ? 'options.put_delta' : 'put_delta')
  }
  if (/\bputs?\b/.test(t)) {
    o.structure = 'Short put'
    filled.push(pf === 'portfolio' ? 'options.structure' : 'structure')
  }
  if (/iron condor/.test(t)) {
    o.structure = 'Iron condor'
    filled.push('structure')
  }
  const tp = /take profit at (\d+)%/.exec(t)
  if (tp) {
    o.take_profit_pct = Number(tp[1])
    filled.push(pf === 'portfolio' ? 'options.take_profit_pct' : 'take_profit_pct')
  }
  const dte = /(\d+) dte/.exec(t)
  if (dte) {
    o.target_dte = Number(dte[1])
    filled.push('target_dte')
  }
  const draft: J = { options: o, portfolio: p }
  if (pf === 'portfolio') {
    if (/60\/40/.test(t)) {
      p.holdings = [{ symbol: 'SPY', weight: 0.6 }, { symbol: 'IEF', weight: 0.4 }]
      filled.push('portfolio.holdings')
    }
    if (/margin/.test(t)) {
      p.margin_model = 'reg_t'
      filled.push('portfolio.margin_model')
    }
    if (/sell|puts?|overlay/.test(t)) {
      draft.overlay = true
      filled.push('overlay')
    }
  }
  return { mode: pf, draft, filled }
}

function body(req: IncomingMessage): Promise<J> {
  return new Promise((res) => {
    let b = ''
    req.on('data', (c) => (b += c))
    req.on('end', () => {
      try {
        res(b ? (JSON.parse(b) as J) : {})
      } catch {
        res({})
      }
    })
  })
}

function json(res: ServerResponse, status: number, data: unknown) {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json')
  res.end(JSON.stringify(data))
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

export function mockAssistant(state: string): Plugin {
  const available = state === 'available' || state === 'cap'
  const usage = { input_tokens: state === 'cap' ? 498200 : 0, output_tokens: state === 'cap' ? 2100 : 0, calls: state === 'cap' ? 214 : 0, est_cost_usd: state === 'cap' ? 0.21 : 0 }
  const sets = new Map<string, J>()
  let busy = false
  const speed = Number(process.env.MOCK_SPEED ?? 450)

  return {
    name: 'mock-assistant',
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const url = req.url ?? ''
        if (!url.startsWith('/api/assistant/')) return next()
        const path = url.replace(/\?.*$/, '')
        if (path === '/api/assistant/status') {
          return json(res, 200, {
            available,
            model: 'claude-haiku-5-5',
            reason: available ? null : 'ANTHROPIC_API_KEY is not set',
            usage_today: usage,
            limits: { daily_tokens: 500000, max_variants: 16 },
          })
        }
        if (path === '/api/assistant/parse') {
          const b = await body(req)
          if (!available) return json(res, 503, { detail: 'The assistant is unavailable: ANTHROPIC_API_KEY is not set.' })
          if (state === 'cap') return json(res, 429, { detail: 'Daily token cap reached (500,000).' })
          await sleep(900)
          const p = heuristicParse(String(b.text ?? ''), String(b.mode ?? 'options'))
          const u = { input_tokens: 1480, output_tokens: 176 }
          usage.input_tokens += u.input_tokens
          usage.output_tokens += u.output_tokens
          usage.calls += 1
          usage.est_cost_usd += 0.0003
          return json(res, 200, respond(p.mode, p.draft, p.filled, u))
        }
        if (path === '/api/assistant/answer') {
          const b = await body(req)
          const mode = String(b.mode ?? 'options')
          const draft = JSON.parse(JSON.stringify(b.draft ?? {})) as J
          draft.options = (draft.options ?? {}) as J
          draft.portfolio = (draft.portfolio ?? {}) as J
          for (const [f, v] of Object.entries((b.answers ?? {}) as J)) {
            if (f === 'overlay') draft.overlay = v
            else if (f.startsWith('portfolio.')) (draft.portfolio as J)[f.slice(10)] = v
            else if (f.startsWith('options.')) (draft.options as J)[f.slice(8)] = v
            else (draft.options as J)[f] = v
          }
          await sleep(120)
          return json(res, 200, respond(mode, draft, [], null))
        }
        if (path === '/api/assistant/explain') {
          if (!available) return json(res, 503, { detail: 'The assistant is unavailable: ANTHROPIC_API_KEY is not set.' })
          await sleep(1200)
          return json(res, 200, {
            text:
              'The 20-delta variant wins because it sells puts further from the money, so the drawdowns in the table are smaller while the CAGR stays ahead of SPY.\nIt beats SPY in both halves, which is why the verdict is robust rather than a fit to one stretch of the range.\nThe 45-DTE variants trail: they hold through more of each selloff.',
            usage: { input_tokens: 2034, output_tokens: 286, est_cost_usd: 0.0004 },
          })
        }
        const m = /^\/api\/assistant\/improve\/(.+)$/.exec(path)
        if (m && req.method === 'GET') {
          const s = sets.get(decodeURIComponent(m[1]))
          return s ? json(res, 200, s) : json(res, 404, { detail: 'unknown improve set' })
        }
        if (path === '/api/assistant/improve') {
          const b = await body(req)
          if (busy) return json(res, 409, { detail: 'An improve job is already running.' })
          const runs = (await (await fetch(`${API}/api/runs`)).json()) as J[]
          const base = runs.find((r) => r.id === b.run_id)
          if (!base) return json(res, 404, { detail: `unknown run ${String(b.run_id)}` })
          const pf = base.kind === 'portfolio'
          const pool = runs.filter((r) => (r.kind ?? 'options') === (base.kind ?? 'options') && r.id !== base.id)
          busy = true
          res.statusCode = 200
          res.setHeader('Content-Type', 'text/event-stream')
          res.setHeader('Cache-Control', 'no-cache')
          const send = (event: string, data: unknown) => res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
          let closed = false
          req.on('close', () => (closed = true))
          const P = pf ? 'options.' : ''
          const plays: [string, J][] = [
            ['Put delta 0.20', { [`${P}put_delta`]: 0.2 }],
            ['Put delta 0.25', { [`${P}put_delta`]: 0.25 }],
            ['Put delta 0.35', { [`${P}put_delta`]: 0.35 }],
            ['Put delta 0.40', { [`${P}put_delta`]: 0.4 }],
            ['Target 45 DTE', { [`${P}target_dte`]: 45 }],
            ['Take profit at 50%', { [`${P}take_profit_pct`]: 50 }],
            ['Stop loss at 200%', { [`${P}stop_loss_pct`]: 200 }],
            ['Close at 21 DTE', { [`${P}exit_at_dte`]: 21 }],
            ['Half the size', { [`${P}bp_pct`]: 0.15 }],
            ['1.5× the size', { [`${P}bp_pct`]: 0.45 }],
            ...(pf
              ? ([
                  ['100% SPY + this overlay', { 'portfolio.holdings': [{ symbol: 'SPY', weight: 1 }] }],
                  ['Leverage 1.2×', { 'portfolio.leverage': 1.2 }],
                ] as [string, J][])
              : []),
          ]
          const ideas: [string, J][] = b.ideas && available ? [['Delta 0.20 with a 50% take profit', { [`${P}put_delta`]: 0.2, [`${P}take_profit_pct`]: 50 }], ['Trend filter: SMA 200', { [`${P}trend_sma`]: 200 }]] : []
          const total = plays.length + ideas.length
          const bc = (base.cagr as number) ?? 0.04
          const bench = 0.1218
          const variants: J[] = []
          const all = [...plays.map((p) => [...p, 'playbook'] as const), ...ideas.map((p) => [...p, 'ideas'] as const)]
          for (let i = 0; i < all.length && !closed; i++) {
            const [title, changes, source] = all[i]
            send('status', { text: `Backtesting ${title}…`, done: i, total })
            await sleep(speed + Math.random() * speed)
            const cagr = bc + (Math.sin(i * 1.7) * 0.06 + (i === 0 ? 0.1 : 0) + (source === 'ideas' ? 0.05 : 0))
            const run = pool[i % Math.max(pool.length, 1)]
            const v = {
              title,
              source,
              changes,
              run_id: run?.id ?? null,
              stats: { cagr, bench_cagr: bench, max_drawdown: -0.08 - Math.abs(Math.cos(i)) * 0.15, sharpe: 0.3 + Math.abs(Math.sin(i)) * 0.9, total_return: cagr * 2 },
            }
            variants.push(v)
            send('variant', v)
          }
          if (closed) {
            busy = false
            return
          }
          send('status', { text: 'Ranking against SPY…', done: total, total })
          await sleep(300)
          const rows = ([
            { run_id: base.id, title: 'Baseline', source: 'baseline', changes: {}, cagr: bc, bench_cagr: bench, max_drawdown: base.max_drawdown, sharpe: base.sharpe },
            ...variants.map((v) => ({ run_id: v.run_id, title: v.title, source: v.source, changes: v.changes, ...(v.stats as J) })),
          ] as J[])
            .map((r) => ({ ...r, excess_cagr: (r.cagr as number) - bench }))
            .sort((a, b2) => b2.excess_cagr - a.excess_cagr)
            .map((r, i): J & { excess_cagr: number; beats_h1: boolean; beats_h2: boolean } => ({ ...r, rank: i + 1, beats_h1: r.excess_cagr > -0.01 + (i % 3) * 0.01, beats_h2: r.excess_cagr > 0.005 * (i % 2) }))
          const winner = rows[0]
          const result = {
            set_id: `set-${Date.now().toString(36)}`,
            baseline_run_id: base.id,
            ranking: rows,
            winner_run_id: winner.run_id,
            beats_spy: winner.excess_cagr > 0,
            robust: winner.excess_cagr > 0 && winner.beats_h1 && winner.beats_h2,
            diagnostics: {
              cagr_vs_spy: bc - bench,
              max_drawdown: base.max_drawdown,
              worst_trade_share_of_loss: 0.41,
              avg_bp_util: 0.22,
              margin_calls: 0,
              losing_years: 1,
              stop_loss_off: true,
              exit_mix: '87% expiry, 13% loss',
            },
            variants,
          }
          sets.set(result.set_id, result)
          send('result', result)
          send('done', { usage: ideas.length ? { input_tokens: 2480, output_tokens: 391, est_cost_usd: 0.0005 } : null })
          busy = false
          res.end()
          return
        }
        return json(res, 404, { detail: `no mock for ${path}` })
      })
    },
  }
}
