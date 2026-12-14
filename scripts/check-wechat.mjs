#!/usr/bin/env node
import { readFile, readdir, stat } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { parseArgs } from 'node:util'
import { checkWechatEnvironment } from './wechat-environments.mjs'
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..')
const { values } = parseArgs({ options: { project: { type: 'string' }, env: { type: 'string' }, release: { type: 'boolean' } } })
const folder=values.project ? path.resolve(values.project) : path.join(root,'apps/miniprogram')
const require=createRequire(import.meta.url)
const config=require(path.join(folder,'config.js'))
const project=JSON.parse(await readFile(path.join(folder,'project.config.json'),'utf8'))
const app=JSON.parse(await readFile(path.join(folder,'app.json'),'utf8'))
const target=values.env ?? (values.release ? 'production' : undefined)
if(target){
  let privateConfig
  try{privateConfig=JSON.parse(await readFile(path.join(folder,'project.private.config.json'),'utf8'))}catch(error){if(error.code!=='ENOENT')throw error}
  checkWechatEnvironment(target, { apiBaseUrl:config.apiBaseUrl, project, privateConfig, release:values.release })
}
let files=0,bytes=0
async function walk(dir){
  for(const name of await readdir(dir)){
    if(name==='project.private.config.json')continue
    const file=path.join(dir,name),info=await stat(file)
    if(info.isDirectory()){await walk(file);continue}
    files++;bytes+=info.size
    if(name.endsWith('.json'))JSON.parse(await readFile(file,'utf8'))
    if(name.endsWith('.js')){
      const result=spawnSync(process.execPath,['--check',file],{encoding:'utf8'})
      if(result.status)throw new Error(result.stderr)
    }
    if(name.endsWith('.wxml')){
      const source=await readFile(file,'utf8')
      if(/<web-view\b/.test(source))throw new Error('小程序需使用原生页面，禁止网页套壳')
      for(const binding of source.matchAll(/wx:(?:if|elif|for)="([^"]*)"/g)){
        if(!binding[1].startsWith('{{') || !binding[1].endsWith('}}'))throw new Error('WXML 动态条件或循环必须使用 {{ }}：'+path.relative(folder,file))
      }
    }
  }
}
await walk(folder)
for(const page of app.pages)for(const extension of ['js','json','wxml'])await stat(path.join(folder,page+'.'+extension))
console.log(`小程序静态检查通过：${app.pages.length} 个原生页面，${files} 个文件，${Math.ceil(bytes/1024)} KB。`)
