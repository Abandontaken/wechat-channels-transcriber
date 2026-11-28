# wechat-channels-transcriber · 视频号下载 + 口播转写

把微信视频号分享链接（`https://weixin.qq.com/sph/...`）变成：本地 MP4、封面、带时间戳的 Markdown 文字稿和 SRT 字幕。附带一个 Grok Bot 用的 `SKILL.md`。

## 出处
- 思路来自 **Kin**（X [@KinGao476942](https://x.com/KinGao476942)）2026-11-27 分享的 Grok Bot 模板「视频号下载 · 口播稿转录」：
  - 介绍帖：https://x.com/KinGao476942/status/2126134405148373345
  - 模板页：https://x.ai/bot/rcEZTOnczv65aMT4hdfxK
- 原模板只能在 Grok Bot 里添加，内部的指令和脚本没有公开源码。本仓库**不是原作者代码**，是根据模板的公开说明和截图展示的流程（解析 → 下载 → 转写 → 写文档）自己重写的。
- 原模板转写用的是阿里云百炼（模板页描述），默认写入飞书文档。本仓库改成：转写默认用火山引擎（Groq whisper 兜底），默认只写本地文件，飞书文档按需再建。
- 分享链接解析优先走腾讯元宝网页端（需要你自己的元宝登录态）；没配登录态时才用 CukeDown 匿名接口。元宝这条路的思路来自开源项目 [ltaoo/wx_channels_download](https://github.com/ltaoo/wx_channels_download) 和 [ythx-101/sph-download](https://github.com/ythx-101/sph-download)，实现是独立重写的。
- 原作者声明：仅限个人学习研究，勿用于商业牟利。本仓库沿用这一声明。

## 用法
```bash
pip install requests        # 另需 ffmpeg / ffprobe
export VOLC_SPEECH_ACCESS_TOKEN=...   # 可选，火山豆包录音文件识别 2.0（中文最准）
export GROQ_API_KEY=...               # 可选，Groq whisper-large-v3（快，兜底）

python3 scripts/wcx.py "https://weixin.qq.com/sph/A0M2NEGIlJ"
python3 scripts/wcx.py "<含链接的分享文字>" --hotwords "刘备,庞统" --out ./out
python3 scripts/wcx.py --file 本地.mp4 --title 标题 --asr groq
python3 scripts/wcx.py "<链接>" --backend yuanbao --no-asr   # 只用元宝，失败不回退第三方
```
输出目录：`<out>/<日期>_<作者>_<标题>/`，里面有 `video.mp4  cover.jpg  transcript.md  transcript.srt  meta.json  asr_raw.json`。

`--backend` 默认 `auto`：本机有元宝登录态就先走元宝，失败或没配再走 CukeDown。`yuanbao` / `cuke` 表示只用其中一条路。

## 配置元宝登录态（推荐）
分享页本身匿名只能看到文案和封面，拿不到视频地址。元宝网页端可以把分享链接换成可下载的直链，但这步必须带你自己的登录态。

1. 安装 Playwright，并准备好 Chromium（无头即可）：
   ```bash
   python3 -m venv yb-venv && yb-venv/bin/pip install playwright
   ```
2. 后台启动登录脚本（用独立的浏览器 profile，不会动你平时用的浏览器）：
   ```bash
   nohup python3 scripts/yuanbao_login.py > /tmp/yuanbao-login.log 2>&1 &
   ```
   默认把二维码写到 `/workspace/yuanbao-login/qr.png`，状态写到同目录的 `status.txt`（`waiting` / `scanned` / `logged_in`）。二维码大约每 110 秒刷新一次，请用最新的图，用微信扫完后在手机上点「确认登录」。排查问题时可加 `--debug`（仍不会打印 cookie 内容）。
3. 登录成功后，cookie 会存到 `~/agent-data/secrets/wcx_yuanbao.cookie`（权限 600）。也可用环境变量 `WCX_YUANBAO_COOKIE` 或 `WCX_YUANBAO_COOKIE_FILE` 指定。脚本不会把 cookie 打到日志里。
4. 浏览器里这次登录写下的 `hy_token` / `hy_user` 过期时间约为 60 天（2026-11-28 实测，从扫码成功算到 2027-01-27）。服务端会话也可能更早失效。失效时 `wcx.py` 会提示重新跑 `scripts/yuanbao_login.py`。

不要把 cookie、二维码或浏览器 profile 提交进仓库。

## 实测（2026-11-27 / 11-28，美国出口的 Linux 主机）
测试视频是 `https://weixin.qq.com/sph/A0M2NEGIlJ`（史图记忆簿《刘备借荆州是怎么回事》，8 分 55 秒）。
- 元宝解析约 3 秒，下载 32.8MB 约 2 秒。文件大小、时长、编码、md5 都和 11-27 用 CukeDown 下到的那份一致；抽帧画面正常。
- 走 CukeDown 时：解析约 10 秒，下载 32.8MB 用了 2–14 秒。
- 火山转写 48–52 秒，分 93 段。专名基本正确（华容道、孙刘联军、裴松之注引、吴录），只有个别古文错字。
- Groq whisper-large-v3 转写约 6 秒，但专名错得多，还漏了一句（00:58–01:06）。

## 局限
- **推荐用自己的元宝登录态**。没配或失效时才会把分享链接发给 cuke.io（它再找 BugPk 公益接口）。CukeDown 的网页接口不是正式 API，随时可能失效。
- **CukeDown 额度**：匿名用户每个 IP 每天 3 次满速，之后慢速排队，最多 12 次。批量处理不现实。
- **拿不到的内容**：直播、付费、私密视频拿不到。
- **转写会经过云端**：火山模式下视频直链交给火山引擎，Groq 模式下音频上传到 Groq。要内容不出本机，就用 `--asr whisper`，需要自己装 faster-whisper。
- **字幕**：视频带内封字幕轨时优先用字幕。画面里烧录的字幕不会自动 OCR。
- 机器转写一定有错字，引用前要对照原视频核对。

## License
MIT（只适用于本仓库的代码；视频内容版权归原作者和平台所有）。
