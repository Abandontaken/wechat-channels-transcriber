# wechat-channels-transcriber · 视频号下载 + 口播转写

把微信视频号分享链接（`https://weixin.qq.com/sph/...`）变成：本地 MP4、封面、带时间戳的 Markdown 文字稿和 SRT 字幕。附带一个 Grok Bot 用的 `SKILL.md`。

## 出处
- 思路来自 **Kin**（X [@KinGao476942](https://x.com/KinGao476942)）2026-11-27 分享的 Grok Bot 模板「视频号下载 · 口播稿转录」：
  - 介绍帖：https://x.com/KinGao476942/status/2126134405148373345
  - 模板页：https://x.ai/bot/rcEZTOnczv65aMT4hdfxK
- 原模板只能在 Grok Bot 里添加，内部的指令和脚本没有公开源码。本仓库**不是原作者代码**，是根据模板的公开说明和截图展示的流程（CukeDown 解析 → 下载 → 转写 → 写文档）自己重写的。
- 原模板转写用的是阿里云百炼（模板页描述），默认写入飞书文档。本仓库改成：转写默认用火山引擎（Groq whisper 兜底），默认只写本地文件，飞书文档按需再建。
- 原作者声明：仅限个人学习研究，勿用于商业牟利。本仓库沿用这一声明。

## 用法
```bash
pip install requests        # 另需 ffmpeg / ffprobe
export VOLC_SPEECH_ACCESS_TOKEN=...   # 可选，火山豆包录音文件识别 2.0（中文最准）
export GROQ_API_KEY=...               # 可选，Groq whisper-large-v3（快，兜底）

python3 scripts/wcx.py "https://weixin.qq.com/sph/A0M2NEGIlJ"
python3 scripts/wcx.py "<含链接的分享文字>" --hotwords "刘备,庞统" --out ./out
python3 scripts/wcx.py --file 本地.mp4 --title 标题 --asr groq
```
输出目录：`<out>/<日期>_<作者>_<标题>/`，里面有 `video.mp4  cover.jpg  transcript.md  transcript.srt  meta.json  asr_raw.json`。

## 实测（2026-11-27，美国出口的 Linux 主机）
测试视频是 `https://weixin.qq.com/sph/A0M2NEGIlJ`（史图记忆簿《刘备借荆州是怎么回事》，8 分 55 秒）。
- 解析约 10 秒，下载 32.8MB 用了 2–14 秒。文件大小、时长、编码都和原模板截图一致。
- 火山转写 48–52 秒，分 93 段。专名基本正确（华容道、孙刘联军、裴松之注引、吴录），只有个别古文错字。
- Groq whisper-large-v3 转写约 6 秒，但专名错得多，还漏了一句（00:58–01:06）。

## 局限
- **解析经过第三方**：分享链接会发给 cuke.io，cuke.io 再找 BugPk 公益接口取视频。用的是 CukeDown 网页自己调用的匿名接口，不是正式 API，随时可能失效。
- **额度**：匿名用户每个 IP 每天 3 次满速，之后慢速排队，最多 12 次。批量处理不现实。
- **拿不到的内容**：直播、付费、私密视频拿不到。
- **转写会经过云端**：火山模式下视频直链交给火山引擎，Groq 模式下音频上传到 Groq。要内容不出本机，就用 `--asr whisper`，需要自己装 faster-whisper。
- **字幕**：视频带内封字幕轨时优先用字幕。画面里烧录的字幕不会自动 OCR。
- 机器转写一定有错字，引用前要对照原视频核对。

## License
MIT（只适用于本仓库的代码；视频内容版权归原作者和平台所有）。
