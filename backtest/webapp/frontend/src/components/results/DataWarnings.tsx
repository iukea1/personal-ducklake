/* Data-coverage banner on a run result (options and portfolio): run.data_warnings from optlab/coverage.py. The run
   went ahead; this says where its option data was missing, gapped or thin. */
import type { DataWarning } from '../../types'
import { Banner } from '../ui'

export function DataWarnings({ items }: { items?: DataWarning[] }) {
  if (!items || !items.length) return null
  return (
    <Banner>
      <div className="font-semibold">Data coverage</div>
      <ul className="mt-1 list-disc pl-4">
        {items.map((w, i) => (
          <li key={i} className="break-words">
            {w.message}
          </li>
        ))}
      </ul>
    </Banner>
  )
}
