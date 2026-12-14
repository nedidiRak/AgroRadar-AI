/**
 * Run only with a disposable AGRORADAR_DATA_DIR and the CI test password.
 * Vite proxies to a real FastAPI backend. Discard three replies only AFTER the
 * real requests commit, to exercise idempotence during mobile reconnection.
 */
import assert from 'node:assert/strict'
import {randomBytes} from 'node:crypto'
import {launch, offlineTiles, site, secret} from './browser-helpers.mjs'

const origin = process.env.AGRO_SITE || site
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(origin).hostname))
const browser = await launch()
const context = await browser.newContext({viewport: {width: 390, height: 844}, hasTouch: true})
const page = await context.newPage()
const errors = []
page.on('pageerror', e => errors.push(e.message))
page.setDefaultTimeout(15000)
await offlineTiles(context)
const work = page.locator('[data-learn-view="inspections"] .inspect-root')
const button = name => work.getByRole('button', {name, exact: true})
const comment = 'Выборочный осмотр вдоль дороги'
const account = 'scout_' + randomBytes(5).toString('hex')
const password = randomBytes(20).toString('hex')
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64')
const api = async (url, data, token) => {
  const result = await page.request.fetch(origin + '/api/' + url, {
    method: data ? 'POST' : 'GET', data,
    headers: token ? {'X-Agro-CSRF': token} : {},
  })
  assert.ok(result.ok(), url + ' HTTP ' + result.status())
  return result.json()
}
async function checkWidth() {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  assert.ok(overflow <= 2, 'Mobile overflow +' + overflow + ' px')
}
async function login(username) {
  await page.goto(origin)
  await page.locator('#agro-username').fill(username)
  await page.locator('#agro-admin-password').fill(password)
  await page.locator('.agro-login-card button[type=submit]').click()
  await work.waitFor()
}
try {
  const {csrf_token} = await api('auth/login', {username: 'admin', password: secret})
  const {user} = await api('auth/users', {username: account, password, role: 'agronomist'}, csrf_token)
  const other = account + '_other'
  await api('auth/users', {username: other, password, role: 'agronomist'}, csrf_token)
  const {task} = await api('operations/tasks', {
    field_id: 1, title: 'Проверить состояние посевов', action: 'Проверить контрольные точки',
    assignee_id: user.account_id,
  }, csrf_token)
  await api('auth/logout', {}, csrf_token)
  await login(account)
  await button('Принять в работу').click()
  await button('Начать выполнение').click()
  await work.locator('.agr-task [data-state="in_progress"]').waitFor()
  await checkWidth()
  await button('Провести обследование').click()
  const form = work.locator('form[aria-label="Обследование поля"]')
  await form.waitFor()
  await form.getByLabel('Тип обследования').selectOption('growth')
  await form.locator('summary').click()
  await form.getByLabel('Подтверждённая фаза развития').fill('Всходы')
  await form.getByLabel('Нужен повторный осмотр').check()
  await context.setOffline(true)
  await form.getByLabel('Комментарий').fill(comment)
  await form.getByLabel('Файлы обследования').setInputFiles({name: 'sample.png', mimeType: 'image/png', buffer: png})
  await form.getByLabel('Описание фото 1').fill('Тестовый кадр')
  await checkWidth()
  await button('Сохранить черновик').click()
  await button('Открыть черновик').waitFor()
  await context.setOffline(false)

  // Same browser profile and origin, different immutable user id.
  await context.clearCookies()
  await login(other)
  await button('Новое обследование').click()
  await button('Закрыть').click()
  await button('Новое обследование').waitFor()
  assert.equal(await button('Открыть черновик').count(), 0)
  await context.clearCookies()
  await login(account)
  await button('Открыть черновик').click()
  assert.equal(await form.getByLabel('Комментарий').inputValue(), comment)
  assert.equal(await form.getByLabel('Описание фото 1').inputValue(), 'Тестовый кадр')
  assert.equal(await form.getByLabel('Подтверждённая фаза развития').inputValue(), 'Всходы')
  for (const width of [320, 390, 768, 1366, 1920]) {
    await page.setViewportSize({width, height: 844})
    await checkWidth()
  }
  await page.setViewportSize({width: 390, height: 844})

  const dropped = []
  await page.route('**/api/inspections**', async route => {
    const {pathname} = new URL(route.request().url())
    const method = route.request().method()
    const step = method === 'POST' && pathname.endsWith('/photos') ? 'photo'
      : method === 'POST' ? 'create' : method === 'PUT' ? 'finish' : ''
    if (!step || dropped.includes(step)) return route.continue()
    const result = await route.fetch()
    if (!result.ok()) return route.fulfill({response: result})
    dropped.push(step)
    return route.abort('connectionreset')
  })
  for (const step of ['create', 'photo', 'finish']) {
    await button(step === 'create' ? 'Завершить и отправить' : 'Повторить отправку').click()
    await form.getByText(/Нет ответа от сервера/).waitFor()
    assert.equal(dropped.at(-1), step)
    await page.reload()
    await button('Открыть черновик').click()
  }
  await button('Повторить отправку').click()
  await work.getByText(/Обследование №\d+ отправлено/).waitFor()
  const {inspections} = await api('inspections?field_id=1&kind=growth')
  const rows = inspections.filter(row => row.task_id === task.id)
  assert.equal(rows.length, 1)
  const [record] = rows
  assert.equal(record.comment, comment)
  assert.equal(record.status, 'completed')
  assert.equal(record.author_id, user.account_id)
  assert.equal(record.photos.length, 1)
  assert.equal(record.photos[0].description, 'Тестовый кадр')
  const photo = await page.request.get(origin + record.photos[0].url)
  assert.equal(photo.headers()['content-type'], 'image/jpeg')
  assert.equal(await button('Открыть черновик').count(), 0)
  await work.getByLabel('Результат задания ' + task.title).fill('Осмотр окончен')
  await button('Завершить').click()
  await work.getByText(/Результат сохранён|Задание выполнено|По этому фильтру заданий нет/).first().waitFor()
  const {tasks} = await api('operations/tasks?mine=true')
  assert.equal(tasks.find(t => t.id === task.id)?.status, 'done')
  const item = work.locator('article.inspect-subpanel').filter({hasText: comment}).first()
  await item.locator('summary').click()
  await item.getByAltText('Тестовый кадр').scrollIntoViewIfNeeded()
  await item.getByAltText('Тестовый кадр').evaluate(img => img.decode())
  const report = await page.request.get(origin + await item.getByRole('link', {name:'Отчёт'}).getAttribute('href'))
  assert.ok(report.ok() && (await report.text()).includes(comment))

  // No explicit save. The latest committed edit survives a reload. A second
  // stale tab cannot silently overwrite it or undo the subsequent deletion.
  await button('Новое обследование').click()
  await form.getByLabel('Комментарий').fill('Версия 1')
  await form.getByText('Черновик сохранён на устройстве').waitFor()
  await page.reload()
  await button('Открыть черновик').click()
  assert.equal(await form.getByLabel('Комментарий').inputValue(), 'Версия 1')
  const stale = await context.newPage()
  stale.on('pageerror', e => errors.push(e.message))
  await stale.goto(origin)
  await stale.getByRole('button', {name: 'Открыть черновик'}).click()
  const staleForm = stale.locator('.inspect-root form')
  await staleForm.waitFor()
  await form.getByLabel('Комментарий').fill('Версия 2')
  await button('Сохранить черновик').click()
  await button('Открыть черновик').waitFor()
  await staleForm.getByLabel('Комментарий').fill('Конфликт')
  await staleForm.getByRole('alert').filter({hasText: 'В другой вкладке'}).waitFor()
  await stale.close()
  await button('Открыть черновик').click()
  assert.equal(await form.getByLabel('Комментарий').inputValue(), 'Версия 2')
  await button('Сохранить черновик').click()
  page.once('dialog', dialog => dialog.accept())
  await button('Удалить локальный черновик').click()
  await button('Открыть черновик').waitFor({state:'detached'})
  assert.deepEqual(errors, [])
  console.log('PASS agronomist task, 5 widths, offline IndexedDB + file, accounts, 3 lost replies, one record and JPEG, report, autosave, conflict and deletion')
} catch (error) {
  console.error(errors, await work.innerText({timeout: 1000}).catch(() => 'No workspace'))
  await page.screenshot({path: 'browser-failure-inspections.png', fullPage: true})
  throw error
} finally {
  await browser.close()
}
