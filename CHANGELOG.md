# 变更记录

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
