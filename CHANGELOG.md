# 变更记录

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
