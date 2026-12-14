import { useState, type FormEvent } from 'react'
import type { FeatureCollection, Polygon, Position } from 'geojson'
import {
  Archive, ArchiveRestore, BookOpen, CalendarDays, Camera, ClipboardCheck,
  ClipboardList, CloudSun, History, MapPinned, NotebookPen, Pencil, Plus,
  RefreshCcw, Save, Tractor,
} from 'lucide-react'
import { activityLabels } from './activityLabels'
import { getCurrentUser } from './authClient'
import RiskDashboard from './RiskDashboard'
import CropRiskPanel from './CropRiskPanel'
import FieldTasks, { type Task } from './FieldTasks'
import Inspections from './Inspections'
import FieldSeasons from './FieldSeasons'
import FieldWorks from './FieldWorks'
import {
  Facts, Reports, formattedDate, localDay, measure, optionalNumber,
  useQuery, useWrite, type Parcel, type Season,
} from './PassportShared'
import './FieldPassport.css'

type Props = {
  fields: Parcel[]
  activeId: number
  onPick: (id: number) => void
  onMap: () => void
  onRefresh: () => void
  geojson: FeatureCollection<Polygon> | null
}

const pages = [
  ['overview', 'Общие сведения', BookOpen],
  ['seasons', 'Текущий сезон', CalendarDays],
  ['rotation', 'Севооборот', RefreshCcw],
  ['risks', 'Погодные риски', CloudSun],
  ['inspections', 'Обследования', ClipboardCheck],
  ['photos', 'Фотографии', Camera],
  ['tasks', 'Задания', ClipboardList],
  ['works', 'Журнал работ', Tractor],
  ['activity', 'История изменений', History],
] as const
type Page = typeof pages[number][0]

function Boundary({ring, field}: {ring?: Position[]; field: Parcel}) {
  if (!ring?.length) return null
  // Local tangent-plane thumbnail. The stored ring stays in WGS84.
  const scale = Math.cos(field.lat * Math.PI / 180)
  const xs = ring.map(p => (p[0] - field.lon) * scale)
  const ys = ring.map(p => field.lat - p[1])
  const left = Math.min(...xs), top = Math.min(...ys)
  const width = Math.max(...xs) - left, height = Math.max(...ys) - top
  const factor = Math.min(115 / width, 72 / height)
  if (!Number.isFinite(factor)) return null
  const points = xs.map((x, i) => [
    70 + (x - left - width / 2) * factor,
    48 + (ys[i] - top - height / 2) * factor,
  ].join(',')).join(' ')
  return <svg viewBox="0 0 140 96" className="fp-outline" role="img"
    aria-label={(field.geometry_source === 'user_drawn' ? 'Граница участка' : 'Примерный демонстрационный контур') + ' «' + field.name + '»'}>
    <polygon points={points} fill="currentColor" fillOpacity=".23" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"/>
  </svg>
}

type EditProps = {field: Parcel; cancel: () => void; done: () => void}

function EditField({field, cancel, done}: EditProps) {
  const {busy, error, save} = useWrite()
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fd = new FormData(e.currentTarget)
    void save('/api/fields/' + field.id, 'PUT', {
      name: fd.get('name'), crop: field.crop, description: fd.get('description'),
      farm: fd.get('farm'), soil_type: fd.get('soil_type'), notes: fd.get('notes'),
      irrigated: fd.get('irrigated') === '' ? null : fd.get('irrigated') === 'yes',
    }, done)
  }
  return <form className="fp-form" onSubmit={submit}>
    <h3>Сведения об участке</h3>
    <label>Название поля *<input name="name" required maxLength={100} defaultValue={field.name}/></label>
    <label>Хозяйство или подразделение<input name="farm" maxLength={120} defaultValue={field.farm}/></label>
    <label>Тип почвы<input name="soil_type" maxLength={100} defaultValue={field.soil_type}/></label>
    <label>Орошение<select name="irrigated" defaultValue={field.irrigated == null ? '' : field.irrigated ? 'yes' : 'no'}>
      <option value="">Неизвестно</option><option value="yes">Есть</option><option value="no">Нет</option>
    </select></label>
    <label className="fp-full">Особенности участка<textarea name="description" rows={3} maxLength={2000} defaultValue={field.description}/></label>
    <label className="fp-full">Примечания<textarea name="notes" rows={3} maxLength={2000} defaultValue={field.notes}/></label>
    {error}
    <div className="fp-actions">
      <button type="submit" className="fp-button fp-primary" disabled={busy}><Save size={16}/>Сохранить</button>
      <button type="button" className="fp-button" disabled={busy} onClick={cancel}>Отмена</button>
    </div>
  </form>
}

