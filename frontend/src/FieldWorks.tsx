import { useState, type FormEvent } from 'react'
import { Plus, Save } from 'lucide-react'
import { getCurrentUser } from './authClient'
import {
  Reports, formattedDate, localDay, measure, optionalNumber,
  useQuery, useWrite, type Parcel, type Season,
} from './PassportShared'

const labels = {
  tillage: 'Обработка почвы', sowing: 'Посев', fertilizing: 'Внесение удобрений',
  irrigation: 'Орошение', treatment: 'Обработка растений', inspection: 'Обследование',
  harvest: 'Уборка урожая', other: 'Прочее',
}
type Work = {
  id: number; kind: keyof typeof labels; worked_on: string; season_id: number | null
  responsible: string; area_ha: number | null; comment: string; result: string; resources: string
}
type Props = {field: Parcel; seasons: Season[]}

const kinds = Object.entries(labels).map(([key, name]) => <option key={key} value={key}>{name}</option>)
const pageSize = 50

function WorkForm({field, seasons, onSuccess, cancel}: Props & {onSuccess: () => void; cancel: () => void}) {
  const {busy, error, save} = useWrite()
  const current = seasons.find(s => s.status === 'active')
  const today = localDay()
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fd = new FormData(e.currentTarget)
    void save('/api/works', 'POST', {
      field_id: field.id, season_id: optionalNumber(fd, 'season_id'), kind: fd.get('kind'),
      worked_on: fd.get('worked_on'), responsible: fd.get('responsible'),
      area_ha: optionalNumber(fd, 'area_ha'), comment: fd.get('comment'),
      result: fd.get('result'), resources: fd.get('resources'),
    }, onSuccess)
  }
  return <form className="fp-form" onSubmit={submit}>
    <h3>Выполненная работа</h3>
    <label>Вид работы *<select name="kind" required defaultValue=""><option disabled value="">Выберите работу</option>{kinds}</select></label>
    <label>Дата выполнения *<input type="date" name="worked_on" required defaultValue={today} max={today}/></label>
    <label>Сезон<select name="season_id" defaultValue={current?.id ?? ''}>
      <option value="">Не указан</option>
      {seasons.map(s => <option key={s.id} value={s.id}>{s.year} · {s.crop}</option>)}
    </select></label>
    <label>Ответственный<input maxLength={120} name="responsible" defaultValue={getCurrentUser()?.username}/></label>
    <label>Обработано, га<input type="number" step="any" min={0} max={field.area_ha} name="area_ha"
      placeholder={'Площадь поля ' + measure(field.area_ha, 'га')}/></label>
    <label>Ресурсы<input name="resources" maxLength={1000}/></label>
    <label className="fp-full">Результат<textarea name="result" rows={2} maxLength={2000}/></label>
    <label className="fp-full">Комментарий<textarea name="comment" rows={2} maxLength={3000}/></label>
    {error}
    <div className="fp-actions">
      <button className="fp-button fp-primary" type="submit" disabled={busy}><Save size={16}/>{busy ? 'Сохранение…' : 'Записать работу'}</button>
      <button className="fp-button" type="button" disabled={busy} onClick={cancel}>Отмена</button>
    </div>
  </form>
}

export default function FieldWorks({field, seasons}: Props) {
  const role = getCurrentUser()?.role
  const canWrite = !field.archived && (role === 'admin' || role === 'agronomist')
  const [adding, setAdding] = useState(false)
  const [notice, setNotice] = useState('')
  const [filter, setFilter] = useState('')
  const [offset, setOffset] = useState(0)
  const query = new URLSearchParams({field_id: String(field.id), offset: String(offset), limit: String(pageSize)})
  if (filter) query.set('kind', filter)
  const log = useQuery<{works: Work[]; has_more: boolean}>('/api/works?' + query)
  const rows = log.data?.works
  if (adding && canWrite) return <WorkForm field={field} seasons={seasons} cancel={() => setAdding(false)}
    onSuccess={() => {
      setNotice('Работа записана в журнал.')
      setFilter('')
      setOffset(0)
      setAdding(false)
      log.reload()
    }}/>
  return <>
    <div className="fp-row">
      <h2>Журнал работ</h2>
      {canWrite && <button className="fp-button fp-primary" type="button" onClick={() => {setNotice(''); setAdding(true)}}>
        <Plus size={16}/>Добавить работу</button>}
    </div>
    {notice && <p className="fp-note" role="status">{notice}</p>}
    <div className="fp-row">
      <select className="fp-select" aria-label="Фильтр по виду работ" value={filter}
        onChange={e => {setFilter(e.target.value); setOffset(0)}}>
        <option value="">Все виды работ</option>{kinds}
      </select>
      <Reports kind="works" id={field.id}/>
    </div>
    {log.status}
    {rows?.length === 0 && <p className="fp-note">{filter ? 'Нет работ выбранного вида.' : 'Записей пока нет.'}</p>}
    <div className="fp-log">{rows?.map(w => {
      const season = seasons.find(s => s.id === w.season_id)
      return <article key={w.id}>
        <div className="fp-row"><h3>{labels[w.kind]}</h3><time dateTime={w.worked_on}>{formattedDate(w.worked_on)}</time></div>
        <p className="fp-note">{[w.responsible, season && (season.year + ' · ' + season.crop),
          w.area_ha != null && measure(w.area_ha, 'га')].filter(Boolean).join(' · ')}</p>
        {w.result && <p>{w.result}</p>}
        {w.resources && <p><b>Ресурсы</b> · {w.resources}</p>}
        {w.comment && <p className="fp-note">{w.comment}</p>}
      </article>
    })}</div>
    {rows && (offset > 0 || log.data?.has_more) && <div className="fp-actions">
      <button className="fp-button" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>Назад</button>
      <span>{offset + 1}–{offset + rows.length}</span>
      <button className="fp-button" disabled={!log.data?.has_more} onClick={() => setOffset(offset + pageSize)}>Далее</button>
    </div>}
  </>
}

