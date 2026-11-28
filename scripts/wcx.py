#!/usr/bin/env python3
"""视频号（微信视频号）下载 + 口播转写，输出本地 Markdown / SRT。

流程：
  1. 把 weixin.qq.com/sph/... 分享链接换成腾讯 CDN 直链。默认 --backend auto：
       若本机已配置元宝登录态，走自建解析（公开预览页 + 元宝网页端，不经第三方解析站）；
       没配或登录态失效时，再走 CukeDown (cuke.io → BugPk 公益接口)。
     登录态用 scripts/yuanbao_login.py 扫码获取，存在 ~/agent-data/secrets/wcx_yuanbao.cookie。
  2. 直接从腾讯 CDN 下载 MP4（不走 cuke.io 的代理，不吃它的慢速通道）。
  3. 视频自带字幕轨就直接用字幕；否则做语音转写：
       volc  = 火山引擎 豆包录音文件识别 2.0（中文最准，需 VOLC_SPEECH_ACCESS_TOKEN；
               把 CDN 直链交给火山去拉，音频会经过火山）
       groq  = Groq whisper-large-v3（快，需 GROQ_API_KEY；中文专名错得多，偶尔漏句）
       whisper = 本地 faster-whisper（需 pip install faster-whisper；慢，不出本机）
     auto 按 volc -> groq -> whisper 顺序降级。
  4. 写出 <输出目录>/<日期>_<作者>_<标题>/ 下的 video.mp4、cover.jpg、transcript.md、
     transcript.srt、meta.json、asr_raw.json。

用法：
  python3 wcx.py "https://weixin.qq.com/sph/A0M2NEGIlJ"
  python3 wcx.py "<含链接的分享文字>" --asr groq --out /workspace/wechat-channels
  python3 wcx.py --file 本地.mp4 --title 标题    # 已有视频文件，只转写
  python3 wcx.py <链接> --no-asr                  # 只下载
  python3 wcx.py <链接> --backend yuanbao --no-asr  # 只用元宝，失败不回退 cuke
只依赖 Python3 标准库 + requests + ffmpeg/ffprobe。登录脚本另需 playwright。
"""
import argparse, datetime, json, os, re, subprocess, sys, time, uuid

try:
    import requests
except ImportError:
    sys.exit("缺少 requests：pip install requests")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CUKE = "https://cuke.io"
SPH_RE = re.compile(r"https?://(?:weixin\.qq\.com/sph/[A-Za-z0-9_\-]+|channels\.weixin\.qq\.com/\S+)")


def log(*a):
    print("[wcx]", *a, file=sys.stderr, flush=True)


def extract_link(text):
    m = SPH_RE.search(text or "")
    return m.group(0).rstrip("。，,.)）") if m else None


# ---------- 1. 解析 ----------
def cuke_parse(share_url, timeout=300):
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": CUKE + "/wechat-channels"})
    me = s.get(CUKE + "/api/omni/me", timeout=30).json()
    pt = me.get("parse_token", "")
    tier = me.get("tier", {})
    log(f"CukeDown 匿名额度：满速剩 {tier.get('fast_remaining')}/{tier.get('fast_limit')}，"
        f"慢速剩 {tier.get('slow_remaining')}/{tier.get('slow_limit')}")
    r = s.get(CUKE + "/api/omni/parse/stream", params={"url": share_url, "pt": pt},
              stream=True, timeout=(30, timeout))
    r.raise_for_status()
    t0 = time.time()
    for raw in r.iter_lines(decode_unicode=True):
        if time.time() - t0 > timeout:
            raise RuntimeError("CukeDown 解析超时")
        if not raw or not raw.startswith("data:"):
            continue
        msg = json.loads(raw[5:].strip())
        typ = msg.get("type")
        if typ == "evidence":
            log("解析中：", msg.get("detail", ""))
        elif typ == "slow_queue":
            log(f"进入免费慢速排队，约 {msg.get('remaining_sec')} 秒")
        elif typ in ("result", "result_update"):
            res = msg.get("result") or {}
            if res.get("code") == 200 and res.get("data"):
                if msg.get("partial"):
                    continue
                return res["data"]
            raise RuntimeError(f"CukeDown 解析失败：code={res.get('code')} {res.get('msg')} {res.get('reason','')}")
    raise RuntimeError("CukeDown 连接结束但没有返回结果")