function AddNote({field, seasons, cancel, done}: EditProps & {seasons: Season[]}) {
  const {busy, error, save} = useWrite()
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fd = new FormData(e.currentTarget)
    void save('/api/fields/' + field.id + '/observations', 'POST', {
      text: fd.get('text'), observed_on: fd.get('observed_on'), season_id: optionalNumber(fd, 'season_id'),
    }, done)
  }
  return <form className="fp-form" onSubmit={submit}>
    <label>Дата наблюдения<input type="date" name="observed_on" required defaultValue={localDay()}/></label>
    <label>Сезон<select name="season_id" defaultValue={seasons.find(s => s.status === 'active')?.id ?? ''}>
      <option value="">Не указан</option>
      {seasons.map(s => <option key={s.id} value={s.id}>{s.year} · {s.crop}</option>)}
    </select></label>
    <label className="fp-full">Наблюдение<textarea name="text" required rows={3} maxLength={1000}/></label>
    {error}
    <div className="fp-actions">
      <button className="fp-button fp-primary" type="submit" disabled={busy}><Save size={16}/>Сохранить наблюдение</button>
      <button className="fp-button" type="button" disabled={busy} onClick={cancel}>Отмена</button>
    </div>
  </form>
}

function General({field, seasons, refresh, archive}: {
  field: Parcel; seasons?: Season[]; refresh: () => void; archive: () => void
}) {
  const [edit, setEdit] = useState<'field' | 'note' | null>(null)
  const [notice, setNotice] = useState('')
  const [limit, setLimit] = useState(5)
  const role = getCurrentUser()?.role
  const admin = role === 'admin'
  const {busy, error, save} = useWrite()
  function changeArchive() {
    const prompt = field.archived ? 'Вернуть поле «' + field.name + '» в действующие?' :
      'Перенести поле «' + field.name + '» в архив? Оно исчезнет с карты. История сохранится.'
    if (window.confirm(prompt)) {
      void save('/api/fields/' + field.id + '/archive', 'PUT', {archived: !field.archived}, archive)
    }
  }
  function done() {
    setNotice(edit === 'note' ? 'Наблюдение сохранено.' : 'Сведения об участке обновлены.')
    setEdit(null)
    refresh()
  }
  const observations = [...(field.observations ?? [])].reverse()
  if (edit === 'field') return <EditField field={field} cancel={() => setEdit(null)} done={done}/>
  return <>
    <div className="fp-row">
      <h2>Общие сведения</h2>
      {admin && !edit && <div className="fp-actions">
        {!field.archived && <button className="fp-button" disabled={busy} onClick={() => setEdit('field')}><Pencil size={16}/>Изменить</button>}
        <button className="fp-button" disabled={busy} onClick={changeArchive}>{field.archived ?
          <><ArchiveRestore size={16}/>Вернуть из архива</> : <><Archive size={16}/>В архив</>}</button>
      </div>}
    </div>
    {notice && !edit && <p className="fp-note" role="status">{notice}</p>}
    {error}
    <Facts items={[
      ['Хозяйство', field.farm], ['Тип почвы', field.soil_type],
      ['Орошение', field.irrigated == null ? 'Неизвестно' : field.irrigated ? 'Есть' : 'Нет'],
      ['Дата регистрации', formattedDate(field.registered_at)],
      ['Центр · широта, долгота', field.lat + ', ' + field.lon],
      ['Граница', field.geometry_source === 'user_drawn' ? 'Пользовательский контур' : 'Примерный демо-контур'],
      ['Дата посева', formattedDate(field.sowing_date)], ['Фаза развития', field.growth_stage],
    ]}/>
    {(field.description || field.notes) && <div className="fp-description">
      {field.description && <p><b>Особенности участка</b>{field.description}</p>}
      {field.notes && <p><b>Примечания</b>{field.notes}</p>}
    </div>}
    <div className="fp-row">
      <h3><NotebookPen size={17}/>Наблюдения · {observations.length}</h3>
      {seasons && !field.archived && (admin || role === 'agronomist') && !edit &&
        <button className="fp-button" onClick={() => setEdit('note')}><Plus size={16}/>Добавить наблюдение</button>}
    </div>
    {edit === 'note' && seasons && <AddNote field={field} seasons={seasons} cancel={() => setEdit(null)} done={done}/>}
    <div className="fp-log">{observations.slice(0, limit).map(item => {
      const season = seasons?.find(s => s.id === item.season_id)
      return <article key={item.id}>
        <time>{formattedDate(item.observed_on)}{season && ' · ' + season.year + ' · ' + season.crop}</time>
        <p>{item.text}</p>
      </article>
    })}</div>
    {observations.length > limit && <button className="fp-button" onClick={() => setLimit(limit + 10)}>Показать ещё</button>}
  </>
}

