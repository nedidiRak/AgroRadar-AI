import { apiFetch, getCurrentUser } from './authClient'

export const kinds = {
  planned: 'Плановое обследование',
  frost: 'После заморозков',
  rain: 'После сильных осадков',
  drought: 'После засухи',
  wind: 'После сильного ветра',
  disease: 'Признаки заболеваний',
  pests: 'Признаки вредителей',
  growth: 'Контроль развития',
  preharvest: 'Перед уборкой',
  other: 'Прочее',
}
export const observations = {
  plant_state: 'Состояние растений',
  growth_stage: 'Подтверждённая фаза развития',
  disease: 'Признаки заболеваний',
  pests: 'Повреждения вредителями',
  weeds: 'Сорные растения',
  soil: 'Состояние почвы',
  drought: 'Признаки недостатка влаги',
  waterlogging: 'Признаки переувлажнения',
  temperature_damage: 'Температурные повреждения',
}
export type Payload = {
  client_id: string
  field_id: number
  season_id: number | null
  task_id: number | null
  alert_id: number | null
  observed_at: string
  kind: keyof typeof kinds
  comment: string
  affected_ha: number | null
  follow_up: boolean
} & Partial<Record<keyof typeof observations, string>>
export type Photo = { id: number; author_id: string; description: string; url: string; client_id: string }
export type ServerDraft = { id: number; version: number; photos: Photo[] }
export type Inspection = Payload & ServerDraft & {
  created_at: string; updated_at: string; author_id: string; author: string; status: 'draft' | 'completed'
}

export type Draft = {
  owner: string
  revision: string
  modified: number
  data: Payload
  attachments: { client_id: string; file: File; description: string }[]
  server?: ServerDraft
  // While the server response is unknown, repeat the exact same request.
  pending?: 'create' | 'photo' | 'finish'
}

// getRandomValues is available over LAN HTTP, where randomUUID may be absent.
export function clientId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, '0')).join('')
}

export function localMinute(value = new Date()) {
  return new Date(value.getTime() - value.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

export function newDraft(owner: string, field_id: number): Draft {
  return {
    owner, revision: '', modified: Date.now(), attachments: [],
    data: {
      field_id, season_id: null, task_id: null, alert_id: null, kind: 'planned',
      client_id: clientId(), observed_at: localMinute(), affected_ha: null, comment: '', follow_up: false,
    },
  }
}

export function resumeDraft(row: Inspection): Draft {
  const {author_id, author, status, created_at, updated_at, id, version, photos, ...data} = row
  return {
    owner: author_id, revision: '', modified: Date.now(), data, attachments: [],
    server: {id, version, photos},
  }
}

export function describe(error: unknown): string {
  if (error instanceof DOMException && error.name === 'QuotaExceededError') {
    return 'Недостаточно места в браузере. Освободите место или уменьшите размер фото.'
  }
  if (error instanceof TypeError || (error instanceof DOMException && error.name === 'AbortError')) {
    return 'Нет ответа от сервера. Проверьте соединение и повторите попытку.'
  }
  return error instanceof Error ? error.message : 'Не удалось выполнить действие.'
}

const storage = 'drafts'
let database: Promise<IDBDatabase> | undefined
function openDatabase() {
  if (!database) {
    database = new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('agroradar-inspections', 1)
      request.onupgradeneeded = () => {
        const store = request.result.createObjectStore(storage, {keyPath: ['owner', 'data.client_id']})
        store.createIndex('byOwner', 'owner')
      }
      request.onsuccess = () => {
        const db = request.result
        db.onversionchange = () => { db.close(); database = undefined }
        db.onclose = () => { database = undefined }
        resolve(db)
      }
      request.onerror = () => reject(new Error('Браузер не открыл хранилище черновиков.'))
    })
    database.catch(() => { database = undefined })
  }
  return database
}

export async function listDrafts(owner: string): Promise<Draft[]> {
  const db = await openDatabase()
  return new Promise((resolve, reject) => {
    const req = db.transaction(storage).objectStore(storage).index('byOwner').getAll(owner)
    req.onsuccess = () => resolve((req.result as Draft[]).sort((a, b) => b.modified - a.modified))
    req.onerror = () => reject(req.error)
  })
}

