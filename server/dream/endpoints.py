
from __future__ import annotations

from dataclasses import dataclass
from typing import Final

REGION_HOSTS: Final[dict[str, str]] = {
    "yuketang": "https://www.yuketang.cn",
    "pro": "https://pro.yuketang.cn",
    "changjiang": "https://changjiang.yuketang.cn",
    "huanghe": "https://huanghe.yuketang.cn",
}

REGION_WS: Final[dict[str, str]] = {
    "yuketang": "wss://www.yuketang.cn/wsapp/",
    "pro": "wss://pro.yuketang.cn/wsapp/",
    "changjiang": "wss://changjiang.yuketang.cn/wsapp/",
    "huanghe": "wss://huanghe.yuketang.cn/wsapp/",
}

DEFAULT_REGION: Final[str] = "yuketang"

def host_for(region: str) -> str:
    return REGION_HOSTS.get((region or "").lower(), REGION_HOSTS[DEFAULT_REGION])

def ws_for(region: str) -> str:
    return REGION_WS.get((region or "").lower(), REGION_WS[DEFAULT_REGION])

@dataclass(frozen=True, slots=True)
class Endpoint:

    method: str
    path: str
    source: str
    note: str = ""

LOGIN_APP_QR: Final = Endpoint(
    "GET", "/api/v3/user/login/app-web-pre-info", "APK",
    "★雨课堂 App 扫码登录票据。响应 data.qrContent 指向 www.yuketang.cn 的 "
    "app-web-qr 链接，**App 能识别**。"
    "对照：/api/v3/user/login/pre-info 返回的是微信二维码（weixin.qq.com），"
    "那是网页版微信登录，用雨课堂 App 扫会被拒绝——这是实际踩过的坑。",
)

LOGIN_PRE_INFO: Final = Endpoint(
    "GET", "/api/v3/user/login/pre-info", "APK",
    "生成扫码登录票据。响应 data: {token, qrContent, qrImage}(qrImage 恒空，自行渲染 qrContent)；"
    "网页端变体为 /api/v3/user/login/app-web-pre-info（调研）。token 为 HS256 JWT，有效期约 300s",
)

LOGIN_POLL: Final = Endpoint(
    "POST", "/api/v3/user/login", "APK",
    "扫码授权长轮询：body {token}，客户端超时 38s，服务端挂起约 30s，未授权超时原样重发，"
    "整体窗口约 280s。成功返回 data:{user_id,name,avatar,school} 并 Set-Cookie: sessionid",
)

SMS_SEND: Final = Endpoint(
    "POST", "/api/v3/user/code/send", "APK",
    "发送短信验证码。body {phoneNumber, email:'', ticket, rand}（ticket/rand 为腾讯防水墙凭据）",
)

SMS_SEND_PC: Final = Endpoint(
    "POST", "/pc/login/send_sms_login_code/", "APK",
    "短信验证码 PC 端回退通道。body {mobile, login:true, hcaptcha_token:'', randstr, ticket}，"
    "Referer 为 /web",
)

SMS_VERIFY: Final = Endpoint(
    "POST", "/api/v3/user/code/verify", "APK",
    "短信验证码前置校验。body {phoneNumber, email:'', code}；网络失败时跳过校验直接登录",
)

LOGIN_APP: Final = Endpoint(
    "POST", "/api/v3/user/login/app", "APK",
    "密码/短信登录。body {type:1|3, phoneNumber, password, email:'', code, "
    "pushDeviceId, ticket, rand}；type=1 密码、type=3 短信。成功同样 Set-Cookie: sessionid",
)

USER_INFO: Final = Endpoint(
    "GET", "/v/course_meta/user_info", "APK",
    "登录后资料补全（pe()）。Cookie 鉴权；响应 data.user_profile|user: "
    "{user_id, name|nickname, avatar|avatar_96, school}，data.school_name 兜底；"
    "响应头可能追加 Cookie 并入会话",
)

