/** Run only against the isolated CI/test server. Exercises assignment and role changes via the UI. */
import assert from 'node:assert/strict'
import {randomBytes} from 'node:crypto'
import {button, launch, offlineTiles, secret, settle, site} from './browser-helpers.mjs'

const browser = await launch()
const base = process.env.AGRORADAR_TEST_PORT ? 'http://127.0.0.1:' + Number(process.env.AGRORADAR_TEST_PORT) : site
const username = 'staff_' + randomBytes(6).toString('hex')
const password = randomBytes(24).toString('hex')
const errors = []
const title = 'Демо · осмотр ' + username
async function open(width, height, login, pass) {
  const page = await browser.newPage({viewport:{width,height}, reducedMotion:'reduce'})
  page.setDefaultTimeout(12000)
  page.on('pageerror', e => errors.push(e.message))
  await offlineTiles(page.context())
  await page.goto(base)
  await page.locator('#agro-username').fill(login)
  await page.locator('#agro-admin-password').fill(pass)
  await page.locator('.agro-login-card button[type=submit]').click()
  await page.locator('.agr-shell').waitFor()
  return page
}
async function checkWidth(page) {
  await settle(page)
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1))
}

try {
  const admin = await open(1366, 768, 'admin', secret)
  await button(admin, 'Пользователи').click()
  await admin.locator('#new-staff-role').selectOption('agronomist')
  await admin.locator('#new-viewer-login').fill(username)
  await admin.locator('#new-viewer-password').fill(password)
  await button(admin, 'Создать пользователя').click()
  await admin.getByLabel('Роль пользователя ' + username).waitFor()
  await checkWidth(admin)

  await button(admin, 'Центр решений').click()
  const tasks = admin.locator('.agr-ops .agr-tasks')
  await button(tasks, 'Новое задание').click()
  const editor = tasks.locator('.agr-tasks-form')
  await editor.getByLabel('Название').fill(title)
  await editor.getByLabel('Что сделать').fill('Отметить состояние посевов на участке')
  await editor.getByLabel('Исполнитель').selectOption({label: username})
  await editor.getByLabel('Приоритет').selectOption('high')
  await editor.getByLabel('Срок проверки').fill('2020-01-01')
  await button(tasks, 'Сохранить задание').click()
  await tasks.locator('.agr-task', {hasText:title}).waitFor()
  await checkWidth(admin)

  const employee = await open(360, 780, username, password)
  const mine = employee.locator('.inspect-root .agr-tasks')
  const item = mine.locator('.agr-task', {hasText:title})
  await item.locator('.agr-task-overdue').waitFor()
  assert.equal(await button(mine,'Новое задание').count(),0)
  await button(item, 'Принять в работу').click()
  await button(item, 'Начать выполнение').click()
  await item.locator('[data-state=in_progress]').waitFor()
  await button(item, 'Провести обследование').waitFor()
  await item.getByLabel('Результат задания ' + title).fill('Проведён учебный обход.')
  await checkWidth(employee)
  await button(item, 'Завершить').click()
  await item.waitFor({state:'detached'})
  await mine.getByRole('button',{name:/^Все ·/}).click()
  await item.locator('[data-state=done]').waitFor()
  assert.equal(await item.locator('.agr-task-overdue').count(),0)
  await item.locator('summary').click()
  await item.locator('li').nth(3).waitFor()
  assert.equal(await item.locator('li').count(), 4)
  await checkWidth(employee)

  await button(admin, 'Пользователи').click()
  admin.once('dialog', d=>d.accept())
  await admin.getByLabel('Роль пользователя ' + username).selectOption('manager')
  await admin.getByText('Роль пользователя ' + username + ' изменена.',{exact:false}).waitFor()
  assert.equal((await employee.request.get(base + '/api/operations/tasks')).status(), 401)
  const manager = await open(1920,1080,username,password)
  await manager.locator('.farm5-metrics').waitFor()
  assert.equal(await button(manager,'Пользователи').count(),0)
  await button(manager,'Центр решений').click()
  const list = manager.locator('.agr-ops .agr-tasks')
  await list.getByRole('button',{name:/^Все ·/}).click()
  await list.locator('.agr-task-completed',{hasText:'Проведён учебный обход.'}).first().waitFor()
  assert.equal(await list.locator('.agr-task-controls').count(),0)
  const research = manager.locator('.agr-ops a[href*="/research"]')
  const csv = await manager.request.get(base + await research.getAttribute('href'))
  assert.equal(csv.status(),200)
  assert.match(csv.headers()['content-type'],/text\/csv/)
  await checkWidth(manager)
  assert.deepEqual(errors,[])
  console.log('PASS role creation, assignment, mobile task lifecycle and history, session revocation, manager CSV')
} finally {
  await browser.close()
}
