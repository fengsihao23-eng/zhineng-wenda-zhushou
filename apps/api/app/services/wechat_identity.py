"""Exchange one-time WeChat codes without exposing provider credentials."""
import asyncio
import re
from time import monotonic

import httpx

from app.core.config import settings
from app.core.errors import ApiError

PRIVACY_VERSION = "1"
MOBILE = re.compile(r"1[3-9]\d{9}", re.ASCII)
_access = ("", "", 0.0)
_access_lock = asyncio.Lock()


def app_id():
    value = settings.WECHAT_MINIPROGRAM_APP_ID
    if not settings.WECHAT_MINIPROGRAM_APP_SECRET or not re.fullmatch(r"wx[0-9a-fA-F]{16}", value):
        raise ApiError(503, "WECHAT_NOT_CONFIGURED", "当前环境尚未开通微信手机号授权，请联系学校管理员。")
    return value


async def provider(method, path, **kwargs):
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.request(method, "https://api.weixin.qq.com" + path, **kwargs)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Invalid WeChat response")
            return result
    except (httpx.HTTPError, ValueError):
        # URLs and upstream error bodies can contain codes, secrets or tokens.
        raise ApiError(502, "WECHAT_UNAVAILABLE", "暂时无法连接微信授权服务，请稍后重试。") from None


async def exchange_login(code):
    result = await provider("GET", "/sns/jscode2session", params={"appid": app_id(),
        "secret": settings.WECHAT_MINIPROGRAM_APP_SECRET, "js_code": code, "grant_type": "authorization_code"})
    openid = result.get("openid")
    if result.get("errcode") or not isinstance(openid, str) or not 1 <= len(openid) <= 128:
        raise ApiError(400, "WECHAT_LOGIN_FAILED", "微信身份授权未完成，请重新授权。")
    return openid


async def access_token(expired=None):
    global _access
    current_app = app_id()
    async with _access_lock:
        owner, token, expires = _access
        if owner == current_app and token and token != expired and expires > monotonic():
            return token
        result = await provider("POST", "/cgi-bin/stable_token", json={"grant_type": "client_credential", "appid": current_app,
            "secret": settings.WECHAT_MINIPROGRAM_APP_SECRET, "force_refresh": False})
        token, ttl = result.get("access_token"), result.get("expires_in")
        if result.get("errcode") or not isinstance(token, str) or not token or not isinstance(ttl, int) or ttl <= 0:
            raise ApiError(502, "WECHAT_UNAVAILABLE", "微信手机号授权暂不可用，请联系学校管理员。")
        _access = current_app, token, monotonic() + max(ttl - 90, 0)
        return token


async def exchange_phone(code):
    token = await access_token()
    path = "/wxa/business/getuserphonenumber"
    result = await provider("POST", path, params={"access_token": token}, json={"code": code})
    if result.get("errcode") in (40014, 42001):
        result = await provider("POST", path, params={"access_token": await access_token(expired=token)}, json={"code": code})
    phone = result.get("phone_info")
    if result.get("errcode") or not isinstance(phone, dict):
        raise ApiError(400, "WECHAT_PHONE_FAILED", "未能验证手机号，请重新授权。")
    number = phone.get("purePhoneNumber")
    if str(phone.get("countryCode")) != "86" or not isinstance(number, str) or not MOBILE.fullmatch(number):
        raise ApiError(422, "WECHAT_PHONE_INVALID", "请选择有效的中国大陆手机号。")
    watermark = phone.get("watermark")
    if not isinstance(watermark, dict) or watermark.get("appid") != app_id():
        raise ApiError(400, "WECHAT_PHONE_FAILED", "未能验证手机号，请重新授权。")
    return number
