# sideup — 一个精简的全能软件中心

官方源之外的 deb/rpm 自动更新 + 系统软件（dnf5/apt/pacman + Flatpak）搜索安装卸载，
一套东西取代 Discover / GNOME Software，还不用背 PackageKit 那套重量级中间层。

装微信、WPS、Joplin 这类"只在自己官网/GitHub Releases 发安装包"的软件,
隔几个月就得手动去官网看一眼有没有新版、再下载、再双击安装。sideup 把这件事
变成一条命令:每个软件一行配置,定时检查、下载前测速、装之前自检。

纯 Python 标准库 + GTK3 图形界面,单文件引擎,无第三方依赖（包里自带 tomli，
Python 3.8+ 都能跑，不需要联网 pip）。
本机是哪个发行版它自己认：rpm 系走 `dnf5`/`dnf`，deb 系走 `apt`，Arch 走 `pacman`
（装了 `paru`/`yay` 顺带连 AUR），Flatpak 始终可用。

## 安装

仓库的 [Releases](../../releases) 里有现成的包:

```
curl -LO https://github.com/Bloodbeast522/sideup/releases/latest/download/sideup_1.5.0_all.deb
sudo dpkg -i sideup_1.5.0_all.deb
systemctl --user enable --now sideup-check.timer    # 每日自动检查
```

Fedora / openSUSE 用 `sideup-1.5.0-1.noarch.rpm`：

```
curl -LO https://github.com/Bloodbeast522/sideup/releases/latest/download/sideup-1.5.0-1.noarch.rpm
sudo dnf install ./sideup-1.5.0-1.noarch.rpm
systemctl --user enable --now sideup-check.timer    # 每日自动检查
```

装完首次运行会从 `/usr/share/sideup/apps.toml`（deb 版示例）生成 `~/.config/sideup/apps.toml`。
**rpm 系发行版换成 rpm 版示例**：包里带了一份 `apps.toml.fedora`，六个应用（微信、WPS、
Super Productivity、Gopeed、Heroic、RustDesk）已按 rpm 包名和资产名调好。

```
mkdir -p ~/.config/sideup
cp /usr/share/sideup/apps.toml.fedora ~/.config/sideup/apps.toml
sideup check
```

自己写 rpm 规则时注意四处：`manager` 和 `type` 都写 `rpm`；`asset` 模板换成 `.rpm` 资产名；
WPS 的 `version_pattern` 要取到 rpm 里的四段版本串（示例是
`wps-office-12.1.2.29183.AK.preread.sw`，多带一段就永远判"有更新"）；微信直链换成
`WeChatLinux_x86_64.rpm`。

## 从源码构建

```
./build.sh              # 产出 dist/sideup_<版本>_all.deb 和 dist/sideup-<版本>-1.noarch.rpm
VER=1.3.0 ./build.sh    # 指定版本号
```

构建 deb 只依赖 `dpkg-deb`;构建 rpm 需要 `rpm`(`sudo apt install rpm`)。

## 命令

```
sideup list                  列出配置的应用和本机版本
sideup check                 检查更新(有更新返回码 10)
sideup check --json          机器可读输出
sideup update                检查并逐个询问后更新
sideup update joplin --yes   只更新 Joplin,不逐条确认
sideup update --dry-run      只显示版本和下载地址,不下载
sideup update --download-only  只下载并自检,不安装

sideup search 微信            搜内置目录(不联网也能用)
sideup search chrome          内置目录 + GitHub 一起搜
sideup discover               列出已安装但还没纳入管理的软件
sideup add https://github.com/owner/repo --install
sideup add https://linux.weixin.qq.com/ --package wechat --install
sideup remove joplin                       从管理里移除(软件保留)
sideup remove joplin --purge --yes         移除并卸载软件包
```

## 系统软件（官方源 + Flatpak）

`sideup pkgs` 管的是普通软件：装、卸、搜、刷新，跟 sideup 自己管的非仓库包互不干扰。

```
sideup pkgs search gimp              搜原生源 + Flathub
sideup pkgs search gimp --source native    只搜原生源(apt/dnf/pacman)
sideup pkgs installed                已装列表(原生 + flatpak)
sideup pkgs install gimp             装包名就是原生包
sideup pkgs install org.gnome.Calculator   三段以上带点 → 自动当 flatpak ID
sideup pkgs remove gimp
sideup pkgs update                   一键更新:原生包管理器 + flatpak
sideup pkgs refresh                  刷新元数据(相当于 apt update / makecache / -Sy)
sideup pkgs install foo --dry-run    只打印会执行的命令
```

后端自动选择，不用配置：

