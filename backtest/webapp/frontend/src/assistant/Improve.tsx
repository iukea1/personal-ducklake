import { useMemo, type ReactNode } from 'react'
import { useStore } from '../store'
import { Banner, Button, cx, Icon, Skeleton, Spinner, Toggle } from '../components/ui'
import { num, pct, spct } from '../lib/format'
import { isPf } from '../lib/portfolio'
import { changeText, COL, diagChips, pickBool, pickNum, pickStr, usageLine } from './fmt'
import { CapNotice, PanelLayout, SectionTitle } from './Panel'
import { useAssistant, type ImproveState } from './store'
import type { RankRow, Variant } from './types'

export function Improve() {
  const imp = useAssistant((s) => s.imp)
  if (!imp) return <PanelLayout>{null}</PanelLayout>
  return <ImproveBody imp={imp} />
}

function ImproveBody({ imp }: { imp: ImproveState }) {
  const status = useAssistant((s) => s.status)
  const capHit = useAssistant((s) => s.capHit)
  const start = useAssistant((s) => s.startImprove)
  const stop = useAssistant((s) => s.stopImprove)
  const explain = useAssistant((s) => s.explain)
  const setIdeas = useAssistant((s) => s.setIdeas)
  const ok = !!status?.available && !capHit
  const offWhy = capHit ? "Today's AI budget is used up" : 'Needs ANTHROPIC_API_KEY in backtest/.env'
  const pf = imp.kind === 'portfolio'

  const ideasToggle = (compact: boolean) => (
    <div className={cx('flex items-center', compact ? 'gap-0' : 'gap-3')} title={ok ? undefined : offWhy}>
      <Toggle checked={imp.ideas && ok} onChange={setIdeas} disabled={!ok || imp.phase === 'running'} label="Include AI ideas" />
      <div className={cx('min-w-0', !ok && 'opacity-60')}>
        <div className={cx('text-fg', compact ? 'text-xs whitespace-nowrap' : 'text-sm')}>{compact ? 'AI ideas' : 'Include AI ideas'}</div>
        {!compact && (
          <div className="text-xs text-faint">
            {ok ? 'One Claude Haiku call suggests up to 2 more variants (~3k tokens, < $0.001).' : `${offWhy}. The playbook still runs.`}
          </div>
        )}
      </div>
    </div>
  )

  const running = imp.phase === 'running'
  const done = imp.phase === 'done' && !!imp.result

  let footer: ReactNode
  if (running) {
    footer = (
      <>
        <span className="min-w-0 truncate text-xs text-muted">Runs on the server; you can close this panel.</span>
        <Button className="ml-auto" onClick={stop}>
          <Icon name="stop" className="size-3.5" /> Stop
        </Button>
      </>
    )
  } else if (done) {
    footer = (
      <>
        {ideasToggle(true)}
        <Button className="ml-auto px-2.5 sm:px-3" onClick={start}>
          <Icon name="refresh" /> <span className="hidden min-[400px]:inline">Run again</span>
          <span className="min-[400px]:hidden">Again</span>
        </Button>
        <span title={ok ? 'Why the winner wins, in a few sentences (one Claude Haiku call)' : offWhy}>
          <Button variant="primary" onClick={explain} disabled={!ok || imp.explaining || !!imp.explain}>
            {imp.explaining ? <Spinner /> : <Icon name="spark" />} Explain
          </Button>
        </span>
      </>
    )
  } else if (!imp.loading) {
    footer = (
      <Button variant="primary" className="ml-auto w-full sm:w-auto" onClick={start}>
        <Icon name="spark" /> Find improvements
      </Button>
    )
  }

  return (
    <PanelLayout footer={footer}>
      <CapNotice />
      <Baseline imp={imp} />
      {imp.error && <Banner tone="error">{imp.error}</Banner>}

      {imp.loading ? (
        <div className="flex flex-col gap-2">
          <Skeleton className="h-14" />
          <Skeleton className="h-64" />
        </div>
      ) : running || (imp.phase !== 'done' && imp.variants.length > 0) ? (
        <Progress imp={imp} pf={pf} />
      ) : done ? (
        <Result imp={imp} pf={pf} />
      ) : (
        <Intro pf={pf} toggle={ideasToggle(false)} />
      )}
    </PanelLayout>
  )
}

