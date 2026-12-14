#!/usr/bin/env node
import { readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'
import { TEST_APP_ID, publicApiConfig, wechatEnvironment } from './wechat-environments.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const project = path.join(root, 'apps/miniprogram')
const { values: { api, appid, local } } = parseArgs({ options: { api: { type: 'string' }, appid: { type: 'string' }, local: { type: 'boolean' } } })
if (!api && !appid) throw new Error('用法：npm run mini:configure -- --api http://127.0.0.1:8048/api/v1 --local')
const projectFile = path.join(project, 'project.config.json')
const projectConfig = JSON.parse(await readFile(projectFile, 'utf8'))
if ((appid ?? projectConfig.appid) !== TEST_APP_ID) {
  throw new Error('源码工作目录保留个人测试 AppID；请用 mini:prepare 生成独立的广州生产工程')
}

let url
if (api) {
  url = new URL(api)
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash || url.pathname.replace(/\/$/,'') !== '/api/v1') throw new Error('接口地址需为 https://域名/api/v1，不含用户名、密码或查询参数')
  const productionHost = new URL(wechatEnvironment('production').apiBaseUrl).hostname
  const host = url.hostname.replace(/\.$/, '')
  if (host === productionHost || host.endsWith('.' + productionHost)) {
    throw new Error('广州生产域名仅用于独立生产工程；请用 mini:prepare -- --env production')
  }
  if (!local && (url.protocol !== 'https:' || /^(localhost|127\.|0\.0\.0\.0)/.test(url.hostname))) throw new Error('HTTP 或本地接口需加 --local')
}
const privateFile = path.join(project, 'project.private.config.json')
let privateConfig
try { privateConfig = JSON.parse(await readFile(privateFile, 'utf8')) } catch (error) { if (error.code !== 'ENOENT') throw error }

if (url) await writeFile(path.join(project, 'config.js'), publicApiConfig(url.href.replace(/\/$/, '')))
if (appid) {
  projectConfig.appid = appid
  await writeFile(projectFile, JSON.stringify(projectConfig, null, 2) + '\n')
}
if (local || privateConfig) {
  const config = { ...privateConfig, setting: { ...privateConfig?.setting, urlCheck: !local } }
  await writeFile(privateFile, JSON.stringify(config, null, 2) + '\n')
}
console.log('微信小程序配置已更新：'+project)
