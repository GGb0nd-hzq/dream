# Dream · 雨课堂助手

一个**完全运行在本机**的雨课堂个人助手：登录自己的账号、手动签到、
自动轮询是否正在上课并自动签到、随堂题 AI 解答、考试 / 章节测验 / 作业的
读题、AI 解答、暂存与交卷。所有可自动化行为默认关闭，由你自己在
「设置」页开启。
开源万岁

## 快速开始（Windows）

1. 安装 [Python 3.11+](https://www.python.org/downloads/)（已装可跳过）；
2. 双击 **`启动助手.bat`**（首次自动建虚拟环境、装依赖，约 1-2 分钟）；
3. 浏览器自动打开 <http://127.0.0.1:8000>；
4. 「登录」页用雨课堂 App 扫码登录；
5. 「设置」页开启 自动监控 / 自动签到 / AI 答题（需自填模型 Key）。

停止服务：启动窗口按 `Ctrl+C`，或双击 **`停止助手.bat`**。

详细操作见 **[使用教程.md](使用教程.md)**。

## 功能

| 功能 | 说明 |
|---|---|
| 登录 | 扫码登录（推荐）；短信验证码登录（部分环境需先过官方滑块） |
| 手动签到 | 「课堂」页一键刷新在课列表，逐课或全部签到进班 |
| 自动轮询 + 自动签到 | 后台每 N 秒查 `on-lesson`，发现正在上课的课堂自动签到 |
| 随堂题 AI 答题 | 课堂内自动/手动拉题，调你自配的视觉大模型解答；可自动提交或挂起等确认 |
| 考试 / 测验 AI | 跨课程列出待办测验与考试，打开即可读题（题干图片自动拼接）、AI 解答整卷、暂存、交卷 |
| 自定义配置 | 区域、轮询间隔、各自动化开关、置信度门槛、AI 协议/地址/模型/Key 全部可配置 |

## 目录结构

```
dream/
├── 启动助手.bat        双击启动
├── 停止助手.bat        双击停止（结束占用 8000 端口的进程）
├── start.ps1           启动逻辑（建 venv、装依赖、起服务）
├── requirements.txt    Python 依赖
├── 使用教程.md          面向使用者的完整教程
├── web/index.html      单文件前端（登录/课堂/随堂题/考试/日志/设置）
├── config/             运行时生成：config.json + session.json（凭据只存本机）
└── server/
    ├── app/            本地服务（FastAPI：会话 + 看门狗 + 随堂题 AI + 考试 AI）
    └── dream/          雨课堂协议核心库
```

## HTTP 接口（本机 127.0.0.1:8000）

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | /api/status | 总状态（会话/监控/课堂/题目/AI） |
| GET | /api/events?since= | 运行日志（增量） |
| POST | /api/auth/qr · /api/auth/qr/poll | 扫码登录（poll 单次阻塞 ≤38s） |
| POST | /api/auth/sms/send · /api/auth/sms/login | 短信登录 |
| POST | /api/auth/logout | 退出并删除本地会话 |
| POST | /api/lessons/live · /api/checkin | 在课列表 / 手动签到 |
| POST | /api/watch/check | 立即执行一轮「轮询+签到+答题」 |
| GET | /api/quiz/refresh | 刷新当前课堂随堂题 |
| POST | /api/quiz/ai-answer · /api/quiz/ai-submit · /api/quiz/submit-all-ai | 随堂题 AI 解答 / 提交 |
| POST | /api/quiz/answer | 手动提交随堂题答案 |
| GET | /api/quiz/problem-image | 随堂题题干 PNG |
| GET | /api/exam/pending | 跨课程考试 / 测验待办列表 |
| GET | /api/exam/quiz | 读取一份测验（题目图片自动拼接） |
| POST | /api/exam/ai | AI 解答整份测验 |
| POST | /api/exam/cache · /api/exam/submit | 暂存 / 交卷 |
| GET | /api/exam/problem-image | 测验题干 PNG |
| GET/POST | /api/config | 读/改配置（Key 只回掩码） |
| POST | /api/ai/test | AI 连通性自检 |

## 已知限制

1. **现场动态码课堂签不了到**：上游强制要求本人在教室扫码 / 输码，工具会如实提示并退避，不提供绕过手段。
2. **单账号单会话**：这里登录会把官方 App 挤下线，反之亦然。
3. **整卷交卷只含客观题**：填空 / 主观题答案只做暂存（上游协议限制）。
4. **题干多为图片**：AI 必须用视觉模型（如 glm-4v-flash、gpt-4o、qwen-vl 系列）。
5. 课件 / 题目图片的 `auth_key` 约 1 小时过期，过期重新打开即可。

## 安全与隐私

- 服务只监听 `127.0.0.1`，不写访问日志；
- 登录凭据、AI Key 只存本机 `config/`，不经过任何第三方服务器；
- AI 请求只发给**你在设置里填的那个基地址**，本项目不内置任何 Key。

## 声明

仅供持有**本人账号**的同学做协议学习与个人使用；请遵守学校纪律与雨课堂用户协议，
勿用于代签、代答、刷课等用途。使用产生的后果由使用者自负。

> AI生成
