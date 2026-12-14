import {useEffect, useState} from 'react'
import {ArrowRight, CalendarCheck, ClipboardList, CloudOff, Download, FileText, ListFilter, MapPinned, RotateCcw, ShieldAlert, Sprout} from 'lucide-react'
import {apiFetch, getCurrentUser} from './authClient'

const reset = {crop:'', field_id:'', year:'', risk:'', responsible:'', date_from:'', date_to:''}
const risks = {unknown:'Нет оценки',low:'Низкий',medium:'Умеренный',high:'Высокий'}
const states = {unavailable:'Нет прогноза',demo:'Демо',stale:'Устарел',fresh:'Актуален'}
type Summary = {
  fields:{id:number;name:string;crop:string;area_ha:number;year:number|null;demo:boolean;alert:boolean;
    status:string|null;risk:keyof typeof risks;forecast:keyof typeof states;responsible:string|null;
    tasks:number;overdue:number;inspections:number;follow_up:boolean}[]
  distribution:Record<string,number>
  recent:{id:number;field_id:number;name:string;label:string;worked_on:string;responsible:string;result:string}[]
  options:{crops:string[];years:number[];people:string[]}
  totals:Record<string,number>
  generated_at:string
}
const metrics = [
  ['fields','Действующие поля',MapPinned],['alert','Поля с сигналами',ShieldAlert],
  ['no_forecast','Без актуального прогноза',CloudOff],['active','С активным сезоном',Sprout],
  ['tasks','Открытые задания',ClipboardList],['overdue','Просрочено',CalendarCheck],
  ['inspections','Завершённые осмотры',FileText],['follow_up','Повторный осмотр',RotateCcw],
] as const
const fmt = new Intl.NumberFormat('ru-RU',{maximumFractionDigits:2})