| 本机 | 搜索 | 安装 | 卸载 | 全量更新 | 刷新 |
|---|---|---|---|---|---|
| Fedora 等 | `dnf5 repoquery` | `dnf5 install` | `dnf5 remove` | `dnf5 upgrade` | `dnf5 makecache` |
| Debian/Ubuntu | `apt-cache search` | `apt-get install` | `apt-get remove` | `apt-get upgrade` | `apt-get update` |
| Arch | `pacman -Ss`（有 paru/yay 含 AUR） | `pacman -S` / `paru -S` | `pacman -Rns` | `pacman -Syu` | `pacman -Sy` |
| 任意 | `flatpak search` | `flatpak install` | `flatpak uninstall` | `flatpak update` | `flatpak update --appstream` |

`--json` 输出机器可读结果，图形界面就用它。提权顺序：免密 `sudo -n` → `pkexec` 图形授权 →
打印手动命令，不会静默失败。

非交互环境(脚本、CI、agent)里跑 `sideup update` 要带 `--yes`,
否则会在确认提示处等输入。

## 添加一个新软件

三种入口,任选:

1. **搜名字**:`sideup search 微信`,命中内置目录后照抄它给的地址。
2. **贴 GitHub 仓库**:`sideup add https://github.com/owner/repo`
   自动取最新 release、挑 amd64 的 deb/rpm、推断包名。
3. **贴下载页或直链**:`sideup add https://example.com/download`
   自动抓页面里的 deb/rpm 链接;文件名里没有包名时加 `--package 包名`。
   加 `--install` 就下载并安装,一步到位。

添加后写进 `~/.config/sideup/apps.toml`,以后 `sideup check` 自动跟踪。
链接里没有版本号的站点,自动退化为“跟踪安装包变动”(`version_tracking = "digest"`),
文件一变就提示有更新。

不要加 `sudo` 运行:配置文件在你自己家目录,加 sudo 会去找 root 的配置。

## 配置

`~/.config/sideup/apps.toml`,每个应用一节。三种取数方式:

### 1. GitHub Releases

```toml
[apps.obsidian]
name = "Obsidian"
manager = "dpkg"
package = "obsidian"
type = "deb"
source = "github"
repo = "obsidianmd/obsidian-releases"
tag_prefix = "v"
asset = "obsidian_{version}_amd64.deb"    # {version} 会被替换
```

资产文件名里没有版本号就原样写(`asset = "fastfetch-linux-amd64.deb"`);
版本号在文件名里出现两次就写两次(`komi-store_{version}-{version}_amd64.deb`)。

### 2. 厂商下载页(抓版本号和链接)

```toml
[apps.example]
name = "示例"
manager = "dpkg"
package = "example"
type = "deb"
source = "page"
page = "https://example.com/download"
version_pattern = '版本[：: ]*([0-9]+\.[0-9]+\.[0-9]+)'   # 从页面抓版本
download_pattern = 'https?://[^"]*_amd64\.deb'          # 从页面抓下载链接
# 或者 download = "固定地址"
# version_from = "url"                                   # 版本号从下载链接里取
```

页面版本号不全(例如只写到 4.1.13、实际装的是 4.1.13.9)时,加
`watch_download = true`,引擎会额外记住安装包的 Last-Modified/Content-Length,
文件一变就提示"有更新(安装包已变)"。

版本号必须和 `dpkg-query` 读出来的串对得上。本机版本带后缀时
(例如 RaiDrive 的 `2025.12.0-linux`),正则要把后缀一起捕获,
否则引擎永远认为本地版本更新、再也不提示升级。

### 3. 固定地址

```toml
[apps.fixed]
download = "https://example.com/app_1.2.3_amd64.deb"
version_pattern = 'app_([0-9.]+)_amd64'   # 从 URL 里取版本
```

### 其它可选字段

| 字段 | 作用 |
|---|---|
| `manager` | `dpkg`(默认)、`rpm`、`flatpak`、`file` |
| `package` | 已安装包名,用来读本机版本 |
| `sha256` | 下载后校验,填了就一定校验 |
| `sign` | 下载前对 URL 做签名的 shell 片段,`{url}` 会被替换(用于 WPS 这类防盗链) |
| `mirror` | GitHub 加速镜像,默认取 `[settings].mirror` |
| `timeout` | 单次网络超时秒数 |

## 下载镜像

GitHub 直连慢的时候，配置一组镜像：

```toml
[settings]
mirrors = ["https://gh-proxy.com/", "https://ghfast.top/", "https://ghproxy.net/"]
```

下载前会并发测速（各拉 256KB），按速度排序，最快的先用；实测太慢
（低于 20KB/s）或下载不完整会自动换下一个源。测速只对 GitHub 链接做，
厂商直链（微信、WPS）本来就不走镜像。

不想用镜像就把 `mirrors` 删掉或写成 `mirrors = []`。

## 官方商店的软件不掺和

