import { useState, type FormEvent } from 'react'
import { CheckCircle2, Pencil, Plus, Save } from 'lucide-react'
import { getCurrentUser } from './authClient'
import {
  Facts, Reports, formattedDate, measure, optionalNumber,
  useQuery, useWrite, type Parcel, type Season,
} from './PassportShared'

type Props = {
  field: Parcel
  seasons: Season[]
  history: boolean
  onChange: (message: string) => void
}

type Edit = Season | 'active' | 'completed'
const endpoint = (id: number) => '/api/fields/' + id + '/seasons'

function SeasonForm({field, edit, close, onChange}: {
  field: Parcel; edit: Edit; close: () => void; onChange: () => void
}) {
  const season = typeof edit === 'string' ? null : edit
  const admin = getCurrentUser()?.role === 'admin'
  const {busy, error, save} = useWrite()
  const users = useQuery<{users: {username: string; role: string}[]}>(admin ? '/api/auth/users' : null)
  const crops = useQuery<{crops: {name_ru: string}[]}>(admin ? '/api/crops' : null)
  const title = !admin ? 'Подтверждение фазы развития' :
    season ? 'Изменить сезон ' + season.year : edit === 'active' ? 'Новый сезон' : 'Добавить завершённый сезон'

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fd = new FormData(e.currentTarget)
    const details = admin ? {
      year: Number(fd.get('year')), crop: fd.get('crop'), variety: fd.get('variety'),
      responsible: fd.get('responsible'), previous_crop: fd.get('previous_crop'),
      sowing_date: fd.get('sowing_date'), harvest_date: fd.get('harvest_date'),
      planned_harvest_date: fd.get('planned_harvest_date'),
      planned_yield: optionalNumber(fd, 'planned_yield'), actual_yield: optionalNumber(fd, 'actual_yield'),
    } : {}
    const data = {...details, growth_stage: fd.get('growth_stage')}
    if (season) void save(endpoint(field.id) + '/' + season.id, 'PUT', data, onChange)
    else void save(endpoint(field.id), 'POST', {...data, status: edit}, onChange)
  }

  return <form className="fp-form" onSubmit={submit}>
    <h3>{title}</h3>
    {edit === 'active' && (field.sowing_date || field.growth_stage) && <p className="fp-warning">
      Новый сезон заменит дату посева и фазу в паспорте. Сейчас указаны {formattedDate(field.sowing_date)} · {field.growth_stage || 'фаза неизвестна'}.
      Если данные относятся к новому сезону, внесите их в форму.
    </p>}
    {admin && <>
      <label>Год сезона *<input name="year" required type="number" min={1900} max={2200}
        defaultValue={season?.year ?? (edit === 'active' ? new Date().getFullYear() : '')}/></label>
      <label>Культура *<input name="crop" required maxLength={80} list="fp-crops"
        defaultValue={season?.crop ?? (edit === 'active' ? field.crop : '')}/></label>
      <datalist id="fp-crops">{crops.data?.crops.map(c => <option key={c.name_ru} value={c.name_ru}/>)}</datalist>
      <label>Сорт или гибрид<input name="variety" maxLength={100} defaultValue={season?.variety}/></label>
      <label>Предшественник<input name="previous_crop" maxLength={80} list="fp-crops" defaultValue={season?.previous_crop}/></label>
      <label>Ответственный агроном<input name="responsible" maxLength={120} list="fp-staff" defaultValue={season?.responsible}/></label>
      <datalist id="fp-staff">{users.data?.users.filter(u => u.role === 'agronomist' || u.role === 'admin')
        .map(u => <option value={u.username} key={u.username}/>)}</datalist>
    </>}
    <label>Подтверждённая фаза<input name="growth_stage" maxLength={100} defaultValue={season?.growth_stage}/></label>
    {admin && <>
      <label>Дата посева<input name="sowing_date" type="date" defaultValue={season?.sowing_date ?? ''}/></label>
      <label>Плановая дата уборки<input name="planned_harvest_date" type="date" defaultValue={season?.planned_harvest_date ?? ''}/></label>
      <label>Фактическая дата уборки<input name="harvest_date" type="date" defaultValue={season?.harvest_date ?? ''}/></label>
      <label>Плановая урожайность, т/га<input name="planned_yield" type="number" step="any" min={0} defaultValue={season?.planned_yield ?? ''}/></label>
      <label>Фактическая урожайность, т/га<input name="actual_yield" type="number" step="any" min={0} defaultValue={season?.actual_yield ?? ''}/></label>
      <p className="fp-note">Поля со звёздочкой обязательны. Если значение неизвестно, оставьте ячейку пустой.</p>
    </>}
    {error}
    <div className="fp-actions">
      <button className="fp-button fp-primary" disabled={busy} type="submit"><Save size={16}/>{busy ? 'Сохранение…' : 'Сохранить сезон'}</button>
      <button className="fp-button" type="button" disabled={busy} onClick={close}>Отмена</button>
    </div>
  </form>
}

