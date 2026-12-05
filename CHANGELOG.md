# 变更记录

## 1.5.3

- 图标去掉“走？”文字，只留狗头：改用 `图标/源图_doge微信原图.png`（无字原图）按内容
  自动裁成正方形重新出 48/64/128/256/512 五档，不再用带字的矢量导出图

## 1.5.2

- 换图标：用 BYD 车控那个「狗子」图标（来自 `~/桌面/BYD车控/图标/狗子图标_矢量_最终.png`），
  打包 48/64/128/256/512 五档进 `hicolor`，桌面条目 `Icon=sideup`，postinst 刷新图标缓存

## 1.5.1

- 能在老系统上装：`.deb` 改用 **gzip** 压缩（老 dpkg 1.19，如麒麟 V10 / UOS，不认 zstd）
- Python 降到 **3.8+**：包里自带纯 Python 的 `tomli`，Python < 3.11（没有 `tomllib`）
  时自动从 `/usr/share/sideup/vendor` 加载，不用联网 pip
- 依赖声明同步放宽：`python3 (>= 3.8)` / `Requires: python3 >= 3.8`

## 1.5.0

- 新增 `sideup pkgs`：把「系统软件」纳入同一个工具，一条命令族管官方源与 Flatpak
  - `pkgs search <关键词>` / `pkgs installed` / `pkgs install` / `pkgs remove` /
    `pkgs update` / `pkgs refresh`，`--json` 供界面消费，`--dry-run` 只打印命令
  - 后端自动认发行版：`dnf5`/`dnf`（rpm 系）、`apt-get`/`apt-cache`/`dpkg-query`（deb 系）、
    `pacman`（Arch，装了 `paru`/`yay` 时搜索和安装会连 AUR）
  - Flatpak 有 root 走系统级、没有就退回用户级，不再需要单独一条命令
  - `install`/`remove` 不给 `--source` 时按形状判：`org.gnome.Calculator` 这类三段以上带点
    的当 flatpak，其余当原生包名
  - 提权顺序：免密 `sudo -n` → `pkexec` 图形授权 → 打印手动命令
- sideup-gui 变成三页的软件中心（原「更新器」）：
  - 「我的应用」：sideup 管的非仓库包，新增**卸载**（只取消管理 / 连包一起卸）
  - 「系统软件」：官方源 + Flatpak 搜索、安装、卸载、**刷新列表**（元数据）
  - 「已安装」：原生包与 flatpak 列表、过滤、卸载、一键更新全部
  - 系统关键包（glibc/systemd/kernel/plasma 等）在界面里拒绝卸载，只提示走命令行
  - 界面不再直接调 dnf5/flatpak，全部经 `sideup pkgs`，跨发行版只维护一套逻辑
- 新增 `sideup remove <键|名称|包名>`：从 apps.toml 里整段移除定义，`--purge` 连包卸载

## 1.4.2

- 修 `sideup add` 在 rpm 机器上把包选成 `.deb`：GitHub 资产排序以前写死「.deb 优先」，
  同一仓库同时发 deb 和 rpm 时，Fedora 上会下载 deb，随后撞上没有 `dpkg-deb` 直接抛
  `FileNotFoundError` 栈。现在按本机包类型排序（rpm 系优先 rpm），选中的类型和本机不同
  会列出全部资产和 `--pick` 序号
- 缺工具时给人话：`verify_package` / `install_file` 在没 `dpkg-deb` / `dpkg` 的机器上
  直接说明「校不了/装不了 deb」并返回失败，不再把 Python 栈打给用户
- `add --install` 的下载接上 `[settings] mirrors`：以前只把下载地址给 `download()`，
  没带镜像，国内直连 `github.com` 必然超时，加 `--install` 永远显示「下载失败」
- 文件名解析兼容连字符和 `linux-` 段：`MusicFree-1.0.0-linux-amd64.rpm` 这类
  Electron 风格命名也能认出包名/版本/架构，不再一律回落成 `unknown`
- `add` 下载后一律从包里读真实包名（`rpm -qp` / `dpkg-deb -f`），文件名只是产品名时
  不会拿错包名去查版本；写入后若本机查不到该包名会提示用 `--package` 纠正