由 apt 源提供、能 `apt upgrade` 的包（比如 curl、firefox），sideup 会直接跳过，
状态显示“由系统源管理”，升级交给系统更新器。判断依据是 `apt-cache policy`
里有没有 http(s) 源行；手工装的 deb 没有源行，照常跟踪。

确实想管，在该应用节里加 `skip_apt_managed = false`。

## 图形界面（软件中心）

`sideup-gui`(菜单里搜“sideup 软件中心”)，GTK3 + PyGObject，三页：

- **我的应用** — sideup 管的非仓库包：检查更新、更新、添加、**卸载**（只取消管理 / 连包一起卸）
- **系统软件** — 原生源 + Flathub 搜索、安装、卸载、**刷新列表**
- **已安装** — 原生包与 flatpak 全量列表、过滤、卸载、**一键更新全部**

所有包操作都由 `sideup pkgs` 落地，界面本身不拼命令，所以换到 Arch/Debian 上界面不用改。
系统关键包（glibc、systemd、kernel、plasma 等）在界面里直接拒绝卸载，只提示去命令行。
耗时操作在线程里跑，界面不卡；下载/安装输出实时流到下方日志。

## 定时检查

`sideup-check.timer` 每天 09:00 跑一次 `sideup check`,有更新弹桌面通知。
只检查不自动装——装包要动系统,留给你决定。

```
systemctl --user list-timers sideup-check.timer
systemctl --user start sideup-check.service     # 立即跑一次
journalctl --user -u sideup-check.service -n 20
```

停用:`systemctl --user disable --now sideup-check.timer`

## 无人值守自动更新

不想每次自己点 `sideup update`，就开这个定时器：

```
systemctl --user enable --now sideup-autoupdate.timer
```

它每 30 分钟跑一次 `sideup autoupdate`，规矩是：

- 系统闲着才装：用户离开 ≥5 分钟，或 1 分钟负载低于 0.4
- 有人用就挂起，等下一轮；挂起超过 3 天，就在低负载时强装
- 负载高于 1.5 一律不装
- 装完弹一条桌面通知，过程写进 `journalctl --user -u sideup-autoupdate`

门槛可以在 `~/.config/sideup/apps.toml` 的 `[settings]` 里调：

```toml
[settings]
idle_min_seconds = 300    # 离开多久算空闲
load_busy = 1.5           # 负载高于此值一律不装
load_quiet = 0.4          # 负载低于此值，即使人在也装
pending_force_days = 3    # 挂起多少天后在低负载时强装
```

某个应用不想自动装，在它那一节加 `auto_install = false`，它只参与 `sideup check` 的通知。

装包要动系统，所以无人值守的前提是这个用户免密 sudo（`sudo -n true` 能过）。
过不了就只下载不安装，日志里写清楚原因，也不会弹授权框卡在那里。

先看它会装什么、不真装：

```
sideup autoupdate --dry-run
```

## 安全边界

- 下载后一律做结构自检(deb 用 `dpkg-deb` 解包,坏包不装)
- 配置了 `sha256` 就严格比对,不符直接拒绝
- 安装走 `sudo -n`,不可用则退回 `pkexec` 图形授权
- 不会静默升级,定时任务只提示

## 已知限制

- 系统软件只做「搜索/装/卸/刷新/全量更新」，不做封面图、评分、分类浏览（那是 AppStream
  的活，Discover 干得更好，需要时留着它）。
- Fedora 上不能直接装 `.deb`：本机没有 dpkg，debian 系的 deb 通道才有意义；跨发行版指的是
  「在哪个系统上就用那个系统自己的包管理器」，不是「一套包通吃所有系统」。
- sideup 自己管的非仓库包与 flatpak 装的同一个软件仍会变成两份副本，按需二选一。
- `discover` 只认内置目录里的软件,输出为空不等于"全部已纳管"。
- 没有全网搜索:内置目录 + GitHub + 你粘贴的网址,冷门国产软件的下载页
  抓不到 deb/rpm 时会直接说"没找到",不猜链接。

## 发版

版本号从 git tag 自动推导，不用手改任何文件：

| 情况 | 推导结果 |
|---|---|
| HEAD 正好在 tag `v1.2.4` 上 | `1.2.4` |
| tag 之后还有 N 个提交 | `1.2.3+N.gabc1234`（开发版） |
| 不在 git 仓库里（源码压缩包） | `0.0.0` |
| 想强制指定 | `VER=1.3.0 ./build.sh` |

发版只需两步：

```
git tag v1.2.4
git push origin main v1.2.4
```

推 tag 后 GitHub Actions 自动构建 deb/rpm、跑冒烟测试、把产物传到对应的 Release。
日常 push 到 main 也会构建，产出带提交号的开发版包，不进 Releases。

## 许可

MIT