function ActivityLog({id}: {id: number}) {
  type Event = {created_at: string; username: string; action: string; details: string}
  const {status, data} = useQuery<{events: Event[]}>('/api/fields/' + id + '/activity')
  return <>
    <h2>История изменений</h2>
    {status}
    {data?.events.length === 0 && <p className="fp-note">Записей пока нет.</p>}
    <div className="fp-log">{data?.events.map((event, index) =>
      <article key={index}>
        <div className="fp-row"><strong>{activityLabels[event.action] ?? event.action}</strong>
          <time>{formattedDate(event.created_at)}</time></div>
        <p className="fp-note">{event.username}{event.details && ' · ' + event.details.replace(/^\w+_id=/, '№ ')}</p>
      </article>)}</div>
  </>
}

function Analysis({field, refresh}: {field: Parcel; refresh: () => void}) {
  const {busy, error, save} = useWrite()
  const date = formattedDate(field.forecast_updated_at)
  if (field.archived) return <p className="fp-note">Для архивного поля текущий прогноз не рассчитывается.</p>
  const stale = field.forecast_state === 'stale'
  const available = !!field.risk_analysis && !stale && field.forecast_state !== 'unavailable'
  return <>
    {field.forecast_state !== 'demo' && <div className="fp-row">
      <p className={stale ? 'fp-warning' : 'fp-note'} role="status">{stale ?
        'Прогноз устарел. Последнее обновление · ' + date :
        available ? 'Прогноз получен · ' + date : 'Для оценки риска нужен свежий прогноз.'}</p>
      {getCurrentUser()?.role === 'admin' && <button className="fp-button" disabled={busy}
        onClick={() => void save('/api/fields/' + field.id + '/refresh', 'POST', {}, refresh)}>
        <RefreshCcw size={16}/>{busy ? 'Запрос погоды…' : 'Обновить прогноз поля'}
      </button>}
    </div>}
    {error}
    {available && <RiskDashboard fieldName={field.name} analysis={field.risk_analysis}/>}
    {available && field.crop_risk_analysis && <CropRiskPanel analysis={field.crop_risk_analysis}/>}
  </>
}

function Content({field, refresh, archive}: {field: Parcel; refresh: () => void; archive: () => void}) {
  const [page, setPage] = useState<Page>('overview')
  const [task, setTask] = useState<Task>()
  const [notice, setNotice] = useState('')
  const admin = getCurrentUser()?.role === 'admin'
  const seasons = useQuery<{seasons: Season[]}>('/api/fields/' + field.id + '/seasons')
  const list = seasons.data?.seasons
  const usesSeasons = page === 'seasons' || page === 'rotation' || page === 'works' || page === 'overview'
  return <div className="fp-layout">
    <nav className="fp-nav" aria-label="Разделы паспорта">
      {pages.filter(([id]) => id !== 'activity' || admin).map(([id, label, Icon]) =>
        <button key={id} type="button" data-learn={'passport-' + id} aria-current={page === id ? 'page' : undefined}
          onClick={() => {setTask(undefined); setNotice(''); setPage(id)}}><Icon size={17}/>{label}</button>)}
    </nav>
    <section className="fp-panel" aria-label={pages.find(([id]) => page === id)?.[1]}>
      {usesSeasons && seasons.status}
      {notice && <p className="fp-note" role="status">{notice}</p>}
      {page === 'overview' && <General field={field} seasons={list} refresh={refresh} archive={archive}/>}
      {(page === 'rotation' || page === 'seasons') && list &&
        <FieldSeasons key={page} field={field} seasons={list} history={page === 'rotation'}
          onChange={message => {setNotice(message); seasons.reload(); refresh()}}/>}
      {page === 'works' && list && <FieldWorks field={field} seasons={list}/>}
      {page === 'risks' && <Analysis field={field} refresh={refresh}/>}
      {page === 'activity' && admin && <ActivityLog id={field.id}/>}
      {(page === 'photos' || page === 'inspections') &&
        <Inspections key={page} fields={[field]} fieldId={field.id} startTask={task} photosOnly={page === 'photos'}/>}
      {page === 'tasks' && <>
        <Reports kind="tasks" id={field.id}/>
        <FieldTasks fields={[field]} fieldId={field.id} canEdit={admin && !field.archived}
          suggested={null} onInspect={field.archived ? undefined : t => {setTask(t); setPage('inspections')}}/>
      </>}
    </section>
  </div>
}

