export const roleNames = {
  admin: 'Администратор',
  agronomist: 'Агроном',
  manager: 'Руководитель',
  viewer: 'Наблюдатель',
} as const
export type Role = keyof typeof roleNames
export type CurrentUser = { username: string; role: Role; account_id: string }

let csrfToken = ''
let currentUser: CurrentUser | null = null

export function setCurrentUser(username?: string | null, role?: Role | null, account_id?: string | null) {
  currentUser = username && role && account_id ? { username, role, account_id } : null
}

export function getCurrentUser() {
  return currentUser
}

export function setCsrfToken(value: string | null | undefined) {
  csrfToken = value || ''
}

export async function apiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const method = (init.method || 'GET').toUpperCase()
  const headers = new Headers(init.headers)
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) headers.set('X-Agro-CSRF', csrfToken)
  const response = await fetch(input, { ...init, headers, credentials: 'same-origin' })
  if (response.status === 401) { setCurrentUser(null, null); window.dispatchEvent(new Event('agroradar-auth-expired')) }
  return response
}
