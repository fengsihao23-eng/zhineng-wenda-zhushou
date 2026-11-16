'use strict';
const api = require('./api');
const PRIVACY_VERSION = '1';
const BINDING_VIEWS = ['privacy','wechat','bindRole','bindPhone','bindSchool','bindActivate','bindSuccess','accounts'];
const FORM = {account:'',password:'',newPassword:'',repeatPassword:'',identities:[]};

function wxCall(method) {
  return new Promise((resolve,reject) => wx[method]({success:resolve,fail:reject}));
}

module.exports = {
  BINDING_VIEWS,
  methods: {
    startPrivacy() { this.authView('privacy'); },
    openPrivacyContract() {
      wxCall('openPrivacyContract').catch(() => this.toast('暂时无法打开微信隐私保护指引。'));
    },
    agreePrivacy() {
      return this.wechatAction(async () => {
        if (typeof wx.requirePrivacyAuthorize !== 'function') throw new Error('请升级微信后重新授权。');
        try { await wxCall('requirePrivacyAuthorize'); }
        catch (_) { throw new Error('尚未同意隐私保护指引，可以重新选择。'); }
        this.authView('wechat');
      });
    },
    async wechatSession() {
      let login;
      try { login = await wxCall('login'); }
      catch (_) { throw new Error('微信身份授权未完成，请重试。'); }
      if (!login.code) throw new Error('微信身份授权未完成，请重试。');
      return api.wechat('/session',{code:login.code,privacy_version:PRIVACY_VERSION});
    },
    useWechatSession(result) {
      this._wechatSession=result.session;
      this.setData({boundAccounts:result.accounts,verifiedPhones:result.phones});
      this.startBinding(result.accounts.length ? 'accounts':'bindRole');
    },
    authorizeWechat() {
      return this.wechatAction(async () => this.useWechatSession(await this.wechatSession()));
    },
    openAccounts() {
      return this.wechatAction(async () => {
        const current=api.auth();
        if (!current || current.user.login_method!=='wechat') return;
        const result=await this.wechatSession();
        await this.releaseSchoolAccount();
        this.resetSchoolView();
        this.setData({lastUsedId:current.user.id});
        this.useWechatSession(result);
      });
    },
    startBinding(view='bindRole') {
      this._phoneToken=null; this._activationToken=null;
      this.setData({...FORM,bindRole:'',phoneMask:'',boundAccount:null});
      this.authView(view);
    },
    addAccount() { this.startBinding(); },
    chooseRole(event) {
      const {role,id}=event.currentTarget.dataset;
      if (!['student','teacher'].includes(role)) return;
      const account=this.data.boundAccounts.find(row=>row.id===id);
      this._phoneToken=null;
      this.setData({...FORM,bindRole:role,account:account && role==='student' ? account.account:'',phoneMask:''});
      this.authView('bindPhone');
    },
    getPhone(event) {
      if (this.data.busy) return;
      const detail=event.detail || {};
      if (!detail.code) {
        let notice=/deny|cancel|拒绝/i.test(detail.errMsg || '') ? '未授权手机号，可以重新授权。' : '当前小程序无法获取微信手机号，请联系学校管理员。';
        if (this._phoneToken) notice+='原已验证号码仍可使用。';
        this.setData({notice});
        return;
      }
      return this.verifyPhone({code:detail.code});
    },
    reusePhone(event) { return this.verifyPhone({reuse_user_id:event.currentTarget.dataset.id}); },
    verifyPhone(proof) {
      return this.wechatAction(async () => {
        const result=await api.wechat('/phone',{session:this._wechatSession,...proof});
        this._phoneToken=result.phone_token;
        this.setData({phoneMask:result.phone_mask,password:'',identities:[]});
        this.authView('bindSchool');
      });
    },
    bindSchoolAccount(event) {
      const selected=event && event.currentTarget.dataset.identity;
      const {account,password,bindRole}=this.data;
      if (!account.trim() || !password) { this.toast('请输入学校发放的账号和密码'); return; }
      return this.wechatAction(async () => {
        const result=await api.wechat('/bind',{session:this._wechatSession,phone_token:this._phoneToken,role:bindRole,
          username:account.trim(),password,identity_id:selected});
        this.setData({password:'',identities:[]});
        if (result.activation_token) {
          this._activationToken=result.activation_token;
          this.authView('bindActivate');
        } else this.bindingSucceeded(result.account);
      });
    },
    activateBinding() {
      const {newPassword,repeatPassword,account}=this.data;
      if (newPassword!==repeatPassword) { this.toast('两次新密码不一致'); return; }
      if (newPassword.length<8 || newPassword===account.trim()) { this.toast('新密码至少8位，且不同于账号'); return; }
      return this.wechatAction(async () => {
        const result=await api.wechat('/activate',{session:this._wechatSession,activation_token:this._activationToken,new_password:newPassword});
        this.bindingSucceeded(result.account);
      });
    },
    bindingSucceeded(account) {
      const boundAccounts=[account,...this.data.boundAccounts.filter(row=>row.id!==account.id)];
      const verifiedPhones=this.data.verifiedPhones.filter(row=>row.user_id!==account.id);
      if (!verifiedPhones.some(row=>row.mask===account.phone_mask)) verifiedPhones.unshift({user_id:account.id,mask:account.phone_mask});
      this._activationToken=null; this._phoneToken=null;
      this.setData({...FORM,boundAccount:account,boundAccounts,verifiedPhones});
      this.authView('bindSuccess');
    },
    boundAccountList() { this.startBinding('accounts'); },
    enterWechat(event) {
      const selected=event.currentTarget.dataset.id;
      return this.wechatAction(async () => {
        const user=await api.wechatEnter({session:this._wechatSession,user_id:selected});
        this.resetSchoolView();
        this.setData({lastUsedId:user.id,loginPhone:user.phone_mask});
        try { await this.startSchoolView(); this.clearWechatState(); }
        catch (error) { this.handleError(error); }
      }, selected);
    },
    clearWechatState() {
      this._wechatSession=null; this._phoneToken=null; this._activationToken=null;
      this.setData({...FORM,bindRole:'',boundAccount:null,boundAccounts:[],verifiedPhones:[],phoneMask:''});
    },
    backBinding() {
      const {view,boundAccounts}=this.data;
      if (view==='bindActivate') {
        this._activationToken=null;
        this.setData({newPassword:'',repeatPassword:''});
        this.authView('bindSchool');
      } else if (view==='bindSchool') {
        this._phoneToken=null;
        this.setData({phoneMask:'',password:'',identities:[]});
        this.authView('bindPhone');
      } else if (view==='bindPhone') this.startBinding();
      else if (view==='bindRole' && boundAccounts.length) this.boundAccountList();
      else if (BINDING_VIEWS.includes(view) || view==='passwordLogin') {
        this.clearWechatState(); this.authView('login');
      } else return false;
      return true;
    },
    authView(view) {
      this.setData({notice:'',offline:false});
      this.setView(view);
    },
    async wechatAction(action, selected) {
      if (this.data.busy) return;
      this.setData({busy:true,notice:'',offline:false});
      try { await action(); }
      catch (error) {
        if (error.code==='WECHAT_SESSION_EXPIRED') {
          this.clearWechatState(); this.authView('wechat');
        } else if (error.code==='WECHAT_PHONE_EXPIRED') {
          this._phoneToken=null; this.setData({phoneMask:'',password:'',identities:[]}); this.authView('bindPhone');
        } else if (this.data.view==='bindActivate' && ['WECHAT_ACTIVATION_EXPIRED','WECHAT_ACCOUNT_CHANGED'].includes(error.code)) {
          this._activationToken=null; this.setData({newPassword:'',repeatPassword:''}); this.authView('bindSchool');
        } else if (error.code==='WECHAT_IDENTITY_REQUIRED') {
          this.setData({identities:error.details.identities || []});
        } else if (error.code==='WECHAT_REVERIFY_REQUIRED' && selected) {
          this.setData({boundAccounts:this.data.boundAccounts.map(row=>row.id===selected ? {...row,status:'reverify'}:row)});
          this.authView('accounts');
        } else if (error.code==='WECHAT_SCHOOL_CREDENTIALS_INVALID') this.setData({password:'',identities:[]});
        this.setData({notice:error.message,offline:!error.status && /^NETWORK_/.test(error.code || '')});
      } finally { this.setData({busy:false,ready:true}); }
    },
  },
};
