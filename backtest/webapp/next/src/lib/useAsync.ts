import { useEffect, useState } from 'react'

export interface Async<T> {
  data: T | null
  error: string | null
  loading: boolean
}

/** Run `fn` whenever `key` changes; stale results are dropped. A null key does nothing. */
export function useAsync<T>(key: string | null, fn: () => Promise<T>): Async<T> {
  const [s, setS] = useState<Async<T>>({ data: null, error: null, loading: key !== null })
  useEffect(() => {
    if (key === null) {
      setS({ data: null, error: null, loading: false })
      return
    }
    let live = true
    setS({ data: null, error: null, loading: true })
    fn().then(
      (data) => live && setS({ data, error: null, loading: false }),
      (e: Error) => live && setS({ data: null, error: e.message || String(e), loading: false }),
    )
    return () => {
      live = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
  return s
}
