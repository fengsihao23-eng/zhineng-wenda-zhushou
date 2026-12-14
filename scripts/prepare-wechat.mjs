#!/usr/bin/env node
import { cp, lstat, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { execFileSync } from 'node:child_process'
import { parseArgs } from 'node:util'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { TEST_APP_ID, PENDING_APP_ID, checkWechatEnvironment, isWechatAppId, publicApiConfig, wechatEnvironment } from './wechat-environments.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const source = path.join(root, 'apps/miniprogram')
const { values } = parseArgs({ options: { env: { type: 'string' }, appid: { type: 'string' } } })
const target = values.env
const environment = wechatEnvironment(target)
if (values.appid !== undefined && (target !== 'production' || !isWechatAppId(values.appid))) {
  throw new Error('--appid 仅用于生产工程，必须填写 wx 开头的18位小程序 AppID')
}

const project = JSON.parse(await readFile(path.join(source, 'project.config.json'), 'utf8'))
project.appid = target === 'test' ? TEST_APP_ID : values.appid ?? PENDING_APP_ID
project.projectname = `学科智能问答（${environment.label}）`
project.setting = { ...project.setting, urlCheck: environment.urlCheck }
const release = target === 'production' && values.appid !== undefined
checkWechatEnvironment(target, { apiBaseUrl: environment.apiBaseUrl, project, release })

const buildRoot = path.join(root, '.local/wechat-builds')
await mkdir(buildRoot, { recursive: true, mode: 0o700 })
const output = await mkdtemp(path.join(buildRoot, `${target}-`))
try {
  // Copy application files; rebuild the two environment settings and exclude private IDE settings.
  for (const name of ['app.js', 'app.json', 'app.wxss', 'sitemap.json', 'pages', 'utils', 'assets', 'components']) {
    const from = path.join(source, name)
    if (['assets', 'components'].includes(name)) {
      try { await lstat(from) } catch (error) { if (error.code === 'ENOENT') continue; throw error }
    }
    await cp(from, path.join(output, name), {
      recursive: true,
      filter: async file => {
        if (path.basename(file).startsWith('.')) return false
        if ((await lstat(file)).isSymbolicLink()) throw new Error('小程序包内不能包含符号链接：' + path.relative(source, file))
        return true
      },
    })
  }
  await writeFile(path.join(output, 'config.js'), publicApiConfig(environment.apiBaseUrl))
  await writeFile(path.join(output, 'project.config.json'), JSON.stringify(project, null, 2) + '\n')
  execFileSync(process.execPath, [path.join(root, 'scripts/check-wechat.mjs'), '--project', output,
    '--env', target, ...(release ? ['--release'] : [])], { stdio: 'inherit' })
} catch (error) {
  await rm(output, { recursive: true, force: true })
  throw error
}

console.log(`${environment.label}工程：${output}`)
if (project.appid === PENDING_APP_ID) console.log('已固定广州接口；待提供正式 AppID 后重新生成可上传的工程。')
