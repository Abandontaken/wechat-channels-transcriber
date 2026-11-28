---
name: wechat-channels-transcriber
description: 当用户发来微信视频号链接（weixin.qq.com/sph/...）或视频号分享文字，要下载视频、拿口播文字稿/字幕、或把视频号内容存进本地知识库时使用。默认只出本地 MP4 + Markdown + SRT，用户明确要求才建飞书文档。
---

# 视频号下载 + 口播转写

复刻自 Kin（X @KinGao476942）分享的 Grok Bot 模板「视频号下载 · 口播稿转录」
（https://x.ai/bot/rcEZTOnczv65aMT4hdfxK ）。原模板的内部指令不公开，本 skill 是按其公开说明和截图流程自己重写的。
仓库：https://github.com/Abandontaken/wechat-channels-transcriber

## 什么时候用
- 用户发来 `https://weixin.qq.com/sph/xxxx` 链接，或一段带这种链接的分享文字。
- 用户说「把这条视频号下下来 / 转成文字稿 / 出字幕 / 存一份」。
- 用户已经有视频号的 mp4 文件，只要文字稿（用 `--file`）。

## 步骤
1. 先说一句「我下载并转写，大概 1–2 分钟」，然后直接跑，不用逐步汇报：
   ```bash
   python3 /home/box/agent-data/workflows/wechat-channels-transcriber/scripts/wcx.py "<用户发来的整段文字或链接>"
   ```
   - 默认 `--backend auto`：本机已有元宝登录态就走自建解析（公开预览页 + 元宝网页端，不经第三方）；没配或失效再走 CukeDown。
   - 默认输出目录 `/workspace/wechat-channels/<日期>_<作者>_<标题>/`：`video.mp4`、`cover.jpg`、`transcript.md`、`transcript.srt`、`meta.json`、`asr_raw.json`。
   - 脚本最后在 stdout 打印一段 JSON（目录、引擎、段数、各步耗时），以它为准汇报。看 `meta.json` 的 `parse_source` 确认走的是哪条路。
2. 转写引擎 `--asr auto`（默认）按顺序降级：
   - `volc` 火山引擎豆包录音文件识别 2.0：中文最准，9 分钟视频约 50 秒；需要 `VOLC_SPEECH_ACCESS_TOKEN`。它要的是公网直链，所以只在走链接解析时可用。
   - `groq` whisper-large-v3：约 6 秒，但中文专名错得多（实测把「孙刘联军」写成「孙流连军」，「吴录」写成「无路」），还会漏句。只适合要速度、不在意错字的时候。
   - `whisper` 本地 faster-whisper：没装就跳过，内容不出本机。
3. 字幕优先：视频带内封字幕轨时，脚本直接用字幕，不做语音识别（`--force-asr` 可强制转写）。视频号绝大多数没有字幕轨。
   如果画面上有烧录字幕，而用户很在意准确度，就用 `ffmpeg -ss <秒> -i video.mp4 -frames:v 1 f.jpg` 抽几帧看画面字幕，校对人名、地名、引文。这一步要手动做，脚本不自动 OCR。
4. 交付：把 `transcript.md` 的路径和前几段内容给用户，视频文件能发就直接发。明确告诉用户解析走的是哪条路（元宝自建，或第三方 cuke.io / BugPk）；文字稿是机器转写，专名可能有错。
5. 飞书文档：只在用户明确要求时才建，一条视频建一篇，内容就用 `transcript.md`。不要默认批量建飞书文档。

## 元宝登录态
登录态文件默认是 `~/agent-data/secrets/wcx_yuanbao.cookie`（权限 600），也可用环境变量 `WCX_YUANBAO_COOKIE` 或 `WCX_YUANBAO_COOKIE_FILE`。不要把 cookie 内容打印到对话、日志或仓库里。

浏览器里这次登录写下的 `hy_token` / `hy_user` 过期时间约为 60 天（2026-11-28 实测，从扫码成功算到 2027-01-27）。服务端也可能更早失效。`wcx.py --backend yuanbao` 遇到 401 时会提示重新跑登录脚本；`--backend auto` 则会回退到 CukeDown（会消耗额度），日志里会说明。

需要重新登录时（不要用箱内桌面共享浏览器）：
```bash
nohup /workspace/yb-venv/bin/python /home/box/agent-data/workflows/wechat-channels-transcriber/scripts/yuanbao_login.py \
  > /workspace/yuanbao-login/login.log 2>&1 &
```
把 `/workspace/yuanbao-login/qr.png` 发给用户，请他用微信扫并在手机上确认登录。看同目录 `status.txt`：`waiting` → `scanned` → `logged_in`。二维码大约每 110 秒刷新，要发最新的图。脚本最多等 20 分钟。登录成功后不必再扫。排查可加 `--debug`。

## 常用参数
- `--backend auto|yuanbao|cuke`：解析后端，默认 auto。
- `--hotwords "刘备,庞统,夏水"`：火山热词，专有名词多的视频（历史、行业）先加上。
- `--speakers`：访谈、对谈类视频区分说话人（火山）。
- `--no-asr`：只下载。
- `--file 本地.mp4 --title 标题`：跳过解析，只转写本地文件（这时火山不可用，会自动走 groq）。
- `--out 目录`：改输出位置。

## 坑
- **优先用元宝**：有登录态时不要主动走 CukeDown，以节省额度、少经过第三方。
- **第三方依赖（备用）**：CukeDown 的匿名网页接口（`/api/omni/me` 拿 parse_token，再请求 `/api/omni/parse/stream` 读 SSE）不是正式公开 API，随时可能改版、限流或停掉。
- **CukeDown 额度**：匿名用户每天 3 次满速（按出口 IP 算，箱子上所有 bot 共用），用完后进入慢速排队，每天最多 12 次。解析失败不扣次数。批量处理前先告诉用户这个限制。
- **下载**：脚本直接从腾讯 CDN（finder.video.qq.com）下载，不走 cuke.io 的限速代理。实测美国出口的箱子能直连，32.8MB 用了 1.7–14 秒。直链带 token，会过期，拿到就下，不要存起来以后再用。
- **火山提交格式**：CDN 返回的是 mp4，火山文档只列了 raw/wav/mp3/ogg，但按 `format=mp3` 提交实测能识别。如果哪天火山报格式错，加 `--asr groq`。
- **拿不到的内容**：直播、付费、私密、已删除的视频，解析侧只返回封面或直接报错。遇到这种情况如实告诉用户，可以让用户在自己电脑上下好，再把 mp4 发过来走 `--file`。
- **错字**：火山实测仍有个别古文、通假字错误（「备愿」写成「卑愿」，「夏水」写成「下水」）。用户要引用时提醒对照视频核对。
- 仅供个人学习研究和资料留存，不用于商业搬运。