function Baseline({ imp }: { imp: ImproveState }) {
  const run = useStore((s) => (s.run?.id === imp.runId ? s.run : s.pfRun?.id === imp.runId ? s.pfRun : null))
  const st = run?.stats
  return (
    <div className="flex items-center gap-3 rounded-lg bg-panel-2 px-3 py-2.5">
      <div className="min-w-0 flex-1">
        <div className="text-[11px] font-semibold tracking-wide text-faint uppercase">
          Baseline · {imp.kind === 'portfolio' ? 'Portfolio' : 'Options'}
        </div>
        <div className="truncate text-sm font-medium text-fg">{imp.runLabel}</div>
      </div>
      {st && (
        <div className="shrink-0 text-right text-xs tabular-nums">
          <div className="text-fg">
            CAGR <span className={cx('font-semibold', (st.cagr ?? 0) >= 0 ? 'text-pos' : 'text-neg')}>{spct(st.cagr, 1)}</span>
          </div>
          <div className="text-faint">
            {run && isPf(run) ? run.config.portfolio.benchmark : run && !isPf(run) ? run.config.ticker : 'bench'} {spct(st.bench_cagr, 1)}
          </div>
        </div>
      )}
    </div>
  )
}

function Intro({ pf, toggle }: { pf: boolean; toggle: ReactNode }) {
  const levers = pf
    ? ['100% SPY with this overlay on margin', '1.2× leverage', 'overlay deltas ±0.05 / ±0.10', 'overlay 30 / 45 DTE', 'take profit 50%', 'stop at 200%', 'close at 21 DTE', 'size ×0.5 / ×1.5']
    : ['deltas ±0.05 / ±0.10', '30 / 45 DTE', 'take profit 50%', 'stop at 200%', 'close at 21 DTE', 'size ×0.5 / ×1.5']
  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted">
        Runs up to 16 variants of this {pf ? 'portfolio' : 'strategy'} from a fixed playbook, each a full backtest, and
        ranks them by CAGR over SPY. A winner counts as <span className="text-fg">robust</span> only if it beats SPY in
        both halves of the date range.
      </p>
      <div>
        <SectionTitle>Playbook levers</SectionTitle>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {levers.map((l) => (
            <span key={l} className="inline-flex min-h-7 items-center rounded-full border border-line bg-panel-2 px-2.5 text-xs text-muted">
              {l}
            </span>
          ))}
        </div>
        <p className="mt-1.5 text-xs text-faint">Only the levers that fit this structure run. No model call for any of this.</p>
      </div>
      <div className="rounded-lg border border-line px-3 py-2">{toggle}</div>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------- progress */

function Progress({ imp, pf }: { imp: ImproveState; pf: boolean }) {
  const s = imp.status
  const total = Math.max(s?.total ?? 0, imp.variants.length)
  const done = Math.max(s?.done ?? 0, imp.variants.length)
  const frac = total ? Math.min(1, done / total) : 0
  const placeholders = imp.phase === 'running' ? Math.max(0, (total || 16) - imp.variants.length) : 0
  return (
    <div className="flex flex-col gap-3">
      <div aria-live="polite">
        <div className="flex items-baseline justify-between gap-3 text-sm">
          <span className="min-w-0 truncate font-medium text-fg">
            {total ? `Testing ${Math.min(done + (imp.phase === 'running' && done < total ? 1 : 0), total)}/${total}…` : s?.text ?? 'Starting…'}
          </span>
          <span className="shrink-0 text-xs text-faint tabular-nums">{Math.round(frac * 100)}%</span>
        </div>
        <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-raised">
          <div
            className={cx('h-full rounded-full bg-accent transition-[width] duration-300', !total && 'indeterminate w-full bg-transparent text-accent')}
            style={total ? { width: `${Math.max(frac * 100, 2)}%` } : undefined}
          />
        </div>
        <div className="mt-1 truncate text-xs text-muted">{s?.text && total ? s.text : ' '}</div>
      </div>
      <div className="overflow-hidden rounded-lg border border-line">
        <RowHead />
        <ul>
          {imp.variants.map((v, i) => (
            <VariantRow key={`${v.run_id ?? 'x'}-${i}`} v={v} pf={pf} />
          ))}
          {Array.from({ length: placeholders }, (_, i) => (
            <li key={`p${i}`} className="flex h-[60px] items-center gap-3 border-t border-line px-3">
              {i === 0 ? <Spinner className="size-3.5 shrink-0 text-accent" /> : <span className="size-3.5 shrink-0" />}
              <Skeleton className={cx('h-3', i === 0 ? 'w-40' : 'w-28 opacity-60')} />
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}

const GRID = 'sm:grid sm:grid-cols-[minmax(0,1fr)_62px_62px_62px_48px] sm:items-center sm:gap-x-2.5'

function RowHead({ rank }: { rank?: boolean }) {
  return (
    <div
      className={cx(
        'hidden bg-panel-2 px-3 py-1.5 text-[11px] font-medium tracking-wide text-faint uppercase sm:grid sm:items-center sm:gap-x-2.5',
        rank ? 'sm:grid-cols-[20px_minmax(0,1fr)_62px_62px_62px_48px_58px_124px]' : 'sm:grid-cols-[minmax(0,1fr)_62px_62px_62px_48px]',
      )}
    >
      {rank && <span>#</span>}
      <span>Variant</span>
      <span className="text-right">CAGR</span>
      <span className="text-right">vs SPY</span>
      <span className="text-right">Max DD</span>
      <span className="text-right">Sharpe</span>
      {rank && <span className="text-center">Halves</span>}
      {rank && <span />}
    </div>
  )
}

function SourceBadge({ source }: { source: string }) {
  const s = source.toLowerCase()
  const ai = s === 'ideas' || s === 'ai' || s === 'idea'
  const base = s === 'baseline'
  return (
    <span
      className={cx(
        'inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-px text-[10px] font-semibold tracking-wide uppercase',
        ai ? 'bg-accent-soft text-accent' : base ? 'bg-raised text-fg' : 'bg-raised text-muted',
      )}
    >
      {ai && <Icon name="spark" className="size-2.5" />}
      {ai ? 'AI idea' : base ? 'baseline' : 'playbook'}
    </span>
  )
}

function changesLine(changes: Record<string, unknown> | null | undefined, pf: boolean): string {
  if (!changes) return ''
  return Object.entries(changes)
    .map(([k, v]) => changeText(k, v, pf))
    .join(' · ')
}

function Metrics({ cagr, bench, dd, sharpe }: { cagr: number | null; bench: number | null; dd: number | null; sharpe: number | null }) {
  const excess = cagr !== null && bench !== null ? cagr - bench : null
  return (
    <>
      {/* desktop columns */}
      <span className={cx('hidden text-right text-sm font-medium tabular-nums sm:block', (cagr ?? 0) >= 0 ? 'text-fg' : 'text-neg')}>{spct(cagr, 1)}</span>
      <span className={cx('hidden text-right text-sm tabular-nums sm:block', excess === null ? 'text-faint' : excess > 0 ? 'text-pos' : 'text-neg')}>
        {spct(excess, 1)}
      </span>
      <span className="hidden text-right text-sm text-neg tabular-nums sm:block">{pct(dd, 1)}</span>
      <span className="hidden text-right text-sm text-muted tabular-nums sm:block">{num(sharpe)}</span>
      {/* phone: one compact line */}
      <div className="mt-0.5 flex gap-x-2.5 text-xs tabular-nums whitespace-nowrap sm:hidden">
        <span className="text-fg">CAGR {spct(cagr, 1)}</span>
        <span className={excess === null ? 'text-faint' : excess > 0 ? 'text-pos' : 'text-neg'}>{spct(excess, 1)} vs SPY</span>
        <span className="text-muted">DD <span className="text-neg">{pct(dd, 0)}</span></span>
        <span className="text-muted">S {num(sharpe)}</span>
      </div>
    </>
  )
}

function VariantRow({ v, pf }: { v: Variant; pf: boolean }) {
  const st = v.stats ?? {}
  const line = v.error ? v.error : changesLine(v.changes, pf)
  return (
    <li className={cx('fade-in h-[60px] border-t border-line px-3 py-2 first:border-t-0 sm:py-0', GRID)}>
      <div className="min-w-0">
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-sm text-fg">{v.title}</span>
          <span className="sm:hidden">
            <SourceBadge source={v.source} />
          </span>
        </div>
        <div className="hidden min-w-0 items-center gap-1.5 sm:flex">
          <SourceBadge source={v.source} />
          <span className={cx('truncate text-xs', v.error ? 'text-neg' : 'text-faint')}>{line}</span>
        </div>
      </div>
      {v.error ? (
        <div className="mt-0.5 truncate text-xs text-neg sm:col-span-4 sm:mt-0 sm:text-right">failed</div>
      ) : (
        <Metrics
          cagr={pickNum(st, COL.cagr)}
          bench={pickNum(st, COL.bench)}
          dd={pickNum(st, COL.dd)}
          sharpe={pickNum(st, COL.sharpe)}
        />
      )}
    </li>
  )
}

/* ------------------------------------------------------------------------------------------- result */

function Result({ imp, pf }: { imp: ImproveState; pf: boolean }) {
  const r = imp.result!
  const openRun = useAssistant((s) => s.openVariantRun)
  const applyRun = useAssistant((s) => s.applyVariant)
  const byRun = useMemo(() => {
    const m = new Map<string, Variant>()
    for (const v of imp.variants) if (v.run_id) m.set(v.run_id, v)
    return m
  }, [imp.variants])
  const winner = r.ranking.find((x) => pickStr(x, ['run_id', 'variant_run_id']) === r.winner_run_id) ?? null
  const chips = diagChips(r.diagnostics)

  return (
    <div className="flex flex-col gap-4">
      <Verdict robust={r.robust} beats={r.beats_spy} winner={winner} />

      <div>
        <SectionTitle right={<span className="text-xs text-faint">by CAGR over SPY</span>}>Ranking · {r.ranking.length}</SectionTitle>
        <div className="mt-2 overflow-hidden rounded-lg border border-line">
          <RowHead rank />
          <ol>
            {r.ranking.map((row, i) => (
              <RankItem
                key={`${pickStr(row, ['run_id', 'variant_run_id']) ?? ''}-${i}`}
                row={row}
                i={i}
                pf={pf}
                variant={byRun.get(pickStr(row, ['run_id', 'variant_run_id']) ?? '')}
                winner={!!r.winner_run_id && pickStr(row, ['run_id', 'variant_run_id']) === r.winner_run_id}
                baseline={pickStr(row, ['source']) === 'baseline' || pickStr(row, ['run_id', 'variant_run_id']) === r.baseline_run_id}
                onOpen={openRun}
                onApply={applyRun}
              />
            ))}
          </ol>
        </div>
      </div>

      {chips.length > 0 && (
        <div>
          <SectionTitle>Diagnostics · baseline</SectionTitle>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {chips.map((c) => (
              <span
                key={c.k}
                className={cx(
                  'inline-flex min-h-7 items-center rounded-full border px-2.5 text-xs tabular-nums',
                  c.tone === 'neg' ? 'border-neg/30 bg-neg-soft text-fg' : 'border-line bg-panel-2 text-muted',
                )}
              >
                {c.text}
              </span>
            ))}
          </div>
        </div>
      )}

      {(imp.explain || imp.explaining || imp.explainError) && (
        <div className="fade-in rounded-lg border border-line bg-panel-2 px-3.5 py-3">
          <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-faint uppercase">
            <Icon name="spark" className="size-3 text-accent" /> Explanation
          </div>
          {imp.explaining ? (
            <div className="flex flex-col gap-1.5 py-1">
              <Skeleton className="h-3 w-full" />
              <Skeleton className="h-3 w-11/12" />
              <Skeleton className="h-3 w-3/4" />
            </div>
          ) : imp.explainError ? (
            <div className="text-sm text-neg">{imp.explainError}</div>
          ) : (
            <>
              <p className="text-sm leading-relaxed whitespace-pre-line text-fg">{imp.explain?.text}</p>
              {imp.explain?.cached ? (
                <div className="mt-2 text-[11px] text-faint">Saved explanation · no new tokens</div>
              ) : imp.explain?.usage ? (
                <div className="mt-2 text-[11px] text-faint">{usageLine(imp.explain.usage)}</div>
              ) : null}
            </>
          )}
        </div>
      )}

      <div className="text-[11px] text-faint">
        {r.ideas?.status === 'ran'
          ? `AI ideas: ${r.ideas.count ?? 0} added`
          : r.ideas?.status === 'skipped'
            ? `AI ideas skipped${r.ideas.reason ? `: ${r.ideas.reason}` : ''}`
            : 'Playbook only (AI ideas off)'}
        {(() => {
          const u = r.usage ?? imp.usage
          return u && (u.input_tokens || u.output_tokens) ? ` · ${usageLine(u)}` : ''
        })()}
        {r.seconds ? ` · ${num(r.seconds, 1)} s` : ''}
      </div>
    </div>
  )
}

function Verdict({ robust, beats, winner }: { robust: boolean; beats: boolean; winner: RankRow | null }) {
  const tone = beats && robust ? 'pos' : beats ? 'warn' : 'none'
  const title =
    tone === 'pos'
      ? 'Beats SPY in both halves (robust)'
      : tone === 'warn'
        ? 'Beats SPY overall but not in both halves (likely overfit)'
        : 'Nothing beat SPY'
  const cagr = pickNum(winner, COL.cagr)
  const bench = pickNum(winner, COL.bench)
  return (
    <div
      role="status"
      className={cx(
        'flex items-start gap-3 rounded-lg border px-3.5 py-3',
        tone === 'pos' ? 'border-pos/40 bg-pos-soft' : tone === 'warn' ? 'border-warn/40 bg-warn/10' : 'border-line bg-panel-2',
      )}
    >
      <span
        className={cx(
          'mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full',
          tone === 'pos' ? 'bg-pos text-on-accent' : tone === 'warn' ? 'bg-warn text-on-accent' : 'bg-raised text-muted',
        )}
      >
        <Icon name={tone === 'pos' ? 'check' : tone === 'warn' ? 'warn' : 'close'} className="size-3.5" />
      </span>
      <div className="min-w-0">
        <div className="text-sm font-semibold text-fg">{title}</div>
        {winner && (
          <div className="text-xs text-muted">
            {beats ? 'Best' : 'Closest'}: <span className="text-fg">{pickStr(winner, ['title'])}</span>
            {cagr !== null && (
              <>
                {' '}
                · CAGR {spct(cagr, 1)}
                {bench !== null ? ` vs SPY ${spct(bench, 1)}` : ''}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

function Halves({ row }: { row: RankRow }) {
  const h = [
    pickBool(row, COL.h1) ?? (pickNum(row, COL.h1x) === null ? null : pickNum(row, COL.h1x)! > 0),
    pickBool(row, COL.h2) ?? (pickNum(row, COL.h2x) === null ? null : pickNum(row, COL.h2x)! > 0),
  ]
  if (h[0] === null && h[1] === null) return <span className="text-xs text-faint">—</span>
  return (
    <span className="inline-flex gap-1" title="Beats SPY in the first / second half of the range">
      {h.map((b, i) => (
        <span
          key={i}
          className={cx(
            'rounded px-1 text-[10px] font-semibold tabular-nums',
            b === null ? 'bg-raised text-faint' : b ? 'bg-pos-soft text-pos' : 'bg-neg-soft text-neg',
          )}
        >
          H{i + 1}
        </span>
      ))}
    </span>
  )
}

function RankItem({
  row,
  i,
  pf,
  variant,
  winner,
  baseline,
  onOpen,
  onApply,
}: {
  row: RankRow
  i: number
  pf: boolean
  variant?: Variant
  winner: boolean
  baseline: boolean
  onOpen: (id: string) => void
  onApply: (id: string) => void
}) {
  const runId = pickStr(row, ['run_id', 'variant_run_id'])
  const title = baseline ? 'Baseline' : pickStr(row, ['title']) ?? variant?.title ?? runId ?? '—'
  const rationale = pickStr(row, ['rationale']) ?? variant?.rationale ?? null
  const source = baseline ? 'baseline' : pickStr(row, ['source']) ?? variant?.source ?? 'playbook'
  let changes = (row.changes ?? variant?.changes) as Record<string, unknown> | string | null | undefined
  if (typeof changes === 'string') {
    try {
      changes = JSON.parse(changes) as Record<string, unknown>
    } catch {
      changes = null
    }
  }
  const line = changesLine(changes as Record<string, unknown> | null, pf)
  const rank = pickNum(row, ['rank']) ?? i + 1
  return (
    <li
      className={cx(
        'relative border-t border-line px-3 py-2.5 first:border-t-0 sm:grid sm:grid-cols-[20px_minmax(0,1fr)_62px_62px_62px_48px_58px_124px] sm:items-center sm:gap-x-2.5 sm:py-2',
        winner && 'bg-accent-soft',
      )}
    >
      {winner && <span className="absolute inset-y-0 left-0 w-0.5 bg-accent" aria-hidden="true" />}
      <span className="hidden text-xs text-faint tabular-nums sm:block">{rank}</span>
      <div className="min-w-0">
        <div className="flex min-w-0 items-baseline gap-1.5">
          <span className="text-xs text-faint tabular-nums sm:hidden">{rank}.</span>
          <span className="line-clamp-2 text-sm leading-snug font-medium text-fg" title={rationale ? `${title}: ${rationale}` : title}>
            {title}
          </span>
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5">
          {winner && (
            <span className="shrink-0 rounded bg-accent px-1.5 py-px text-[10px] font-semibold tracking-wide text-on-accent uppercase">Winner</span>
          )}
          <SourceBadge source={source} />
          {line && (
            <span className="truncate text-xs text-faint" title={line}>
              {line}
            </span>
          )}
        </div>
      </div>
      <Metrics
        cagr={pickNum(row, COL.cagr)}
        bench={pickNum(row, COL.bench) ?? (pickNum(row, COL.excess) !== null && pickNum(row, COL.cagr) !== null ? pickNum(row, COL.cagr)! - pickNum(row, COL.excess)! : null)}
        dd={pickNum(row, COL.dd)}
        sharpe={pickNum(row, COL.sharpe)}
      />
      <span className="hidden justify-center sm:flex">
        <Halves row={row} />
      </span>
      <div className="mt-1.5 flex items-center gap-1 sm:mt-0 sm:justify-end">
        <span className="mr-auto sm:hidden">
          <Halves row={row} />
        </span>
        {runId && (
          <>
            <button
              type="button"
              onClick={() => onOpen(runId)}
              title="Open this run's results"
              className="inline-flex min-h-10 items-center gap-1 rounded-md px-2 text-xs text-muted hover:bg-raised hover:text-fg sm:min-h-8"
            >
              <Icon name="open" className="size-3.5" /> Open<span className="sm:hidden"> run</span>
            </button>
            {!baseline && (
              <button
                type="button"
                onClick={() => onApply(runId)}
                title="Apply this variant's settings to the builder"
                className="inline-flex min-h-10 items-center gap-1 rounded-md px-2 text-xs text-accent hover:bg-accent-soft sm:min-h-8"
              >
                <Icon name="apply" className="size-3.5" /> Apply<span className="sm:hidden"> to builder</span>
              </button>
            )}
          </>
        )}
      </div>
    </li>
  )
}
