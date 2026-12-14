import {useEffect, useRef, useState} from 'react'
import { Camera, Check, CloudOff, Images, Save, Send, Trash2 } from 'lucide-react'
import { getCurrentUser } from './authClient'
import { type Season, useQuery } from './PassportShared'
import {
  clientId, describe, draftWriter, kinds, observations, submitDraft, type Draft,
  type Inspection, type Payload,
} from './inspectionDrafts'

export type Field = {id: number; name: string; archived?: boolean}
type Alert = {id: number; field_id: number; title: string; status: string}
export type TaskLink = {
  id: number; field_id: number; alert_id?: number | null; season_id?: number | null
}
type FormProps = {
  initial: Draft
  fields: Field[]
  fixedField: boolean
  onClose: (result?: Inspection, warning?: string) => void
}

export function KindOptions() {
  return <>{Object.entries(kinds).map(([key, title]) => <option key={key} value={key}>{title}</option>)}</>
}

function Preview({file}: {file: File}) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    const next = URL.createObjectURL(file)
    setUrl(next)
    return () => URL.revokeObjectURL(next)
  }, [file])
  return url ? <img src={url} alt={'Предпросмотр · ' + file.name}/> : null
}

type Attachments = {draft: Draft; change: (files: Draft['attachments']) => void}
function PhotoPicker({draft, change}: Attachments) {
  const [error, setError] = useState('')
  const camera = useRef<HTMLInputElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const files = draft.attachments
  const received = draft.server?.photos ?? []
  function select(input: HTMLInputElement) {
    const incoming = Array.from(input.files ?? [])
    input.value = ''
    if (!incoming.length) return
    if (files.length + received.length + incoming.length > 12) {
      setError('К обследованию можно добавить до 12 фотографий.')
      return
    }
    const problem = incoming.find(f => !f.size || f.size > 10 * 1024 * 1024 ||
      !['image/jpeg', 'image/png', 'image/webp'].includes(f.type))
    if (problem) {
      setError('Выберите файлы заново. Не подходит формат или размер файла «' + problem.name + '».')
      return
    }
    setError('')
    change([...files, ...incoming.map(file => ({file, description: '', client_id: clientId()}))])
  }
  return <div className="inspect-stack">
    <div className="inspect-row">
      <strong>Фотографии · {received.length + files.length}/12</strong>
      <button type="button" className="inspect-btn" onClick={() => camera.current?.click()}><Camera size={18}/>Камера</button>
      <button type="button" className="inspect-btn" onClick={() => picker.current?.click()}><Images size={18}/>Выбрать файлы</button>
      <input ref={camera} aria-label="Снять фото" type="file" accept="image/*" capture="environment" hidden onChange={e => select(e.target)}/>
      <input ref={picker} aria-label="Файлы обследования" type="file" accept="image/jpeg,image/png,image/webp" multiple hidden onChange={e => select(e.target)}/>
    </div>
    <small>JPEG, PNG или WebP до 10 МБ и 25 Мп. В черновике хранятся оригиналы. Сервер удаляет метаданные.</small>
    {error && <p className="inspect-error" role="alert">{error}</p>}
    <div className="inspect-grid inspect-photos">
      {received.map(item => <figure key={item.client_id}><img src={item.url} alt={item.description || 'Фото обследования'}/>
        <figcaption>На сервере · {item.description || 'Без описания'}</figcaption></figure>)}
      {files.map((item, index) => <figure className="inspect-stack" key={item.client_id}>
        <Preview file={item.file}/>
        <label>Описание фото {index + 1}
          <input value={item.description} maxLength={500}
            onChange={e => change(files.map(f => f === item ? {...f, description: e.target.value} : f))}/>
        </label>
        <button type="button" className="inspect-btn" onClick={() => {
          if (window.confirm('Убрать фотографию из черновика?')) change(files.filter(f => f !== item))
        }}><Trash2 size={16}/>Убрать фото</button>
      </figure>)}
    </div>
  </div>
}

