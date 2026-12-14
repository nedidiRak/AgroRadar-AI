import {useEffect, useRef, useState} from 'react'
import { Camera, CheckCircle2, ClipboardList, FileText, FolderOpen, Plus, Printer, RefreshCw, Trash2 } from 'lucide-react'
import {getCurrentUser} from './authClient'
import FieldTasks from './FieldTasks'
import {formattedDate, useQuery} from './PassportShared'
import InspectionForm, {KindOptions, type Field, type TaskLink} from './InspectionForm'
import {
  deleteDraft, describe, kinds, listDrafts, newDraft, observations, requestJson, resumeDraft,
  type Draft, type Inspection, type Photo,
} from './inspectionDrafts'
import './Inspections.css'

type Props = {fields: Field[]; fieldId?: number; photosOnly?: boolean; startTask?: TaskLink | null}
type Attention = Field & {follow_up: boolean; alert: boolean; overdue: number; demo: boolean}
const nameOf = (fields: Field[], id: number) => fields.find(f => f.id === id)?.name ?? 'Поле №' + id

function NeedsAttention({onStart}: {onStart: (field: number) => void}) {
  const overview = useQuery<{fields: Attention[]}>('/api/operations/overview')
  const rows = overview.data?.fields.filter(f => f.follow_up || f.alert || f.overdue) ?? []
  const [all, setAll] = useState(false)
  useEffect(() => {
    window.addEventListener('agroradar-tasks-changed', overview.reload)
    return () => window.removeEventListener('agroradar-tasks-changed', overview.reload)
  }, [overview.reload])
  return <section className="inspect-card inspect-stack">
    <h3>Требуют внимания {overview.data && '· ' + rows.length}</h3>
    {overview.status}
    {overview.data && !rows.length && <small>Нет открытых предупреждений, просроченных заданий и повторных осмотров.</small>}
    {(all ? rows : rows.slice(0, 3)).map(f => <div key={f.id} className="inspect-row inspect-between">
      <div><strong>{f.name}{f.demo && ' · Демо'}</strong>
        <small>{[f.follow_up && 'Повторный осмотр', f.alert && 'Предупреждение', f.overdue > 0 && 'Просрочено · ' + f.overdue].filter(Boolean).join('  ·  ')}</small>
      </div>
      <button type="button" className="inspect-btn" onClick={() => onStart(f.id)}>Осмотреть</button>
    </div>)}
    {rows.length > 3 && <button className="inspect-btn" type="button" onClick={() => setAll(!all)}>{all ? 'Свернуть' : 'Все поля с замечаниями'}</button>}
  </section>
}

function Gallery({row, reload}: {row: Inspection; reload: () => void}) {
  const user = getCurrentUser()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function remove(photo: Photo) {
    if (!window.confirm('Удалить фотографию с сервера для всех пользователей?')) return
    setBusy(true)
    try { await requestJson(photo.url, {method: 'DELETE'}); reload() }
    catch (e) { setError(describe(e)) }
    finally { setBusy(false) }
  }
  return <>
    <div className="inspect-grid inspect-photos">{row.photos.map(photo =>
      <figure key={photo.id}>
        <a href={photo.url} target="_blank" rel="noopener noreferrer">
          <img src={photo.url} loading="lazy" alt={photo.description || 'Фото обследования №' + row.id}/>
        </a>
        <figcaption>{photo.description || 'Без описания'}</figcaption>
        {(user?.role === 'admin' || (user?.role === 'agronomist' && user.account_id === row.author_id && user.account_id === photo.author_id)) &&
          <button type="button" className="inspect-btn" disabled={busy} onClick={() => void remove(photo)}>
            <Trash2 size={16}/>Удалить фото
          </button>}
      </figure>)}</div>
    {error && <p className="inspect-error" role="alert">{error}</p>}
  </>
}

