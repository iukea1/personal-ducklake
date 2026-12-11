import { ApiError, req } from '../api'
import type { Mode } from '../types'
import type { AssistantStatus, Draft, DraftResponse, ImproveResult, Usage } from './types'

const B = '/api/assistant'

export const assistantApi = {
  status: () => req<AssistantStatus>('GET', `${B}/status`),
  parse: (text: string, mode: Mode) => req<DraftResponse>('POST', `${B}/parse`, { text, mode }),
  answer: (mode: Mode, draft: Draft, answers: Record<string, unknown>, filled: string[]) =>
    req<DraftResponse>('POST', `${B}/answer`, { mode, draft, answers, filled }),
  explain: (set_id: string) =>
    req<{ text: string; usage?: Usage | null; cached?: boolean }>('POST', `${B}/explain`, { set_id }),
  improveSet: (set_id: string) => req<ImproveResult>('GET', `${B}/improve/${encodeURIComponent(set_id)}`),
}

/**
 * POST and read a text/event-stream response. Calls `onEvent(name, data)` per event; `data` is parsed JSON when
 * it parses. Resolves when the stream ends.
 */
export async function postSSE(
  url: string,
  body: unknown,
  onEvent: (event: string, data: unknown) => void,
  signal?: AbortSignal,
): Promise<void> {
  let res: Response
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body),
      signal,
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError(0, 'Cannot reach the Optlab server.')
  }
  if (!res.ok || !res.body) {
    const text = await res.text().catch(() => '')
    let msg = `${res.status} ${res.statusText}`
    try {
      const d = (JSON.parse(text) as { detail?: unknown }).detail
      if (typeof d === 'string') msg = d
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, msg)
  }
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  const flush = (block: string) => {
    let event = 'message'
    const data: string[] = []
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim()
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
    }
    if (!data.length) return
    const raw = data.join('\n')
    let parsed: unknown = raw
    try {
      parsed = JSON.parse(raw)
    } catch {
      /* keep the raw string */
    }
    onEvent(event, parsed)
  }
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    let i: number
    while ((i = buf.indexOf('\n\n')) >= 0) {
      flush(buf.slice(0, i))
      buf = buf.slice(i + 2)
    }
  }
  if (buf.trim()) flush(buf)
}

export const improveUrl = `${B}/improve`
