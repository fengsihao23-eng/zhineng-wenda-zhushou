import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { nativeRuntime } from './native-runtime.mjs'

const event=(dataset={}, detail={})=>({currentTarget:{dataset},detail})
const reply=(value,status=200)=>new Response(status===204 ? null:JSON.stringify(value),{status})

test('native consent, first activation, shared phone, and role switch clear the prior account view', async()=>{
  const dir=await mkdtemp(path.join(tmpdir(),'qa-wechat-login-'))
  const student={id:'student-user',name:'合成学生',role:'student',account:'student-account',phone_mask:'138****0017',status:'ready'}
  const teacher={id:'teacher-user',name:'合成教师',role:'teacher',account:'138****0017',phone_mask:'138****0017',status:'ready'}
  const accounts=[]
  let consent=false
  const runtime=await nativeRuntime(dir,{
    apiBaseUrl:'https://qa.invalid/api/v1',
    platform:{requirePrivacyAuthorize:options=>consent ? options.success({}):options.fail({}),login:options=>options.success({code:'wx-code'})},
    fetch:async (url, request)=>{
      const endpoint=new URL(url).pathname
      const input=request.body ? JSON.parse(request.body):{}
      const identity=accounts.find(row=>request.headers.Authorization==='Bearer access-'+row.id)
      if(endpoint.endsWith('/wechat/session'))return reply({session:'wx-session',accounts,phones:accounts.length ? [{user_id:student.id,mask:student.phone_mask}]:[]})
      if(endpoint.endsWith('/wechat/phone'))return reply({phone_token:'verified-phone',phone_mask:student.phone_mask})
      if(endpoint.endsWith('/wechat/bind')){
        assert.equal(input.phone_token,'verified-phone')
        if(input.role==='student')return reply({activation_token:'activation'})
        accounts.push(teacher);return reply({account:teacher})
      }
      if(endpoint.endsWith('/wechat/activate')){accounts.push(student);return reply({account:student})}
      if(endpoint.endsWith('/wechat/enter'))return reply({access_token:'access-'+input.user_id,refresh_token:'refresh-'+input.user_id,
        user:{id:input.user_id,login_method:'wechat',phone_mask:student.phone_mask}})
      assert.ok(identity,endpoint)
      if(endpoint.endsWith('/mini/state'))return reply({identity:{name:identity.name,role:identity.role},exams:[],reports:[],tickets:[],audit:[],
        sessions:identity===student ? [{id:'prior-student-chat',title:'学生对话',messages:[{id:'m',role:'user',text:'仅学生可见'}]}]:[]})
      if(endpoint.endsWith('/mini/presence'))return reply({})
      if(endpoint.endsWith('/auth/logout'))return reply(null,204)
      throw Error(endpoint)
    }
  })
  const {page}=runtime
  try {
    assert.equal(page.data.testPasswordLogin,false)
    page.startPrivacy();await page.agreePrivacy()
    assert.equal(page.data.view,'privacy')
    assert.equal(runtime.requests.length,0)
    consent=true;await page.agreePrivacy();await page.authorizeWechat()
    assert.equal(page.data.view,'bindRole')
    page.chooseRole(event({role:'student'}))
    await page.getPhone(event({}, {errMsg:'getPhoneNumber:fail user deny'}))
    assert.equal(page.data.view,'bindPhone')
    await page.getPhone(event({}, {code:'phone-code'}))
    page.setData({account:'student-account',password:'old-password'})
    await page.bindSchoolAccount(event())
    assert.equal(page.data.view,'bindActivate')
    assert.equal(page.data.password,'')
    page.setData({newPassword:'new-password',repeatPassword:'different'})
    await page.activateBinding()
    assert.equal(page.data.view,'bindActivate')
    page.setData({repeatPassword:'new-password'});await page.activateBinding()
    assert.equal(page.data.view,'bindSuccess')
    page.addAccount();page.chooseRole(event({role:'teacher'}));await page.reusePhone(event({id:student.id}))
    page.setData({account:'13800000017',password:'teacher-password'});await page.bindSchoolAccount(event())
    page.boundAccountList()
    assert.equal(page.data.boundAccounts.length,2)
    await page.enterWechat(event({id:student.id}))
    assert.equal(page.data.view,'chat');assert.equal(page.data.activeSession,'prior-student-chat')
    page.setData({chatDraft:'未发送的学生问题'});await page.openAccounts()
    assert.equal(page.data.view,'accounts');assert.equal(page.data.identity,null);assert.equal(page.data.messages.length,0)
    assert.equal(page.data.chatDraft,'');assert.equal(runtime.api.auth(),null)
    await page.enterWechat(event({id:teacher.id}))
    assert.equal(page.data.view,'chat');assert.equal(page.data.identity.role,'teacher');assert.equal(page.data.activeSession,null)
    assert.equal(page.data.messages.length,0)
  } finally { runtime.close();await rm(dir,{recursive:true,force:true}) }
})