# ---------- 1b. 自建解析：公开预览页 + 元宝网页端（需要 Scott 自己的元宝登录态） ----------
# 原理（依据：开源项目 ltaoo/wx_channels_download 的 yuanbao.go、ythx-101/sph-download 的 resolve.py 源码，
#       本文件为按同一流程的独立实现）：
#   1) 视频号公开预览页接口匿名可读：文案、作者、互动数、封面——但不给视频地址（实测）。
#   2) 元宝网页端接口 get_parse_result 能把 sph 链接换成一个临时访问凭据（token + eid），
#      这一步必须带元宝登录态（实测：匿名请求返回 401）。
#   3) 用凭据再请求预览接口，就拿到视频号 CDN 上可直接播放的 mp4 地址（这条路径的视频是未加密的）。
PREVIEW = "https://channels.weixin.qq.com"
YB = "https://yuanbao.tencent.com"
YB_COOKIE_FILE = os.environ.get("WCX_YUANBAO_COOKIE_FILE",
                                os.path.expanduser("~/agent-data/secrets/wcx_yuanbao.cookie"))


class LoginProblem(RuntimeError):
    pass


def load_yb_cookie():
    v = os.environ.get("WCX_YUANBAO_COOKIE", "").strip()
    if v:
        return v
    if os.path.isfile(YB_COOKIE_FILE):
        return open(YB_COOKIE_FILE, encoding="utf-8").read().strip() or None
    return None


def short_id_of(link):
    m = re.search(r"/sph/([A-Za-z0-9_\-]+)", link) or re.search(r"[?&]id=([A-Za-z0-9_\-]+)", link)
    return m.group(1) if m else None