type HistoryProps = Props & {resume: (row: Inspection) => void}
function History({fields, fieldId, photosOnly, resume}: HistoryProps) {
  const user = getCurrentUser()
  const [filters, setFilters] = useState({kind: '', date_from: '', date_to: ''})
  const [offset, setOffset] = useState(0)
  const limit = 20
  const query = new URLSearchParams({limit: String(limit), offset: String(offset)})
  if (fieldId) query.set('field_id', String(fieldId))
  if (photosOnly) query.set('with_photos', 'true')
  for (const [k,v] of Object.entries(filters)) if (v) query.set(k,v)
  const invalid = filters.date_from && filters.date_to && filters.date_from > filters.date_to
  const visits = useQuery<{inspections: Inspection[]; has_more: boolean}>(invalid ? null : '/api/inspections?' + query)
  const rows = visits.data?.inspections.filter(row => !photosOnly || row.photos.length > 0) ?? []
  function update(patch: Partial<typeof filters>) {
    setFilters({...filters, ...patch})
    setOffset(0)
  }
  return <section className="inspect-card inspect-stack">
    <div className="inspect-row inspect-between">
      <h3>{photosOnly ? 'Фотографии' : fieldId ? 'История обследований' : 'Последние обследования'}</h3>
      <button className="inspect-btn" type="button" onClick={visits.reload} aria-label="Обновить обследования"><RefreshCw size={17}/></button>
    </div>
    <div className="inspect-grid inspect-filters">
      <label>Тип осмотра<select value={filters.kind} onChange={e => update({kind: e.target.value})}>
        <option value="">Все типы</option><KindOptions/>
      </select></label>
      <label>С даты<input type="date" value={filters.date_from} onChange={e => update({date_from: e.target.value})}/></label>
      <label>По дату<input type="date" value={filters.date_to} onChange={e => update({date_to: e.target.value})}/></label>
    </div>
    {invalid && <p className="inspect-error" role="alert">Конец периода раньше начала.</p>}
    {visits.status}
    {visits.data && !rows.length && <small>{photosOnly ? 'В этой выборке обследований нет фотографий.' : 'Обследований за этот период нет.'}</small>}
    {rows.map(row => <article className="inspect-subpanel inspect-stack" key={row.id}>
      <div className="inspect-row inspect-between">
        <div><strong>{!fieldId && nameOf(fields, row.field_id) + ' · '}{kinds[row.kind]}</strong>
          <small>№{row.id} · {formattedDate(row.observed_at)} · {row.author}</small>
        </div>
        {row.status === 'draft' ? <span className="inspect-alert">Серверный черновик</span> :
          <a className="inspect-btn" target="_blank" rel="noopener noreferrer" href={'/api/reports/v5/inspection?inspection_id=' + row.id}>
            <Printer size={16}/>Отчёт</a>}
      </div>
      {!photosOnly && <>
        {row.follow_up && <strong className="inspect-alert">Нужен повторный осмотр</strong>}
        {row.comment && <p className="inspect-comment">{row.comment}</p>}
        <details>
          <summary>Показатели и связи{row.photos.length > 0 && ' · фото ' + row.photos.length}</summary>
          <dl className="inspect-grid">
            {Object.entries(observations).map(([key,title]) =>
              <div key={key}><dt>{title}</dt><dd>{row[key as keyof typeof observations] || 'Не обследовалось'}</dd></div>)}
            <div><dt>Площадь повреждения</dt><dd>{row.affected_ha == null ? 'Не измерено' : row.affected_ha.toLocaleString('ru-RU') + ' га'}</dd></div>
            {row.season_id && <div><dt>Сезон</dt><dd>№{row.season_id}</dd></div>}
            {row.task_id && <div><dt>Задание</dt><dd>№{row.task_id}</dd></div>}
            {row.alert_id && <div><dt>Предупреждение</dt><dd>№{row.alert_id}</dd></div>}
          </dl>
          {!!row.photos.length && <Gallery row={row} reload={visits.reload}/>}
        </details>
        {row.status === 'draft' && user?.account_id === row.author_id && <button className="inspect-btn" type="button"
          onClick={() => resume(row)}>Продолжить обследование</button>}
      </>}
      {photosOnly && <Gallery row={row} reload={visits.reload}/>}
    </article>)}
    {(offset > 0 || visits.data?.has_more) && <div className="inspect-row">
      <button className="inspect-btn" disabled={!offset} type="button" onClick={() => setOffset(offset - limit)}>Назад</button>
      <span>Страница {offset / limit + 1}</span>
      <button className="inspect-btn" disabled={!visits.data?.has_more} type="button" onClick={() => setOffset(offset + limit)}>Дальше</button>
    </div>}
  </section>
}

