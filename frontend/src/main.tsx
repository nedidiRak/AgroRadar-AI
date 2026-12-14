import { TrainingContext, useTraining } from './training/useTraining'
import { TrainingWelcome, TrainingOverlay } from './training/TrainingUI'
import { ContextHelp } from './training/ContextHelp'
import { practiceStages } from './training/scenarios'
import { TemperatureTimeline, type Forecast } from './TemperaturePlot'
import AuthGate from './AuthGate'
import UserManager from './UserManager'
import UiSettings from './UiSettings'
import { loadPreferences, savePreferences, presetPreferences, presetOf, type UiPreferences, type UiFlag, type UiPreset } from './uiPreferences'
import { loadAppearance, saveAppearance, type UiAppearance } from './uiAppearance'
import OperationsCenter, { AlertCenter } from './OperationsCenter'
import FieldTasks, { type SuggestedInspection } from './FieldTasks'
import DashboardWorkspace from './DashboardWorkspace'
import type { RenderWidget } from './WorkspaceGrid'
import AgronomyInsights from './AgronomyInsights'
import { apiFetch, roleNames } from './authClient'
import {BookOpen, ClipboardCheck, LayoutDashboard, CloudSun} from 'lucide-react'
import { setCsrfToken, setCurrentUser, getCurrentUser } from './authClient'
import React, { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import GeoFieldsMap from './GeoFieldsMap'
import AiAgronom from './AiAgronom'
import RiskDashboard, { Recommendations } from './RiskDashboard'
import CropRiskPanel from './CropRiskPanel'
import type { CropRiskAnalysis } from './CropRiskPanel'
import FiveDayForecast from './FiveDayForecast'
import type { FiveDayData } from './FiveDayForecast'
import type { RiskAnalysis } from './RiskDashboard'
import { Activity, Leaf, MapPinned, ShieldAlert, RefreshCcw, Pencil, Trash2, X, Save, Bot, ArrowRight, ChevronDown, Search, SlidersHorizontal, Info, Thermometer, Wind, Droplets, CheckCircle2, LogOut, Users, ChartNoAxesCombined, Settings2 } from 'lucide-react'
import type { FeatureCollection, Polygon } from 'geojson'
import './style.css'
import './FieldsManager.css'
import './layout-v1.2.css'
import './mobile-v1.3.css'
import './agronomy-v2.1.css'
import './ui-mobile-fixes.css'
import './ui-palette-coverage.css'
import './ui-appearance.css'
import './laptop-responsive.css'
import './workspace.css'
import './field-management.css'

const FarmOverview = React.lazy(()=>import('./FarmOverview'))
const FieldPassport = React.lazy(()=>import('./FieldPassport'))
const Inspections = React.lazy(()=>import('./Inspections'))
type LinkedTask = {id:number;field_id:number;season_id?:number|null;alert_id?:number|null}
const farmViews = [
  {id:'farm',label:'Хозяйство',Icon:LayoutDashboard},
  {id:'passport',label:'Паспорт',Icon:BookOpen},
  {id:'inspections',label:'Осмотры',Icon:ClipboardCheck},
] as const

type Weather = { temperature_c:number|null;humidity_pct:number|null;wind_ms:number|null;source:string;observed_at:string|null }
type Risk = {level:'high'|'medium'|'low'|'unknown';label:string;reason:string;basis:string;rule:string;min_temperature_next_24h_c:number|null}
type Observation = {id:string;observed_on:string;recorded_at:string;text:string;source:'manual'}
type CropChoice = {crop_id:string;name_ru:string;group:string;stages:{code:string;label:string;bbch:null}[]}
type Field = {forecast_state?:'fresh'|'demo'|'stale'|'unavailable';forecast_updated_at?:string|null;weather_error?:string;id:number;name:string;crop:string;crop_id?:string;crop_stage_code?:string;crop_risk_analysis?:CropRiskAnalysis;description:string;sowing_date?:string;growth_stage?:string;soil_type?:string;observations?:Observation[];kind:'demo'|'user';area_ha:number;lat:number;lon:number;geometry_source?:string;weather:Weather;forecast:Forecast;risk:Risk; risk_analysis?:RiskAnalysis;temperature_risk?:Risk;five_day_forecast?:FiveDayData}
type Dashboard = { fields:Field[];count:number;high_risk_count:number;degraded_count?:number;degraded_field_ids?:number[];mode:'demo'|'live_forecast' }
type View = 'overview' | 'fields' | 'operations' | 'assistant' | 'users' | 'farm' | 'passport' | 'inspections'
const navigation: {id: View; label:string; Icon: typeof Activity}[] = [
  {id:'overview', label:'Обзор',Icon:Activity},
  {id:'fields',label:'Карта и поля',Icon:MapPinned},
  {id:'operations',label:'Центр решений',Icon:ChartNoAxesCombined},
  {id:'assistant',label:'ИИ-агроном',Icon:Bot},
]
const phoneLabels: Partial<Record<View, string>> = {fields:'Карта', operations:'Решения', assistant:'ИИ', users:'Доступ'}
const riskLabel = {high:'Высокий',medium:'Умеренный',low:'Низкий',unknown:'Нет данных'} as const
const riskOrder = {high:0,medium:1,low:2,unknown:3} as const
const weatherText = (value:number|null|undefined, unit:string) => value == null ? '—' : `${value} ${unit}`

function App() {
  const [data,setData] = useState<Dashboard|null>(null)
  const [crops,setCrops] = useState<CropChoice[]>([])
  const [cropSearch,setCropSearch] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    apiFetch('/api/crops', {signal: controller.signal})
      .then(response => response.ok ? response.json() : Promise.reject(new Error('Недоступен справочник')))
      .then(value => {if (!controller.signal.aborted) setCrops(Array.isArray(value.crops) ? value.crops : [])})
      .catch(() => { /* Legacy editing remains available without the research catalog. */ })
    return () => controller.abort()
  }, [])
  const currentUser = getCurrentUser()
  const canEdit = currentUser?.role === 'admin'
  const username = currentUser?.username
  const [ui, setUi] = useState<UiPreferences>(() => {
    let storage: Storage | null = null
    try { storage = window.localStorage } catch { /* private browsing */ }
    return loadPreferences(storage, username, window.matchMedia?.('(max-width: 650px)').matches ?? false)
  })
  const [appearance, setAppearance] = useState<UiAppearance>(() => {
    try { return loadAppearance(window.localStorage, username) } catch { return loadAppearance(null, username) }
  })
  const [settingsOpen, setSettingsOpen] = useState(false)
  const closeSettings = useCallback(() => setSettingsOpen(false), [])
  useEffect(() => {
    try { savePreferences(window.localStorage, username, ui) } catch { /* storage disabled */ }
  }, [username, ui])
  useEffect(() => {
    try { saveAppearance(window.localStorage, username, appearance) } catch { /* browser storage disabled */ }
  }, [username, appearance])
  function setVisibility(key: UiFlag, visible: boolean) {
    setUi(previous => ({ ...previous, [key]: visible }))
  }
  function useUiPreset(preset: UiPreset) { setUi(presetPreferences(preset)) }
  const [geojson,setGeojson] = useState<FeatureCollection<Polygon>|null>(null)
  const [selected,setSelected] = useState(1)
  const [error,setError] = useState('')
  const [geoError,setGeoError] = useState('')
  const [loading,setLoading] = useState(false)
  const [actionMessage,setActionMessage] = useState('')
  const [dialog,setDialog] = useState<{mode:'create'|'edit';id?:number;outline?:[number,number][]}|null>(null)
  const [form,setForm] = useState({name:'',crop:'',crop_id:'',crop_stage_code:'',description:'',sowing_date:'',growth_stage:'',soil_type:''})
  const [formError,setFormError] = useState('')
  const [busy,setBusy] = useState(false)
  const [view,setView] = useState<View>(currentUser?.role==='agronomist'?'inspections':currentUser?.role==='manager'?'farm':'overview')
  const [startTask,setStartTask] = useState<LinkedTask>()
  const [weatherLoading,setWeatherLoading] = useState(false)
  const [visitedMap,setVisitedMap] = useState(false)
  const [visitedAi,setVisitedAi] = useState(false)
  const [inspection, setInspection] = useState<SuggestedInspection | null>(null)
  const [fieldQuery,setFieldQuery] = useState('')
  const [showFieldDetails,setShowFieldDetails] = useState(false)
  const [observationText,setObservationText] = useState('')
  const [observationDate,setObservationDate] = useState('')
  const [observationBusy,setObservationBusy] = useState(false)
  useEffect(()=>{ setObservationText(''); setObservationDate('') },[selected])
  const [requestedAi,setRequestedAi] = useState(false)
  const navigate = useCallback((to:View, guided=false) => {
    if(to==='assistant' && !guided) setRequestedAi(true)
    if(to==='fields') setVisitedMap(true)
    if(to==='assistant') setVisitedAi(true)
    if (to !== 'operations') setInspection(null)
    if (to !== 'inspections') setStartTask(undefined)
    setActionMessage('')
    setView(to)
    window.scrollTo({top:0,behavior:'auto'})
  }, [])
  const navigateTraining = useCallback((to:View)=>{if(to!==view) navigate(to,true)},[view,navigate])
  const training = useTraining(currentUser?.role ?? 'viewer',username,navigateTraining)
  function inspectTask(task: LinkedTask) {
    setSelected(task.field_id)
    setStartTask(task)
    navigate('inspections')
  }
  async function refreshWeather(field: Field) {
    setWeatherLoading(true); setActionMessage('')
    try {
      const result = await apiFetch('/api/fields/'+field.id+'/refresh',{method:'POST'})
      const body = await result.json().catch(()=>({}))
      if (!result.ok) throw Error(serverMessage(body,result.status))
      setActionMessage('Прогноз обновлён для поля «'+field.name+'».')
    } catch (e) {
      setActionMessage(e instanceof Error ? e.message : 'Не удалось обновить прогноз')
    } finally {setWeatherLoading(false);await refresh()}
  }
  const practice = training.step && practiceStages.has(training.step.id) ? training.step.id : null
  async function logout() {
    try {
      await apiFetch('/api/auth/logout', { method: 'POST' })
    } finally {
      setCsrfToken(null)
      setCurrentUser(null, null)
      window.location.reload()
    }
  }
  async function refresh() {
    setLoading(true); setError(''); setGeoError('')
    try {
      const response = await apiFetch('/api/dashboard')
      if(!response.ok) {
        const extra = await response.json().catch(()=>null)
        throw new Error(typeof extra?.detail==='string' ? extra.detail : `Сервер вернул ошибку ${response.status}`)
      }
      const next:Dashboard = await response.json()
      setData(next)
      setSelected(previous => next.fields.some(f => f.id === previous) ? previous : (next.fields[0]?.id ?? 0))
    } catch(e) {setError(e instanceof Error ? e.message : 'Не удалось загрузить данные')}
    finally {setLoading(false)}
    try {
      const resp = await apiFetch('/api/fields.geojson')
      if(!resp.ok) throw new Error(`Ошибка GeoJSON: ${resp.status}`)
      setGeojson(await resp.json())
    } catch(e) {setGeoError(e instanceof Error ? e.message : 'Не удалось загрузить контуры')}
  }
  useEffect(()=>{void refresh()},[])
  function openCreate(outline:[number,number][]) {
    setForm({name:'',crop:'',crop_id:'',crop_stage_code:'',description:'',sowing_date:'',growth_stage:'',soil_type:''})
    setCropSearch('')
    setFormError('')
    setDialog({mode:'create',outline})
  }
  function openEdit(field:Field) {
    setForm({name:field.name,crop:field.crop,crop_id:field.crop_id??'',crop_stage_code:field.crop_stage_code??'',description:field.description??'',sowing_date:field.sowing_date??'',growth_stage:field.growth_stage??'',soil_type:field.soil_type??''})
    setCropSearch('')
    setFormError('')
    setDialog({mode:'edit',id:field.id})
  }
  function serverMessage(extra:any, status:number):string {
    if(typeof extra?.detail==='string') return extra.detail
    if(Array.isArray(extra?.detail)) return extra.detail.map((x:any)=>x.msg).filter(Boolean).join('; ')
    return `Ошибка API ${status}`
  }
  async function submitField(event:React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if(!dialog || busy) return
    setFormError('')
    setBusy(true)
    try {
      const creating = dialog.mode==='create'
      if(creating && (!dialog.outline || dialog.outline.length<3)) throw new Error('Нарисуй хотя бы три вершины поля')
      const url = creating ? '/api/fields' : `/api/fields/${dialog.id}`
      const response = await apiFetch(url,{
        method:creating?'POST':'PUT',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify(creating ? {
          ...form,coordinates:dialog.outline!.map(([lat,lon])=>[lon,lat])
        } : form)
      })
      const result = await response.json().catch(()=>null)
      if(!response.ok) throw new Error(serverMessage(result,response.status))
      setDialog(null)
      if(creating) setSelected(result.field.id)
      await refresh()
      setActionMessage(creating
        ? `Поле «${result.field.name}» создано. Координаты и площадь сохранены.`
        : `Данные поля «${result.field.name}» обновлены.`)
    } catch(e) {
      setFormError(e instanceof Error ? e.message : 'Не удалось сохранить поле')
    } finally { setBusy(false) }
  }
  async function addObservation(event:React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!active || observationBusy || !observationText.trim()) return
    setObservationBusy(true)
    try {
      const response = await apiFetch(`/api/fields/${active.id}/observations`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({text:observationText.trim(), observed_on:observationDate || null}),
      })
      const result = await response.json().catch(()=>null)
      if (!response.ok) throw new Error(serverMessage(result,response.status))
      setObservationText('')
      setObservationDate('')
      await refresh()
      setActionMessage('Наблюдение добавлено в журнал поля.')
    } catch (e) {setActionMessage(e instanceof Error?e.message:'Не удалось добавить наблюдение')}
    finally {setObservationBusy(false)}
  }
  async function removeObservation(fieldId:number, observation:Observation) {
    if (observationBusy || !window.confirm(`Удалить наблюдение от ${observation.observed_on}?`)) return
    setObservationBusy(true)
    try {
      const response = await apiFetch(`/api/fields/${fieldId}/observations/${observation.id}`, {method:'DELETE'})
      if (!response.ok) {
        const result = await response.json().catch(()=>null)
        throw new Error(serverMessage(result,response.status))
      }
      await refresh()
      setActionMessage('Наблюдение удалено.')
    } catch (e) {setActionMessage(e instanceof Error?e.message:'Не удалось удалить наблюдение')}
    finally {setObservationBusy(false)}
  }
  async function deleteField(field:Field) {
    if(busy || !window.confirm(`Переместить поле «${field.name}» в архив? Данные и контур сохранятся.`)) return
    setBusy(true);setActionMessage('')
    try {
      const response = await apiFetch(`/api/fields/${field.id}`,{method:'DELETE'})
      if(!response.ok) {
        const result=await response.json().catch(()=>null)
        throw new Error(serverMessage(result,response.status))
      }
      if(selected===field.id) setSelected(0)
      await refresh()
      setActionMessage(`Поле «${field.name}» перемещено в архив.`)
    } catch(e) {setActionMessage(e instanceof Error?e.message:'Не удалось удалить поле')}
    finally {setBusy(false)}
  }
  async function saveGeometry(id:number,vertices:[number,number][]):Promise<boolean> {
    setActionMessage('')
    try {
      const response = await apiFetch(`/api/fields/${id}/geometry`,{
        method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({coordinates:vertices.map(([lat,lon])=>[lon,lat])})
      })
      if(!response.ok) {
        const result=await response.json().catch(()=>null)
        throw new Error(typeof result?.detail==='string'?result.detail:`Ошибка сервера ${response.status}`)
      }
      setActionMessage('Контур поля сохранён. Площадь и координаты пересчитаны.')
      await refresh()
      return true
    } catch(e) {setActionMessage(e instanceof Error?e.message:'Не удалось сохранить контур');return false}
  }
  async function resetGeometry(id:number) {
    setActionMessage('')
    try {
      const response=await apiFetch(`/api/fields/${id}/geometry`,{method:'DELETE'})
      if(!response.ok) throw new Error(`Ошибка ${response.status}`)
      setActionMessage('Восстановлена демонстрационная граница выбранного поля.')
      await refresh()
    } catch(e) {setActionMessage(e instanceof Error?e.message:'Не удалось сбросить контур')}
  }
  async function importGeoJSON(event:React.ChangeEvent<HTMLInputElement>) {
    const file=event.target.files?.[0]
    event.target.value=''
    if(!file || !active) return
    try {
      const source=JSON.parse(await file.text())
      let polygon=source
      if(source.type==='FeatureCollection') {
        const features=source.features as Array<{properties?:{field_id?:number};geometry?:{type:string;coordinates:unknown}}>
        polygon=(features.find(f=>Number(f.properties?.field_id)===active.id)??(features.length===1?features[0]:null))?.geometry
      } else if(source.type==='Feature') polygon=source.geometry
      if(polygon?.type!=='Polygon'||!Array.isArray(polygon.coordinates?.[0]))
        throw new Error('Нужен GeoJSON Polygon, Feature или FeatureCollection с field_id выбранного поля.')
      const coords=polygon.coordinates[0]
      if(!Array.isArray(coords)) throw new Error('Некорректный контур GeoJSON')
      await saveGeometry(active.id,coords.map(([lon,lat]:[number,number])=>[lat,lon] as [number,number]))
    } catch(e) {setActionMessage(e instanceof Error?e.message:'Не удалось прочитать GeoJSON')}
  }
  function exportGeoJSON(){
    if(!geojson)return
    const blob=new Blob([JSON.stringify(geojson,null,2)],{type:'application/geo+json'})
    const url=URL.createObjectURL(blob)
    const link=document.createElement('a');link.href=url;link.download='agroradar-fields.geojson';link.click()
    setTimeout(()=>URL.revokeObjectURL(url),500)
  }
  const active = data?.fields.find(f=>f.id===selected) ?? data?.fields[0]
  const demo = data?.mode==='demo'
  const filteredFields = (data?.fields ?? []).filter(f=>`${f.name} ${f.crop}`.toLocaleLowerCase('ru-RU').includes(fieldQuery.toLocaleLowerCase('ru-RU')))
  const sortedFields = [...(data?.fields ?? [])].sort((a,b)=>(riskOrder[a.risk.level]-riskOrder[b.risk.level]))
  const pageInfo = {
    overview:['Обзор хозяйства','Прогноз рисков на ближайшие сутки и следующие пять дней, архив прежних прогнозов.'],
    fields:['Карта и поля', canEdit?'Управляй участками, границами и карточками культур.':'Просматривай карту, контуры и карточки культур.'],
    operations:['Центр решений','История прогнозов, предупреждения и отчёты по полям.'],
    assistant:['ИИ-агроном','Обсуди выбранный участок с помощником DeepSeek.'],
    farm:['Хозяйство','Состояние полей, выполнение заданий и результаты работы сотрудников.'],
    passport:['Паспорт поля','Характеристики участка, сезоны, журнал работ и история обследований.'],
    inspections:['Осмотры','Задания, результаты выездов и сохранённые на устройстве черновики.'],
    users:['Пользователи','Администрирование учётных записей и доступа.'],
  }[view]
  const picker = (id:string) => <select id={id} className="agr-field-picker" value={active?.id??''} onChange={e=>setSelected(Number(e.target.value))} aria-label="Выбрать поле">
    {!active && <option value="">Нет полей</option>}
    {data?.fields.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}
  </select>

  const mapPanel = <section className="map-panel agr-main-map"><div className="panel-head"><h2>Карта хозяйства</h2><span>Яндекс Карты · GeoJSON</span></div><div className="map-wrap"><GeoFieldsMap fields={data?.fields??[]} geojson={geojson} activeId={active?.id} onSelect={setSelected} onSaveGeometry={saveGeometry} onCreateOutline={openCreate} canEdit={canEdit} theme={appearance.theme}/></div><div className="map-foot" data-learn="risk-legend"><span><i className="dot green"/> Низкий</span><span><i className="dot yellow"/> Умеренный</span><span><i className="dot red"/> Высокий</span></div></section>
  const fieldInfo = active && <><div className="agr-selected-card__title"><h3>{active.name}</h3><span className={`agr-risk-pill agr-risk-pill--${active.risk.level}`}>{riskLabel[active.risk.level]}</span></div>
    <p className="agr-selected-card__meta">{active.crop} · {active.area_ha} га</p>
    <div className="agr-selected-card__numbers"><span><Thermometer size={14}/> {weatherText(active.weather.temperature_c,'°C')}</span><span><Droplets size={14}/> {weatherText(active.weather.humidity_pct,'%')}</span><span><Wind size={14}/> {weatherText(active.weather.wind_ms,'м/с')}</span></div>
    {canEdit && <div className="agr-selected-card__actions"><button onClick={()=>openEdit(active)} disabled={busy}><Pencil size={14}/> Изменить</button><button className="agr-delete-button" onClick={()=>void deleteField(active)} disabled={busy}><Trash2 size={14}/> В архив</button></div>}
    <details className="agr-disclosure agr-field-extra" open={showFieldDetails} onToggle={e=>setShowFieldDetails(e.currentTarget.open)}><summary><span>Описание и координаты</span><ChevronDown size={15}/></summary><div className="agr-field-extra__body"><p>{active.description||'Описание ещё не добавлено.'}</p><small>{active.lat.toFixed(5)}° N, {active.lon.toFixed(5)}° E</small><small>{active.geometry_source==='user_drawn'?'Граница сохранена вручную':'Граница демонстрационная'}</small></div></details></>
  const passport = active && <details className="agr-disclosure agr-agronomy-details"><summary><span><Leaf size={15}/> Агрономический паспорт</span><ChevronDown size={15}/></summary>
      <div className="agr-agronomy-grid">
        <div><small>Дата посева</small><strong>{active.sowing_date || 'Не указана'}</strong></div>
        <div><small>Фаза развития</small><strong>{active.growth_stage || 'Не указана'}</strong></div>
        <div><small>Тип почвы</small><strong>{active.soil_type || 'Не указан'}</strong></div>
      </div>
      <ContextHelp topic="passport"/>
      <p className="agr-agronomy-notice">Указано агрономом вручную. Погодные пороги v2.0 пока не калиброваны под культуру.</p>
      {canEdit && <button className="agr-agronomy-action" type="button" onClick={()=>openEdit(active)}><Pencil size={14}/> Заполнить паспорт</button>}
    </details>
  const observations = (scope: string) => active && <details className="agr-disclosure agr-agronomy-details"><summary data-learn="field-journal"><span><Info size={15}/> Журнал наблюдений ({active.observations?.length ?? 0})</span><ChevronDown size={15}/></summary>
      <div className="agr-observations"><ContextHelp topic="observation"/>
        {(canEdit || currentUser?.role==='agronomist') && <form onSubmit={e=>void addObservation(e)} className="agr-observations-form">
          <label htmlFor={scope + '-observation-date'}>Дата наблюдения</label>
          <input id={scope + '-observation-date'} type="date" value={observationDate} onChange={e=>setObservationDate(e.target.value)} />
          <label htmlFor={scope + '-observation-text'}>Что заметили на поле?</label>
          <textarea id={scope + '-observation-text'} rows={3} maxLength={1000} placeholder="Например: осмотр после дождя, состояние всходов, почва влажная на поверхности…" value={observationText} onChange={e=>setObservationText(e.target.value)}/>
          <button type="submit" disabled={observationBusy || !observationText.trim()}>+ Добавить запись</button>
        </form>}
        {(active.observations ?? []).length === 0 ? <p className="agr-observations-empty">Записей пока нет.</p> :
          <div className="agr-observations-list">{[...(active.observations ?? [])].reverse().map(item=><article key={item.id} className="agr-observation-item"><div><time dateTime={item.observed_on}>{item.observed_on}</time>{canEdit && <button type="button" aria-label={`Удалить наблюдение ${item.observed_on}`} title="Удалить наблюдение" onClick={()=>void removeObservation(active.id,item)} disabled={observationBusy}><Trash2 size={14}/></button>}</div><p>{item.text}</p></article>)}</div>}
      </div>
    </details>
  const weatherSummary = (active: Field) => <div className="agr-weather-summary">
      <div><span>Сейчас</span><strong>{weatherText(active.weather.temperature_c,'°C')}</strong></div>
      <div><span>Минимум за 24 ч</span><strong>{weatherText(active.forecast.min_temperature_next_24h_c,'°C')}</strong></div>
      <div><span>Ветер</span><strong>{weatherText(active.weather.wind_ms,'м/с')}</strong></div>
    </div>
  const emptyField = <p className="agr-empty">Выбери участок, чтобы посмотреть данные.</p>
  const renderWidget: RenderWidget = (type, _id, fieldId) => {
    const field = fieldId ? data?.fields.find(f => f.id === fieldId) : active
    if (fieldId && !field) return <p className="agr-empty">Закреплённое поле недоступно. Выбери другое поле в параметрах виджета.</p>
    switch (type) {
      case 'map': return mapPanel
      case 'field': return active ? <div className="agr-selected-card">{fieldInfo}</div> : emptyField
      case 'passport': return passport || emptyField
      case 'observations': return observations('overview') || emptyField
      case 'stats': return <div className="agr-stats" data-learn="overview-stats">
          <div className="agr-stat"><div className="agr-stat__icon"><MapPinned size={19}/></div><span>Поля хозяйства</span><strong>{data?.count ?? '—'}</strong><small>Участков на карте</small></div>
          <div className="agr-stat"><div className="agr-stat__icon agr-stat__icon--warning"><ShieldAlert size={19}/></div><span>Высокий погодный риск</span><strong className={(data?.high_risk_count??0)>0?'agr-text-danger':''}>{data?.high_risk_count??'—'}</strong><small>По погодным факторам за 24 часа</small></div>
          <div className="agr-stat"><div className="agr-stat__icon"><Thermometer size={19}/></div><span>Температура · {active?.name??'поле'}</span><strong>{active?weatherText(active.weather.temperature_c,'°C'):'—'}</strong><small>{active?.weather.source==='demo'?'Демо-данные':'OpenWeather'}</small></div>
        </div>
      case 'fields': return <article className="agr-card agr-field-list-card">
          <div className="agr-card-heading"><div><div className="agr-overline">СОСТОЯНИЕ УЧАСТКОВ</div><h2>Поля и риски</h2></div><button className="agr-text-link" onClick={()=>navigate('fields')}>Открыть карту <ArrowRight size={16}/></button></div>
          <div className="agr-summary-strip"><CheckCircle2 size={18}/><span>{!data?'Загрузка показателей…':data.high_risk_count>0?`Есть поля с высоким погодным риском: ${data.high_risk_count}`:'По доступным погодным данным высокий риск не выявлен (проверь полноту прогноза)'}</span></div>
          <div className="agr-field-rows">{sortedFields.length===0?<div className="agr-empty">Полей пока нет. Создай первый участок на карте.</div>:sortedFields.slice(0,8).map(field=><button key={field.id} type="button" className={`agr-field-row ${active?.id===field.id?'is-selected':''}`} onClick={()=>setSelected(field.id)}>
            <span className={`agr-field-row__mark agr-risk-${field.risk.level}`} />
            <span className="agr-field-row__text"><strong>{field.name}</strong><small>{field.crop} · {field.area_ha} га</small></span>
            <span className={`agr-risk-pill agr-risk-pill--${field.risk.level}`}>{riskLabel[field.risk.level]}</span>
          </button>)}</div>
          {sortedFields.length>8&&<button className="agr-text-link agr-more-fields" onClick={()=>navigate('fields')}>Показать ещё {sortedFields.length-8} полей <ArrowRight size={15}/></button>}
        </article>
      case 'forecast': return <article className="agr-card agr-forecast-card">
        <div className="agr-card-heading"><div><div className="agr-overline">ПРОГНОЗ ДЛЯ ПОЛЯ</div><h2>{active?.name ?? 'Выбери поле'}</h2></div></div>
        {active ? <>{weatherSummary(active)}<TemperatureTimeline forecast={active.forecast}/>
          <div className={`agr-risk-note agr-risk-note--${active.risk.level}`}><span className={`agr-risk-pill agr-risk-pill--${active.risk.level}`}>{riskLabel[active.risk.level]}</span><p>{active.risk.reason}</p></div>
          <button className="agr-ai-link" onClick={()=>navigate('assistant')}><Bot size={17}/> Спросить ИИ об этом поле <ArrowRight size={16}/></button>
        </> : emptyField}
      </article>
      case 'weather':
      case 'temperature':
      case 'hourly':
        return field ? <article className="agr-card agr-forecast-card">
          <div className="agr-card-heading"><div><div className="agr-overline">{type === 'weather' ? 'ПОГОДА СЕЙЧАС' : 'ПРОГНОЗ ДЛЯ ПОЛЯ'}</div><h2>{field.name}</h2></div></div>
          {type === 'weather' ? weatherSummary(field) : <TemperatureTimeline forecast={field.forecast} part={type === 'hourly' ? 'hourly' : 'chart'}/>}
        </article> : emptyField
      case 'fiveDay': return <>{fieldId && <strong>{field?.name}</strong>}<FiveDayForecast fieldId={field?.id ?? null} forecast={field?.five_day_forecast}/></>
      case 'risk': return <RiskDashboard fieldName={active?.name ?? 'не выбрано'} analysis={active?.risk_analysis}/>
      case 'cropRisk': return <CropRiskPanel analysis={active?.crop_risk_analysis}/>
      case 'analytics': return <AgronomyInsights fieldId={active?.id ?? null}/>
      case 'recommendations': return <div className="agr-risk-engine"><Recommendations actions={active?.risk_analysis?.priority_actions}/></div>
      case 'tasks': return <FieldTasks fields={data?.fields ?? []} canEdit={canEdit} suggested={null} onInspect={inspectTask}/>
      case 'alerts': return <AlertCenter canEdit={canEdit} onSuggest={suggestion => {setInspection(suggestion); navigate('operations')}}/>
      case 'help': return <details className="agr-disclosure agr-data-info"><summary><Info size={15}/> Как читать показатели <ChevronDown size={15}/></summary><p>{demo?'Погода и прогноз приведены для демонстрации.':'Погодные данные и прогноз получены от OpenWeather; это модельные данные, не датчики непосредственно на участке.'} AgroRisk Engine 3.0 оценивает заморозки, осадки, ветер и сухую жару, показывает неполные данные и проверяемые действия по открытым учебным порогам. Это не подтверждённый прогноз ущерба культуре и не диагноз засухи. Отсутствующие погодные показатели помечаются как «Нет данных». Сценарии для жюри не влияют на реальные поля или контекст DeepSeek. Границы исходных полей могут быть демонстрационными.</p></details>
    }
  }
  return <TrainingContext.Provider value={training}><div data-learn-app className={`shell agr-shell ${view === 'assistant' ? 'agr-shell--assistant' : ''} ${ui.navLabels ? '' : 'agr-shell--hide-nav-labels'} agr-density--${presetOf(ui)} agr-theme--${appearance.theme} agr-font--${appearance.fontSize}`}>
    <aside className="sidebar agr-sidebar">
      <div className="brand agr-brand"><div className="brand-icon"><Leaf size={23}/></div><div><strong>AgroRadar <span>AI</span></strong><small>Аналитика сельхозполей</small></div></div>
      <button type="button" data-learn="settings" className="agr-settings-launch agr-settings-launch--brand" aria-label="Настройки интерфейса" title="Настройки интерфейса" onClick={()=>setSettingsOpen(true)}><Settings2 size={19}/></button>
      <div className="menu-title">НАВИГАЦИЯ</div>
      <nav aria-label="Разделы приложения" className="agr-navigation" style={{'--agr-nav-count':canEdit?5:4} as React.CSSProperties}>
        {[...navigation,...(canEdit ? [{id:'users' as View,label:'Пользователи',Icon:Users}] : [])].map(({id,label,Icon})=><button key={id} type="button" className={`menu agr-nav-item ${view===id?'active':''}`} aria-label={label} title={label} aria-current={view===id?'page':undefined} onClick={()=>navigate(id)}><Icon size={19}/><span data-short={phoneLabels[id] ?? label}>{label}</span></button>)}
      </nav>
      <nav className="fm-links" aria-label="Управление полями">
        {farmViews.map(({id,label,Icon})=><button type="button" key={id} aria-label={label} title={label} aria-current={view===id?'page':undefined} onClick={()=>navigate(id)}><Icon size={18}/><span>{label}</span></button>)}
      </nav>
      <div className="agr-sidebar-meta"><div className="agr-sidebar-meta__dot"/> {currentUser?.username ?? 'Пользователь'} · {roleNames[currentUser?.role ?? 'viewer']}<br/><span>AgroRadar AI · 5.0</span></div>
    </aside>
    <main className="content agr-content">
      <header className="agr-header">
        <div><div className="eyebrow">АГРОМОНИТОРИНГ / {view==='overview'?'СВОДКА':view==='fields'?'ГЕОДАННЫЕ':view==='operations'?'АНАЛИТИКА':view==='users'?'УЧЁТНЫЕ ЗАПИСИ':view==='assistant'?'ПОМОЩНИК':'УПРАВЛЕНИЕ ПОЛЯМИ'}</div><h1 data-learn="page-heading">{pageInfo[0]}</h1><p>{pageInfo[1]}</p></div>
        <div className="agr-header-actions">{ui.weatherBadge && <span className={`agr-source-status ${demo?'agr-source-status--demo':''}`}><span className="agr-pulse" />{data?(demo?'Демо-погода':data.degraded_count?'OpenWeather · есть пропуски':'OpenWeather · сохранено'):'Загрузка данных'}</span>}<button type="button" data-learn="settings" className="agr-settings-launch agr-settings-launch--header" title="Настройки интерфейса" aria-label="Настройки интерфейса" onClick={()=>setSettingsOpen(true)}><Settings2 size={17}/> Настройки</button><button className="agr-refresh" onClick={()=>void logout()} title="Выйти из системы"><LogOut size={16}/><span>Выйти</span></button><button className="agr-refresh" onClick={()=>void refresh()} disabled={loading}><RefreshCcw size={16} className={loading?'agr-spin':''}/><span>{loading?'Обновляем…':'Обновить'}</span></button></div>
      </header>
      {currentUser?.role==='viewer' && ui.viewerNotice && <div className="agr-viewer-banner" role="status">Режим наблюдателя: просмотр полей, карты и рисков, а также диалог с ИИ. Изменение данных отключено.</div>}
      {error && <div className="error" role="alert">{error}. Проверь, что FastAPI запущен через START_AGRORADAR.bat.</div>}
      {data && (data.degraded_count ?? 0) > 0 && <div className="error" role="status">Нет актуального прогноза для {data.degraded_count} из {data.count} полей. Контуры и данные участков сохранены. Нет данных — не означает отсутствие риска.</div>}
      {actionMessage && <div className="action-message" role="status">{actionMessage}</div>}
      {geoError && view==='fields' && <div className="error" role="alert">{geoError}. Точечные маркеры продолжат работать, если есть данные полей.</div>}

      {active && !demo && ['overview','fields','operations'].includes(view) &&
        <div className="fm-weather" role="status" data-state={active.forecast_state}>
          <span><CloudSun size={18}/><b>{active.name}</b>
            {active.forecast_state==='stale'?'Прогноз устарел':active.forecast_state==='fresh'?'Прогноз получен':'Прогноз недоступен'}
            {active.forecast_updated_at && ' · '+new Date(active.forecast_updated_at).toLocaleString('ru-RU')}
            {active.weather_error && <small>{active.weather_error}</small>}
          </span>
          {canEdit && <button type="button" disabled={weatherLoading || loading} onClick={()=>void refreshWeather(active)}>
            <RefreshCcw size={15}/>{weatherLoading?'Запрос погоды…':'Обновить прогноз поля'}</button>}
        </div>}
      <React.Suspense fallback={<p role="status">Загружаем раздел…</p>}>
        {view==='farm' && <section data-learn-view="farm" className="agr-page" aria-label="Аналитика хозяйства">
          {data && <FarmOverview fields={data.fields} open={id=>{setSelected(id);navigate('passport')}}/>}
        </section>}
        {view==='passport' && <section data-learn-view="passport" className="agr-page" aria-label="Карточка участка">
          {data && <FieldPassport fields={data.fields} activeId={active?.id ?? 0} onPick={setSelected} onRefresh={refresh} onMap={()=>navigate('fields')} geojson={geojson}/>}
        </section>}
        {view==='inspections' && <section data-learn-view="inspections" className="agr-page" aria-label="Рабочее место агронома">
          {data && <Inspections fields={data.fields} startTask={startTask}/>}
        </section>}
      </React.Suspense>
      <section data-learn-view="overview" className="agr-page agr-page--overview" hidden={view!=='overview'} aria-label="Сводка хозяйства">
        <TrainingWelcome/>
        <div hidden={!!practice}><DashboardWorkspace key={username} preferences={ui} render={renderWidget} fields={data?.fields ?? []}
          picker={picker('agr-overview-picker')}/></div>
        {practice && <DashboardWorkspace practiceStep={practice} onPractice={training.action} preferences={ui} render={renderWidget} fields={data?.fields ?? []} picker={null}/>}
      </section>

      <section data-learn-view="fields" className="agr-page agr-page--fields" hidden={view!=='fields'} aria-label="Карта и управление полями">
        {visitedMap && <div className="agr-map-workspace">
          {mapPanel}
          <aside className="agr-map-sidebar"><div className="agr-map-sidebar__head"><h2>Участки <span>{data?.count??0}</span></h2><div className="agr-search"><Search size={15}/><input value={fieldQuery} onChange={e=>setFieldQuery(e.target.value)} placeholder="Найти поле или культуру" aria-label="Поиск поля" /></div></div>
            <div className="agr-map-field-list">{filteredFields.map(field=><button data-learn="field-choice" key={field.id} type="button" className={`agr-map-field ${active?.id===field.id?'is-selected':''}`} onClick={()=>setSelected(field.id)}><span className={`agr-map-field__indicator agr-risk-${field.risk.level}`}/><span><strong>{field.name}</strong><small>{field.crop} · {field.area_ha} га</small></span></button>)}{!filteredFields.length&&<div className="agr-empty">Участки не найдены.</div>}</div>
            <div className="agr-selected-card">{active?<>{fieldInfo}
              <button type="button" className="fm-passport" onClick={()=>navigate('passport')}><BookOpen size={16}/> Открыть паспорт поля</button>
              {passport}
              {observations('map')}
              <button className="agr-selected-card__ask" onClick={()=>navigate('assistant')}><Bot size={16}/> Обсудить с ИИ <ArrowRight size={14}/></button>
            </>:<p className="agr-empty">{canEdit?'Создай поле кнопкой «Новое поле» на карте.':'Доступных полей пока нет.'}</p>}</div>
          </aside>
        </div>}
        <details className="agr-disclosure agr-geo-tools"><summary><span><SlidersHorizontal size={16}/> Дополнительные инструменты GeoJSON</span><ChevronDown size={16}/></summary><div className="agr-geo-tools__inner"><p>{canEdit?'Импорт заменяет границу выбранного поля, экспорт сохраняет все контуры в GeoJSON. Для добавления отдельного поля нажми «Новое поле» на карте.':'Экспорт сохраняет доступные контуры полей в GeoJSON.'}</p><div className="gis-actions">{canEdit && <label className="file-btn">↑ Импорт контура<input type="file" accept=".json,.geojson,application/geo+json" onChange={e=>void importGeoJSON(e)} hidden/></label>}<button type="button" onClick={exportGeoJSON} disabled={!geojson}>↓ Экспорт GeoJSON</button>{canEdit && active?.kind==='demo' && active?.geometry_source==='user_drawn' && <button type="button" className="outline-danger" onClick={()=>void resetGeometry(active.id)}>Сбросить контур</button>}</div></div></details>
      </section>

      <section data-learn-view="assistant" className="agr-page agr-page--ai" hidden={view!=='assistant'} aria-label="ИИ-агроном">
        {(ui.aiFieldPicker || ui.aiMapShortcut) && <div className="agr-ai-context-switch">
          {ui.aiFieldPicker && picker('agr-assistant-picker')}
          {ui.aiMapShortcut && <button className="agr-text-link" onClick={()=>navigate('fields')}><MapPinned size={15}/> На карте</button>}
        </div>}
        {visitedAi && <AiAgronom key={active?.id ?? 0} field={active} ui={ui} allowHealthCheck={requestedAi && view==='assistant' && !training.running} onOpenSettings={()=>setSettingsOpen(true)}/>}
      </section>
      <section data-learn-view="operations" className="agr-page agr-page--operations" hidden={view!=='operations'} aria-label="Центр аналитики и предупреждений">
        {view==='operations' && <OperationsCenter fields={data?.fields ?? []} activeId={active?.id ?? 0}
          onPick={setSelected} canEdit={canEdit} mode={data?.mode ?? 'demo'} initialInspection={inspection} onInspect={inspectTask}/>}
      </section>
      {canEdit && <section className="agr-page agr-page--users" hidden={view!=='users'} aria-label="Управление пользователями">{view==='users' && <UserManager/>}</section>}
      {ui.footer && <footer className="agr-footer">AgroRadar AI 5.0 · Пилотная версия · Карта: Яндекс Карты · Данные исходных участков могут быть демонстрационными</footer>}
      {settingsOpen && <UiSettings value={ui} appearance={appearance} onAppearance={setAppearance} onChange={setVisibility} onPreset={useUiPreset} onClose={closeSettings}/>}
      {canEdit && dialog && <div className="field-modal-backdrop" role="presentation" onMouseDown={e=>{if(e.target===e.currentTarget && !busy) setDialog(null)}}>
        <div className="field-modal" role="dialog" aria-modal="true" aria-labelledby="field-dialog-title">
          <form onSubmit={e=>void submitField(e)}>
            <div className="field-modal__heading"><div><span>{dialog.mode==='create'?'НОВЫЙ УЧАСТОК · ШАГ 2 / 2':'КАРТОЧКА УЧАСТКА'}</span>
              <h2 id="field-dialog-title">{dialog.mode==='create'?'Создать поле':'Редактировать поле'}</h2>
              <p>{dialog.mode==='create'?'Контур уже нарисован. Назови поле и укажи культуру.':'Измени название, культуру или описание. Контур останется прежним.'}</p>
            </div><button type="button" className="field-modal__close" onClick={()=>setDialog(null)} disabled={busy} aria-label="Закрыть"><X size={18}/></button></div>
            <label htmlFor="field-name-input">Название поля <em>*</em></label>
            <input id="field-name-input" autoFocus required maxLength={100} value={form.name} onChange={e=>setForm(prev=>({...prev,name:e.target.value}))} placeholder="Например, Поле Лесное" />
            <label htmlFor="field-crop-input">Культура <em>*</em></label>
            <input id="field-crop-input" required maxLength={80} value={form.crop} onChange={e=>setForm(prev=>({...prev,crop:e.target.value,crop_id:'',crop_stage_code:''}))} placeholder="Например, озимая пшеница" list="agro-crops" />
            <datalist id="agro-crops"><option value="Пшеница"/><option value="Озимая пшеница"/><option value="Подсолнечник"/><option value="Кукуруза"/><option value="Ячмень"/><option value="Соя"/><option value="Рапс"/><option value="Сахарная свёкла"/></datalist>
            <label htmlFor="crop-catalog-search">Научный справочник · 50 культур</label>
            <input id="crop-catalog-search" className="agr-crop-catalog-search" type="search" value={cropSearch} onChange={e=>setCropSearch(e.target.value)} placeholder="Найти культуру в каталоге…" />
            <select className="agr-crop-catalog-select" aria-label="Выбрать культуру из научного каталога" value={form.crop_id} onChange={e=>{
              const item=crops.find(c=>c.crop_id===e.target.value)
              setForm(prev=>({...prev,crop_id:item?.crop_id??'',crop:item?.name_ru??prev.crop,crop_stage_code:'',growth_stage:''}))
            }}>
              <option value="">Не выбрана / свободное название</option>
              {crops.filter(item=>item.name_ru.toLocaleLowerCase('ru-RU').includes(cropSearch.toLocaleLowerCase('ru-RU')) || item.crop_id===form.crop_id).map(item=><option key={item.crop_id} value={item.crop_id}>{item.name_ru}</option>)}
            </select>
            <p className="field-modal__hint">Справочник нужен для научного анализа. Без выбора из списка старый погодный расчёт продолжит работать.</p>
            <div className="agr-agronomy-form-divider"><Leaf size={16}/> Агрономический паспорт <span>необязательно</span></div>
            <label htmlFor="field-sowing-input">Дата посева</label>
            <input id="field-sowing-input" type="date" value={form.sowing_date} onChange={e=>setForm(prev=>({...prev,sowing_date:e.target.value}))}/>
            <label htmlFor="field-stage-input">Фаза развития культуры</label>
            <input id="field-stage-input" maxLength={100} value={form.growth_stage} onChange={e=>setForm(prev=>({...prev,growth_stage:e.target.value,crop_stage_code:''}))} placeholder="Например, кущение или 4 листа" list="agro-stages" />
            <datalist id="agro-stages"><option value="Всходы"/><option value="Кущение"/><option value="Выход в трубку"/><option value="Колошение"/><option value="Цветение"/><option value="Созревание"/></datalist>
            <label htmlFor="agr-stage-catalog">Стадия для научного анализа (выбирается вручную)</label>
            <select id="agr-stage-catalog" className="agr-crop-catalog-select" value={form.crop_stage_code} disabled={!form.crop_id} onChange={e=>{
              const item=crops.find(c=>c.crop_id===form.crop_id)?.stages.find(s=>s.code===e.target.value)
              setForm(prev=>({...prev,crop_stage_code:item?.code??'',growth_stage:item?.label??prev.growth_stage}))
            }}>
              <option value="">Не знаю / недостаточно данных</option>
              {crops.find(c=>c.crop_id===form.crop_id)?.stages.map(stage=><option key={stage.code} value={stage.code}>{stage.label}</option>)}
            </select>
            <p className="field-modal__hint">Фаза указана пользователем, не подтверждена полевыми датчиками или BBCH. Поэтому правила остаются предварительными.</p>
            <label htmlFor="field-soil-input">Тип почвы</label>
            <input id="field-soil-input" maxLength={100} value={form.soil_type} onChange={e=>setForm(prev=>({...prev,soil_type:e.target.value}))} placeholder="Например, чернозём типичный" list="agro-soils" />
            <datalist id="agro-soils"><option value="Чернозём"/><option value="Суглинок"/><option value="Супесь"/><option value="Песчаная почва"/><option value="Глинистая почва"/></datalist>
            <label htmlFor="field-description-input">Описание / заметки</label>
            <textarea id="field-description-input" rows={4} maxLength={2000} value={form.description} onChange={e=>setForm(prev=>({...prev,description:e.target.value}))} placeholder="Например, сорт, особенности участка, планируемые работы…" />
            {dialog.mode==='create' && <div className="field-modal__hint">Вершин контура: {dialog.outline?.length ?? 0}. Площадь и центр автоматически определит сервер.</div>}
            {formError && <div className="field-modal__error" role="alert">{formError}</div>}
            <div className="field-modal__footer"><button type="button" className="field-modal__cancel" onClick={()=>setDialog(null)} disabled={busy}>Отмена</button>
              <button type="submit" disabled={busy}><Save size={16}/>{busy?'Сохранение…':dialog.mode==='create'?'Создать поле':'Сохранить изменения'}</button></div>
          </form>
        </div>
      </div>}
    </main>
    {training.step && <TrainingOverlay tour={training} theme={`agr-theme--${appearance.theme} agr-font--${appearance.fontSize}`}/>}
  </div></TrainingContext.Provider>
}
createRoot(document.getElementById('root')!).render(<React.StrictMode><AuthGate><App/></AuthGate></React.StrictMode>)