ON_LESSON: Final = Endpoint(
    "GET", "/api/v3/classroom/on-lesson", "APK",
    "正在上课的课堂列表。响应 data.onLessonClassrooms[]: {lessonId, name|courseName, "
    "classroomName, joined, checkedIn, ...}；Cookie 鉴权，Referer /lesson/fullscreen/v3/",
)

LESSON_CHECKIN: Final = Endpoint(
    "POST", "/api/v3/lesson/checkin", "APK",
    "★进班+签到一体（官方考勤打卡）。body {source:21, lessonId, joinIfNotIn:true}；"
    "响应头 set-auth = bearer_token，响应 data.lessonToken = lesson_token。"
    "code=0 成功；50070 需现场动态码（必须扫码）；401/50000 会话过期",
)

LESSON_INFO_V2: Final = Endpoint(
    "GET", "/v/lesson/lesson_info_v2", "APK",
    "课堂课件清单。?lesson_id=；响应 data.presentationList[]: {id|presentationID, Title, slides[]}",
)

PRESENTATION_FETCH: Final = Endpoint(
    "GET", "/api/v3/lesson/presentation/fetch", "APK",
    "拉取单份课件（含打包下发的 slides[].problem 题目对象）。?presentation_id=；"
    "Authorization: Bearer <bearer_token> + Cookie；图片相对路径拼 qn-scd1.yuketang.cn",
)

WS_GATEWAY: Final = Endpoint(
    "WS", "/wsapp/", "APK",
    "课堂双向实时通道。连接头 Origin/Referer/Cookie；首帧 "
    "{op:'hello', userid, avatar, role:'student', auth:<lesson_token>, lessonid, ver:1}；"
    "心跳 20s {op:'heartbeat', lessonid}；离开 {op:'leavelesson', lessonid}；"
    "下行：timeline / presentation 切换 / problem 推题 / limit 延长 / isClosed 收卷 / danmu / 抢答",
)

WEB_JOIN_LESSON: Final = Endpoint(
    "GET", "/v2/web/join_lesson", "博客",
    "投屏二维码背后的临时进班链接（旁听通道）：?lesson_id&sign=<短期时间戳签名>&ts；sign 算法未公开",
)

PROBLEM_ANSWER: Final = Endpoint(
    "POST", "/api/v3/lesson/problem/answer", "APK",
    "★正常提交。body {problemId, dt:<秒>, problemType:<1-5>, result:<答案>}；"
    "Authorization: Bearer <bearer_token> + Cookie；9s 超时。"
    "幂等：already_submitted / code=50028 视为成功（覆盖式提交）",
)

PROBLEM_RETRY: Final = Endpoint(
    "POST", "/api/v3/lesson/problem/retry", "APK",
    "★超时补交通道（倒计时归零或老师收卷前）。body {problems:[{problemId, dt, problemType, "
    "result, retry_times:null}]}；触发条件：isClosed 或 now-dt>=limit",
)

QINIU_TOKEN: Final = Endpoint(
    "POST", "/pc/generate_qiniu_token", "APK",
    "申请七牛上传凭证。body {bucket_name:'cms-attachment', expired_time:3600}；"
    "响应 data.token；失败回退 www.yuketang.cn 同路径",
)

QINIU_UPLOAD: Final = Endpoint(
    "POST", "https://upload.qiniup.com/", "APK",
    "七牛直传。multipart: file + {token, key:<ms>_<rand6>.jpg, fname:key}；单题最多 9 张",
)

QINIU_CDN: Final = "https://qn-scd1.yuketang.cn/"

RELAY_AUTH_QR: Final = Endpoint(
    "GET", "/api/ykt/auth/qrcode", "中继",
    "?server=<region>；返回 {token, qr_url, qr_image}",
)

RELAY_LESSON_PRESENTATION: Final = Endpoint(
    "POST", "/api/ykt/lesson/presentation", "中继",
    "body {user_id, presentation_id, lesson_id, server, bearer_token, cookie}",
)

RELAY_LESSON_ANSWER: Final = Endpoint(
    "POST", "/api/ykt/lesson/answer", "中继",
    "body {user_id, problem_id, lesson_id, problem_type, result, problem_dt, retry, server, "
    "bearer_token, cookie}",
)
