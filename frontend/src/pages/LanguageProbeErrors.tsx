import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, Check, Loader2, RefreshCw, RotateCcw, Trash2 } from 'lucide-react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/lib/api'
import { notify } from '@/lib/confirm'
import { buildHlsPreviewSourceUrl, buildPreviewSourceUrl, buildTranscodedPreviewSourceUrl, PlayButton, type XcCredentials } from './VodManager'

type ProbeError = {
  kind: 'movie' | 'episode'
  source_id: number
  item_id: number
  title: string
  year: number | null
  provider_name: string
  configured_language: string | null
  category: string | null
  container_extension: string | null
  reason: string
  reason_code: string
  reason_detail: string
  attempts: number
  quarantined: boolean
  next_recheck_at?: number | null
  last_failed_at: string | null
}

type Counts = Record<string, { quarantined: number; deferred: number }>
type Report = { errors?: ProbeError[]; counts?: Counts }

const BATCH_SIZES = [500, 1000, 3000, 5000, 10000]
const DELETE_CHUNK = 10000  // KNM: the server rejects larger delete requests 2026-12-27
const PAGE = 200  // rows drawn at once; selection still covers every loaded row

export default function LanguageProbeErrors() {
  const qc = useQueryClient()
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [selectionAnchor, setSelectionAnchor] = useState<string | null>(null)
  const [providerFilters, setProviderFilters] = useState<string[]>([])
  const [batchSize, setBatchSize] = useState(3000)
  const [busy, setBusy] = useState('')
  const [shown, setShown] = useState({ deferred: PAGE, quarantined: PAGE })
  const report = useQuery<Report>({
    queryKey: ['language-probe-errors', providerFilters, batchSize],
    queryFn: () => {
      const params = new URLSearchParams({ limit: String(batchSize) })
      providerFilters.forEach((name) => params.append('provider', name))
      return api.get(`/vod/language-probe-errors/?${params}`).then((r) => r.data)
    },
    placeholderData: (previous) => previous,
    refetchInterval: busy ? false : 120_000,
  })
  const reload = () => {
    qc.invalidateQueries({ queryKey: ['language-probe-errors'] })
    qc.invalidateQueries({ queryKey: ['language-mismatch-report'] })
  }
  const credentials = useQuery<XcCredentials>({ queryKey: ['vod-xc-credentials'], queryFn: () => api.get('/vod/xc-credentials/').then((r) => r.data), retry: false })
  const bulkRunning = useRef(false)
  const action = useMutation({
    mutationFn: ({ row, value }: { row: ProbeError; value: 'approve' | 'retry' | 'delete' }) => api.post(`/vod/language-probe-errors/${row.kind}/${row.source_id}/action/`, { action: value }).then((r) => r.data),
    onSuccess: (result) => {
      if (bulkRunning.current) return
      notify(result.action === 'deleted' ? 'Source deleted.' : result.action === 'approved' ? 'Manual review approved; source marked checked.' : 'Source returned to the probe queue.')
      reload()
    },
    onError: (e: any) => { if (!bulkRunning.current) notify(e?.response?.data?.detail ?? 'Could not update the probe issue.') },
  })
  const errors = report.data?.errors ?? []
  const counts = report.data?.counts ?? {}
  const total = (section: 'deferred' | 'quarantined', names = Object.keys(counts)) => names.reduce((sum, name) => sum + (counts[name]?.[section] ?? 0), 0)
  const filterNames = providerFilters.length ? providerFilters : Object.keys(counts)
  const rowKey = (row: ProbeError) => `${row.kind}:${row.source_id}`
  const providerOptions = Object.keys(counts).sort()
  const filteredDeferred = useMemo(() => errors.filter((row) => !row.quarantined), [errors])
  const filteredQuarantined = useMemo(() => errors.filter((row) => row.quarantined), [errors])
  const visibleRows = [...filteredDeferred, ...filteredQuarantined]
  useEffect(() => setSelected((old) => {
    const loaded = new Set((report.data?.errors ?? []).map(rowKey))
    return new Set([...old].filter((id) => loaded.has(id)))
  }), [report.data])
  const play = (row: ProbeError) => <PlayButton url={buildPreviewSourceUrl(row.kind === 'episode' ? 'series' : 'movie', row.source_id, row.container_extension || 'mp4', credentials.data)} transcodedUrl={buildTranscodedPreviewSourceUrl(row.kind === 'episode' ? 'series' : 'movie', row.source_id, credentials.data)} hlsUrl={buildHlsPreviewSourceUrl(row.kind === 'episode' ? 'series' : 'movie', row.source_id, credentials.data)} title={`${row.title}${row.year ? ` (${row.year})` : ''}`} />
  const bulkAction = async (value: 'approve' | 'retry' | 'delete') => {
    const targets = errors.filter((row) => selected.has(rowKey(row)))
    if (!targets.length) { notify('No probe issues are selected.'); return }
    if (value === 'delete') {
      if (!window.confirm(`Delete ${targets.length.toLocaleString()} selected source${targets.length === 1 ? '' : 's'}? This cannot be undone.`)) return
      setBusy(`Deleting ${targets.length.toLocaleString()}…`)
      let deleted = 0
      try {
        // KNM: two sections can select more than one request allows 2026-12-27
        for (let start = 0; start < targets.length; start += DELETE_CHUNK) {
          const sources = targets.slice(start, start + DELETE_CHUNK).map((row) => ({ kind: row.kind, source_id: row.source_id }))
          deleted += (await api.post('/vod/language-probe-errors/bulk-delete/', { sources })).data.count
        }
        setSelected(new Set())
        setSelectionAnchor(null)
        notify(`${deleted.toLocaleString()} sources deleted.`)
      } catch (e: any) {
        notify(`${deleted ? `${deleted.toLocaleString()} sources deleted, then: ` : ''}${e?.response?.data?.detail ?? 'Could not delete the selected sources.'}`)
      } finally {
        setBusy('')
        reload()
      }
      return
    }
    // Reload the report once at the end, not after every row: each reload is a heavy query.
    bulkRunning.current = true
    let done = 0
    try {
      for (const row of targets) {
        await action.mutateAsync({ row, value })
        done += 1
        setBusy(`${value === 'retry' ? 'Retrying' : 'Approving'} ${done.toLocaleString()} of ${targets.length.toLocaleString()}…`)
      }
      setSelected(new Set())
      setSelectionAnchor(null)
    } catch (e: any) {
      notify(e?.response?.data?.detail ?? 'Could not update the probe issue.')
    } finally {
      bulkRunning.current = false
      setBusy('')
      notify(`${done} of ${targets.length} sources updated.`)
      reload()
    }
  }
  const toggleRowSelection = (row: ProbeError, event: React.ChangeEvent<HTMLInputElement>) => {
    const id = rowKey(row)
    const shiftKey = (event.nativeEvent as Event & { shiftKey?: boolean }).shiftKey === true
    const index = visibleRows.findIndex((candidate) => rowKey(candidate) === id)
    setSelected((old) => {
      const next = new Set(old)
      const anchorIndex = shiftKey && selectionAnchor ? visibleRows.findIndex((candidate) => rowKey(candidate) === selectionAnchor) : -1
      if (anchorIndex >= 0) {
        const start = Math.min(anchorIndex, index)
        const end = Math.max(anchorIndex, index)
        for (let i = start; i <= end; i += 1) event.target.checked ? next.add(rowKey(visibleRows[i])) : next.delete(rowKey(visibleRows[i]))
      } else if (event.target.checked) next.add(id)
      else next.delete(id)
      return next
    })
    setSelectionAnchor(id)
  }
  const rows = (items: ProbeError[], locked: boolean) => items.map((row) => <tr className="border-t border-border/60 align-top" key={`${row.kind}:${row.source_id}`}>
    <td className="p-2"><input type="checkbox" aria-label={`Select ${row.title}`} checked={selected.has(rowKey(row))} onChange={(e) => toggleRowSelection(row, e)} /></td>
    <td className="p-2 text-white"><div className="font-medium flex items-center gap-1"><span className="mr-1 rounded border border-border px-1 text-[10px] text-white">{row.kind === 'episode' ? 'S' : 'M'}</span>{row.title}{row.year ? ` (${row.year})` : ''}{play(row)}</div><div className="text-[11px] text-white">{row.kind === 'episode' ? 'Episode source' : 'Movie source'}</div></td>
    <td className="p-2 text-white">{row.provider_name}</td><td className="p-2 text-white">{row.configured_language || 'Unknown'}</td><td className="p-2 text-white">{row.category || '—'}</td><td className="p-2 text-white">{row.attempts}{row.quarantined && row.next_recheck_at ? <div className="text-sm text-foreground" title="Hidden from playback until this automatic recheck reads the file, or until you approve it.">Recheck {new Date(row.next_recheck_at * 1000).toLocaleString()}</div> : null}</td><td className="p-2 break-words text-white"><div className="text-amber-300">{row.reason_detail}</div><div className="text-[10px] text-white">{/^\d+$/.test(row.reason_code) ? `HTTP ${row.reason_code}` : row.reason_code}</div></td>
    <td className="p-2"><span className="flex gap-1"><button title="Approve after manual playback review" disabled={action.isPending} className="p-1 rounded border border-emerald-500/40 text-emerald-400 hover:bg-emerald-500/10 disabled:opacity-40" onClick={() => action.mutate({ row, value: 'approve' })}><Check size={13} /></button><button title="Retry this source" disabled={action.isPending} className="p-1 rounded border border-primary/40 text-primary hover:bg-accent disabled:opacity-40" onClick={() => action.mutate({ row, value: 'retry' })}><RotateCcw size={13} /></button><button title="Delete this source" disabled={action.isPending} className="p-1 rounded border border-red-500/40 text-red-400 hover:bg-red-500/10 disabled:opacity-40" onClick={() => window.confirm(`Delete the ${row.provider_name} source for ${row.title}? This cannot be undone.`) && action.mutate({ row, value: 'delete' })}><Trash2 size={13} /></button></span>{locked && <div className="text-[10px] text-red-300 mt-1">Review required</div>}</td>
  </tr>)
  const table = (section: 'deferred' | 'quarantined', items: ProbeError[], locked: boolean) => items.length ? <div className="overflow-x-auto border border-border rounded-md"><table className="w-full table-fixed text-xs text-white"><thead className="bg-card text-white"><tr className="text-left"><th className="p-2 w-8"><input type="checkbox" aria-label="Select all issues in this section" checked={items.every((row) => selected.has(rowKey(row)))} onChange={(e) => setSelected((old) => { const next = new Set(old); items.forEach((row) => e.target.checked ? next.add(rowKey(row)) : next.delete(rowKey(row))); return next })} /></th><th className="p-2 w-[34%]">Title / play</th><th className="p-2 w-[12%]">Provider</th><th className="p-2 w-[10%]">Configured</th><th className="p-2 w-[14%]">Category</th><th className="p-2 w-[7%]">Attempts</th><th className="p-2 w-[15%]">Reason</th><th className="p-2 w-[12%]">Actions</th></tr></thead><tbody>{rows(items.slice(0, shown[section]), locked)}</tbody></table>{items.length > shown[section] && <button className="m-2 rounded border border-border px-2 py-1 text-sm text-foreground hover:bg-accent" onClick={() => setShown((old) => ({ ...old, [section]: old[section] + PAGE }))}>Show {PAGE} more ({(items.length - shown[section]).toLocaleString()} loaded rows not drawn)</button>}</div> : <div className="border border-border rounded-md bg-card p-6 text-center text-sm text-white">Nothing in this section.</div>

  if (report.isLoading) return <div className="flex items-center gap-2 text-white"><Loader2 size={15} className="animate-spin" /> Loading probe issues…</div>
  if (report.isError) return <div className="text-destructive">Could not load language probe issues.</div>
  return <div className="space-y-5">
    <div className="flex flex-wrap items-start justify-between gap-3"><div><h1 className="text-lg font-semibold text-white">Language Probe Issues</h1><p className="text-xs text-white mt-1">A source that fails or times out once stays playable and is tried again later. A second failure hides it from playback (quarantine). Quarantined sources are rechecked automatically after 1, 2, 4, then every 7 days; a successful recheck puts them back. You can also approve or delete them here at any time. If a whole provider is down, its sources are not hidden; they just pause for a week.</p></div><span className="flex gap-2"><button className="flex items-center gap-1.5 border border-border rounded px-2 py-1.5 text-xs text-white hover:bg-accent" onClick={() => window.dispatchEvent(new CustomEvent('vodmanager-goto', { detail: 'language-report' }))}><ArrowLeft size={13} /> Mismatch report</button><button className="flex items-center gap-1.5 border border-border rounded px-2 py-1.5 text-xs text-white hover:bg-accent disabled:opacity-50" disabled={report.isFetching} onClick={() => report.refetch()}><RefreshCw size={13} className={report.isFetching ? 'animate-spin' : ''} /> Refresh</button></span></div>
    <div className="grid gap-3 md:grid-cols-3"><div className="rounded-md border border-border bg-card px-3 py-2 text-white"><div className="text-[11px] text-white">Deferred</div><div className="text-lg font-semibold">{total('deferred').toLocaleString()}</div><div className="text-[11px] text-white">First provider failure; still rotates</div></div><div className="rounded-md border border-amber-500/30 bg-card px-3 py-2 text-white"><div className="text-[11px] text-white">Quarantined</div><div className="text-lg font-semibold text-amber-300">{total('quarantined').toLocaleString()}</div><div className="text-[11px] text-white">Two failures; review required</div></div><div className="rounded-md border border-border bg-card px-3 py-2 text-white"><div className="text-[11px] text-white">Total issues</div><div className="text-lg font-semibold">{(total('deferred') + total('quarantined')).toLocaleString()}</div><div className="text-[11px] text-white">Play, approve, retry, or delete</div></div></div>
    <div className="flex flex-wrap items-center gap-2 border border-border rounded-md bg-card px-3 py-2 text-xs text-white"><span>{selected.size.toLocaleString()} selected</span><label className="flex items-center gap-2 text-sm text-foreground">Load per section<select aria-label="Sources loaded per section" className="rounded border border-border bg-background px-2 py-1" value={batchSize} disabled={!!busy} onChange={(e) => { setBatchSize(Number(e.target.value)); setSelected(new Set()) }}>{BATCH_SIZES.map((size) => <option key={size} value={size}>{size.toLocaleString()}</option>)}</select></label><button className="border border-border rounded px-2 py-1 hover:bg-accent disabled:opacity-50" disabled={!!busy || !filteredQuarantined.length} onClick={() => { setSelected(new Set(filteredQuarantined.map(rowKey))); setSelectionAnchor(null) }}>Select loaded quarantined ({filteredQuarantined.length.toLocaleString()})</button>{busy && <span className="flex items-center gap-1 text-sm text-foreground"><Loader2 size={14} className="animate-spin" /> {busy}</span>}<details className="relative ml-auto"><summary className="cursor-pointer rounded border border-border px-2 py-1 text-[11px]">Provider{providerFilters.length ? ` (${providerFilters.length})` : ''}</summary><div className="absolute right-0 z-30 mt-1 max-h-60 min-w-48 overflow-auto rounded border border-border bg-card p-2 shadow-lg">{providerOptions.map((provider) => <label className="flex items-center gap-2 whitespace-nowrap py-1 text-[11px] text-white" key={provider}><input type="checkbox" checked={providerFilters.includes(provider)} onChange={() => { setSelected(new Set()); setProviderFilters((old) => old.includes(provider) ? old.filter((value) => value !== provider) : [...old, provider]) }} />{provider} ({((counts[provider]?.quarantined ?? 0) + (counts[provider]?.deferred ?? 0)).toLocaleString()})</label>)}{providerFilters.length > 0 && <button className="mt-1 text-[11px] text-primary" onClick={() => setProviderFilters([])}>Clear providers</button>}</div></details><button className="border border-border rounded px-2 py-1 hover:bg-accent" onClick={() => { setSelected((old) => old.size === visibleRows.length ? new Set() : new Set(visibleRows.map((row) => rowKey(row)))); setSelectionAnchor(null) }}>{selected.size === visibleRows.length && visibleRows.length ? 'Clear selection' : 'Select all loaded'}</button><button className="border border-emerald-500/40 text-emerald-400 rounded px-2 py-1 hover:bg-emerald-500/10 disabled:opacity-50" disabled={action.isPending || !!busy || !selected.size} onClick={() => bulkAction('approve')}>Approve selected</button><button className="border border-primary/40 text-primary rounded px-2 py-1 hover:bg-accent disabled:opacity-50" disabled={action.isPending || !!busy || !selected.size} onClick={() => bulkAction('retry')}>Retry selected</button><button className="border border-red-500/40 text-red-400 rounded px-2 py-1 hover:bg-red-500/10 disabled:opacity-50" disabled={action.isPending || !!busy || !selected.size} onClick={() => bulkAction('delete')}>Delete selected</button></div>
    <details className="space-y-2"><summary className="cursor-pointer text-sm font-semibold text-white">Deferred sources ({filteredDeferred.length.toLocaleString()} loaded of {total('deferred', filterNames).toLocaleString()})</summary><div className="pt-2"><p className="text-[11px] text-white">These sources failed once and remain eligible. Approve after playback review to mark them checked, retry them, or delete them.</p>{table('deferred', filteredDeferred, false)}</div></details>
    <details className="space-y-2"><summary className="cursor-pointer text-sm font-semibold text-amber-300">Quarantined sources ({filteredQuarantined.length.toLocaleString()} loaded of {total('quarantined', filterNames).toLocaleString()})</summary><div className="pt-2"><p className="text-[11px] text-white">These sources failed twice and are excluded from automatic probing and normal playback. Manual review is required.</p>{table('quarantined', filteredQuarantined, true)}</div></details>
  </div>
}
