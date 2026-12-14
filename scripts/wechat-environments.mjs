export const TEST_APP_ID = 'wx04d59f99c0121046'
export const PENDING_APP_ID = 'touristappid'

const environments = {
  test: { label: '深圳测试', apiBaseUrl: 'http://47.107.52.85:8088/api/v1', urlCheck: false },
  production: { label: '广州生产', apiBaseUrl: 'https://xueqingai.com/api/v1', urlCheck: true },
}

export function wechatEnvironment(name) {
  if (!Object.hasOwn(environments, name)) throw new Error('请指定 --env test 或 --env production')
  return environments[name]
}

export function isWechatAppId(appid) {
  return typeof appid === 'string' && /^wx[0-9a-f]{16}$/.test(appid)
}

export function publicApiConfig(apiBaseUrl) {
  return '// Public API origin; never place API keys or AppSecret here.\nmodule.exports = ' +
    JSON.stringify({ apiBaseUrl }, null, 2) + ';\n'
}

export function checkWechatEnvironment(name, { apiBaseUrl, project, privateConfig, release = false }) {
  const environment = wechatEnvironment(name)
  if (release && name !== 'production') throw new Error('只有广州生产工程可通过发布检查')
  if (apiBaseUrl !== environment.apiBaseUrl) throw new Error(`${environment.label}必须使用 ${environment.apiBaseUrl}`)
  if (privateConfig?.appid !== undefined && privateConfig.appid !== project.appid) {
    throw new Error('本机配置的 AppID 与工程不一致')
  }
  if (name === 'test') {
    if (project.appid !== TEST_APP_ID) throw new Error('深圳测试工程必须保留原个人 AppID')
  } else {
    if (project.appid === TEST_APP_ID) throw new Error('广州生产工程不能使用个人测试 AppID')
    if (!isWechatAppId(project.appid) && (release || project.appid !== PENDING_APP_ID)) {
      throw new Error('尚未配置独立的正式小程序 AppID')
    }
    const override = privateConfig?.setting?.urlCheck
    if (project.setting?.urlCheck !== true || (override !== undefined && override !== true)) {
      throw new Error('广州生产工程必须开启合法域名校验')
    }
  }
}