export default function InspectionForm({initial, fields, fixedField, onClose}: FormProps) {
  const [draft, setDraft] = useState(initial)
  const [write] = useState(() => draftWriter(initial))
  const [status, setStatus] = useState<'new' | 'saving' | 'saved' | 'failed'>(initial.revision ? 'saved' : 'new')
  const [localError, setLocalError] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [offline, setOffline] = useState(!navigator.onLine)
  const sequence = useRef(0)
  const user = getCurrentUser()
  const data = draft.data
  const alerts = useQuery<{alerts: Alert[]}>('/api/operations/alerts?limit=300&field_id=' + data.field_id)
  const seasons = useQuery<{seasons: Season[]}>('/api/fields/' + data.field_id + '/seasons')
  const tasks = useQuery<{tasks: (TaskLink & {title: string; status: string})[]}>(
    '/api/operations/tasks?limit=500&field_id=' + data.field_id + (user?.role === 'admin' ? '' : '&mine=true'))
  const taskChoices = tasks.data?.tasks.filter(t => t.id === data.task_id || !['cancelled', 'done'].includes(t.status)) ?? []
  const alertChoices = alerts.data?.alerts.filter(a => a.status !== 'resolved' || a.id === data.alert_id) ?? []
  const selectedTask = taskChoices.find(t => t.id === data.task_id)
  const changedConnection = useRef(offline)
  useEffect(() => {
    const update = () => {
      setOffline(!navigator.onLine)
      if (navigator.onLine && changedConnection.current) {
        alerts.reload()
        seasons.reload()
        tasks.reload()
      }
      changedConnection.current = !navigator.onLine
    }
    window.addEventListener('online', update)
    window.addEventListener('offline', update)
    return () => {
      window.removeEventListener('online', update)
      window.removeEventListener('offline', update)
    }
  }, [])

  useEffect(() => {
    if (status !== 'failed' && status !== 'saving') return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [status])

  async function persist(value: Draft) {
    const serial = ++sequence.current
    setDraft(value)
    setStatus('saving')
    try {
      await write(value)
      if (sequence.current === serial) { setStatus('saved'); setLocalError('') }
    } catch (reason) {
      if (sequence.current === serial) { setStatus('failed'); setLocalError(describe(reason)) }
      throw reason
    }
  }
  function change(patch: Partial<Draft>) {
    setError('')
    void persist({...draft, ...patch}).catch(() => { /* displayed next to the autosave status */ })
  }
  const edit = (values: Partial<Payload>) => change({data: {...data, ...values}})
  async function saveAndClose() {
    setBusy('Сохраняем на устройстве…')
    try { await persist(draft); onClose() }
    catch { setBusy('') }
  }
  async function finish() {
    if (busy) return
    setError('')
    setBusy('Готовим отправку…')
    try {
      await persist(draft)
      const inspection = await submitDraft(draft, persist, setBusy)
      try { await write(draft, true) }
      catch { onClose(inspection, 'Не удалось убрать локальную копию. Сверьте её с историей.'); return }
      onClose(inspection)
    } catch (reason) {
      setError(describe(reason))
      setBusy('')
    }
  }

  const indicator = <div role="status" className="inspect-indicator">
    {status === 'saving' && 'Сохраняем на устройстве…'}
    {status === 'saved' && <><Check size={16}/>Черновик сохранён на устройстве</>}
    {status === 'failed' && <span className="inspect-error">Не сохранено. {localError}</span>}
    {status === 'new' && 'Изменения сохраняются в этом браузере.'}
  </div>
  return <form className="inspect-card inspect-stack" aria-label="Обследование поля"
    onKeyDown={event => {
      // Pressing Enter in an observation should not finalize a field visit.
      if (event.key === 'Enter' && event.target instanceof HTMLInputElement && event.target.type === 'text') {
        event.preventDefault()
      }
    }}
    onSubmit={event => {event.preventDefault(); void finish()}}>
    <div className="inspect-row">
      <h2>{initial.revision || initial.server ? 'Черновик обследования' : 'Новое обследование'}</h2>
      <small>Автор · {user?.username}</small>
    </div>
    {offline && <div className="inspect-row inspect-alert inspect-message"><CloudOff size={18}/>Нет сети. Можно заполнить форму и отправить позже.</div>}
    {draft.pending && !busy && <p className="inspect-alert">Сервер не подтвердил последний шаг. Повторите отправку без изменения данных.</p>}
    {indicator}
    <fieldset className="inspect-stack" disabled={!!busy || !!draft.pending}>
      <div className="inspect-grid">
        <label>Поле<select required disabled={fixedField || !!draft.server} value={data.field_id}
          onChange={e => edit({field_id: Number(e.target.value), task_id: null, alert_id: null, season_id: null})}>
          {!fields.some(f => f.id === data.field_id) && <option value={data.field_id}>Поле №{data.field_id}</option>}
          {fields.map(f => <option key={f.id} value={f.id} disabled={f.archived}>{f.name}</option>)}
        </select></label>
        <label>Дата и время осмотра<input type="datetime-local" required value={data.observed_at.slice(0, 16)}
          onChange={e => edit({observed_at: e.target.value})}/></label>
        <label>Тип обследования<select value={data.kind} onChange={e => edit({kind: e.target.value as Payload['kind']})}>
          <KindOptions/>
        </select></label>
        <label>Сезон<select value={data.season_id ?? ''} disabled={!!selectedTask?.season_id}
          onChange={e => edit({season_id: Number(e.target.value) || null})}>
          <option value="">Не указан</option>
          {data.season_id && !seasons.data?.seasons.some(s => s.id === data.season_id) && <option value={data.season_id}>Сезон №{data.season_id}</option>}
          {seasons.data?.seasons.map(s => <option value={s.id} key={s.id}>{s.year} · {s.crop}{s.status === 'active' ? ' · текущий' : ''}</option>)}
        </select></label>
        <label>Задание<select value={data.task_id ?? ''} onChange={e => {
          const task = taskChoices.find(t => t.id === Number(e.target.value))
          edit({task_id: task?.id ?? null, season_id: task?.season_id ?? data.season_id, alert_id: task?.alert_id ?? null})
        }}>
          <option value="">Без задания</option>
          {data.task_id && !selectedTask && <option value={data.task_id}>Задание №{data.task_id}</option>}
          {taskChoices.map(t => <option value={t.id} key={t.id}>{t.title}</option>)}
        </select></label>
        <label>Предупреждение<select value={data.alert_id ?? ''} disabled={!!selectedTask?.alert_id}
          onChange={e => edit({alert_id: Number(e.target.value) || null})}>
          <option value="">Без предупреждения</option>
          {data.alert_id && !alertChoices.some(a => a.id === data.alert_id) && <option value={data.alert_id}>Предупреждение №{data.alert_id}</option>}
          {alertChoices.map(a => <option value={a.id} key={a.id}>{a.title}</option>)}
        </select></label>
      </div>
      {(!tasks.data || !seasons.data || !alerts.data) && <div className="inspect-row">
        <small>Часть списков загружается или недоступна. Введённые данные можно сохранить.</small>
        <button type="button" className="inspect-btn" onClick={() => {alerts.reload(); seasons.reload(); tasks.reload()}}>Обновить списки</button>
      </div>}
      <label>Комментарий<textarea rows={3} maxLength={3000} placeholder="Что вы увидели на участке?" value={data.comment}
        onChange={e => edit({comment: e.target.value})}/></label>
      <datalist id="inspect-unknown"><option value="Не определено"/><option value="Не измерено"/><option value="Не обследовалось"/></datalist>
      <details className="inspect-subpanel" open={Object.keys(observations).some(k => !!initial.data[k as keyof typeof observations]) || initial.data.affected_ha != null}>
        <summary>Растения, почва и повреждения</summary>
        <p>Заполните только проверенные показатели. Для остальных останется отметка «Не обследовалось».</p>
        <div className="inspect-grid">
          {Object.entries(observations).map(([key, title]) => <label key={key}>{title}
            <input maxLength={300} value={data[key as keyof typeof observations] ?? ''}
              list="inspect-unknown" placeholder="Не обследовалось" onChange={e => edit({[key]: e.target.value})}/>
          </label>)}
          <label>Площадь повреждения, га<input type="number" step="any" min={0} inputMode="decimal" placeholder="Не измерено"
            value={data.affected_ha ?? ''} onChange={e => edit({affected_ha: e.target.value === '' ? null : Number(e.target.value)})}/></label>
        </div>
      </details>
      <label className="inspect-check"><input type="checkbox" checked={data.follow_up} onChange={e => edit({follow_up: e.target.checked})}/>
        Нужен повторный осмотр</label>
      <PhotoPicker draft={draft} change={attachments => change({attachments})}/>
    </fieldset>
    {error && <p className="inspect-error" role="alert">{error}</p>}
    {busy && <p role="status">{busy}</p>}
    {status === 'failed' && <p className="inspect-error" role="alert">Изменения не сохранены. {localError}</p>}
    <small>Проверьте поле, дату и снимки. После отправки текст осмотра нельзя изменить.</small>
    <div className="inspect-row">
      <button className="inspect-btn inspect-primary" type="submit" disabled={!!busy}><Send size={17}/>
        {draft.pending || draft.server ? 'Повторить отправку' : 'Завершить и отправить'}</button>
      <button className="inspect-btn" type="button" onClick={() => void saveAndClose()} disabled={!!busy}>
        <Save size={17}/>Сохранить черновик</button>
      {(status === 'new' || status === 'failed') && <button className="inspect-btn" type="button" disabled={!!busy}
        onClick={() => { if (status === 'new' || window.confirm('Выйти и потерять несохранённые изменения?')) onClose() }}>Закрыть</button>}
    </div>
    <small>Черновики доступны только в этом браузере по тому же адресу. Для открытия приложения и отправки нужен сервер.</small>
  </form>
}