function Details({season}: {season: Season}) {
  return <Facts items={[
    ['Сорт или гибрид', season.variety], ['Предшественник', season.previous_crop],
    ['Ответственный агроном', season.responsible], ['Подтверждённая фаза', season.growth_stage],
    ['Дата посева', formattedDate(season.sowing_date)], ['План уборки', formattedDate(season.planned_harvest_date)],
    ['Уборка по факту', formattedDate(season.harvest_date)], ['Плановая урожайность', measure(season.planned_yield, 'т/га')],
    ['Фактическая урожайность', measure(season.actual_yield, 'т/га')],
  ]}/>
}

export default function FieldSeasons({field, seasons, history, onChange}: Props) {
  const role = getCurrentUser()?.role
  const admin = role === 'admin' && !field.archived
  const [edit, setEdit] = useState<Edit | null>(null)
  const {busy, error, save} = useWrite()
  const active = seasons.find(s => s.status === 'active')
  const ordered = [...seasons].sort((a, b) => b.year - a.year || b.id - a.id)
  const max = Math.max(1, ...seasons.flatMap(s => [s.actual_yield ?? 0, s.planned_yield ?? 0]))

  function complete(season: Season) {
    if (!window.confirm('Завершить сезон ' + season.year + ' · ' + season.crop + '? Записи сохранятся в истории севооборота.')) return
    void save(endpoint(field.id) + '/' + season.id + '/complete', 'POST', {}, () => {
      onChange('Сезон завершён. Его показатели доступны в разделе «Севооборот».')
    })
  }
  function editButton(season: Season) {
    const allowStage = !field.archived && role === 'agronomist' && season.status === 'active'
    return (admin || allowStage) && <button className="fp-button" type="button" disabled={busy}
      onClick={() => setEdit(season)}><Pencil size={16}/>{admin ? 'Изменить сезон' : 'Подтвердить фазу'}</button>
  }

  if (edit) return <SeasonForm field={field} edit={edit} close={() => setEdit(null)} onChange={() => {
    setEdit(null)
    onChange('Данные сезона сохранены.')
  }}/>
  return <>
    {error}
    {history ? <>
      <div className="fp-row">
        <h2>История сезонов</h2>
        {admin && <button className="fp-button" type="button" onClick={() => setEdit('completed')}><Plus size={16}/>Добавить прошлый сезон</button>}
      </div>
      {!ordered.length ? <p className="fp-note">Сезоны пока не зарегистрированы.</p> : <>
        <p className="fp-note">Урожайность по годам, т/га. Прочерк означает, что показатель не указан.</p>
        <div className="fp-rotation">
          {ordered.map(s => <details key={s.id}>
            <summary>
              <span><b>{s.year} · {s.crop}</b><small>{s.status === 'active' ? 'Текущий сезон' : 'Завершён'}</small></span>
              <span className="fp-bars">
                <span>План <i><i style={{width: (s.planned_yield ?? 0) * 100 / max + '%'}}/></i><b>{measure(s.planned_yield, '')}</b></span>
                <span>Факт <i><i style={{width: (s.actual_yield ?? 0) * 100 / max + '%'}}/></i><b>{measure(s.actual_yield, '')}</b></span>
              </span>
            </summary>
            <Details season={s}/>
            <div className="fp-row">{editButton(s)}<Reports kind="season" id={field.id} seasonId={s.id}/></div>
          </details>)}
        </div>
        <Reports kind="rotation" id={field.id}/>
      </>}
    </> : active ? <>
      <div className="fp-row"><h2>{active.year} · {active.crop}</h2><Reports kind="season" id={field.id} seasonId={active.id}/></div>
      <Details season={active}/>
      <div className="fp-actions">
        {editButton(active)}
        {admin && <button className="fp-button" type="button" disabled={busy} onClick={() => complete(active)}>
          <CheckCircle2 size={16}/>Завершить сезон</button>}
      </div>
    </> : <>
      <h2>Текущий сезон</h2>
      <p className="fp-note">Активного сезона нет. Журнал работ и история прошлых сезонов доступны в своих разделах.</p>
      {admin && <button className="fp-button fp-primary" type="button" onClick={() => setEdit('active')}><Plus size={16}/>Новый сезон</button>}
    </>}
  </>
}

