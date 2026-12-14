/** Use only with a disposable local browser-test server (same fixture as browser-smoke). */
import assert from 'node:assert/strict'
import { launch, secret, settle, site } from './browser-helpers.mjs'

const base = process.env.AGRO_PASSPORT_PORT ? 'http://127.0.0.1:' + Number(process.env.AGRO_PASSPORT_PORT) : site
const browser = await launch()
const page = await browser.newPage({ viewport: {width:1366, height:768}, reducedMotion:'reduce' })
page.setDefaultTimeout(12000)
const fp = page.locator('.fp')
const click = name => fp.getByRole('button', {name, exact:true}).click()
const input = name => fp.locator('[name="' + name + '"]')
const errors = []
page.on('pageerror', e => errors.push(e.message))
page.on('response', r => { if (r.url().startsWith(base + '/api/') && !r.ok()) errors.push(r.url() + ' · ' + r.status()) })
page.on('dialog', dialog => dialog.accept())

async function fit(label) {
  await settle(page)
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  assert.ok(overflow <= 2, label + ' overflows by ' + overflow + 'px')
}

try {
  const login = await page.request.post(base + '/api/auth/login', {data:{username:'admin', password:secret}})
  assert.equal(login.status(), 200)
  const headers = {'X-Agro-CSRF':(await login.json()).csrf_token}
  const name = 'Тест паспорта ' + Date.now()
  const created = await page.request.post(base + '/api/fields', {headers, data:{
    name, crop:'Соя', coordinates:[[36.55,50.55],[36.56,50.55],[36.555,50.56]],
  }})
  assert.equal(created.status(), 201)
  const {field} = await created.json()

  await page.goto(base)
  await page.getByRole('button', {name:'Паспорт', exact:true}).click()
  await fp.getByLabel('Поле в паспорте').selectOption(String(field.id))
  await fp.getByRole('img', {name:'Граница участка «' + name + '»'}).waitFor()
  await click('Изменить')
  await input('farm').fill('Учебное хозяйство')
  await input('irrigated').selectOption('no')
  await click('Сохранить')
  await fp.getByText('Учебное хозяйство', {exact:true}).waitFor()
  await fit('Общие сведения')
  await click('Текущий сезон')
  await click('Новый сезон')
  await input('year').fill('2026')
  await input('sowing_date').fill('2026-05-01')
  await input('planned_yield').fill('2.5')
  await input('actual_yield').fill('0')
  await click('Сохранить сезон')
  await fp.getByText('0 т/га', {exact:true}).waitFor()
  await click('Изменить сезон')
  await input('actual_yield').fill('2.1')
  await click('Сохранить сезон')
  await fp.getByText('2,1 т/га', {exact:true}).waitFor()
  const seasonReport = await fp.getByRole('link', {name:'Отчёт за сезон', exact:true}).getAttribute('href')
  const report = await page.request.get(base + seasonReport)
  assert.equal(report.status(), 200)
  assert.ok((await report.text()).includes('Соя'))
  await click('Журнал работ')
  await click('Добавить работу')
  await input('kind').selectOption('sowing')
  await input('worked_on').fill('2026-05-01')
  await input('area_ha').fill('4')
  await input('result').fill('Посев на 4 га завершён')
  await click('Записать работу')
  await fp.getByText('Посев на 4 га завершён').waitFor()
  const works = await page.request.get(base + '/api/works?field_id=' + field.id)
  const row = (await works.json()).works[0]
  assert.equal(row.kind, 'sowing')
  assert.ok(row.season_id > 0)

  await page.setViewportSize({width:390,height:844})
  await click('Текущий сезон')
  await fit('Сезон на смартфоне')
  await click('Завершить сезон')
  await click('Новый сезон')
  await input('year').fill('2027')
  await input('crop').fill('Кукуруза')
  await fit('Новый сезон на смартфоне')
  await click('Сохранить сезон')
  await fp.getByText('2027 · Кукуруза', {exact:true}).waitFor()
  await click('Севооборот')
  await fp.getByText('2026 · Соя', {exact:true}).click()
  await fp.getByText('2,1 т/га', {exact:true}).waitFor()
  await fit('Севооборот')
  for (const section of ['Погодные риски','Обследования','Фотографии','Задания','Журнал работ','История изменений']) {
    await click(section)
    await fp.locator('.fp-panel .fp-note[role="status"]').waitFor({state:'hidden'})
    await fit(section)
  }
  await fp.getByText('Сезон завершён', {exact:true}).waitFor()
  await click('Общие сведения')
  await click('Добавить наблюдение')
  await input('text').fill('Подтверждена фаза всходов')
  await click('Сохранить наблюдение')
  await fp.getByText('Подтверждена фаза всходов', {exact:true}).waitFor()
  await click('В архив')
  await fp.getByRole('button', {name:'Вернуть из архива'}).waitFor()
  await click('Вернуть из архива')
  await fp.getByRole('button', {name:'В архив', exact:true}).waitFor()
  await fp.getByRole('img', {name:'Граница участка «' + name + '»'}).waitFor()
  await page.setViewportSize({width:1920,height:1080})
  await fit('Восстановленное поле')
  assert.equal(await fp.getByLabel('Поле в паспорте').inputValue(), String(field.id))
  assert.deepEqual(errors, [])
  console.log('PASS passport · profile, seasons, reports, works, observations, archive/restore · 1366, 390, 1920')
} catch (error) {
  await page.screenshot({path:'browser-failure-passport.png', fullPage:true})
  console.error(errors)
  throw error
} finally {
  await browser.close()
}

