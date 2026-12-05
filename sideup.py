#!/usr/bin/env python3
"""sideup — 更新官方源之外的 deb/rpm 包。

思路：引擎 + 应用定义。每个应用在 apps.toml 里声明"版本从哪查、包从哪下、
怎么自检、装完怎么验"，引擎统一跑。
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    import tomllib                                   # Python 3.11+
except ModuleNotFoundError:                          # 3.10 及更老：Ubuntu 22.04、麒麟 V10、UOS
    _VENDOR = Path("/usr/share/sideup/vendor")
    if _VENDOR.is_dir():
        sys.path.insert(0, str(_VENDOR))
    try:
        import tomli as tomllib                       # 包里自带的纯 Python 解析器
    except ModuleNotFoundError:
        sys.exit("sideup 需要 Python 3.11+，或系统里有 tomli（pip3 install tomli）")

CONFIG = Path(os.environ.get("SIDEUP_CONFIG", Path.home() / ".config/sideup/apps.toml"))
STATE_FILE = Path(os.environ.get("SIDEUP_STATE", Path.home() / ".local/state/sideup/state.json"))
LOCK_FILE = STATE_FILE.parent / "sideup.lock"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"


# ---------- 基础 ----------
def run(cmd, timeout=120, check=False):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} 失败: {p.stderr.strip()}")
    return p


def host_pkg_type():
    """本机优先的包类型：rpm 系返回 rpm，其余返回 deb。

    以前按扩展名排资产时写死 .deb 优先，rpm 机器上 add 会把包选成 deb，
    再撞上没有 dpkg-deb 直接抛栈。
    """
    try:
        osr = Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        osr = ""
    ids = " ".join(re.findall(r"^(?:id|id_like)=.*$", osr, re.M))
    if any(k in ids for k in ("rhel", "fedora", "centos", "suse", "rocky", "almalinux", "openeuler")):
        return "rpm"
    if shutil.which("dnf") or shutil.which("zypper") or shutil.which("microdnf"):
        return "rpm"
    return "deb"


def http_get(url, timeout=25, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_head(url, timeout=20, headers=None):
    """取响应头和最终 URL。优先 curl：urllib 对部分 CDN 的 HEAD 会挂死。"""
    if shutil.which("curl"):
        cmd = ["curl", "-sIL", "--max-time", str(timeout), "-A", UA,
               "-w", "\n__EFF__%{url_effective}"]
        for k, v in (headers or {}).items():
            cmd += ["-H", f"{k}: {v}"]
        cmd.append(url)
        p = run(cmd, timeout=timeout + 5)
        out = p.stdout
        eff = url
        m = re.search(r"__EFF__(\S+)\s*$", out)
        if m:
            eff = m.group(1)
            out = out[:m.start()]
        blocks = [b for b in re.split(r"\r?\n\r?\n", out.strip()) if b.strip()]
        h = {}
        if blocks:
            for line in blocks[-1].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    h[k.strip()] = v.strip()
        return h, eff

    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return dict(r.headers), r.geturl()


@contextmanager
def single_instance():
    """同一时间只允许一个 sideup 改状态或装包，避免定时检查和手动更新撞车。"""
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    fh = LOCK_FILE.open("w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        sys.exit("另一个 sideup 正在运行（定时检查或手动更新），稍后再试")
    try:
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def load_config():
    # 首次运行：从发行包里的示例配置生成一份用户配置
    if not CONFIG.exists():
        for cand in ("/usr/share/sideup/apps.toml", "/usr/local/share/sideup/apps.toml"):
            if Path(cand).exists():
                CONFIG.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(cand, CONFIG)
                print(f"已生成默认配置：{CONFIG}", file=sys.stderr)
                break
    if not CONFIG.exists():
        sys.exit(f"配置文件不存在：{CONFIG}")
    with CONFIG.open("rb") as f:
        return tomllib.load(f)


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2))


# ---------- 版本 ----------
def installed_version(app):
    mgr = app.get("manager", "dpkg")
    pkg = app.get("package")
    if not pkg:
        return None
    if mgr == "dpkg":
        if not shutil.which("dpkg-query"):
            return None
        p = run(["dpkg-query", "-W", "-f=${Version}", pkg])
        # 未安装时 dpkg-query 也可能把提示写进 stdout，只看返回码
        return (p.stdout.strip() or None) if p.returncode == 0 else None
    if mgr == "rpm":
        p = run(["rpm", "-q", "--qf", "%{VERSION}", pkg])
        # Fedora 的 rpm 把"未安装软件包 xxx"写到 stdout 而不是 stderr，
        # 只按输出判断会把它当成已装版本，于是永远不装
        return (p.stdout.strip() or None) if p.returncode == 0 else None
    if mgr == "flatpak":
        p = run(["flatpak", "list", "--app", "--columns=application,version"])
        for line in p.stdout.splitlines():
            if line.split("\t")[0] == pkg:
                return line.split("\t")[-1]
        return None
    if mgr == "file":
        path = app.get("path", "")
        return "installed" if path and Path(path).exists() else None
    return None


def ver_cmp(a, b, manager="dpkg"):
    """返回 -1/0/1。dpkg 包用 dpkg 的比较规则，其余按数字段比。"""
    if manager == "dpkg":
        p = run(["dpkg", "--compare-versions", a, "gt", b])
        if p.returncode == 0:
            return 1
        p = run(["dpkg", "--compare-versions", a, "eq", b])
        return 0 if p.returncode == 0 else -1

    def key(v):
        return [int(x) if x.isdigit() else x for x in re.split(r"[.\-_+~]", v)]
    ka, kb = key(a), key(b)
    return (ka > kb) - (ka < kb)


# ---------- 取版本与下载地址 ----------
def resolve_github(app):
    repo = app["repo"]
    prefix = app.get("tag_prefix", "")
    token = os.environ.get("GITHUB_TOKEN") or app.get("token") or gh_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    tag = None
    data = None

    # 先问 API：api.github.com 在国内可达，一次请求就带回 tag 和资产列表。
    # github.com/releases/latest 的直连重定向经常拿不到（实测国内 0 字节），只作兜底。
    try:
        data = json.loads(http_get(f"https://api.github.com/repos/{repo}/releases/latest",
                                   timeout=app.get("timeout", 25), headers=headers))
        tag = data.get("tag_name") or None
    except Exception:
        data = None

    if not tag:
        try:
            _, final = http_head(f"https://github.com/{repo}/releases/latest", headers=headers)
            m = re.search(r"/tag/([^/]+)$", final)
            if m:
                tag = m.group(1)
        except Exception:
            pass

    if not tag:
        raise RuntimeError(f"{repo} 取不到最新版本号（API 和 releases 页面都没通）")

    version = tag[len(prefix):] if prefix and tag.startswith(prefix) else tag.lstrip("v")

    # 资产名以配置为准。不能退回去按扩展名挑：同一项目常同时发 deb 和 rpm，
    # 按扩展名挑会把 rpm 系统上的包下成 .deb（实测踩过）。
    if app.get("asset"):
        asset = app["asset"].format(version=version)
        return version, f"https://github.com/{repo}/releases/download/{tag}/{asset}", asset

    if data:
        pattern = re.compile(app.get("asset_regex", r"\.(deb|rpm)$"))
        for a in data.get("assets", []):
            if pattern.search(a["name"]):
                return version, a["browser_download_url"], a["name"]
    raise RuntimeError(f"{repo} 最新版里没有匹配的安装包")


def resolve_page(app):
    html = http_get(app["page"], timeout=app.get("timeout", 25)).decode("utf-8", "ignore")
    dl_pat = app.get("download_pattern")
    url = None
    version = None

    if dl_pat:
        m = re.search(dl_pat, html)
        if not m:
            raise RuntimeError("页面里没找到下载地址（页面结构可能变了）")
        url = m.group(1) if m.groups() else m.group(0)
    elif app.get("download"):
        url = app["download"]

    if app.get("version_from") == "url" and url:
        m = re.search(app["version_pattern"], url)
        if not m:
            raise RuntimeError("下载地址里提取不到版本号")
        version = m.group(1)
    elif app.get("version_pattern"):
        m = re.search(app["version_pattern"], html)
        if not m:
            raise RuntimeError("页面里没找到版本号（页面结构可能变了）")
        version = m.group(1)

    if not url or not version:
        raise RuntimeError("定义不完整：需要 download/download_pattern 和 version_pattern")
    return version, url, os.path.basename(url.split("?")[0])


def resolve_static(app):
    url = app["download"]
    if app.get("version_pattern"):
        m = re.search(app["version_pattern"], url)
        if m:
            return m.group(1), url, os.path.basename(url)
    headers, _ = http_head(url)
    stamp = headers.get("Last-Modified") or headers.get("ETag") or ""
    version = app.get("fallback_version") or re.sub(r"\W+", "", stamp)[:16] or "unknown"
    return version, url, os.path.basename(url)


def resolve(app):
    src = app.get("source")
    if src == "github":
        return resolve_github(app)
    if src == "page":
        return resolve_page(app)
    if src == "static":
        return resolve_static(app)
    raise RuntimeError(f"未知 source: {src}")


# ---------- 下载 / 校验 / 安装 ----------
def signed_url(app, url):
    tpl = app.get("sign")
    if not tpl:
        return url
    cmd = tpl.replace("{url}", url)
    p = run(["bash", "-c", cmd], timeout=30)
    return p.stdout.strip() or url


def probe_speed(url, size=262144, timeout=8):
    """用 Range 请求拉一小段测速，返回 B/s。"""
    if not shutil.which("curl"):
        return 0.0
    p = run(["curl", "-sL", "-r", f"0-{size - 1}", "--max-time", str(timeout),
             "-o", "/dev/null", "-w", "%{speed_download}", url], timeout=timeout + 3)
    try:
        return float(p.stdout.strip() or 0)
    except ValueError:
        return 0.0


def rank_candidates(urls, timeout=8):
    """并发测速，快的排前面；全失败则保持原顺序。"""
    if len(urls) <= 1:
        return urls
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(urls)) as ex:
        speeds = list(ex.map(lambda u: probe_speed(u, timeout=timeout), urls))
    if max(speeds) <= 0:
        return urls
    order = sorted(range(len(urls)), key=lambda i: (-speeds[i], i))
    show = "，".join(f"{urls[i].split('/')[2]} {speeds[i] / 1024:.0f}KB/s" for i in order)
    print(f"   测速：{show}")
    return [urls[i] for i in order]


def candidate_urls(url, app):
    urls = [url]
    if url.startswith("https://github.com/"):
        mirrors = app.get("mirrors") or []
        if isinstance(mirrors, str):
            mirrors = [mirrors]
        for m in mirrors:
            u = m.rstrip("/") + "/" + url
            if u not in urls:
                urls.append(u)
    return urls


def download(url, dest, app, timeout=600):
    ranked = rank_candidates(candidate_urls(url, app))
    for u in ranked:
        for attempt in range(1, 3):
            if shutil.which("aria2c"):
                run(["aria2c",
                     "-x16", "-s16", "--max-connection-per-server=16", "--min-split-size=1M",
                     "--file-allocation=none", "--disk-cache=64M",
                     "--allow-overwrite=true", "--auto-file-renaming=false",
                     "--summary-interval=0", "--console-log-level=error",
                     "--lowest-speed-limit=20K", "--max-tries=1", "--timeout=20",
                     "-o", dest.name, "-d", str(dest.parent), signed_url(app, u)],
                    timeout=timeout)
            else:
                try:
                    dest.write_bytes(http_get(signed_url(app, u), timeout=timeout))
                except Exception:
                    pass
            if verify_package(dest, app):
                return True
            print(f"   这个源不行（{u.split('/')[2]} 第 {attempt} 次），换下一个…")
            dest.unlink(missing_ok=True)
    return False


def verify_package(path, app):
    """结构自检：deb 用 dpkg-deb，rpm 用 rpm -K；可选 sha256。"""
    if not path.exists() or path.stat().st_size < 1024:
        return False
    kind = app.get("type", "deb")
    tool = "dpkg-deb" if kind == "deb" else "rpm"
    if not shutil.which(tool):
        # rpm 系机器上没有 dpkg-deb，这里要给人话，不能让 subprocess 抛栈
        print(f"   本机没有 {tool}，校验不了 {kind} 包；{host_pkg_type()} 系请选对应的包")
        return False
    if kind == "deb":
        try:
            proc = subprocess.run(["dpkg-deb", "--fsys-tarfile", str(path)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
        except OSError:
            return False
        if proc.returncode != 0:
            return False
    elif kind == "rpm":
        # 厂商包和 GitHub 包一般不导入签名，rpm -K 会因 SIGNATURES 未校验返回非 0，
        # 只校验摘要即可，否则所有源都会被判"这个源不行"。
        if run(["rpm", "-K", "--nosignature", str(path)]).returncode != 0:
            return False
    want = app.get("sha256")
    if want:
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if got.lower() != want.lower():
            print(f"   sha256 不符：期望 {want}，实得 {got}")
            return False
    return True


def run_as_root(cmd, allow_pkexec=True):
    """按 免密 sudo → pkexec 的顺序提权执行；拿不到权限就打印手动命令并返回 None。"""
    if os.geteuid() == 0:
        return run(cmd, timeout=300)
    if run(["sudo", "-n", "true"]).returncode == 0:
        return run(["sudo", "-n"] + cmd, timeout=300)
    if allow_pkexec and shutil.which("pkexec") and os.environ.get("DISPLAY"):
        return run(["pkexec"] + cmd, timeout=300)
    print("   需要管理员权限，请手动执行：sudo " + " ".join(cmd))
    return None


def uninstall_package(app, allow_pkexec=True):
    """把应用定义里那个包真删掉（rpm 走 dnf5/dnf，deb 走 apt-get）。"""
    mgr = app.get("manager", "dpkg")
    pkg = app.get("package")
    if not pkg:
        print("   应用定义里没有包名，无法卸载", file=sys.stderr)
        return False
    if mgr == "rpm":
        if shutil.which("dnf5"):
            cmd = ["dnf5", "-y", "remove", pkg]
        elif shutil.which("dnf"):
            cmd = ["dnf", "-y", "remove", pkg]
        else:
            cmd = ["rpm", "-e", pkg]
    elif mgr == "dpkg":
        if not shutil.which("dpkg"):
            print("   本机没有 dpkg，卸不了 deb", file=sys.stderr)
            return False
        cmd = ["apt-get", "-y", "remove", pkg]
    elif mgr == "flatpak":
        cmd = ["flatpak", "uninstall", "-y", pkg]
    else:
        print(f"   不支持卸载 {mgr}", file=sys.stderr)
        return False
    p = run_as_root(cmd, allow_pkexec)
    return bool(p) and p.returncode == 0


def strip_app_section(text, key):
    """从 apps.toml 文本里整段删掉 [apps.<key>]，不留残行。"""
    out, skip = [], False
    for line in text.splitlines(keepends=True):
        if re.match(rf"^\[apps\.{re.escape(key)}\]\s*$", line):
            skip = True
            continue
        if skip and line.startswith("["):
            skip = False
        if not skip:
            out.append(line)
    return "".join(out).rstrip("\n") + "\n"


def install_file(path, app, allow_pkexec=True):
    mgr = app.get("manager", "dpkg")
    if mgr == "dpkg":
        if not shutil.which("dpkg"):
            print("   本机没有 dpkg，装不了 deb；rpm 系发行版请选 rpm 资产")
            return False
        cmd = ["dpkg", "-i", str(path)]
    elif mgr == "rpm":
        # dnf 会做依赖解析、事务回滚，也能顺带走仓库补依赖；没有 dnf 才退回 rpm -Uvh
        if shutil.which("dnf"):
            cmd = ["dnf", "-y", "install", str(path)]
        else:
            cmd = ["rpm", "-Uvh", str(path)]
    else:
        raise RuntimeError(f"不支持安装 {mgr}")

    if os.geteuid() == 0:
        return run(cmd, timeout=300).returncode == 0
    if run(["sudo", "-n", "true"]).returncode == 0:
        r = run(["sudo", "-n"] + cmd, timeout=300)
    elif allow_pkexec and shutil.which("pkexec") and os.environ.get("DISPLAY"):
        r = run(["pkexec"] + cmd, timeout=300)
    else:
        print("   需要管理员权限，请手动执行：sudo " + " ".join(cmd))
        return False
    if r.returncode != 0 and mgr == "dpkg":
        run(["sudo", "-n", "apt-get", "-y", "-f", "install"], timeout=300)
        r = run(["sudo", "-n"] + cmd, timeout=300)
    return r.returncode == 0


# ---------- 系统软件商店后端（官方源 + flatpak，自动认发行版） ----------
NATIVE_ORDER = (("dnf5", "dnf5"), ("dnf", "dnf"), ("apt-get", "apt"), ("pacman", "pacman"))


def native_tool():
    """本机原生包管理器：dnf5 / dnf / apt / pacman，都没有就 None。"""
    for tool, name in NATIVE_ORDER:
        if shutil.which(tool):
            return name
    return None


def aur_helper():
    """Arch 上顺带认 AUR 助手（装了就用，没装就只查官方源）。"""
    for h in ("paru", "yay"):
        if shutil.which(h):
            return h
    return None


def has_flatpak():
    return bool(shutil.which("flatpak"))


def _search_native(mgr, kw):
    out = []
    if mgr in ("dnf5", "dnf"):
        p = run([mgr, "-q", "repoquery", "--available", "--arch=x86_64,noarch",
                 "--queryformat", "%{name}\t%{evr}\t%{summary}\n", f"*{kw}*"], timeout=180)
        seen = set()
        for line in p.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2 or parts[0] in seen:
                continue
            seen.add(parts[0])
            out.append({"name": parts[0], "id": parts[0],
                        "version": re.sub(r"^\d+:", "", parts[1]),
                        "summary": parts[2] if len(parts) > 2 else "", "source": "native"})
    elif mgr == "apt":
        p = run(["apt-cache", "search", kw], timeout=120)
        for line in p.stdout.splitlines():
            name, sep, summary = line.partition(" - ")
            if name and sep:
                out.append({"name": name.strip(), "id": name.strip(), "version": "",
                            "summary": summary.strip(), "source": "native"})
    elif mgr == "pacman":
        helper = aur_helper()
        p = run(([helper] if helper else ["pacman"]) + ["-Ss", kw], timeout=180)
        for line in p.stdout.splitlines():
            if line[:1] not in ("", " ") and "/" in line:
                head = line.split()
                name = head[0].split("/", 1)[1]
                out.append({"name": name, "id": name,
                            "version": head[1] if len(head) > 1 else "",
                            "summary": "", "source": "native"})
            elif line.startswith(" ") and out and not out[-1]["summary"]:
                out[-1]["summary"] = line.strip()
    return out


def _search_flatpak(kw):
    if not has_flatpak():
        return []
    p = run(["flatpak", "search", "--columns=name,application,version,description", kw], timeout=180)
    rows, seen = [], set()
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1] or parts[1] in seen:
            continue
        seen.add(parts[1])
        rows.append({"name": parts[0], "id": parts[1],
                     "version": parts[2] if len(parts) > 2 else "",
                     "summary": parts[3] if len(parts) > 3 else "", "source": "flatpak"})
    return rows


def pkg_search(kw, source="all"):
    mgr = native_tool()
    rows = []
    if source in ("all", "native") and mgr:
        rows += _search_native(mgr, kw)
    if source in ("all", "flatpak"):
        rows += _search_flatpak(kw)
    low = kw.lower()
    rows.sort(key=lambda r: (0 if r["name"].lower().startswith(low) else 1,
                             len(r["name"]), r["name"].lower()))
    return rows


def _installed_native(mgr):
    out = []
    if mgr in ("dnf5", "dnf"):
        p = run(["rpm", "-qa", "--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{SUMMARY}\n"], timeout=120)
        for line in p.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                out.append({"name": parts[0], "id": parts[0], "version": parts[1],
                            "summary": parts[2] if len(parts) > 2 else "", "source": "native"})
    elif mgr == "apt":
        p = run(["dpkg-query", "-W", "-f=${Package}\t${Version}\t${binary:Summary}\n"], timeout=120)
        for line in p.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                out.append({"name": parts[0], "id": parts[0], "version": parts[1],
                            "summary": parts[2] if len(parts) > 2 else "", "source": "native"})
    elif mgr == "pacman":
        p = run(["pacman", "-Q"], timeout=120)
        for line in p.stdout.splitlines():
            parts = line.split()
            if parts:
                out.append({"name": parts[0], "id": parts[0],
                            "version": parts[1] if len(parts) > 1 else "",
                            "summary": "", "source": "native"})
    return out


def _installed_flatpak():
    if not has_flatpak():
        return []
    p = run(["flatpak", "list", "--app", "--columns=application,name,version"], timeout=120)
    out = []
    for line in p.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0]:
            out.append({"name": parts[1], "id": parts[0], "version": parts[2] if len(parts) > 2 else "",
                        "summary": parts[0], "source": "flatpak"})
    return out


def pkg_installed(source="all"):
    mgr = native_tool()
    rows = []
    if source in ("all", "native") and mgr:
        rows += _installed_native(mgr)
    if source in ("all", "flatpak"):
        rows += _installed_flatpak()
    rows.sort(key=lambda r: (r["source"], r["name"].lower()))
    return rows


def can_root():
    return os.geteuid() == 0 or run(["sudo", "-n", "true"]).returncode == 0


def _flatpak_cmd(*args):
    """有 root 就走系统级（对本机所有用户可见），否则退回用户级。"""
    scope = ["--system"] if can_root() else ["--user"]
    return ["flatpak", args[0], *scope, *args[1:]]


def guess_source(target):
    """按形状猜来源：org.gnome.Calculator 这种三段以上带点是 flatpak，其余当原生包名。"""
    if has_flatpak() and re.match(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+){2,}$", target):
        return "flatpak"
    return "native"


def pkg_command(action, target, source):
    """把动作翻译成一条命令；返回 (cmd, need_root)。"""
    mgr = native_tool()
    if source == "native":
        if mgr in ("dnf5", "dnf"):
            table = {"install": [mgr, "-y", "install"], "remove": [mgr, "-y", "remove"],
                     "update": [mgr, "-y", "upgrade"], "refresh": [mgr, "-y", "makecache"]}
            return table[action] + ([target] if action in ("install", "remove") else []), True
        if mgr == "apt":
            table = {"install": ["apt-get", "-y", "install"], "remove": ["apt-get", "-y", "remove"],
                     "update": ["apt-get", "-y", "upgrade"], "refresh": ["apt-get", "update"]}
            return table[action] + ([target] if action in ("install", "remove") else []), True
        if mgr == "pacman":
            helper = aur_helper()
            if action == "install" and helper:
                return [helper, "-S", "--noconfirm", target], True
            table = {"install": ["pacman", "-S", "--noconfirm"], "remove": ["pacman", "-Rns", "--noconfirm"],
                     "update": ["pacman", "-Syu", "--noconfirm"], "refresh": ["pacman", "-Sy"]}
            return table[action] + ([target] if action in ("install", "remove") else []), True
        raise RuntimeError("本机没有可用的原生包管理器")
    if source == "flatpak":
        if not has_flatpak():
            raise RuntimeError("本机没有 flatpak")
        if action == "install":
            return _flatpak_cmd("install", "-y", "--noninteractive", "flathub", target), can_root()
        if action == "remove":
            return _flatpak_cmd("uninstall", "-y", "--noninteractive", target), can_root()
        if action == "update":
            return _flatpak_cmd("update", "-y", "--noninteractive"), can_root()
        if action == "refresh":
            return _flatpak_cmd("update", "--appstream"), can_root()
    raise RuntimeError(f"不支持 {source}/{action}")


def cmd_pkgs(settings, args):
    """系统软件：search / installed / install / remove / update / refresh。"""
    act, target, src = args.action, args.target, args.source
    if act == "search":
        if not target:
            print("要搜什么？sideup pkgs search <关键词>", file=sys.stderr)
            return 2
        rows = pkg_search(target, src)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for r in rows:
                print(f"{r['name']:<40} {r['version']:<22} {r['source']:<8} {r['summary']}")
            print(f"共 {len(rows)} 条（后端：{native_tool() or '无原生'} / "
                  f"{'flatpak' if has_flatpak() else '无 flatpak'}）", file=sys.stderr)
        return 0
    if act == "installed":
        rows = pkg_installed(src)
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for r in rows:
                print(f"{r['name']:<40} {r['version']:<24} {r['source']}")
            print(f"共 {len(rows)} 项", file=sys.stderr)
        return 0

    if act in ("install", "remove") and src == "all":
        if not target:
            print(f"{act} 要给个软件名或 flatpak 应用 ID", file=sys.stderr)
            return 2
        src = guess_source(target)
    sources = [src] if src in ("native", "flatpak") else \
        [s for s in ("native", "flatpak") if s == "native" or has_flatpak()]
    rc = 0
    for s in sources:
        try:
            cmd, need_root = pkg_command(act, target, s)
        except RuntimeError as e:
            print(f"  跳过 {s}：{e}", file=sys.stderr)
            rc = 1
            continue
        if args.dry_run:
            print(f"  会执行：{'sudo ' if need_root else ''}{' '.join(cmd)}")
            continue
        print(f"── {s}：{' '.join(cmd)}")
        p = run_as_root(cmd) if need_root else run(cmd, timeout=1800)
        if p is None:
            return 1
        out = ((p.stdout or "") + (p.stderr or "")).strip()
        if out:
            print(out)
        if p.returncode != 0:
            rc = p.returncode
    return rc


# ---------- 无人值守 ----------
def log(msg):
    """带时间戳打一行，systemd 收进 journal；手动跑也看得出先后顺序。"""
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}", flush=True)


def notify(summary, body=""):
    if not shutil.which("notify-send"):
        return
    try:
        run(["notify-send", "-a", "sideup", "-u", "normal", summary, body], timeout=10)
    except Exception:
        pass


def user_idle_seconds():
    """用户离开多久（秒）。取 loginctl 的 IdleHint；取不到就当人在电脑前。"""
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return 0
    p = run(["loginctl", "show-user", user, "--value",
             "-p", "IdleHint", "-p", "IdleSinceHint"], timeout=10)
    vals = [v.strip() for v in (p.stdout or "").splitlines() if v.strip()]
    if p.returncode != 0 or len(vals) < 2 or vals[0] != "yes":
        return 0
    try:
        since = int(vals[1]) / 1_000_000
    except ValueError:
        return 0
    return max(0, int(datetime.now().timestamp() - since))


def idle_gate(settings):
    """能不能现在装。判据和原来那套 shell 一致：
    离开 ≥ idle_min_seconds，或 1 分钟负载低于 load_quiet，就算系统闲着；
    负载高于 load_busy 一律不装。"""
    idle_min = int(settings.get("idle_min_seconds", 300))
    load_busy = float(settings.get("load_busy", 1.5))
    load_quiet = float(settings.get("load_quiet", 0.4))
    load = os.getloadavg()[0]
    if load > load_busy:
        return False, f"1 分钟负载 {load:.2f} 高于 {load_busy}"
    idle = user_idle_seconds()
    if idle >= idle_min:
        return True, f"已空闲 {idle // 60} 分钟"
    if load < load_quiet:
        return True, f"负载 {load:.2f} 低于 {load_quiet}"
    return False, f"人在用（空闲 {idle} 秒，负载 {load:.2f}）"


def mark_pending(key, version):
    state = load_state()
    entry = state.setdefault(key, {})
    pending = entry.get("pending") or {}
    if not pending:
        entry["pending"] = {"version": version,
                            "since": datetime.now().isoformat(timespec="seconds")}
    else:
        pending["version"] = version
    save_state(state)


def pending_days(key):
    since = (load_state().get(key, {}).get("pending") or {}).get("since")
    if not since:
        return 0.0
    try:
        return (datetime.now() - datetime.fromisoformat(since)).total_seconds() / 86400
    except ValueError:
        return 0.0


def clear_pending(key):
    state = load_state()
    entry = state.get(key)
    if entry and entry.pop("pending", None) is not None:
        save_state(state)


def cmd_autoupdate(settings, args):
    """没人看着也能装：系统闲着就装，忙着先挂起，挂太久就在低负载时强装。"""
    st = settings.get("settings", {})
    force_days = float(st.get("pending_force_days", 3))
    load_busy = float(st.get("load_busy", 1.5))

    did, left, rc = [], [], 0
    for key, app in collect(settings, args.apps):
        name = app.get("name", key)
        if app.get("auto_install", True) is False:
            log(f"[{name}] 配置了 auto_install = false，不自动装")
            continue
        try:
            info = check_one(key, app)
        except Exception as e:
            log(f"[{name}] 检查失败：{e}")
            rc = 1
            continue
        status = info["status"]
        if status == "已最新" or status.startswith("由系统源管理"):
            clear_pending(key)
            continue
        if status.startswith("出错"):
            log(f"[{name}] {status}")
            rc = 1
            continue

        ok, why = idle_gate(st)
        if args.force:
            ok, why = True, "指定了 --force"
        elif not ok and pending_days(key) >= force_days and os.getloadavg()[0] <= load_busy:
            ok, why = True, f"挂起已 {pending_days(key):.1f} 天，低负载时强装"
        if not ok:
            mark_pending(key, info["latest"])
            log(f"[{name}] {info['current'] or '未安装'} → {info['latest']}，{why}，挂起等空闲")
            left.append(name)
            rc = 10
            continue

        fname = os.path.basename(info["url"].split("?")[0]) or "package.pkg"
        log(f"[{name}] {info['current'] or '未安装'} → {info['latest']}（{why}），开始下载")
        if args.dry_run:
            log(f"[{name}] dry-run：{info['url']}")
            continue
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / fname
            if not download(info["url"], dest, app):
                log(f"[{name}] 下载或自检没通过，本次跳过")
                rc = 1
                continue
            if not install_file(dest, app, allow_pkexec=False):
                log(f"[{name}] 安装失败：无人值守不弹授权框，要求该用户 sudo -n 可用")
                rc = 1
                continue
        new = installed_version(app) or "?"
        clear_pending(key)
        did.append(f"{name} → {new}")
        log(f"[{name}] 完成，当前版本 {new}")

    if did:
        notify(f"已自动更新 {len(did)} 个应用", "；".join(did))
    if left:
        log(f"待装：{'、'.join(left)}。系统空闲后会自动安装")
    if not did and not left:
        # 无事可做也要留一行，否则 journalctl 里看不到这轮跑过没有
        log("检查完成：没有需要安装的更新")
    return rc


# ---------- 命令 ----------
def gh_token():
    if not shutil.which("gh"):
        return None
    p = run(["gh", "auth", "token"], timeout=10)
    return p.stdout.strip() or None


def collect(settings, only=None):
    apps = settings.get("apps", {})
    out = []
    for key, app in apps.items():
        if only and key not in only:
            continue
        app = dict(app)
        st = settings.get("settings", {})
        mirrors = st.get("mirrors")
        if not mirrors and st.get("mirror"):
            mirrors = [st["mirror"]]
        app.setdefault("mirrors", mirrors or [])
        app.setdefault("timeout", settings.get("settings", {}).get("timeout", 25))
        out.append((key, app))
    return out


def cmd_list(settings, args):
    print(f"{'名称':<12} {'本地版本':<22} {'来源':<8} 配置键")
    for key, app in collect(settings):
        cur = installed_version(app) or "-"
        print(f"{app.get('name', key):<12} {cur:<22} {app.get('source', ''):<8} {key}")
    return 0


def apt_managed(pkg):
    """包是否由 apt 源提供（能 apt upgrade）：有 http(s) 源行即为是。"""
    if not pkg:
        return False
    p = run(["apt-cache", "policy", pkg], timeout=20)
    return bool(re.search(r"^\s+\d+\s+https?://", p.stdout, re.M))


def check_one(key, app):
    # 系统商店（apt 源）装的包不掺和，交给 apt 自己
    if app.get("manager", "dpkg") == "dpkg" and app.get("skip_apt_managed", True) \
            and apt_managed(app.get("package", "")):
        return {"key": key, "name": app.get("name", key),
                "current": installed_version(app), "latest": "—",
                "status": "由系统源管理，跳过", "url": ""}
    cur = installed_version(app)
    version, url, filename = resolve(app)
    version = version.strip().rstrip(".")
    state = load_state()
    entry = state.setdefault(key, {})
    entry["last_check"] = datetime.now().isoformat(timespec="seconds")
    entry["latest"] = version

    # 辅助信号：安装包文件本身变了（应对官网只展示三段版本号的站点，如微信）
    blob_changed = False
    if app.get("watch_download"):
        try:
            h, _ = http_head(url)
            stamp = {k: h.get(k) for k in ("ETag", "Last-Modified", "Content-Length")}
            prev = entry.get("download_stamp")
            if prev and prev != stamp:
                blob_changed = True
            entry["download_stamp"] = stamp
        except Exception:
            pass
    save_state(state)

    if not cur:
        return {"key": key, "name": app.get("name", key), "current": None,
                "latest": version, "status": "未安装", "url": url}
    if app.get("version_tracking") == "digest":
        version = "跟随安装包"
        status = "有更新(安装包已变)" if blob_changed else "已最新"
    else:
        newer = ver_cmp(version, cur, app.get("manager", "dpkg")) > 0
        if newer:
            status = "有更新"
        elif blob_changed:
            status = "有更新(安装包已变)"
        else:
            status = "已最新"
    return {"key": key, "name": app.get("name", key), "current": cur,
            "latest": version, "status": status, "url": url}


def cmd_check(settings, args):
    results = []
    for key, app in collect(settings, args.apps):
        try:
            results.append(check_one(key, app))
        except Exception as e:
            results.append({"key": key, "name": app.get("name", key), "current": installed_version(app),
                            "latest": "-", "status": f"出错: {e}", "url": ""})
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(f"{'名称':<12} {'本地':<20} {'最新':<20} 状态")
        for r in results:
            print(f"{r['name']:<12} {r['current'] or '-':<20} {r['latest']:<20} {r['status']}")
    return 10 if any(r["status"].startswith("有更新") for r in results) else 0


def cmd_update(settings, args):
    rc = 0
    for key, app in collect(settings, args.apps):
        name = app.get("name", key)
        try:
            info = check_one(key, app)
        except Exception as e:
            print(f"[{name}] 检查失败：{e}")
            rc = 1
            continue
        if info["status"] == "由系统源管理，跳过":
            print(f"[{name}] 由系统源管理，跳过（交给 apt 升级）")
            continue
        if info["status"] == "已最新" and not args.force:
            print(f"[{name}] 已是最新 {info['current']}")
            continue
        if info["status"] == "出错" or info["status"].startswith("出错"):
            print(f"[{name}] 跳过：{info['status']}")
            rc = 1
            continue
        print(f"[{name}] {info['current'] or '未安装'} → {info['latest']}")
        if args.dry_run:
            print(f"   下载地址：{info['url']}")
            continue
        if not args.yes:
            ans = input("   现在更新? [y/N] ").strip().lower()
            if ans not in ("y", "yes"):
                continue
        fname = os.path.basename(info["url"].split("?")[0]) or "package.deb"
        if args.download_only:
            ddir = Path(settings.get("settings", {}).get("download_dir", "/tmp"))
            ddir.mkdir(parents=True, exist_ok=True)
            dest = ddir / fname
            if download(info["url"], dest, app):
                print(f"[{name}] 已下载并自检通过：{dest}")
            else:
                print(f"[{name}] 下载失败")
                rc = 1
            continue
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / fname
            if not download(info["url"], dest, app):
                print(f"[{name}] 下载失败")
                rc = 1
                continue
            if not install_file(dest, app):
                print(f"[{name}] 安装失败")
                rc = 1
                continue
        new = installed_version(app) or "?"
        print(f"[{name}] 完成，当前版本 {new}")
    return rc


# ---------- 搜索 / 发现 / 添加 ----------
CATALOG_PATHS = (Path("/usr/share/sideup/catalog.toml"), Path("/usr/local/share/sideup/catalog.toml"))


def load_catalog():
    for p in CATALOG_PATHS:
        if p.exists():
            with p.open("rb") as f:
                return tomllib.load(f).get("items", [])
    return []


def api_headers():
    token = os.environ.get("GITHUB_TOKEN") or gh_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def gh_search(kw, limit=8):
    q = urllib.parse.quote(f"{kw} in:name")
    data = json.loads(http_get(
        f"https://api.github.com/search/repositories?q={q}&sort=stars&per_page={limit}",
        headers=api_headers()))
    return [it["full_name"] for it in data.get("items", [])]


def cmd_search(settings, args):
    kw = args.keyword.lower()
    results = []
    for it in load_catalog():
        hay = " ".join(str(it.get(k, "")) for k in ("name", "package", "github")).lower()
        if kw in hay:
            results.append({"name": it["name"], "source": it.get("kind", ""),
                            "package": it.get("package", ""),
                            "url": it.get("url") or f"https://github.com/{it['github']}"})
    if args.github and not args.local:
        try:
            for full in gh_search(args.keyword):
                results.append({"name": full.split("/")[-1], "source": "github",
                                "package": "", "url": f"https://github.com/{full}"})
        except Exception as e:
            print(f"GitHub 搜索失败：{e}", file=sys.stderr)
    if args.json:
        seen, uniq = set(), []
        for r in results:
            if r["url"] in seen:
                continue
            seen.add(r["url"])
            uniq.append(r)
        print(json.dumps(uniq, ensure_ascii=False, indent=2))
    else:
        seen = set()
        for r in results:
            if r["url"] in seen:
                continue
            seen.add(r["url"])
            print(f"{r['name']:<20} {r['source']:<8} {r['url']}")
    return 0


def cmd_discover(settings, args):
    """内置目录里已装、但还没写进配置的软件。"""
    configured = {a.get("package") for a in settings.get("apps", {}).values()}
    out = []
    for it in load_catalog():
        pkg = it.get("package")
        if not pkg or pkg in configured:
            continue
        v = run(["dpkg-query", "-W", "-f=${Version}", pkg]).stdout.strip()
        if v:
            out.append({"name": it["name"], "package": pkg, "version": v,
                        "url": it.get("url") or f"https://github.com/{it['github']}"})
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for r in out:
            print(f"{r['name']:<16} {r['version']:<20} {r['url']}")
    return 0


def find_deb_links(page_url):
    html = http_get(page_url, timeout=30).decode("utf-8", "ignore")
    links = re.findall(r'https?://[^"\'\s<>]+?\.(?:deb|rpm)(?:\?[^"\'\s<>]*)?', html)
    seen, out = set(), []
    for u in links:
        u = u.rstrip("\\")
        if u not in seen:
            seen.add(u)
            out.append(u)
    pref = host_pkg_type()
    out.sort(key=lambda u: (0 if re.search(r"(amd64|x86_64)", u) else 1,
                            0 if u.split("?")[0].endswith("." + pref) else 1,
                            len(u)))
    return out


def guess_from_filename(url):
    name = os.path.basename(url.split("?")[0])
    # 两种命名都认：wechat_4.1.13_amd64.deb（下划线）和
    # MusicFree-1.0.0-linux-amd64.rpm（连字符 + linux- 段，Electron 应用常见）
    m = re.match(r"(.+?)[_-]([0-9][^_/]*?)[_-](?:linux[_-])?"
                 r"(amd64|x86_64|arm64|aarch64|i386|all|noarch)\.(deb|rpm)$", name)
    if m:
        return m.group(1).lower(), m.group(2), m.group(4)
    return None, None, ("rpm" if name.endswith(".rpm") else "deb")


def version_regex_for(url, version):
    """把下载 URL 里的版本号替换成捕获组，升级后仍能匹配。"""
    if not version or version not in url:
        return None
    return url.replace(version, r"([0-9]+(?:\.[0-9]+)+)", 1)


def build_entry(url, name=None, pick=0):
    """根据 URL 推断出一条应用定义。"""
    m = re.match(r"https?://github\.com/([^/]+)/([^/]+?)/?$", url)
    if m:
        repo = f"{m.group(1)}/{m.group(2)}"
        data = json.loads(http_get(f"https://api.github.com/repos/{repo}/releases/latest",
                                   headers=api_headers()))
        tag = data.get("tag_name", "")
        assets = [a for a in data.get("assets", []) if a["name"].endswith((".deb", ".rpm"))]
        if not assets:
            raise RuntimeError("该仓库最新版没有 deb/rpm 资产")
        pref = host_pkg_type()
        assets.sort(key=lambda a: (0 if re.search(r"(amd64|x86_64)", a["name"]) else 1,
                                   0 if a["name"].endswith("." + pref) else 1))
        asset = assets[pick] if pick < len(assets) else assets[0]
        if not asset["name"].endswith("." + pref):
            print(f"  提示：本机是 {pref} 系，这个仓库也有 {pref} 包；"
                  f"--pick {pick} 选到的是 {asset['name'].split('.')[-1]}", file=sys.stderr)
            for i, a in enumerate(assets):
                print(f"    [{i}] {a['name']}", file=sys.stderr)
        ver = tag[1:] if tag.startswith("v") else tag
        pkg, v2, kind = guess_from_filename(asset["browser_download_url"])
        pkg = pkg or repo.split("/")[-1]
        entry = {"name": name or pkg, "manager": "dpkg" if kind == "deb" else "rpm",
                 "package": pkg, "type": kind, "source": "github", "repo": repo,
                 "asset": asset["name"].replace(ver, "{version}", 1)}
        if tag.startswith("v"):
            entry["tag_prefix"] = "v"
        return entry, asset["browser_download_url"]

    if url.endswith((".deb", ".rpm")):
        pkg, ver, kind = guess_from_filename(url)
        entry = {"name": name or pkg or "unknown", "manager": "dpkg" if kind == "deb" else "rpm",
                 "package": pkg or "unknown", "type": kind, "source": "static",
                 "download": url, "watch_download": True}
        rx = version_regex_for(url, ver)
        if rx:
            entry["version_pattern"] = rx
        return entry, url

    links = find_deb_links(url)
    if not links:
        raise RuntimeError("页面里没找到 deb/rpm 下载链接")
    target = links[pick] if pick < len(links) else links[0]
    pkg, ver, kind = guess_from_filename(target)
    entry = {"name": name or pkg or "unknown", "manager": "dpkg" if kind == "deb" else "rpm",
             "package": pkg or "unknown", "type": kind, "source": "page",
             "page": url, "download": target, "version_from": "url", "watch_download": True}
    rx = version_regex_for(target, ver)
    if rx:
        entry["version_pattern"] = rx
    else:
        # 链接里没有版本号：退化为只看安装包是否变动
        entry["source"] = "static"
        entry.pop("download_pattern", None)
        entry.pop("version_from", None)
        entry["version_tracking"] = "digest"
    return entry, target


def write_app(key, entry):
    order = ["name", "manager", "package", "type", "source", "repo", "tag_prefix", "asset",
             "page", "download", "download_pattern", "version_from", "version_pattern",
             "watch_download", "version_tracking", "sign", "mirror"]
    lines = [f"\n[apps.{key}]"]
    for k in order:
        if k not in entry:
            continue
        v = entry[k]
        if isinstance(v, bool):
            lines.append(f"{k} = {'true' if v else 'false'}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k} = {v}")
        else:
            lines.append(f"{k} = {json.dumps(str(v), ensure_ascii=False)}")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def cmd_remove(settings, args):
    """取消管理（默认）/ 连软件包一起卸载（--purge）。"""
    apps = settings.get("apps", {})
    key = args.key
    if key not in apps:
        hits = [k for k, v in apps.items() if key in (v.get("name"), v.get("package"))]
        if len(hits) != 1:
            print(f"配置里没有 {key}" + (f"，匹配到多个：{', '.join(hits)}" if hits else ""),
                  file=sys.stderr)
            return 1
        key = hits[0]
    app = apps[key]
    label = app.get("name") or app.get("package") or key
    if not args.yes:
        act = "移除并卸载软件包" if args.purge else "从管理里移除（软件保留）"
        if input(f"{act}：{label}？[y/N] ").strip().lower() not in ("y", "yes"):
            print("已取消")
            return 1
    CONFIG.write_text(strip_app_section(CONFIG.read_text(encoding="utf-8"), key), encoding="utf-8")
    print(f"已从管理里移除：{label}（配置键 {key}）")
    if args.purge:
        if uninstall_package(app):
            print("已卸载软件包")
        else:
            print("软件包没卸掉，见上面的输出", file=sys.stderr)
            return 1
    return 0


def cmd_add(settings, args):
    url = args.url.strip()
    try:
        entry, target = build_entry(url, args.name, args.pick)
    except Exception as e:
        print(f"添加失败：{e}", file=sys.stderr)
        return 1

    # 本机没有对应工具就别写进配置：deb 规则在 rpm 机器上查版本、自检、安装全废
    need = "dpkg-deb" if entry["type"] == "deb" else "rpm"
    if not shutil.which(need):
        print(f"添加失败：本机是 {host_pkg_type()} 系，没有 {need}，"
              f"既装不了也查不了 {entry['type']} 包", file=sys.stderr)
        print("换个类型的安装包再加：按上面候选的序号用 --pick N 选", file=sys.stderr)
        return 1

    td_ctx = None
    dest = None
    if args.install:
        st = settings.get("settings", {})
        mirrors = st.get("mirrors")
        if not mirrors and st.get("mirror"):
            mirrors = [st["mirror"]]
        entry.setdefault("mirrors", mirrors or [])
        td_ctx = tempfile.TemporaryDirectory()
        dest = Path(td_ctx.name) / (os.path.basename(target.split("?")[0]) or "package.deb")
        print(f"  下载中：{target}")
        if not download(target, dest, entry):
            print("下载失败或自检不通过", file=sys.stderr)
            td_ctx.cleanup()
            return 1

    # 下载下来的包最有发言权：文件名可能只写产品名（MusicFree、WeChatLinux），
    # 一律从包里读真实包名，避免 sideup 拿错名字去 rpm -q 而永远"未安装"。
    pkg = args.package
    if not pkg and dest:
        if str(dest).endswith(".deb") and shutil.which("dpkg-deb"):
            pkg = run(["dpkg-deb", "-f", str(dest), "Package"]).stdout.strip()
        elif str(dest).endswith(".rpm") and shutil.which("rpm"):
            r = run(["rpm", "-qp", "--qf", "%{NAME}", str(dest)])
            pkg = r.stdout.strip() if r.returncode == 0 else ""
    if pkg:
        entry["package"] = pkg
        if not args.name:
            entry["name"] = pkg
    elif entry["package"] == "unknown":
        print("无法确定包名：用 --package 指定，或加 --install 让程序下载后识别", file=sys.stderr)
        if td_ctx:
            td_ctx.cleanup()
        return 1

    if args.dry_run:
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        print(f"  下载：{target}")
        print("（--dry-run：没写配置，也没安装）")
        if td_ctx:
            td_ctx.cleanup()
        return 0

    key = re.sub(r"[^a-z0-9]+", "_", entry["package"].lower()).strip("_") or "app"
    if key in settings.get("apps", {}) and not args.force:
        print(f"配置里已经有 {key}，要覆盖请加 --force", file=sys.stderr)
        if td_ctx:
            td_ctx.cleanup()
        return 1

    write_app(key, entry)
    print(f"已添加：{entry['name']}（配置键 {key}）")
    print(f"  包名：{entry['package']}　来源：{entry['source']}")
    print(f"  下载：{target}")
    if not args.install and not installed_version(entry):
        print(f"  注意：本机查不到包名 {entry['package']}；若实际包名不同，"
              f"用 --install 从包里读，或 --package 指定后加 --force 重加")

    if args.install and dest:
        app = dict(entry)
        st = settings.get("settings", {})
        mirrors = st.get("mirrors")
        if not mirrors and st.get("mirror"):
            mirrors = [st["mirror"]]
        app.setdefault("mirrors", mirrors or [])
        if not install_file(dest, app):
            print("安装失败", file=sys.stderr)
            td_ctx.cleanup()
            return 1
        print(f"已安装：{installed_version(app) or '?'}（以后 sideup check 会跟踪它）")
        td_ctx.cleanup()
    return 0


def main():
    ap = argparse.ArgumentParser(prog="sideup", description="更新官方源之外的 deb/rpm 包")
    ap.add_argument("-c", "--config", help="配置文件路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="列出已配置的应用")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("check", help="检查更新")
    p.add_argument("apps", nargs="*")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("update", help="检查并更新")
    p.add_argument("apps", nargs="*")
    p.add_argument("--dry-run", action="store_true", help="只显示要做什么")
    p.add_argument("--yes", action="store_true", help="不逐个确认")
    p.add_argument("--force", action="store_true", help="已最新也重装")
    p.add_argument("--download-only", action="store_true", help="只下载并自检，不安装")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("autoupdate", help="无人值守：系统空闲时自动安装更新")
    p.add_argument("apps", nargs="*")
    p.add_argument("--force", action="store_true", help="忽略空闲判断，立即安装")
    p.add_argument("--dry-run", action="store_true", help="只显示会装什么，不下载")
    p.set_defaults(func=cmd_autoupdate)

    p = sub.add_parser("pkgs", help="系统软件：官方源 + flatpak 的搜索/安装/卸载/更新")
    p.add_argument("action", choices=["search", "installed", "install", "remove", "update", "refresh"])
    p.add_argument("target", nargs="?")
    p.add_argument("--source", default="all", choices=["all", "native", "flatpak"])
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="只打印要执行的命令")
    p.set_defaults(func=cmd_pkgs)

    p = sub.add_parser("remove", help="从管理里移除应用（--purge 连软件包一起卸）")
    p.add_argument("key", help="配置键、应用名或包名")
    p.add_argument("--purge", action="store_true", help="同时卸载已安装的软件包")
    p.add_argument("--yes", action="store_true", help="不询问")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("search", help="搜索内置目录和 GitHub")
    p.add_argument("keyword")
    p.add_argument("--json", action="store_true")
    p.add_argument("--github", action="store_true", default=True)
    p.add_argument("--local", action="store_true", help="只搜内置目录")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("discover", help="找出已安装但未纳入管理的软件")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("add", help="按 URL 添加应用")
    p.add_argument("url")
    p.add_argument("--name")
    p.add_argument("--pick", type=int, default=0, help="页面里有多个安装包时选第几个(从0开始)")
    p.add_argument("--package", help="文件名里读不出包名时手动指定")
    p.add_argument("--install", action="store_true", help="添加后立即下载安装")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_add)

    args = ap.parse_args()
    global CONFIG
    if args.config:
        CONFIG = Path(args.config)
    settings = load_config()
    if args.cmd in ("update", "add", "autoupdate") and not shutil.which("aria2c"):
        how = "sudo dnf install aria2" if shutil.which("dnf") else "sudo apt install aria2"
        print(f"提示：未安装 aria2c，下载会退化为单线程。{how}", file=sys.stderr)
    if args.cmd in ("check", "update", "add", "autoupdate"):
        with single_instance():
            sys.exit(args.func(settings, args))
    sys.exit(args.func(settings, args))


if __name__ == "__main__":
    main()