export default function FarmOverview({fields,open}:{fields:{id:number;name:string}[];open:(id:number)=>void}) {
  const [filters,setFilters] = useState(reset)
  const [data,setData] = useState<Summary>()
  const [error,setError] = useState('')
  const [loading,setLoading] = useState(true)
  const [page,setPage] = useState(0)
  const [filtersOpen,setFiltersOpen] = useState(()=>!window.matchMedia('(max-width: 650px)').matches)
  const [followUp,setFollowUp] = useState(false)
  const [reload,setReload] = useState(0)
  const query = new URLSearchParams(Object.entries(filters).filter(([,v])=>v)).toString()
  useEffect(()=>{
    const controller = new AbortController()
    setLoading(true); setError(''); setPage(0)
    apiFetch('/api/operations/overview?'+query,{signal:controller.signal})
      .then(async r=>{
        if(!r.ok) throw Error((await r.json().catch(()=>({}))).detail || 'Не удалось получить сводку')
        return r.json() as Promise<Summary>
      })
      .then(d=>{if(!controller.signal.aborted) setData(d)})
      .catch(e=>{if(!controller.signal.aborted) setError(e instanceof Error?e.message:'Сводка недоступна')})
      .finally(()=>{if(!controller.signal.aborted) setLoading(false)})
    return ()=>controller.abort()
  },[fields,query,reload])
  function bind(key:keyof typeof reset) {
    return {value:filters[key],onChange:(e:React.ChangeEvent<HTMLInputElement|HTMLSelectElement>)=>
      setFilters(prev=>({...prev,[key]:e.target.value}))}
  }
  const visible = data?.fields.filter(f=>!followUp || f.follow_up) ?? []
  const research = ['admin','manager'].includes(getCurrentUser()?.role ?? '')
  return <div className="farm5">
    <section className="farm5-panel" data-learn="farm-filters">
      <div className="farm5-flex"><button type="button" className="farm5-toggle" aria-expanded={filtersOpen} onClick={()=>setFiltersOpen(!filtersOpen)}>
          <ListFilter size={19}/> Фильтры {query && '· '+Object.values(filters).filter(Boolean).length}
        </button>
        <button type="button" onClick={()=>{setFilters(reset);setFollowUp(false);setPage(0)}}>Сбросить</button></div>
      <div hidden={!filtersOpen}><div className="farm5-filters">
        <label>Поле<select {...bind('field_id')}><option value="">Все поля</option>{fields.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}</select></label>
        <label>Культура<select {...bind('crop')}><option value="">Все культуры</option>{data?.options.crops.map(c=><option key={c}>{c}</option>)}</select></label>
        <label>Сезон<select {...bind('year')}><option value="">Все годы</option>{data?.options.years.map(y=><option key={y}>{y}</option>)}</select></label>
        <label>Риск сейчас<select {...bind('risk')}><option value="">Все уровни</option>{Object.entries(risks).map(([v,label])=><option value={v} key={v}>{label}</option>)}</select></label>
        <label>Сотрудник<select {...bind('responsible')}><option value="">Все сотрудники</option>{data?.options.people.map(p=><option key={p}>{p}</option>)}</select></label>
        <label>Период с<input type="date" {...bind('date_from')}/></label>
        <label>Период по<input type="date" {...bind('date_to')}/></label>
      </div>
      <p>Период учитывает дату работы, осмотра и срок задания (без срока — дату создания). Риск и предупреждения показаны на сегодня.
        Повторная проверка определяется по последнему осмотру в выборке.</p></div>
    </section>
    {loading && <p role="status">Обновляем показатели…</p>}
    {error && <div role="alert" className="farm5-panel">{error} <button type="button" onClick={()=>setReload(r=>r+1)}>Повторить</button></div>}
    {!error && data && !loading && <>
      <div className="farm5-flex"><h2>{fmt.format(data.totals.area_ha)} га · полей в выборке {data.totals.fields}</h2>
        <small>{data.fields.some(f=>f.demo) && 'Есть демонстрационные поля · '}{new Date(data.generated_at).toLocaleString('ru-RU')}</small></div>
      <section className="farm5-metrics" aria-label="Показатели хозяйства">
        {metrics.map(([key,label,Icon])=><article key={key} className={key==='overdue' && data.totals[key]?'farm5-warn':''}>
          <div className="farm5-flex"><strong>{data.totals[key]}</strong><Icon size={20}/></div>{label}</article>)}
      </section>
      <section className="farm5-split">
        <div className="farm5-panel"><h2>Поля по культурам</h2>
          {Object.entries(data.distribution).sort((a,b)=>b[1]-a[1]).map(([crop,count])=><div key={crop} className="farm5-bar">
            <div className="farm5-flex"><span>{crop || 'Без культуры'}</span><b>{count}</b></div>
            <meter min={0} max={data.totals.fields} value={count} aria-label={crop}/></div>)}
          {!data.totals.fields && <p>Нет подходящих полей.</p>}
        </div>
        <div className="farm5-panel"><h2>Последние работы</h2>
          {data.recent.slice(0,5).map(w=><button key={w.id} className="farm5-row" onClick={()=>open(w.field_id)}>
            <span>{w.label} · {w.name}<small>{w.worked_on} · {w.responsible || 'Исполнитель не указан'}</small></span><ArrowRight size={17}/></button>)}
          {!data.recent.length && <p>Работы за выбранный период не зарегистрированы.</p>}
        </div>
      </section>
      <section className="farm5-panel">
        <div className="farm5-flex"><h2>Состояние участков</h2><label className="farm5-check">
          <input type="checkbox" checked={followUp} onChange={e=>{setFollowUp(e.target.checked);setPage(0)}}/> Только повторные осмотры</label></div>
        {visible.slice(page*20,page*20+20).map(f=><button className="farm5-row farm5-field" key={f.id} onClick={()=>open(f.id)}>
          <span><b>{f.name}</b><small>{f.crop} · {fmt.format(f.area_ha)} га {f.demo?'· Демо':''}</small></span>
          <span>{f.year ? f.year+(f.status==='active'?' · открыт':' · закрыт') : 'Нет сезона'}<small>{f.responsible || 'Без ответственного'}</small></span>
          <span className={'farm5-risk-'+f.risk}>{risks[f.risk]} {f.alert?'· сигнал':''}<small>{states[f.forecast]}</small></span>
          <span>{f.tasks} заданий {f.overdue>0 && <em>· {f.overdue} просрочено</em>}<small>{f.follow_up?'Нужен повторный осмотр':'Осмотров · '+f.inspections}</small></span>
          <ArrowRight size={18}/></button>)}
        {!visible.length && <p>Нет полей по заданным условиям.</p>}
        {visible.length>20 && <div className="farm5-flex"><button disabled={!page} onClick={()=>setPage(page-1)}>Назад</button>
          <span aria-live="polite">{page+1} из {Math.ceil(visible.length/20)}</span><button disabled={(page+1)*20>=visible.length} onClick={()=>setPage(page+1)}>Далее</button></div>}
      </section>
      <section className="farm5-panel"><h2>Отчёты и данные</h2>
        <p>В сводке по всему хозяйству используются все действующие поля за весь период. Исследовательская выгрузка также включает архивные записи. Фильтры экрана не применяются.</p>
        <div className="farm5-links">
          <a target="_blank" rel="noreferrer" href="/api/reports/v5/farm"><FileText size={17}/> Печать / PDF</a>
          <a href="/api/reports/v5/farm?format=csv"><Download size={17}/> Сводка CSV</a>
          {research && <a href="/api/reports/v5/research?format=csv"><Download size={17}/> Исследование CSV</a>}
        </div>
      </section>
    </>}
  </div>
}
