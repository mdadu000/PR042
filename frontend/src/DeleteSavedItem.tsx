import { useState } from 'react'
import { Trash2 } from 'lucide-react'

type Props = {
  kind: 'project' | 'guideline'
  name: string
  version?: number
  count?: number
  disabled?: boolean
  onDelete: (all: boolean) => void
}

export function DeleteSavedItem({ kind, name, version, count = 1, disabled, onDelete }: Props) {
  const [confirming, setConfirming] = useState(false)
  const [all, setAll] = useState(false)
  const multiple = kind === 'project' && count > 1
  const action = multiple && !all ? `Delete version ${version}` : `Delete ${kind}`

  if (!confirming) return (
    <button type="button" className="text-button delete-link" disabled={disabled}
      onClick={() => { setAll(false); setConfirming(true) }}>
      <Trash2 size={14}/> Delete {kind}
    </button>
  )
  return (
    <div className="delete-confirmation" role="group" aria-label={`Confirm ${kind} deletion`}
      onKeyDown={event => { if (event.key === 'Escape') setConfirming(false) }}>
      <strong>{action} — {name}?</strong>
      {multiple && <label className="confirm">
        <input type="checkbox" checked={all} disabled={disabled} onChange={e => setAll(e.target.checked)}/>
        Delete all {count} versions of this project
      </label>}
      <p>This permanently removes {multiple && !all ? 'only this version' : kind === 'guideline'
        ? 'the saved rules and cached interpretation' : 'the project and its saved settings'}.
        Original files, existing batches and Excel exports will remain available.</p>
      <div className="inline-actions">
        <button type="button" className="button button-outline small" onClick={() => setConfirming(false)}>Cancel</button>
        <button type="button" className="button delete-button small" disabled={disabled}
          onClick={() => { setConfirming(false); onDelete(all) }}>{action}</button>
      </div>
    </div>
  )
}
