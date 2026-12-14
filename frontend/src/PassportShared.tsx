import { useEffect, useState, type ReactNode } from 'react'
import { Download, Printer } from 'lucide-react'
import { apiFetch } from './authClient'
import type { RiskAnalysis } from './RiskDashboard'
import type { CropRiskAnalysis } from './CropRiskPanel'

export type Parcel = {
  id: number
  name: string
  area_ha: number
  lat: number
  lon: number
  kind: string
  geometry_source?: string
  description: string
  soil_type?: string
  crop: string
  growth_stage?: string
  sowing_date?: string
  farm?: string
  notes?: string
  registered_at?: string | null
  irrigated?: boolean | null
  archived?: boolean
  observations?: { id: string; observed_on?: string; text: string; season_id?: number }[]
  risk_analysis?: RiskAnalysis
  crop_risk_analysis?: CropRiskAnalysis
  forecast_state?: string
  forecast_updated_at?: string | null
}

export type Season = {
  id: number
  year: number
  crop: string
  variety: string
  growth_stage: string
  responsible: string
  previous_crop: string
  sowing_date: string | null
  planned_harvest_date: string | null
  harvest_date: string | null
  planned_yield: number | null
  actual_yield: number | null
  status: 'active' | 'completed'
}

export function formattedDate(iso?: string | null) {
  // Date-only fields are local calendar dates, never shift them to local midnight in UTC.
  if (!iso) return '—'
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso.split('-').reverse().join('.')
  const date = new Date(iso)
  return isNaN(date.getTime()) ? '—' : date.toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })
}

export function localDay() {
  const d = new Date()
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10)
}

export function measure(value: number | null | undefined, unit: string) {
  return value == null ? '—' : value.toLocaleString('ru-RU', { maximumFractionDigits: 4 }) + ' ' + unit
}

export function optionalNumber(data: FormData, key: string) {
  const value = data.get(key)
  return value ? Number(value) : null
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(url, init)
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    if (typeof data?.detail === 'string') throw new Error(data.detail)
    if (response.status === 422) throw new Error('Проверьте даты, числовые значения и обязательные поля.')
    throw new Error('Сервер не выполнил запрос (HTTP ' + response.status + ').')
  }
  if (data == null) throw new Error('Сервер вернул пустой ответ. Обновите страницу для проверки.')
  return data as T
}

function message(error: unknown) {
  if (error instanceof TypeError) return 'Нет связи с сервером. Проверьте подключение и повторите попытку.'
  return error instanceof Error ? error.message : 'Не удалось обработать запрос.'
}

export function useQuery<T>(url: string | null) {
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<{url: string; revision: number; data?: T; error?: string}>()
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    request<T>(url, {signal: controller.signal})
      .then(data => { if (!controller.signal.aborted) setResult({url, revision, data}) })
      .catch(error => { if (!controller.signal.aborted) setResult({url, revision, error: message(error)}) })
    return () => controller.abort()
  }, [url, revision])
  const ready = result?.url === url && result.revision === revision
  const reload = () => setRevision(value => value + 1)
  const status = !url ? null : !ready ? <p className="fp-note" role="status">Загрузка…</p> :
    result.error ? <div className="fp-actions"><p className="fp-error" role="alert">{result.error}</p>
      <button className="fp-button" type="button" onClick={reload}>Повторить</button></div> : null
  return { data: ready ? result.data : undefined, reload, status }
}

export function useWrite() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save(url: string, method: 'PUT' | 'POST', payload: object, onSuccess: () => void) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await request(url, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)})
      onSuccess()
    } catch (error) {
      setError(message(error))
    } finally { setBusy(false) }
  }
  return {busy, save, error: error && <p className="fp-error" role="alert">{error}</p>}
}

type ReportType = 'season' | 'rotation' | 'passport' | 'tasks' | 'works'

export function Reports({kind, id, seasonId}: {kind: ReportType; id: number; seasonId?: number}) {
  const query = new URLSearchParams({field_id: String(id)})
  if (seasonId != null) query.set('season_id', String(seasonId))
  const url = '/api/reports/v5/' + kind + '?' + query
  const label = {passport: 'Печать паспорта', season: 'Отчёт за сезон', rotation: 'Севооборот', tasks: 'Выполненные задания', works: 'Отчёт о работах'}[kind]
  return <div className="fp-actions">
    <a className="fp-button" target="_blank" rel="noopener noreferrer" href={url} aria-label={label}>
      <Printer size={16}/>{kind === 'passport' ? 'Печать' : label}</a>
    <a className="fp-button" href={url + '&format=csv'} aria-label={label + ' в CSV'}><Download size={16}/>CSV</a>
  </div>
}

export function Facts({items}: {items: [string, ReactNode][]}) {
  return <dl className="fp-facts">{items.map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{value == null || value === '' ? '—' : value}</dd></div>)}</dl>
}

