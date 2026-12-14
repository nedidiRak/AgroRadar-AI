import { useCallback, useEffect, useRef, useState } from 'react'
import { CheckCircle2, ClipboardList, Plus, RefreshCcw } from 'lucide-react'
import { useCoach } from './training/useTraining'
import { apiFetch, getCurrentUser } from './authClient'
import type { Staff } from './UserManager'
import './FieldTasks.css'

const endpoint = '/api/operations/tasks'
const labels = {
  planned: 'Назначено', accepted: 'Принято в работу', in_progress: 'Выполняется',
  done: 'Выполнено', cancelled: 'Отменено',
}
const priorities = { low: 'Низкий', normal: 'Обычный', high: 'Высокий', urgent: 'Срочный' }
const workTypes = ['Обследование', 'Обработка почвы', 'Посев', 'Внесение удобрений', 'Орошение', 'Обработка растений', 'Уборка урожая', 'Прочее']
type Priority = keyof typeof priorities
type State = keyof typeof labels
export type Task = {
  id: number; field_id: number; field_name: string; field_archived: boolean; title: string; action: string
  status: State; assigned_to: string; assignee_id: string | null; due_date: string | null
  work_type: string | null; priority: Priority | null; comments: string
  alert_id: number | null; season_id: number | null; overdue: boolean; due_today: boolean
  created_at: string; completed_at: string | null; completion_note: string
}
type History = {
  id: number; event: string; status: State; actor: string | null; assigned_to: string
  created_at: string; completion_note: string
}
type Field = {id: number; name: string}
type Season = {id: number; crop: string; year: number; status: string}
type Alert = {id: number; title: string; field_id: number}
export type SuggestedInspection = {field_id:number; alert_id:number; title:string; action:string; sequence:number}
type Props = {
  fields: Field[]; canEdit: boolean; suggested: SuggestedInspection | null
  onInspect?: (task: Task) => void; mineOnly?: boolean; fieldId?: number
}

async function request<T>(url: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await apiFetch(url, body === undefined ? {} : {
    method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  })
  if (!response.ok) {
    const json = await response.json().catch(() => null)
    throw Error(typeof json?.detail === 'string' ? json.detail : 'Ошибка обработки задания (HTTP ' + response.status + ').')
  }
  return response.json()
}
const message = (error: unknown) => error instanceof Error ? error.message : 'Не удалось обработать задание.'
const closed = (task: Task) => task.status === 'done' || task.status === 'cancelled'
const blank = (field_id: number) => ({
  field_id, title: '', action: '', assignee_id: '', due_date: '', alert_id: '', season_id: 'active',
  work_type: workTypes[0], priority: 'normal' as Priority, comments: '',
})

function TaskHistory({ task }: { task: Task }) {
  const [history, setHistory] = useState<History[]>([])
  const [error, setError] = useState('')
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!open) return
    let current = true
    setError(''); setHistory([])
    request<{history: History[]}>(endpoint + '/' + task.id + '/history')
      .then(data => { if (current) setHistory(data.history) })
      .catch(e => { if (current) setError(message(e)) })
    return () => { current = false }
  }, [open, task])
  return <details className="agr-task-history" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>История задания</summary>
    {error ? <p role="alert">{error}</p> : !history.length ? <small>Загружаем историю…</small> :
      <ol>{history.map(row => <li key={row.id}>
        <time>{new Date(row.created_at).toLocaleString('ru-RU')}</time>
            <div>{row.status === 'planned' && !row.assigned_to ? 'В плане' : labels[row.status]} · {row.event === 'legacy' ? 'Из прошлой версии' : row.actor}</div>
        {row.assigned_to && <div>Исполнитель — {row.assigned_to}</div>}
        {row.completion_note && <div>{row.completion_note}</div>}
      </li>)}</ol>}
  </details>
}

