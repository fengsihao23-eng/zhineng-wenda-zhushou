import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { cp, mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { test } from 'node:test'

const root = fileURLToPath(new URL('../..', import.meta.url))
const personalAppId = 'wx04d59f99c0121046'
const exampleAppId = 'wx1111111111111111' // Local fixture only; never uploaded.
const require = createRequire(import.meta.url)

test('test and production builds are separate, and release rejects mixed settings', async t => {
  const tmp = await mkdtemp(path.join(os.tmpdir(), 'qa-wechat-builds-'))
  t.after(() => rm(tmp, { recursive: true, force: true }))
  const source = path.join(tmp, 'apps/miniprogram')
  await mkdir(path.dirname(source), { recursive: true })
  await cp(path.join(root, 'apps/miniprogram'), source, { recursive: true })
  await mkdir(path.join(tmp, 'scripts'))
  for (const name of ['prepare-wechat', 'check-wechat', 'configure-wechat', 'wechat-environments']) {
    await cp(path.join(root, `scripts/${name}.mjs`), path.join(tmp, `scripts/${name}.mjs`))
  }
  await writeFile(path.join(source, 'project.private.config.json'), JSON.stringify({ setting: { urlCheck: false } }))
  const sourceProject = await readFile(path.join(source, 'project.config.json'), 'utf8')
  const sourceApi = await readFile(path.join(source, 'config.js'), 'utf8')
  const run = (script, ...args) => spawnSync(process.execPath, [path.join(tmp, `scripts/${script}.mjs`), ...args], { cwd: tmp, encoding: 'utf8' })
  const ok = r => assert.equal(r.status, 0, r.stderr || r.stdout)
  const fails = (r, pattern) => { assert.notEqual(r.status, 0); assert.match(r.stderr, pattern) }
  const buildRoot = path.join(tmp, '.local/wechat-builds')
  const build = async (name, ...args) => {
    const before = new Set(await readdir(buildRoot).catch(error => { if (error.code === 'ENOENT') return []; throw error }))
    ok(run('prepare-wechat', '--env', name, ...args))
    const added = (await readdir(buildRoot)).filter(dir => !before.has(dir))
    assert.equal(added.length, 1)
    return path.join(buildRoot, added[0])
  }
  const project = async dir => JSON.parse(await readFile(path.join(dir, 'project.config.json'), 'utf8'))
  const api = dir => require(path.join(dir, 'config.js')).apiBaseUrl

  const testBuild = await build('test')
  assert.equal((await project(testBuild)).appid, personalAppId)
  assert.equal(api(testBuild), 'http://47.107.52.85:8088/api/v1')
  assert.equal((await project(testBuild)).setting.urlCheck, false)
  fails(run('check-wechat', '--project', testBuild, '--release'), /必须使用 https:\/\/xueqingai\.com/)

  const draft = await build('production')
  assert.equal((await project(draft)).appid, 'touristappid')
  assert.equal(api(draft), 'https://xueqingai.com/api/v1')
  assert.equal((await project(draft)).setting.urlCheck, true)
  assert.ok(!(await readdir(draft)).includes('project.private.config.json'))
  fails(run('check-wechat', '--project', draft, '--release'), /尚未配置独立的正式小程序 AppID/)
  fails(run('prepare-wechat', '--env', 'production', '--appid', personalAppId), /不能使用个人测试 AppID/)

  const release = await build('production', '--appid', exampleAppId)
  ok(run('check-wechat', '--project', release, '--release'))
  await writeFile(path.join(release, 'project.private.config.json'), JSON.stringify({ setting: { urlCheck: false } }))
  fails(run('check-wechat', '--project', release, '--release'), /必须开启合法域名校验/)

  fails(run('configure-wechat', '--api', 'https://xueqingai.com/api/v1', '--local'), /仅用于独立生产工程/)
  assert.equal(await readFile(path.join(source, 'project.config.json'), 'utf8'), sourceProject)
  assert.equal(await readFile(path.join(source, 'config.js'), 'utf8'), sourceApi)
})