export default function FieldPassport({fields, activeId, onPick, onMap, onRefresh, geojson}: Props) {
  const [archiveId, setArchiveId] = useState<number>()
  const [search, setSearch] = useState('')
  const [notice, setNotice] = useState('')
  const catalog = useQuery<Parcel[]>('/api/fields?include_archived=true')
  const archived = catalog.data?.filter(f => f.archived) ?? []
  const active = fields.find(f => f.id === activeId) ?? fields[0]
  const field = archiveId != null ? archived.find(f => f.id === archiveId) : (active ?? archived[0])
  const oldBoundaries = useQuery<FeatureCollection<Polygon>>(field?.archived ? '/api/fields.geojson?include_archived=true' : null)
  const boundaries = field?.archived ? oldBoundaries.data : geojson
  const ring = boundaries?.features.find(g => g.properties?.field_id === field?.id)?.geometry?.coordinates[0]
  const matches = (f: Parcel) => (f.name + ' ' + f.crop + ' ' + f.id).toLocaleLowerCase('ru').includes(search.trim().toLocaleLowerCase('ru'))
  function pick(id: number) {
    setSearch('')
    setNotice('')
    if (archived.some(f => f.id === id)) setArchiveId(id)
    else { setArchiveId(undefined); onPick(id) }
  }
  function archive() {
    if (!field) return
    setNotice(field.archived ? 'Поле возвращено в реестр.' : 'Поле в архиве. Сведения доступны для просмотра.')
    setArchiveId(field.archived ? undefined : field.id)
    if (field.archived) onPick(field.id)
    catalog.reload()
    onRefresh()
  }
  const showSearch = fields.length + archived.length > 20
  const options = (items: Parcel[]) => items.filter(matches).map(f =>
    <option value={f.id} key={f.id}>{f.name} · № {f.id}{f.archived && ' · Архив'}</option>)
  return <section className="fp" data-learn="passport" aria-label="Электронный паспорт поля">
    {notice && <p className="fp-note" role="status">{notice}</p>}
    {!!(fields.length || archived.length) && <div className="fp-heading">
      {field && <Boundary ring={ring} field={field}/>}
      <div className="fp-chooser">
        {field && <div className="fp-meta">
          <span>{field.archived ? 'Архив' : 'Действующее'} · № {field.id}</span>
          {field.kind === 'demo' && <b>Демо</b>}
          <span>{measure(field.area_ha, 'га')}</span><span>{field.crop || 'Культура не указана'}</span>
        </div>}
        {showSearch && <input className="fp-select" type="search" aria-label="Поиск поля" placeholder="Название, культура или номер"
          value={search} onChange={e => setSearch(e.target.value)}/>}
        <select className="fp-select" aria-label="Поле в паспорте" value={search ? '' : field?.id ?? ''}
          onChange={e => pick(Number(e.target.value))}>
          {search && <option value="" disabled>Найдено полей · {fields.filter(matches).length + archived.filter(matches).length}</option>}
          {fields.length > 0 && <optgroup label="Действующие">{options(fields)}</optgroup>}
          {archived.length > 0 && <optgroup label="Архив">{options(archived)}</optgroup>}
        </select>
      </div>
      {field && <div className="fp-actions">
        {!field.archived && <button type="button" className="fp-button" onClick={onMap}><MapPinned size={16}/>Карта</button>}
        <Reports kind="passport" id={field.id}/>
      </div>}
    </div>}
    {catalog.status}
    {oldBoundaries.status}
    {field ? <Content key={field.id} field={field} refresh={onRefresh} archive={archive}/> :
      !catalog.status && <p className="fp-note">Полей пока нет. Создайте участок в разделе «Карта и поля».</p>}
  </section>
}