def _post(url, payload, headers):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/plain, */*",
         "User-Agent": UA}
    h.update(headers)
    r = requests.post(url, json=payload, headers=h, timeout=30)
    return r


def public_feed(short_id):
    """匿名取公开预览数据（文案/作者/封面），不含视频地址。"""
    r = _post(PREVIEW + "/finder-preview/api/feed/get_feed_info",
              {"baseReq": {"generalToken": ""}, "shortUri": short_id},
              {"Origin": PREVIEW, "Referer": f"{PREVIEW}/finder-preview/pages/sph?id={short_id}"})
    d = r.json()
    if d.get("errCode") != 0:
        raise RuntimeError(f"公开预览接口失败：{d.get('errCode')} {d.get('errMsg')}")
    return d.get("data") or {}


def yuanbao_parse(link, cookie):
    sid = short_id_of(link)
    if not sid:
        raise RuntimeError("链接里取不到视频号短码")
    pub = public_feed(sid)
    feed0, auth0 = pub.get("feedInfo") or {}, pub.get("authorInfo") or {}
    cm = {}
    for it in cookie.split(";"):
        if "=" in it:
            k, v = it.strip().split("=", 1)
            cm[k] = v
    if not cm.get("hy_user") or not cm.get("hy_token"):
        raise LoginProblem("元宝登录态缺 hy_user/hy_token。请重新跑 scripts/yuanbao_login.py，用微信扫新的二维码后再试。")
    r = _post(YB + "/api/weixin/get_parse_result",
              {"type": "video_channel_url", "url": f"https://weixin.qq.com/sph/{sid}", "scene": 1},
              {"Origin": YB, "Referer": YB + "/", "X-Requested-With": "XMLHttpRequest",
               "X-Source": "web", "X-Platform": "mac", "X-Language": "zh-CN",
               "X-Id": cm["hy_user"], "T-Userid": cm["hy_user"], "Cookie": cookie})
    if r.status_code in (401, 403):
        raise LoginProblem(f"元宝登录态已失效（HTTP {r.status_code}）。请重新跑 scripts/yuanbao_login.py，用微信扫新的二维码后再试。")
    pr = r.json()
    code = str((pr.get("error") or {}).get("code") or pr.get("code") or "")
    if code in ("20000", "401", "1001", "20036"):
        raise LoginProblem(f"元宝登录态已失效（错误码 {code}）。请重新跑 scripts/yuanbao_login.py，用微信扫新的二维码后再试。")
    pd = pr.get("data") or {}
    q = {}
    if pd.get("playable_url"):
        from urllib.parse import urlparse, parse_qs
        q = {k: v[0] for k, v in parse_qs(urlparse(pd["playable_url"]).query).items()}
    token, eid = q.get("token", ""), q.get("eid") or pd.get("wx_export_id", "")
    if not token or not eid:
        raise RuntimeError(f"元宝没给出临时凭据（code={pr.get('code')} msg={pr.get('msg')}），可能不是视频或已失效")
    from urllib.parse import quote
    page = PREVIEW + "/finder-preview/pages/feed"
    rid = f"{int(time.time()):x}-" + uuid.uuid4().hex[:8]
    r2 = _post(f"{PREVIEW}/finder-preview/api/feed/get_feed_info?_rid={rid}&_pageUrl={quote(page, safe=':')}",
               {"baseReq": {"generalToken": token}, "exportId": eid},
               {"Origin": PREVIEW,
                "Referer": f"{page}?entry_card_type=48&comment_scene=39&appid=0&token={quote(token, safe='')}"
                           f"&entry_scene=0&eid={quote(eid, safe='')}"})
    d2 = (r2.json().get("data") or {})
    em = d2.get("errMsg") or {}
    if em.get("type") or em.get("title"):
        raise RuntimeError(f"视频不可播放：{re.sub('<[^>]+>', '', str(em.get('title') or ''))}")
    fi = d2.get("feedInfo") or {}
    url = None
    for k in ("h264VideoInfo", "h265VideoInfo"):
        url = (fi.get(k) or {}).get("videoUrl")
        if url:
            break
    url = url or fi.get("videoUrl")
    if not url:
        raise RuntimeError("解析成功但没有视频地址（可能是图文）")
    desc = feed0.get("description") or fi.get("description") or ""
    return {"title": desc, "author": {"name": auth0.get("nickname", "")},
            "copywriting": {"clean_body": re.sub(r"#\S+", "", desc).strip() or desc, "full_text": desc,
                            "author_name": auth0.get("nickname", "")},
            "best_video": {"url": url}, "cover_url": feed0.get("coverUrl")}


# ---------- 2. 下载 ----------
def download(url, path, headers=None):
    h = {"User-Agent": UA, "Referer": "https://channels.weixin.qq.com/"}
    h.update(headers or {})
    with requests.get(url, headers=h, stream=True, timeout=(30, 600)) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return os.path.getsize(path)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", path], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError("ffprobe 读不了文件，可能是加密流或下载不完整：" + out.stderr[-300:])
    return json.loads(out.stdout)


def media_summary(info):
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), {})
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), {})
    subs = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
    return {
        "duration_sec": float(info["format"].get("duration", 0) or 0),
        "size_bytes": int(info["format"].get("size", 0) or 0),
        "video": f"{v.get('codec_name','?')} {v.get('width','?')}x{v.get('height','?')}",
        "audio": a.get("codec_name", "无"),
        "subtitle_streams": len(subs),
    }


# ---------- 3. 字幕 / 转写 ----------
def subs_from_stream(path, workdir):
    srt = os.path.join(workdir, "embedded.srt")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-map", "0:s:0", srt])
    if r.returncode != 0 or not os.path.exists(srt):
        return None
    segs, block = [], []
    for line in open(srt, encoding="utf-8", errors="ignore").read().split("\n") + [""]:
        if line.strip():
            block.append(line.strip()); continue
        if len(block) >= 3 and "-->" in block[1]:
            a, b = [x.strip() for x in block[1].split("-->")]
            segs.append({"start": srt_to_sec(a), "end": srt_to_sec(b), "text": " ".join(block[2:])})
        block = []
    return segs or None


def srt_to_sec(t):
    h, m, rest = t.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def asr_volc(media_url, hotwords=None, speakers=False):
    key = os.environ.get("VOLC_SPEECH_ACCESS_TOKEN")
    if not key:
        raise RuntimeError("没有 VOLC_SPEECH_ACCESS_TOKEN")
    if not media_url:
        raise RuntimeError("火山需要一个公网可拉取的音视频直链（本地文件请用 groq/whisper）")
    base = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/"
    tid = str(uuid.uuid4())
    H = {"X-Api-Key": key, "X-Api-Resource-Id": "volc.seedasr.auc",
         "X-Api-Request-Id": tid, "X-Api-Sequence": "-1"}
    req = {"model_name": "bigmodel", "enable_itn": True, "enable_punc": True,
           "enable_speaker_info": bool(speakers), "show_utterances": True}
    if hotwords:
        req["corpus"] = {"context": json.dumps({"hotwords": [{"word": w} for w in hotwords]},
                                               ensure_ascii=False)}
    # 腾讯 CDN 给的是 mp4，火山文档只列 raw/wav/mp3/ogg，但实测按 mp3 提交可以正常识别
    body = {"user": {"uid": "wcx"}, "audio": {"url": media_url, "format": "mp3"}, "request": req}
    r = requests.post(base + "submit", json=body, headers=H, timeout=60)
    code = r.headers.get("X-Api-Status-Code")
    if code != "20000000":
        raise RuntimeError(f"火山提交失败 {code} {r.headers.get('X-Api-Message')}")
    qh = {k: v for k, v in H.items() if k != "X-Api-Sequence"}
    t0 = time.time()
    while True:
        time.sleep(5)
        r = requests.post(base + "query", json={}, headers=qh, timeout=60)
        code = r.headers.get("X-Api-Status-Code")
        if code not in ("20000001", "20000002"):
            break
        if time.time() - t0 > 1800:
            raise RuntimeError("火山转写超时")
    if code != "20000000":
        raise RuntimeError(f"火山查询失败 {code} {r.headers.get('X-Api-Message')}")
    raw = r.json()
    segs = [{"start": u["start_time"] / 1000, "end": u["end_time"] / 1000, "text": u["text"],
             "speaker": (u.get("additions") or {}).get("speaker")}
            for u in raw["result"].get("utterances", [])]
    return segs, raw


def extract_audio(path, workdir):
    mp3 = os.path.join(workdir, "audio.mp3")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-vn", "-ac", "1", "-ar", "16000",
                    "-b:a", "48k", mp3], check=True)
    return mp3


def asr_groq(path, workdir, prompt):
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise RuntimeError("没有 GROQ_API_KEY")
    mp3 = extract_audio(path, workdir)
    dur = float(probe(mp3)["format"]["duration"])
    chunk = 1200  # 20 分钟一段，48kbps 约 7MB，低于 Groq 25MB 上限
    segs, raws = [], []
    for i, off in enumerate(range(0, int(dur) + 1, chunk)):
        part = os.path.join(workdir, f"audio_{i}.mp3")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(off), "-t", str(chunk), "-i", mp3,
                        "-c", "copy", part], check=True)
        with open(part, "rb") as f:
            r = requests.post("https://api.groq.com/openai/v1/audio/transcriptions",
                              headers={"Authorization": f"Bearer {key}"},
                              files={"file": (os.path.basename(part), f, "audio/mpeg")},
                              data={"model": "whisper-large-v3", "language": "zh",
                                    "response_format": "verbose_json", "prompt": prompt},
                              timeout=600)
        if r.status_code != 200:
            raise RuntimeError(f"Groq 失败 {r.status_code} {r.text[:200]}")
        d = r.json(); raws.append(d)
        for s in d.get("segments", []):
            segs.append({"start": s["start"] + off, "end": s["end"] + off, "text": s["text"].strip()})
        os.remove(part)
    return segs, raws


def asr_whisper(path, prompt):
    from faster_whisper import WhisperModel  # noqa
    model = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
    it, info = model.transcribe(path, vad_filter=True, language="zh", initial_prompt=prompt)
    segs = [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in it]
    return segs, {"language": info.language}


# ---------- 4. 输出 ----------
def ts(sec, srt=False):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    if srt:
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return (f"{h:d}:" if h else "") + f"{m:02d}:{s:02d}.{ms // 10:02d}"


def safe(name, n=40):
    name = re.sub(r"#\S+", "", name or "")
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")
    return name[:n] or "untitled"


def write_outputs(d, meta, segs, engine):
    with open(os.path.join(d, "transcript.srt"), "w", encoding="utf-8") as f:
        for i, s in enumerate(segs, 1):
            f.write(f"{i}\n{ts(s['start'], True)} --> {ts(s['end'], True)}\n{s['text']}\n\n")
    m = meta
    lines = [f"# {m.get('author') or ''} · {m.get('short_title')}", "", "## 视频信息", ""]
    for k, v in [("作者", m.get("author")), ("分享链接", m.get("share_url")),
                 ("时长", f"{m['media']['duration_sec']:.1f} 秒"),
                 ("文件大小", f"{m['media']['size_bytes']} 字节"),
                 ("编码", f"{m['media']['video']}，{m['media']['audio']}"),
                 ("解析来源", m.get("parse_source")), ("文字稿来源", engine),
                 ("本地视频", m.get("video_path")), ("处理时间", m.get("processed_at"))]:
        if v:
            lines.append(f"- {k}：{v}")
    if m.get("caption"):
        lines += ["", "## 原文案", "", m["caption"]]
    lines += ["", "## 逐段文字稿", ""]
    if not segs:
        lines.append("（无文字稿）")
    for s in segs:
        spk = f" S{s['speaker']}" if s.get("speaker") not in (None, "", "1") and engine.startswith("火山") and m.get("speakers") else ""
        lines.append(f"- `{ts(s['start'])}–{ts(s['end'])}`{spk} {s['text']}")
    lines += ["", "> 机器转写，专有名词、人名、古文引文可能有错，引用前对照视频核一遍。", ""]
    with open(os.path.join(d, "transcript.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    ap = argparse.ArgumentParser(description="视频号下载 + 口播转写")
    ap.add_argument("link", nargs="?", help="视频号分享链接或含链接的分享文字")
    ap.add_argument("--file", help="已有的本地视频/音频文件（跳过解析下载）")
    ap.add_argument("--title", help="配合 --file 使用的标题")
    ap.add_argument("--out", default=os.environ.get("WCX_OUT", "/workspace/wechat-channels"))
    ap.add_argument("--asr", default="auto", choices=["auto", "volc", "groq", "whisper"])
    ap.add_argument("--backend", default="auto", choices=["auto", "yuanbao", "cuke"],
                    help="下载解析后端：auto=有元宝登录态先走元宝，失败或没配就走 cuke；yuanbao/cuke=只用一个")
    ap.add_argument("--no-asr", action="store_true", help="只下载不转写")
    ap.add_argument("--hotwords", default="", help="逗号分隔的热词（只对火山生效）")
    ap.add_argument("--speakers", action="store_true", help="火山区分说话人（访谈类有用）")
    ap.add_argument("--force-asr", action="store_true", help="有内封字幕也照样转写")
    a = ap.parse_args()

    t_all = time.time()
    meta = {"processed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    media_url = None
    if a.file:
        title = a.title or os.path.splitext(os.path.basename(a.file))[0]
        meta.update(title=title, short_title=safe(title), author="", parse_source="本地文件")
        d = os.path.join(a.out, f"{datetime.date.today():%Y%m%d}_{safe(title)}")
        os.makedirs(d, exist_ok=True)
        vpath = os.path.abspath(a.file)
    else:
        link = extract_link(a.link or "")
        if not link:
            sys.exit("没找到视频号链接（应形如 https://weixin.qq.com/sph/xxxx）")
        t0 = time.time()
        data, source = None, None
        yb = load_yb_cookie() if a.backend in ("auto", "yuanbao") else None
        if a.backend == "yuanbao" and not yb:
            sys.exit("没有配置元宝登录态（环境变量 WCX_YUANBAO_COOKIE 或文件 " + YB_COOKIE_FILE + "）。请重新跑 scripts/yuanbao_login.py，用微信扫新的二维码后再试。")
        if yb:
            try:
                data = yuanbao_parse(link, yb)
                source = "自建：视频号公开预览页 + 元宝网页端解析（用本机保存的元宝登录态，不经第三方解析站）"
                log("元宝路线解析成功")
            except LoginProblem as e:
                log("元宝路线登录态问题：", e)
                if a.backend == "yuanbao":
                    sys.exit(str(e))
                log("将回退到 CukeDown（会消耗额度）。要更新登录态请跑 scripts/yuanbao_login.py")
            except Exception as e:
                log("元宝路线失败：", e)
                if a.backend == "yuanbao":
                    sys.exit(str(e))
                log("将回退到 CukeDown（会消耗额度）")
        if data is None:
            data = cuke_parse(link)
            source = ("CukeDown 匿名解析（cuke.io → BugPk 公益接口），返回腾讯 CDN 直链；"
                      "分享链接经过上述第三方服务器")
        meta["t_parse"] = round(time.time() - t0, 1)
        cw = data.get("copywriting") or {}
        title = (cw.get("clean_body") or data.get("title") or link.rsplit("/", 1)[-1]).strip()
        author = (data.get("author") or {}).get("name") or cw.get("author_name") or ""
        short = safe(re.split(r"[？?！!。\n]", title)[0])
        meta.update(title=title, short_title=short, author=author, share_url=link,
                    caption=cw.get("full_text") or data.get("title"),
                    parse_source=source, cukedown_notice=data.get("notice"))
        media_url = (data.get("best_video") or {}).get("url") or data.get("video_url")
        if not media_url:
            sys.exit("解析只返回了封面、没有视频直链（可能是直播/付费/私密内容）")
        d = os.path.join(a.out, f"{datetime.date.today():%Y%m%d}_{safe(author, 20)}_{short}")
        os.makedirs(d, exist_ok=True)
        vpath = os.path.join(d, "video.mp4")
        t0 = time.time()
        size = download(media_url, vpath, data.get("video_headers"))
        meta["t_download"] = round(time.time() - t0, 1)
        log(f"已下载 {size/1e6:.1f} MB，用时 {meta['t_download']}s")
        if data.get("cover_url"):
            try:
                download(data["cover_url"], os.path.join(d, "cover.jpg"))
            except Exception as e:
                log("封面下载失败（不影响）：", e)
    meta["video_path"] = vpath
    meta["media"] = media_summary(probe(vpath))
    meta["speakers"] = a.speakers

    segs, engine, raw = [], "未转写", None
    if not a.no_asr:
        if meta["media"]["subtitle_streams"] and not a.force_asr:
            segs = subs_from_stream(vpath, d) or []
            if segs:
                engine = "视频内封字幕轨（未做语音识别）"
        if not segs:
            prompt = "以下是简体中文普通话的口播内容，使用规范的标点符号。" + (meta.get("title") or "")[:120]
            order = ["volc", "groq", "whisper"] if a.asr == "auto" else [a.asr]
            hw = [w.strip() for w in a.hotwords.split(",") if w.strip()]
            for eng in order:
                t0 = time.time()
                try:
                    if eng == "volc":
                        segs, raw = asr_volc(media_url, hw, a.speakers)
                        engine = "火山引擎 豆包录音文件识别 2.0"
                    elif eng == "groq":
                        segs, raw = asr_groq(vpath, d, prompt)
                        engine = "Groq whisper-large-v3"
                    else:
                        segs, raw = asr_whisper(vpath, prompt)
                        engine = "本地 faster-whisper"
                    meta["t_asr"] = round(time.time() - t0, 1)
                    log(f"{engine} 转写完成：{len(segs)} 段，用时 {meta['t_asr']}s")
                    break
                except Exception as e:
                    log(f"{eng} 不可用：{e}")
            else:
                engine = "转写失败（所有引擎都不可用）"
        for f in os.listdir(d):
            if f.startswith("audio") and f.endswith(".mp3"):
                os.remove(os.path.join(d, f))
    meta["asr_engine"] = engine
    meta["segments"] = len(segs)
    meta["t_total"] = round(time.time() - t_all, 1)
    if raw is not None:
        json.dump(raw, open(os.path.join(d, "asr_raw.json"), "w"), ensure_ascii=False)
    write_outputs(d, meta, segs, engine)
    json.dump(meta, open(os.path.join(d, "meta.json"), "w"), ensure_ascii=False, indent=2)
    print(json.dumps({"dir": d, "video": vpath, "transcript_md": os.path.join(d, "transcript.md"),
                      "transcript_srt": os.path.join(d, "transcript.srt"), "engine": engine,
                      "segments": len(segs), "duration_sec": meta["media"]["duration_sec"],
                      "t_parse": meta.get("t_parse"), "t_download": meta.get("t_download"),
                      "t_asr": meta.get("t_asr"), "t_total": meta["t_total"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
