/** Test the isolated demo_farm.py --serve fixture, including its 500-field mode. */
import assert from 'node:assert/strict'
import {launch, offlineTiles, settle} from './browser-helpers.mjs'
const base = 'http://127.0.0.1:' + Number(process.env.AGRO_FARM_PORT || 8095)
const password = process.env.AGRO_FARM_PASSWORD
const expected = Number(process.env.AGRO_COUNT || 20)
if (!password) throw Error('Run with a temporary demo_lead password in AGRO_FARM_PASSWORD')
const browser = await launch()
const page = await browser.newPage({viewport:{width:1366,height:768},reducedMotion:'reduce'})
page.setDefaultTimeout(30000)
await offlineTiles(page.context())
const errors=[]
page.on('pageerror',e=>errors.push(e.message))
page.on('response',r=>{if(r.url().startsWith(base+'/api/') && !r.ok()) errors.push(r.url()+' '+r.status())})
try {
  await page.goto(base)
  await page.locator('#agro-username').fill('demo_lead')
  await page.locator('#agro-admin-password').fill(password)
  const start = Date.now()
  await page.locator('.agro-login-card button[type=submit]').click()
  const farm = page.locator('.farm5')
  const count = farm.locator('article strong').first()
  await count.waitFor()
  assert.equal(await count.textContent(),String(expected))
  console.log('Manager screen ready (ms)',Date.now()-start)
  assert.equal(await farm.locator('.farm5-field').count(),20)
  assert.equal(await farm.locator('article strong').nth(1).textContent(),'6')
  const filters = farm.locator('select')
  const toggle = farm.locator('.farm5-toggle')
  if(await toggle.getAttribute('aria-expanded')==='true') await toggle.click()
  assert.equal(await filters.nth(0).locator('option').count(),expected+1)
  if(expected>20){
    await farm.getByRole('button',{name:'Далее',exact:true}).click()
    await farm.getByText('2 из 25',{exact:true}).waitFor()
    await farm.getByRole('button',{name:'Назад',exact:true}).click()
  }
  for(const [width,height] of [[1920,1080],[1366,768],[390,844],[320,640]]){
    await page.setViewportSize({width,height})
    await settle(page)
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1),'width '+width)
    if(process.env.AGRO_SCREEN_DIR) await page.screenshot({path:process.env.AGRO_SCREEN_DIR+'/farm-'+width+'.png'})
  }
  await toggle.click()
  await filters.nth(0).selectOption('3')
  await farm.locator('article strong').first().getByText('1',{exact:true}).waitFor()
  await farm.locator('.farm5-field').first().click()
  await page.locator('.fp').waitFor()
  await page.locator('.fp').getByText('ДЕМО · Участок 003',{exact:false}).first().waitFor({state:'attached'})
  assert.equal(await page.getByRole('button',{name:'Пользователи',exact:true}).count(),0)
  const file=await page.request.get(base+'/api/reports/v5/research')
  assert.equal(file.status(),200)
  assert.match((await file.body()).toString('utf8'),/ДЕМО · Осмотр по диагонали/)
  assert.deepEqual(errors,[])
  console.log('PASS manager, fields, paging, mobile, selection, report',expected)
} finally { await browser.close() }
