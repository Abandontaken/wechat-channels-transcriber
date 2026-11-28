#!/usr/bin/env python3
"""元宝网页端微信扫码登录：无头浏览器（独立 profile）出二维码 → 人用微信扫 → 存 cookie 给 wcx.py 用。

用法（建议后台跑）：
  nohup python3 yuanbao_login.py > /workspace/yuanbao-login/login.log 2>&1 &
  # 排查时加 --debug，会打印页面跳转和接口状态（仍不打印 cookie 内容）
产物（默认目录 /workspace/yuanbao-login，可用 YB_LOGIN_DIR 改）：
  qr.png      当前二维码截图（失效会自动刷新并覆盖）
  status.txt  waiting / scanned / logged_in / error:<原因>
登录成功后 cookie 写入 ~/agent-data/secrets/wcx_yuanbao.cookie（权限 600；不会打印内容）。
重新登录：直接再跑一次（会先清掉旧的独立 profile）。最长等 20 分钟。
依赖：pip install playwright；浏览器用已有的 chromium headless shell，或用 YB_CHROME 指定。
不会碰箱内桌面浏览器及其 cookie。

扫码成功后的真实流程（2026-11-28 实测，见 yuanbao-login/login.log）：
  主页面跳到 yuanbao.tencent.com/scan → /api/joint/login 返回 200 → 回到 /chat。
  此时二维码 iframe 会消失，脚本必须等待回调完成，不能刷新页面，否则会打断登录。
"""
import argparse, glob, os, shutil, sys, time

from playwright.sync_api import sync_playwright

D = os.environ.get("YB_LOGIN_DIR", "/workspace/yuanbao-login")
PROFILE = os.path.join(D, "profile")
QR = os.path.join(D, "qr.png")
ST = os.path.join(D, "status.txt")
OUT = os.environ.get("WCX_YUANBAO_COOKIE_FILE",
                     os.path.expanduser("~/agent-data/secrets/wcx_yuanbao.cookie"))
MAX_WAIT = 20 * 60
REFRESH_EVERY = 110  # 秒；二维码没被扫就主动换新的，不等它失效
CALLBACK_WAIT = 90   # 秒；进入 /scan 或 joint/login 后，至少等这么久再判断失败
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
DEBUG = False


def debug(*a):
    if DEBUG:
        print(*a, flush=True)


def status(s):
    with open(ST, "w") as f:
        f.write(s)
    print(time.strftime("%H:%M:%S"), "status:", s, flush=True)


def chrome_path():
    p = os.environ.get("YB_CHROME")
    if p:
        return p
    c = sorted(glob.glob(os.path.expanduser(
        "~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")))
    return c[-1] if c else None


def qr_frame(pg):
    for f in pg.frames:
        if "open.weixin.qq.com/connect/qrconnect" in f.url:
            return f
    return None


def snap_qr(pg):
    """只截二维码本体（含白边），不带登录框其它部分。"""
    fr = qr_frame(pg)
    if not fr:
        return False
    best = None
    for img in fr.query_selector_all("img[src*='/connect/qrcode/']"):
        bb = img.bounding_box()
        if bb and bb["width"] > 100 and (best is None or bb["width"] > best["width"]):
            best = bb
    if not best:
        return False
    pad = 30  # 二维码四周留白，手机更好扫
    clip = {"x": max(best["x"] - pad, 0), "y": max(best["y"] - pad, 0),
            "width": best["width"] + 2 * pad, "height": best["height"] + 2 * pad}
    tmp = QR + ".tmp.png"
    pg.screenshot(path=tmp, clip=clip)
    os.replace(tmp, QR)
    return True


def logged_in(ctx):
    names = {c["name"] for c in ctx.cookies("https://yuanbao.tencent.com")}
    if not {"hy_user", "hy_token"} <= names:
        return False
    r = ctx.request.get("https://yuanbao.tencent.com/api/getuserinfo")
    return r.status == 200