// Check and write in ONE readwrite transaction, so an old tab can't overwrite a
// newer draft or resurrect a draft already submitted/deleted in another tab.
// Files stay structured-clone File objects, never JSON/base64.
async function updateDraft(draft: Draft, expected: string, remove: boolean) {
  const db = await openDatabase()
  return new Promise<string>((resolve, reject) => {
    const revision = clientId()
    const tx = db.transaction(storage, 'readwrite')
    const store = tx.objectStore(storage)
    const key = [draft.owner, draft.data.client_id]
    const existing = store.get(key)
    let conflict = false
    existing.onsuccess = () => {
      if ((existing.result?.revision ?? '') !== expected) {
        conflict = true
        tx.abort()
        return
      }
      if (remove) store.delete(key)
      else store.put({...draft, revision, modified: Date.now()})
    }
    tx.oncomplete = () => resolve(revision)
    tx.onabort = () => reject(conflict
      ? new Error('В другой вкладке черновик изменён или удалён. Скопируйте несохранённый текст и откройте актуальную версию.')
      : tx.error ?? new Error('Браузер не сохранил черновик.'))
  })
}

export const deleteDraft = (draft: Draft) => updateDraft(draft, draft.revision, true)

// Serialize editor writes, including checkpoints and the final DELETE. The
// canonical revision only changes after IndexedDB confirms the transaction.
export function draftWriter(initial: Draft) {
  let revision = initial.revision
  let queue = Promise.resolve()
  return (value: Draft, remove = false) => {
    const write = queue.then(async () => { revision = await updateDraft(value, revision, remove) })
    queue = write.catch(() => {})
    return write
  }
}

class HttpError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function requestJson<T>(url: string, options: RequestInit = {}): Promise<T> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 90000)
  try {
    const response = await apiFetch(url, {...options, signal: controller.signal})
    if (!response.ok) {
      const detail = (await response.json().catch(() => ({})))?.detail
      const fallback = response.status === 409
        ? 'Запись на сервере изменилась. Сверьте её с историей перед повторной отправкой.'
        : 'Запрос не выполнен (HTTP ' + response.status + '). Проверьте данные и соединение.'
      throw new HttpError(response.status, typeof detail === 'string' ? detail : fallback)
    }
    return (response.status === 204 ? undefined : await response.json()) as T
  } finally { window.clearTimeout(timeout) }
}

export async function submitDraft(
  initial: Draft,
  checkpoint: (draft: Draft) => Promise<void>,
  progress: (message: string) => void,
): Promise<Inspection> {
  let draft = initial
  const verifyOwner = () => {
    if (getCurrentUser()?.account_id !== initial.owner) throw new Error('Войдите под автором черновика.')
  }
  const save = async (patch: Partial<Draft>) => {
    draft = {...draft, ...patch}
    await checkpoint(draft)
  }
  const endpoint = '/api/inspections'
  const headers = {'Content-Type': 'application/json'}
  verifyOwner()
  if (!navigator.onLine) throw new Error('Нет сети. Отправьте черновик после подключения.')
  try {
    // POST and file upload accept stable client IDs. If a response is lost,
    // retrying the pending step resumes the same record on the server.
    if (!draft.server) {
      progress('Сохраняем обследование…')
      await save({pending: 'create'})
      verifyOwner()
      const {inspection} = await requestJson<{inspection: Inspection}>(endpoint, {
        method: 'POST', headers, body: JSON.stringify({...draft.data, status: 'draft'}),
      })
      const {id, version, photos} = inspection
      if (inspection.status === 'completed') throw new Error('Обследование уже завершено. Сверьте результат в истории.')
      await save({pending: undefined, server: {id, version, photos}})
    }
    const server = draft.server!
    const url = endpoint + '/' + server.id
    while (draft.attachments.length) {
      const attachment = draft.attachments[0]
      progress('Загружаем фото · осталось ' + draft.attachments.length)
      await save({pending: 'photo'})
      const body = new FormData()
      body.append('file', attachment.file)
      body.append('description', attachment.description)
      body.append('client_id', attachment.client_id)
      verifyOwner()
      const {photo} = await requestJson<{photo: Photo}>(url + '/photos', {method: 'POST', body})
      const photos = draft.server!.photos.filter(p => p.client_id !== attachment.client_id)
      await save({pending: undefined, attachments: draft.attachments.slice(1), server: {...server, photos: [...photos, photo]}})
    }
    progress('Подтверждаем результат…')
    await save({pending: 'finish'})
    verifyOwner()
    const {inspection} = await requestJson<{inspection: Inspection}>(url, {
      method: 'PUT', headers,
      body: JSON.stringify({...draft.data, status: 'completed', version: server.version}),
    })
    return inspection
  } catch (error) {
    // A definitive rejection lets the user correct e.g. a bad image.
    // On an ambiguous network failure preserve the original payload for replay.
    if (error instanceof HttpError && [400, 403, 404, 409, 413, 415, 422].includes(error.status)) {
      await save({pending: undefined})
    }
    throw error
  }
}
