import { useMemo, type ReactNode } from 'react'
import { useStore } from '../store'
import { stepSummary } from '../components/builder/Steps'
import { Banner, Button, cx, Icon, Segmented, Spinner } from '../components/ui'
import { MARGIN_LABEL } from '../lib/fields'
import { kmoney, monthYear } from '../lib/format'
import { fmtPf, holdingsString, REBALANCE_LABEL } from '../lib/portfolio'
import type { Config, Mode, PortfolioConfig } from '../types'
import { fieldName, fieldValue, sameValue, splitField, usageLine } from './fmt'
import { CapNotice, PanelLayout, SectionTitle } from './Panel'
import { useAssistant } from './store'
import type { DraftResponse, Question } from './types'

const EXAMPLES = [
  'Sell 20-delta SPY puts on a 60/40 portfolio using margin, take profit at 50%',
  'QQQ iron condor at 16 delta, 45 DTE, close at 21 DTE',
  'Equal-weight AAPL, MSFT and NVDA, rebalanced monthly at 1.2× leverage',
]

export function Describe() {
  const draft = useAssistant((s) => s.draft)
  return draft ? <DraftFlow d={draft} /> : <Entry />
}

/* ------------------------------------------------------------------------------------------- entry */

function Entry() {
  const status = useAssistant((s) => s.status)
  const capHit = useAssistant((s) => s.capHit)
  const text = useAssistant((s) => s.text)
  const setText = useAssistant((s) => s.setText)
  const dMode = useAssistant((s) => s.dMode)
  const setDMode = useAssistant((s) => s.setDMode)
  const busy = useAssistant((s) => s.busy)
  const err = useAssistant((s) => s.dError)
  const parse = useAssistant((s) => s.parse)
  const startManual = useAssistant((s) => s.startManual)
  const hasPf = useStore((s) => !!s.meta?.portfolio)
  const checking = !status
  const ok = !!status?.available && !capHit

  return (
    <PanelLayout
      footer={
        <>
          <Button variant={ok ? 'ghost' : 'primary'} className={ok ? '' : 'flex-1 sm:flex-none'} onClick={startManual} disabled={busy}>
            {busy && !ok ? <Spinner /> : null} Fill in manually
          </Button>
          {ok && (
            <Button variant="primary" className="ml-auto min-w-[9.5rem]" onClick={parse} disabled={busy || !text.trim()}>
              {busy ? <Spinner /> : <Icon name="spark" />} {busy ? 'Reading…' : 'Draft settings'}
            </Button>
          )}
        </>
      }
    >
      <CapNotice />
      <p className="text-sm text-muted">
        Say what you want to test in plain English. Claude turns it into builder settings, and anything it can't tell
        from the text becomes a quick question with preset answers.
      </p>

      {hasPf && (
        <div className="flex items-center gap-3">
          <span className="shrink-0 text-xs text-faint">Build in</span>
          <div className="w-56">
            <Segmented<Mode>
              label="Mode for the draft"
              size="sm"
              value={dMode}
              onChange={setDMode}
              options={[
                { value: 'options', label: 'Options' },
                { value: 'portfolio', label: 'Portfolio' },
              ]}
            />
          </div>
        </div>
      )}

      {checking ? (
        <div className="skeleton h-[132px]" />
      ) : ok ? (
        <div>
          <label className="block rounded-lg border border-line bg-panel-2 transition-colors focus-within:border-accent focus-within:ring-2 focus-within:ring-accent-soft">
            <textarea
              aria-label="Describe the backtest"
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
                  e.preventDefault()
                  e.stopPropagation()
                  void parse()
                }
              }}
              rows={4}
              placeholder="e.g. Sell 30-delta SPY puts every month, 45 days out, take profit at 50%"
              className="block min-h-[112px] w-full resize-y bg-transparent px-3 py-2.5 text-[15px] text-fg outline-none placeholder:text-faint focus-visible:outline-none sm:text-sm"
            />
            <div className="flex justify-end px-3 pb-1.5 text-[11px] text-faint tabular-nums">{text.length}/2000</div>
          </label>
          <div className="mt-3">
            <SectionTitle>Try one</SectionTitle>
            <div className="mt-2 flex flex-col gap-1.5">
              {EXAMPLES.map((x) => (
                <button
                  key={x}
                  type="button"
                  onClick={() => setText(x)}
                  className={cx(
                    'flex min-h-10 items-center gap-2 rounded-lg border px-3 py-1.5 text-left text-[13px] transition-colors sm:min-h-9',
                    text === x ? 'border-accent bg-accent-soft text-fg' : 'border-line bg-panel-2 text-muted hover:border-line-strong hover:text-fg',
                  )}
                >
                  <Icon name="spark" className="size-3 shrink-0 text-accent" />
                  <span className="min-w-0">{x}</span>
                </button>
              ))}
            </div>
          </div>
        </div>
      ) : (
        <Unavailable reason={status?.reason ?? null} capHit={capHit} />
      )}

      {err && <Banner tone="error">{err}</Banner>}
    </PanelLayout>
  )
}