export default function FieldTasks({fields, canEdit, suggested, fieldId, onInspect, mineOnly = false}: Props) {
  const preview = useCoach()?.step?.id === 'task-form'
  const user = getCurrentUser()
  const [tasks,setTasks] = useState<Task[]>([])
  const [loading,setLoading] = useState(true)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [notice,setNotice] = useState('')
  const [open,setOpen] = useState(false)
  const [form,setForm] = useState(() => blank(fieldId ?? fields[0]?.id ?? 0))
  const [seasons,setSeasons] = useState<Season[]>([])
  const [alerts,setAlerts] = useState<Alert[]>([])
  const [staff,setStaff] = useState<Staff[]>([])
  const [staffReady,setStaffReady] = useState(false)
  const [optionsReady,setOptionsReady] = useState(false)
  const [completion,setCompletion] = useState<Record<number,string>>({})
  const [filter,setFilter] = useState<'open' | 'today' | 'late' | 'all'>('open')
  const [revision,setRevision] = useState(0)
  const formRef = useRef<HTMLFormElement>(null)
  const refresh = useCallback(() => setRevision(n => n + 1), [])
  useEffect(() => {
    window.addEventListener('agroradar-tasks-changed', refresh)
    return () => window.removeEventListener('agroradar-tasks-changed', refresh)
  }, [refresh])
  useEffect(() => {
    let current = true
    setLoading(true); setError('')
    async function load() {
      const params = new URLSearchParams({limit: '500'})
      if (fieldId) params.set('field_id', String(fieldId))
      if (mineOnly) params.set('mine', 'true')
      const all: Task[] = []
      while (current) {
        params.set('offset', String(all.length))
        const data = await request<{tasks: Task[]; has_more: boolean}>(endpoint + '?' + params)
        all.push(...data.tasks)
        if (!data.has_more || !data.tasks.length) break
      }
      if (current) setTasks(all)
    }
    void load().catch(e => { if (current) setError(message(e)) })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [fieldId, mineOnly, revision])
  useEffect(() => {
    if (!canEdit) return
    let current = true
    setStaffReady(false)
    request<{users: Staff[]}>('/api/auth/users')
      .then(data => {
        if (current) {
          setStaff(data.users.filter(u => u.role === 'agronomist'))
          setStaffReady(true)
        }
      })
      .catch(e => { if (current) setError(message(e)) })
    return () => { current = false }
  }, [canEdit, open, revision])
  useEffect(() => {
    if (!suggested || !canEdit) return
    setForm({...blank(suggested.field_id), title: suggested.title.slice(0,160),
      action: suggested.action.slice(0,1200), alert_id: String(suggested.alert_id)})
    setOpen(true)
    const frame = requestAnimationFrame(() => formRef.current?.scrollIntoView({block:'nearest'}))
    return () => cancelAnimationFrame(frame)
  }, [suggested, canEdit])
  useEffect(() => {
    if (fieldId) {
      setForm(blank(fieldId)); setOpen(false); setTasks([]); setNotice('')
    }
  }, [fieldId])
  useEffect(() => {
    setOptionsReady(false)
    if (!open || !form.field_id) return
    let current = true
    setSeasons([]); setAlerts([])
    Promise.all([
      request<{seasons: Season[]}>(`/api/fields/${form.field_id}/seasons`),
      request<{alerts: Alert[]}>(`/api/operations/alerts?field_id=${form.field_id}`),
    ]).then(([s, a]) => {
      if (!current) return
      setSeasons(s.seasons); setAlerts(a.alerts); setOptionsReady(true)
    }).catch(e => { if (current) setError(message(e)) })
    return () => { current = false }
  }, [open, form.field_id, revision])

  const pending = tasks.filter(task => !closed(task))
  const today = pending.filter(task => task.due_today)
  const late = pending.filter(task => task.overdue)
  const visible = {open: pending, today, late, all: tasks}[filter]
  const active = seasons.find(s => s.status === 'active')
  const staffOptions = staff.map(person =>
    <option key={person.account_id} value={person.account_id}>{person.username}</option>)
  async function save(path: string, method: 'PUT' | 'POST', body: unknown, success: string) {
    if (busy) return false
    setBusy(true); setError(''); setNotice('')
    try {
      await request(endpoint + path, method, body)
      setNotice(success)
      window.dispatchEvent(new Event('agroradar-tasks-changed'))
      return true
    } catch (e) { setError(message(e)); return false }
    finally { setBusy(false) }
  }
  async function postTask() {
    if (preview || !optionsReady) return
    if (!form.field_id || form.title.trim().length < 4 || form.action.trim().length < 5) {
      setError('Укажи поле, название и действие.'); return
    }
    if (await save('', 'POST', {
      ...form, due_date: form.due_date || null, assignee_id: form.assignee_id || null,
      alert_id: Number(form.alert_id) || null,
      season_id: form.season_id === 'active' ? active?.id ?? null : Number(form.season_id) || null,
    }, 'Задание сохранено.')) {
      setForm(blank(fieldId ?? fields[0]?.id ?? 0)); setOpen(false); setFilter('open')
    }
  }
  async function updateTask(task: Task, next: State) {
    const note = (completion[task.id] ?? '').trim()
    if (next === 'cancelled' && !window.confirm(`Отменить задание «${task.title}»?`)) return
    if (next === 'done' && !note) { setError('Заполни результат выполнения задания.'); return }
    if (await save('/' + task.id, 'PUT', {
      status: next, completion_note: next === 'done' ? note : '',
    }, `Задание №${task.id} · ${labels[next]}`)) {
      if (next === 'done' || next === 'cancelled') setCompletion(old => ({...old, [task.id]: ''}))
    }
  }
  async function assign(task: Task, assignee_id: string) {
    const selected = staff.find(person => person.account_id === assignee_id)
    if (!selected || selected.account_id === task.assignee_id) return
    if (!window.confirm(`Назначить задание №${task.id} сотруднику ${selected.username}? Статус изменится на «Назначено».`)) return
    await save(`/${task.id}/assignee`, 'PUT', {assignee_id}, 'Исполнитель назначен.')
  }

  return <section className="agr-tasks" aria-label="Полевые задания">
    <div className="agr-tasks-head">
      <div><h2><ClipboardList size={19}/> {mineOnly ? 'Мои задания' : 'Полевые задания'}</h2>
        <p>Срок и статус помогают выбрать следующий участок для осмотра.</p></div>
      <div className="agr-tasks-actions">
        <button type="button" title="Обновить задания" onClick={refresh} disabled={loading}><RefreshCcw size={16}/></button>
        {canEdit && <button type="button" data-learn="new-task" onClick={()=>{
          if (!form.field_id) setForm(blank(fieldId ?? fields[0]?.id ?? 0))
          setOpen(v => !v); setError('')
        }}><Plus size={16}/>{open ? 'Скрыть форму' : 'Новое задание'}</button>}
      </div>
    </div>
    <div className="agr-tasks-summary">
      <button aria-pressed={filter === 'open'} onClick={()=>setFilter('open')}>Открыто · {pending.length}</button>
      <button aria-pressed={filter === 'today'} onClick={()=>setFilter('today')}>Сегодня · {today.length}</button>
      <button aria-pressed={filter === 'late'} onClick={()=>setFilter('late')}>Просрочено · {late.length}</button>
      <button aria-pressed={filter === 'all'} onClick={()=>setFilter('all')}>Все · {tasks.length}</button>
    </div>
    {error && <p role="alert" className="agr-tasks-error">{error}</p>}
    {notice && <p role="status" className="agr-tasks-ok">{notice}</p>}
    {canEdit && (open || preview) && <form className="agr-tasks-form" ref={formRef}
      onSubmit={e=>{e.preventDefault(); void postTask()}}>
      <label>Поле<select required disabled={!!fieldId} value={form.field_id}
        onChange={e=>setForm({...form, field_id:Number(e.target.value), alert_id:'', season_id:'active'})}>
        {fields.map(field => <option key={field.id} value={field.id}>{field.name}</option>)}</select></label>
      <label data-learn="task-preview">Название<input required minLength={4} maxLength={160} value={form.title}
        onChange={e=>setForm({...form,title:e.target.value})} placeholder="Например, осмотреть листья пшеницы"/></label>
      <label className="agr-tasks-span">Что сделать<textarea required minLength={5} maxLength={1200} value={form.action}
        onChange={e=>setForm({...form,action:e.target.value})} rows={2}
        placeholder="Действие, основание и способ проверки"/></label>
      <label>Сезон<select value={form.season_id} onChange={e=>setForm({...form,season_id:e.target.value})}>
        <option value="active">{active ? `Текущий · ${active.year} · ${active.crop}` : 'Нет активного сезона'}</option>
        {seasons.filter(s => s.id !== active?.id).map(s => <option key={s.id} value={s.id}>{s.year} · {s.crop}</option>)}
        {active && <option value="">Без привязки</option>}
      </select></label>
      <label>Вид работы<select value={form.work_type} onChange={e=>setForm({...form,work_type:e.target.value})}>
        {workTypes.map(name => <option key={name}>{name}</option>)}</select></label>
      <label>Исполнитель<select value={form.assignee_id} onChange={e=>setForm({...form,assignee_id:e.target.value})}>
        <option value="">Назначить позже</option>{staffOptions}</select>
        {staffReady && !staff.length && <span>Добавь агронома в разделе «Пользователи».</span>}</label>
      <label>Срок проверки<input type="date" value={form.due_date}
        onChange={e=>setForm({...form,due_date:e.target.value})}/></label>
      <label>Приоритет<select value={form.priority} onChange={e=>setForm({...form,priority:e.target.value as Priority})}>
        {Object.entries(priorities).map(([key,title]) => <option key={key} value={key}>{title}</option>)}</select></label>
      <label>Предупреждение<select value={form.alert_id} onChange={e=>setForm({...form,alert_id:e.target.value})}>
        <option value="">Без привязки</option>
        {alerts.map(alert => <option key={alert.id} value={alert.id}>№{alert.id} · {alert.title}</option>)}
        {form.alert_id && !alerts.some(a=>String(a.id)===form.alert_id) && <option value={form.alert_id}>№{form.alert_id}</option>}
      </select></label>
      <label className="agr-tasks-span">Комментарий<textarea maxLength={1200} value={form.comments}
        onChange={e=>setForm({...form,comments:e.target.value})} rows={2}/></label>
      <button type="submit" disabled={preview || busy || !fields.length || !optionsReady}>
        <Plus size={16}/>{busy ? 'Сохраняем…' : 'Сохранить задание'}</button>
    </form>}
    {loading && !tasks.length && <p className="agr-tasks-empty">Загружаем задания…</p>}
    {!loading && !visible.length && !error && <p className="agr-tasks-empty">
      {tasks.length ? 'По этому фильтру заданий нет.' : mineOnly ? 'Тебе пока не назначили заданий.' : 'Заданий пока нет.'}
    </p>}
    <div className="agr-tasks-list">{visible.map(task => {
      const mayWork = canEdit || (user?.role === 'agronomist' && user.account_id === task.assignee_id)
      return <article key={task.id} className="agr-task">
        <div className="agr-task-head"><strong>№{task.id} · {task.title}</strong>
          <span data-state={task.status}>{task.status === 'planned' && !task.assignee_id ? 'В плане' : labels[task.status]}</span></div>
        <small>{task.field_name}{task.field_archived && ' (поле в архиве или недоступно)'} · {task.assigned_to || 'Без исполнителя'}
          {task.assigned_to && !task.assignee_id && ' (без аккаунта)'}
          {canEdit && staffReady && !closed(task) && task.assignee_id && !staff.some(person => person.account_id === task.assignee_id) &&
            <b className="agr-task-overdue"> (доступ агронома отозван)</b>}
          {task.due_date && ' · до ' + task.due_date.split('-').reverse().join('.')}
          {task.overdue && <b className="agr-task-overdue"> · Просрочено</b>}</small>
        <small>{[task.work_type, task.priority && priorities[task.priority] + ' приоритет',
          task.season_id && 'Сезон №' + task.season_id, task.alert_id && 'Предупреждение №' + task.alert_id].filter(Boolean).join(' · ')}</small>
        <p>{task.action}</p>
        {task.comments && <p>{task.comments}</p>}
        {task.status === 'done' && <div className="agr-task-completed"><CheckCircle2 size={15}/>
          <span><b>Результат</b> {task.completion_note}</span></div>}
        {mayWork && !closed(task) && <div className="agr-task-controls">
          {canEdit && !task.field_archived && staff.length > 0 && <select disabled={busy} value="" aria-label={'Назначить исполнителя задания ' + task.title}
            onChange={e=>void assign(task,e.target.value)}>
            <option value="" disabled>{task.assignee_id ? 'Сменить исполнителя' : 'Назначить исполнителя'}</option>
            {staffOptions}
          </select>}
          {task.status === 'planned' && <button disabled={busy} onClick={()=>void updateTask(task,'accepted')}>Принять в работу</button>}
          {task.status === 'accepted' && <button disabled={busy} onClick={()=>void updateTask(task,'in_progress')}>Начать выполнение</button>}
          {(task.status === 'in_progress' || task.status === 'accepted') && <>
            {onInspect && !task.field_archived && <button disabled={busy} onClick={()=>onInspect(task)}>Провести обследование</button>}
            <textarea rows={2} maxLength={1000} aria-label={'Результат задания '+task.title}
              placeholder="Зафиксируй фактический результат"
              value={completion[task.id] ?? ''}
              onChange={e=>setCompletion({...completion,[task.id]:e.target.value})}/>
            <button disabled={busy || !(completion[task.id] ?? '').trim()}
              onClick={()=>void updateTask(task,'done')}><CheckCircle2 size={14}/> Завершить</button>
          </>}
          {canEdit && <button className="agr-task-cancel" disabled={busy} onClick={()=>void updateTask(task,'cancelled')}>Отменить задание</button>}
        </div>}
        <TaskHistory task={task}/>
      </article>
    })}</div>
    <p className="agr-tasks-disclaimer">Завершение задания сохраняет результат осмотра. Погодные предупреждения обновляются по данным прогноза.</p>
  </section>
}