def save_cookie(ctx):
    cs = ctx.cookies("https://yuanbao.tencent.com")
    header = "; ".join(f"{c['name']}={c['value']}" for c in cs)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    fd = os.open(OUT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(header)
    os.chmod(OUT, 0o600)


def open_login(pg):
    pg.goto("https://yuanbao.tencent.com/", wait_until="domcontentloaded", timeout=60000)
    # 未登录时页面会自动弹登录框；没弹就点右上角「登录」，再选「微信」
    for _ in range(20):
        if qr_frame(pg):
            return True
        pg.wait_for_timeout(1000)
    try:
        pg.get_by_text("登录", exact=True).first.click(timeout=5000)
        pg.wait_for_timeout(3000)
    except Exception:
        pass
    return qr_frame(pg) is not None


def in_callback(pg, joint_ok):
    """主页面已进入扫码回调，这时绝不能刷新。"""
    return "/scan" in (pg.url or "") or joint_ok


def main():
    global DEBUG
    ap = argparse.ArgumentParser(description="元宝网页端微信扫码登录")
    ap.add_argument("--debug", action="store_true",
                    help="打印页面跳转和相关接口状态（仍不打印 cookie 内容）")
    args = ap.parse_args()
    DEBUG = args.debug or os.environ.get("YB_LOGIN_DEBUG", "").strip() in ("1", "true", "yes")

    os.makedirs(D, exist_ok=True)
    if os.path.exists(QR):
        os.remove(QR)
    shutil.rmtree(PROFILE, ignore_errors=True)
    status("waiting")
    exe = chrome_path()
    t_start = time.time()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            PROFILE, headless=True, executable_path=exe, args=["--no-sandbox"],
            viewport={"width": 1280, "height": 800}, device_scale_factor=2,
            locale="zh-CN", user_agent=UA)
        try:
            pg = ctx.pages[0] if ctx.pages else ctx.new_page()
            state = {"joint_ok": False}

            def _nav(f):
                u = f.url.split("?")[0]
                if "weixin" in u or "login" in u or "callback" in u or "/scan" in u or f == pg.main_frame:
                    debug("NAV", "main" if f == pg.main_frame else "sub", u)

            def _resp(r):
                u = r.url
                if "yuanbao.tencent.com/api/joint/login" in u and r.status == 200:
                    state["joint_ok"] = True
                if DEBUG and "yuanbao.tencent.com" in u and any(
                    k in u for k in ("login", "wx", "auth", "token", "user", "/scan")
                ):
                    print("RESP", r.status, u.split("?")[0], flush=True)

            pg.on("framenavigated", _nav)
            pg.on("response", _resp)
            if DEBUG:
                pg.on("popup", lambda x: print("POPUP", x.url.split("?")[0], flush=True))

            t_qr = 0
            t_cb = 0
            scanned = False
            while time.time() - t_start < MAX_WAIT:
                if logged_in(ctx):
                    save_cookie(ctx)
                    status("logged_in")
                    print("cookie 已保存到", OUT, "（内容未打印）", flush=True)
                    return 0

                fr = qr_frame(pg)
                txt = ""
                if fr:
                    try:
                        txt = fr.inner_text("body", timeout=2000)
                    except Exception:
                        pass
                now_scanned = any(k in txt for k in ("扫描成功", "轻触", "确认登录", "在微信中"))
                expired = any(k in txt for k in ("失效", "过期"))  # 不要把「刷新」当成过期
                callback = in_callback(pg, state["joint_ok"]) or now_scanned or (
                    (not fr) and t_qr and not expired
                )
                if callback and not scanned:
                    scanned = True
                    status("scanned")
                    t_cb = time.time()

                if callback:
                    # 等待 /scan → joint/login → /chat，期间不能刷新页面
                    if t_cb and time.time() - t_cb > CALLBACK_WAIT:
                        print("扫码回调已超过 90 秒仍未登录，重新出码。请再扫一次新的二维码。", flush=True)
                        if DEBUG:
                            try:
                                pg.screenshot(path=os.path.join(D, "after_cb.png"))
                                print("COOKIES", sorted({c["name"] for c in ctx.cookies()}), flush=True)
                            except Exception as e:
                                print("dbg err", e, flush=True)
                        scanned = False
                        state["joint_ok"] = False
                        t_qr = 0
                        t_cb = 0
                    else:
                        time.sleep(1)
                        continue

                if expired or (not scanned and (not fr or time.time() - t_qr > REFRESH_EVERY)):
                    scanned = False
                    state["joint_ok"] = False
                    t_cb = 0
                    if open_login(pg):
                        pg.wait_for_timeout(2500)
                        if snap_qr(pg):
                            t_qr = time.time()
                            status("waiting")
                    else:
                        print("没能打开登录框，稍后重试", flush=True)
                        time.sleep(5)
                elif not scanned and not os.path.exists(QR):
                    snap_qr(pg)
                time.sleep(1.5)
            status("error:timeout 20分钟内没有扫码登录成功")
            return 2
        finally:
            ctx.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        status(f"error:{type(e).__name__}: {str(e)[:200]}")
        raise