function Unavailable({ reason, capHit }: { reason: string | null; capHit: boolean }) {
  const noKey = !capHit && (!reason || /key|anthropic|credential|api_key/i.test(reason))
  return (
    <div className="flex min-h-[132px] flex-col gap-2 rounded-lg border border-dashed border-line-strong bg-panel-2 px-4 py-3.5">
      <div className="flex items-center gap-2 text-sm font-medium text-fg">
        <Icon name="info" className="size-4 shrink-0 text-faint" />
        {capHit ? 'Plain-English drafting is paused for today' : 'Plain-English drafting is off'}
      </div>
      {noKey ? (
        <p className="text-sm text-muted">
          It needs an Anthropic API key. Add <code className="rounded bg-raised px-1 py-px font-mono text-[12px] text-fg">ANTHROPIC_API_KEY=…</code>{' '}
          to <code className="rounded bg-raised px-1 py-px font-mono text-[12px] text-fg">backtest/.env</code>. No restart
          needed: reopen this panel.
        </p>
      ) : null}
      {reason && !noKey && <p className="text-xs break-words text-faint">Server: {reason}</p>}
      <p className="text-sm text-muted">
        You can still fill it in by hand: a few question cards with preset answers, starting from the defaults. No
        model call is involved.
      </p>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------- draft */

function DraftFlow({ d }: { d: DraftResponse }) {
  const text = useAssistant((s) => s.text)
  const manual = useAssistant((s) => s.manual)
  const busy = useAssistant((s) => s.busy)
  const err = useAssistant((s) => s.dError)
  const picks = useAssistant((s) => s.picks)
  const answered = useAssistant((s) => s.answered)
  const parseUsage = useAssistant((s) => s.parseUsage)
  const pick = useAssistant((s) => s.pick)
  const submit = useAssistant((s) => s.submitAnswers)
  const reset = useAssistant((s) => s.resetDescribe)
  const apply = useAssistant((s) => s.applyDraft)
  const running = useStore((s) => s.running || s.pfRunning)
  const meta = useStore((s) => s.meta)
  const pfMode = d.mode === 'portfolio'
  const valueOf = (f: string) => {
    const v = draftValue(d, f)
    if (v !== undefined || !meta) return v
    const [scope, k] = splitField(f)
    const pfd = meta.portfolio?.defaults as Record<string, unknown> | undefined
    const od = meta.defaults as unknown as Record<string, unknown>
    return scope === 'portfolio' || (scope === null && pfMode && pfd && k in pfd) ? pfd?.[k] : od[k]
  }
  const qs = d.questions ?? []

  const understood = useMemo(() => {
    const seen = new Set<string>()
    const out: { f: string; v: unknown; from: 'text' | 'answer' }[] = []
    for (const f of d.filled ?? []) {
      if (seen.has(f)) continue
      seen.add(f)
      out.push({ f, v: valueOf(f), from: f in answered ? 'answer' : 'text' })
    }
    for (const [f, v] of Object.entries(answered)) {
      if (seen.has(f)) continue
      seen.add(f)
      out.push({ f, v, from: 'answer' })
    }
    return out
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [d, answered, meta])
  const assumed = (d.assumed ?? []).filter((f) => !(f in answered))

  return (
    <PanelLayout
      footer={
        qs.length ? (
          <>
            <Button variant="ghost" onClick={reset} disabled={busy}>
              <Icon name="reset" /> Start over
            </Button>
            <Button variant="primary" className="ml-auto min-w-[9rem]" onClick={submit} disabled={busy}>
              {busy ? <Spinner /> : null}
              {qs.length === 1 ? 'Continue' : `Continue · ${qs.length} answers`}
              {!busy && <Icon name="chev" className="size-4 -rotate-90" />}
            </Button>
          </>
        ) : (
          <>
            <Button variant="ghost" className="px-2 sm:px-3" onClick={reset} aria-label="Start over">
              <Icon name="reset" /> <span className="hidden sm:inline">Start over</span>
            </Button>
            <Button className="ml-auto" onClick={() => apply(false)}>
              <Icon name="apply" /> Apply<span className="hidden min-[400px]:inline"> to builder</span>
            </Button>
            <Button
              variant="primary"
              onClick={() => apply(true)}
              disabled={running || d.ready === false}
              title={d.ready === false ? 'Fix the problems above first, or apply and edit in the builder' : undefined}
            >
              <Icon name="play" /> Apply &amp; run
            </Button>
          </>
        )
      }
    >
      <CapNotice />
      <div className="flex items-start gap-2 rounded-lg bg-panel-2 px-3 py-2.5">
        <div className="min-w-0 flex-1">
          <div className="text-[11px] font-semibold tracking-wide text-faint uppercase">
            {manual ? 'Manual fill' : 'Your description'} · {pfMode ? 'Portfolio' : 'Options'}
          </div>
          {manual ? (
            <div className="text-sm text-muted">Starting from the defaults. Pick an answer on each card.</div>
          ) : (
            <div className="text-sm text-fg">“{text}”</div>
          )}
        </div>
        {!manual && (
          <button type="button" onClick={reset} className="min-h-10 shrink-0 rounded-md px-2 text-xs text-accent hover:bg-raised sm:min-h-8">
            Edit
          </button>
        )}
      </div>

      {(understood.length > 0 || assumed.length > 0) && (
        <div className="flex flex-col gap-2.5">
          {understood.length > 0 && (
            <div>
              <SectionTitle>Understood</SectionTitle>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {understood.map(({ f, v, from }) => (
                  <FactChip key={f} tone="filled" title={from === 'answer' ? 'Your answer' : 'From your description'}>
                    <Icon name="check" className="size-3 shrink-0 text-accent" />
                    <span className="text-muted">{fieldName(f, pfMode)}</span>
                    {v !== undefined && <span className="font-medium text-fg">{fieldValue(f, v)}</span>}
                  </FactChip>
                ))}
              </div>
            </div>
          )}
          {assumed.length > 0 && (
            <div>
              <SectionTitle>Assumed defaults</SectionTitle>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {assumed.map((f) => {
                  const v = valueOf(f)
                  return (
                    <FactChip key={f} tone="assumed" title="Not in your description: the default is used">
                      <span>{fieldName(f, pfMode)}</span>
                      {v !== undefined && <span className="text-muted">{fieldValue(f, v)}</span>}
                    </FactChip>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {d.unclear && d.unclear.length > 0 && (
        <Banner tone="info">
          Couldn't map: {d.unclear.join('; ')}. Set {d.unclear.length === 1 ? 'it' : 'them'} in the builder after applying.
        </Banner>
      )}
      {d.problems && d.problems.length > 0 && <Banner>{d.problems.join(' ')}</Banner>}
      {err && <Banner tone="error">{err}</Banner>}

      {qs.length > 0 ? (
        <div className="flex flex-col gap-2.5">
          <SectionTitle right={<span className="text-xs text-faint">{qs.length} left · defaults preselected</span>}>
            A few questions
          </SectionTitle>
          {qs.map((q, i) => (
            <QuestionCard key={q.field} n={i + 1} q={q} pf={pfMode} value={q.field in picks ? picks[q.field] : q.default} onPick={(v) => pick(q.field, v)} />
          ))}
        </div>
      ) : (
        <DraftCard d={d} />
      )}

      {parseUsage && <div className="text-[11px] text-faint">Parsed with one model call · {usageLine(parseUsage)}</div>}
    </PanelLayout>
  )
}

function FactChip({ children, tone, title }: { children: ReactNode; tone: 'filled' | 'assumed'; title: string }) {
  return (
    <span
      title={title}
      className={cx(
        'inline-flex min-h-7 max-w-full items-center gap-1.5 rounded-full border px-2.5 text-xs',
        tone === 'filled' ? 'border-accent/40 bg-accent-soft' : 'border-dashed border-line-strong text-faint',
      )}
    >
      {children}
    </span>
  )
}

function QuestionCard({
  n,
  q,
  pf,
  value,
  onPick,
}: {
  n: number
  q: Question
  pf: boolean
  value: unknown
  onPick: (v: unknown) => void
}) {
  const opts = q.options.some((o) => sameValue(o.value, q.default))
    ? q.options
    : [{ label: `${fieldValue(q.field, q.default)} (default)`, value: q.default }, ...q.options]
  return (
    <div className="fade-in rounded-xl border border-line bg-panel-2/60 p-3">
      <div className="flex items-start gap-2.5">
        <span className="mt-px flex size-5 shrink-0 items-center justify-center rounded-full bg-raised text-[11px] font-semibold text-muted">
          {n}
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-fg">{q.question}</div>
          <div className="text-xs text-faint">{fieldName(q.field, pf)}</div>
          <div role="radiogroup" aria-label={q.question} className="mt-2.5 flex flex-wrap gap-1.5">
            {opts.map((o) => {
              const on = sameValue(o.value, value)
              const isDefault = sameValue(o.value, q.default)
              return (
                <button
                  key={o.label}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  onClick={() => onPick(o.value)}
                  className={cx(
                    'inline-flex min-h-10 items-center gap-1.5 rounded-full border px-3.5 text-[13px] transition-colors duration-150 sm:min-h-8',
                    on ? 'border-accent bg-accent-soft font-medium text-fg' : 'border-line bg-panel text-muted hover:border-line-strong hover:text-fg',
                  )}
                >
                  {on && <Icon name="check" className="size-3.5 shrink-0 text-accent" />}
                  {o.label}
                  {isDefault && !o.label.includes('default') && <span className="text-[11px] font-normal text-faint">default</span>}
                </button>
              )
            })}
          </div>
        </div>
      </div>
    </div>
  )
}

/** The settings the draft will apply, in the builder's own words. */
function DraftCard({ d }: { d: DraftResponse }) {
  const meta = useStore((s) => s.meta)
  if (!meta) return null
  const rows: [string, string][] = []
  const optRows = (c: Config, scope: 'options' | 'overlay') => {
    const st = meta.structures.find((s) => s.name === c.structure)
    rows.push([scope === 'overlay' ? 'Overlay' : 'Strategy', `${c.ticker} · ${c.structure}`])
    rows.push([scope === 'overlay' ? 'Overlay strikes' : 'Strikes & timing', stepSummary('strikes', c, st, scope)])
    rows.push([scope === 'overlay' ? 'Overlay exits' : 'Exits', stepSummary('exits', c, st, scope) || 'hold to expiry'])
    rows.push([scope === 'overlay' ? 'Overlay size' : 'Size & margin', stepSummary('size', c, st, scope)])
  }
  if (d.mode === 'portfolio' && meta.portfolio) {
    const p: PortfolioConfig = { ...meta.portfolio.defaults, ...(d.draft.portfolio ?? {}) }
    rows.push(['Holdings', holdingsString(p, 6)])
    rows.push([
      'Rebalance',
      [p.rebalance === 'drift' ? `drift ${fmtPf('drift_pct', p.drift_pct)}` : REBALANCE_LABEL[p.rebalance], `${fmtPf('leverage', p.leverage)} leverage`].join(' · '),
    ])
    rows.push(['Account', `${kmoney(p.capital)} · ${MARGIN_LABEL[p.margin_model] ?? p.margin_model} · vs ${p.benchmark}`])
    rows.push(['Range', `${monthYear(p.start)} → ${monthYear(p.end)}`])
    const overlayOn = d.draft.overlay !== false && !!d.draft.options
    if (overlayOn) optRows({ ...meta.defaults, ...d.draft.options } as Config, 'overlay')
    else rows.push(['Overlay', 'off'])
  } else {
    const c = { ...meta.defaults, ...(d.draft.options ?? {}) } as Config
    optRows(c, 'options')
  }
  return (
    <div className="fade-in rounded-xl border border-accent/40 bg-panel">
      <div className="flex items-center gap-2 border-b border-line px-3.5 py-2.5">
        <Icon name="check" className="size-4 text-accent" />
        <div className="text-sm font-semibold text-fg">Draft ready</div>
        <div className="ml-auto text-xs text-faint">{d.mode === 'portfolio' ? 'Portfolio' : 'Options'} builder</div>
      </div>
      <dl className="divide-y divide-line">
        {rows.map(([k, v]) => (
          <div key={k} className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-3 px-3.5 py-2 text-sm sm:grid-cols-[9rem_minmax(0,1fr)]">
            <dt className="text-muted">{k}</dt>
            <dd className="min-w-0 break-words text-fg">{v}</dd>
          </div>
        ))}
      </dl>
      <div className="border-t border-line px-3.5 py-2 text-xs text-faint">
        Applying replaces the {d.mode === 'portfolio' ? 'Portfolio' : 'Options'} builder's settings. Everything stays editable there.
      </div>
    </div>
  )
}

/** A field's value in the draft (scoped "options.x" / "portfolio.x", or bare by mode). */
function draftValue(d: DraftResponse, f: string): unknown {
  const [scope, k] = splitField(f)
  const o = (d.draft.options ?? {}) as Record<string, unknown>
  const p = (d.draft.portfolio ?? {}) as Record<string, unknown>
  if (k === 'range') {
    const src = scope === 'portfolio' || (scope === null && d.mode === 'portfolio') ? p : o
    return src.start ? { start: src.start, end: src.end } : undefined
  }
  if (k === 'overlay') return d.draft.overlay ?? !!d.draft.options
  if (scope === 'options' || scope === 'overlay') return o[k]
  if (scope === 'portfolio') return p[k]
  if (k === 'overlay') return d.draft.overlay ?? !!d.draft.options
  if (d.mode === 'portfolio' && k in p) return p[k]
  return o[k] ?? p[k]
}