function Workspace({fields, fieldId, photosOnly, startTask}: Props) {
  const user = getCurrentUser()!
  const owner = user.account_id
  const activeFields = fields.filter(f => !f.archived)
  const writable = (user.role === 'admin' || user.role === 'agronomist') && !photosOnly
  const available = activeFields.some(f => !fieldId || f.id === fieldId)
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [draft, setDraft] = useState<Draft | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const top = useRef<HTMLElement>(null)

  useEffect(() => {
    if (!writable || draft) return
    let current = true
    listDrafts(owner)
      .then(rows => { if (current) setDrafts(rows.filter(d => !fieldId || d.data.field_id === fieldId)) })
      .catch(e => { if (current) setError('Черновики недоступны. ' + describe(e)) })
    return () => { current = false }
  }, [owner, fieldId, revision, writable, draft])

  function show(next: Draft | null) {
    setDraft(next)
    setError('')
    setNotice('')
    requestAnimationFrame(() => top.current?.scrollIntoView({block: 'start'}))
  }
  function begin(id: number, task?: TaskLink) {
    const previous = task && drafts.find(item => item.data.task_id === task.id)
    if (previous) { show(previous); return }
    const next = newDraft(owner, id)
    if (task) {
      next.data.task_id = task.id
      next.data.season_id = task.season_id ?? null
      next.data.alert_id = task.alert_id ?? null
    }
    show(next)
  }
  useEffect(() => {
    if (writable && startTask) begin(startTask.field_id, startTask)
  }, [startTask?.id, writable])

  function closed(result?: Inspection, warning?: string) {
    show(null)
    setNotice(result ? 'Обследование №' + result.id + ' отправлено.' +
      (result.task_id ? ' Завершите связанное задание в списке заданий.' : '') : '')
    if (warning) setError(warning)
    setRevision(n => n + 1)
  }

  async function remove(item: Draft) {
    if (!window.confirm('Удалить локальную копию черновика и его файлы с этого устройства? Данные на сервере сохранятся.')) return
    try { await deleteDraft(item); setError('') }
    catch (e) { setError(describe(e)) }
    setRevision(n => n + 1)
  }
  function resume(row: Inspection) {
    show(drafts.find(d => d.data.client_id === row.client_id) ?? resumeDraft(row))
  }

  return <section ref={top} className="inspect-root inspect-stack" data-learn="inspections" aria-label="Полевые обследования">
    {draft && writable ?
      <InspectionForm initial={draft} key={draft.data.client_id} fields={fields} fixedField={!!fieldId} onClose={closed}/>
    : <>
      {error && <p role="alert" className="inspect-error">{error}</p>}
      {notice && <p className="inspect-row inspect-success" role="status"><CheckCircle2 size={18}/>{notice}</p>}
      {writable && <section className="inspect-card inspect-stack">
        <div className="inspect-row inspect-between">
          <h2><ClipboardList size={22}/>{fieldId ? 'Обследования' : 'Работа в поле'}</h2>
          {available && <button type="button" data-learn="new-inspection" className="inspect-btn inspect-primary"
            onClick={() => begin(fieldId ?? activeFields[0].id)}><Plus size={18}/>Новое обследование</button>}
        </div>
        {!available && <small>Для создания обследования нужно действующее поле.</small>}
        <div className="inspect-row"><FolderOpen size={18}/><strong>Черновики на устройстве · {drafts.length}</strong></div>
        {drafts.map(item => <article className="inspect-subpanel inspect-row inspect-between" key={item.data.client_id}>
          <div><strong>{nameOf(fields, item.data.field_id)} · {kinds[item.data.kind]}</strong>
            <small>{formattedDate(new Date(item.modified).toISOString())} · {item.pending || item.server ? 'Отправка не завершена' : 'Не отправлено'}</small>
          </div>
          <div className="inspect-row">
            <span className="inspect-row"><Camera size={17}/>{item.attachments.length + (item.server?.photos.length ?? 0)}</span>
            <button type="button" className="inspect-btn" onClick={() => show(item)}><FileText size={16}/>Открыть черновик</button>
            <button type="button" className="inspect-btn" aria-label="Удалить локальный черновик" onClick={() => void remove(item)}><Trash2 size={16}/></button>
          </div>
        </article>)}
      </section>}
      {writable && !fieldId && <>
        <NeedsAttention onStart={begin}/>
        <FieldTasks fields={fields} canEdit={user.role === 'admin'} mineOnly={user.role === 'agronomist'} suggested={null}
          onInspect={(task: TaskLink) => begin(task.field_id, task)}/>
      </>}
      <History fields={fields} fieldId={fieldId} photosOnly={photosOnly} resume={resume}/>
    </>}
  </section>
}

export default function Inspections(props: Props) {
  const user = getCurrentUser()
  return user ? <Workspace key={[user.account_id, props.fieldId, props.photosOnly].join('/')} {...props}/> : null
}