- `add --dry-run` 真的只预览：以前这参数根本没被读，加不加都会写配置
- 修 `installed_version` 把 rpm 的「未安装软件包 xxx」当成版本号：Fedora 的 `rpm -q`
  把这句提示写到 stdout，非空就被当成已装版本，未安装的应用于是永远判成「已是最新」
  而不去装。现在按返回码判断（dpkg 同理）
- `build.sh` 在没有 `dpkg-deb` 的机器上只构建 rpm（deb 由 CI 出），Fedora 上可直接打包

## 1.4.0

- 新增 `sideup autoupdate`：无人值守安装。系统闲着才装，忙着先挂起，挂太久在低负载时强装
  - 判据取 `loginctl show-user` 的 IdleHint 和 1 分钟负载，门槛在 `[settings]` 里配：
    `idle_min_seconds` / `load_busy` / `load_quiet` / `pending_force_days`
  - 挂起状态记在 `~/.local/state/sideup/state.json`，装成或版本追平后自动清掉
  - 装完发一条桌面通知；全过程带时间戳输出，`sideup-autoupdate.service` 收进 journal
  - 无人值守时不弹 `pkexec` 授权框：拿不到 `sudo -n` 就只下载不装，并在日志里说明
  - 单个应用可加 `auto_install = false` 退出自动安装，仍参与 `check` 通知
- 新增 `sideup-autoupdate.service` / `sideup-autoupdate.timer`（用户级，每 30 分钟一轮，
  `Persistent=true`，返回码 10 视为正常）

## 1.3.0

- 修 rpm 自检：`rpm -K` 遇到未导入签名的包一律返回非 0（厂商包和 GitHub 包几乎都没签名），
  在 rpm 系发行版上会让每个源都被判"这个源不行"、最后报"下载失败"；改为 `rpm -K --nosignature`
- 修 `sideup-notify` 写死 `/usr/local/bin/sideup`：包内装在 `/usr/bin`，`postinst` 还会删掉
  `/usr/local/bin` 下的副本，于是每日检查把"没有那个文件或目录"当成正常输出、静默报
  "全部已是最新"。改为按 PATH 找 `sideup`，并且检查本身出错时如实报错退出
- 修 GitHub 版本解析：先问 API（`api.github.com` 国内可达），`releases/latest` 的直连
  重定向只作兜底；配置了 `asset` 模板时一律按模板拼资产地址，不再退回按扩展名挑
  （同一项目同时发 deb 和 rpm，按扩展名挑会把 rpm 机器上的包下成 `.deb`）
- rpm 安装改走 `dnf -y install`，有依赖解析和事务回滚；没有 dnf 时才退回 `rpm -Uvh`
- `check` / `update` / `add` 加单实例锁，定时检查和手动更新不再同时下载、同时装
- rpm 依赖补上 `python3-gobject`（原来是 `Recommends`，Fedora 默认不装，`sideup-gui` 直接 ImportError）
- 新增 `share/apps.toml.example.fedora`：六个 rpm 应用的可直接用配置（微信、WPS、
  Super Productivity、Gopeed、Heroic、RustDesk），WPS 的版本正则与防盗链签名按 rpm 包名调好
- aria2c 缺失提示按发行版给命令（`dnf install aria2` / `apt install aria2`）

## 1.2.4

- 版本号从 git tag 自动推导，不再手改 build.sh：在 tag 上得到 `1.2.4`，tag 之后有提交得到 `1.2.4+N.g<hash>`，不在 git 仓库里得到 `0.0.0`，`VER=` 仍可强制覆盖
- CI checkout 改为 `fetch-depth: 0`，浅克隆拿不到 tag 会让版本推导退化

## 1.2.3

- 补 GitHub Actions：语法检查、构建 deb/rpm、装包冒烟测试、产物上传，打 tag 时自动发 Release
- Issues 表单模板（Bug 报告 / 功能请求），关闭空白 issue
- README 补发版流程

## 1.2.2

- 修复打包的 user unit 把 `ExecStart` 写成 `/usr/local/bin/sideup-notify`：postinst 会删掉该脚本，导致每日检查静默 203/EXEC
- postinst 增加迁移逻辑，自动修正已存在的旧用户级副本
- README 移到仓库根目录，rpm spec 与 build.sh 同步改路径

## 1.2.1

- 镜像并发测速与慢速自动换源
- `discover`、`add`、`search` 三个入口
- GTK3 图形界面
- apt 托管的包自动跳过
