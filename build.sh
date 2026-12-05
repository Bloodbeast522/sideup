#!/bin/bash
# 构建 sideup 的 deb 和 rpm 包
set -euo pipefail
cd "$(dirname "$0")"

VER="${VER:-}"
REL="${REL:-1}"
PKGROOT=build/stage

# 版本号优先取环境变量，其次从 git tag 推导：
#   正好在 tag 上   -> 1.2.3
#   tag 之后有提交  -> 1.2.3+4.gabc1234（4=距 tag 的提交数）
#   不在 git 仓库里 -> 0.0.0
if [ -z "$VER" ]; then
    if git rev-parse --git-dir >/dev/null 2>&1; then
        base=$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//') || base=""
        VER="${base:-0.0.0}"
        if ! git describe --tags --exact-match >/dev/null 2>&1; then
            ahead=$(git describe --tags --long 2>/dev/null | sed -nE 's/.*-([0-9]+)-g[0-9a-f]+$/\1/p')
            head=$(git rev-parse --short HEAD)
            [ -n "$ahead" ] && VER="${VER}+${ahead}.g${head}"
        fi
    else
        VER=0.0.0
    fi
fi
echo "== 版本 $VER =="

echo "== 清理 =="
rm -rf build dist
mkdir -p "$PKGROOT"/{DEBIAN,usr/bin,usr/share/applications,usr/lib/systemd/user,usr/share/doc/sideup,usr/share/sideup} dist

echo "== 组装文件 =="
install -m755 sideup.py      "$PKGROOT/usr/bin/sideup"
install -m755 sideup-gui.py  "$PKGROOT/usr/bin/sideup-gui"
install -m755 sideup-notify  "$PKGROOT/usr/bin/sideup-notify"
for w in wechat-update wps-update joplin-update; do
    install -m755 "wrappers/$w" "$PKGROOT/usr/bin/$w"
done
install -m644 share/sideup.desktop        "$PKGROOT/usr/share/applications/"
for s in 512x512 256x256 128x128 64x64 48x48; do
    install -d "$PKGROOT/usr/share/icons/hicolor/$s/apps"
    install -m644 "share/icons/hicolor/$s/apps/sideup.png" "$PKGROOT/usr/share/icons/hicolor/$s/apps/"
done
install -m644 share/sideup-check.service  "$PKGROOT/usr/lib/systemd/user/"
install -m644 share/sideup-check.timer    "$PKGROOT/usr/lib/systemd/user/"
install -m644 share/sideup-autoupdate.service "$PKGROOT/usr/lib/systemd/user/"
install -m644 share/sideup-autoupdate.timer   "$PKGROOT/usr/lib/systemd/user/"
install -m644 README.md                  "$PKGROOT/usr/share/doc/sideup/"
install -m644 share/apps.toml.example     "$PKGROOT/usr/share/sideup/apps.toml"
install -m644 share/apps.toml.example.fedora "$PKGROOT/usr/share/sideup/apps.toml.fedora"
# 自带 tomli：Python 3.10 及更老（Ubuntu 22.04、麒麟 V10、UOS）没有 tomllib
mkdir -p "$PKGROOT/usr/share/sideup/vendor"
cp -r vendor/tomli "$PKGROOT/usr/share/sideup/vendor/"

sed "s/@VERSION@/$VER/" debian/control.in > "$PKGROOT/DEBIAN/control"
install -m755 debian/postinst "$PKGROOT/DEBIAN/postinst"
echo "/usr/share/sideup/apps.toml" > "$PKGROOT/DEBIAN/conffiles" || true

echo "== 构建 deb =="
if command -v dpkg-deb >/dev/null 2>&1; then
    # -Zgzip：老 dpkg（麒麟 V10 / UOS 的 1.19）不认 zstd，gzip 才能装
    dpkg-deb -Zgzip --build --root-owner-group "$PKGROOT" "dist/sideup_${VER}_all.deb"
    dpkg-deb --info "dist/sideup_${VER}_all.deb" 2>/dev/null | head -12 || true
else
    # rpm 系机器上没有 dpkg-deb：只出 rpm，deb 交给 CI（ubuntu）出
    echo "跳过 deb：未安装 dpkg-deb（rpm 系机器正常，deb 由 CI 构建）"
fi

if command -v rpmbuild >/dev/null 2>&1; then
    echo "== 构建 rpm =="
    rpmbuild -bb --define "_topdir $PWD/build/rpm" \
             --define "ver $VER" --define "src $PWD" rpm/sideup.spec >/tmp/sideup-rpm.log 2>&1 \
        || { echo "rpm 构建失败，日志：/tmp/sideup-rpm.log"; tail -20 /tmp/sideup-rpm.log; exit 1; }
    cp build/rpm/RPMS/noarch/*.rpm dist/
else
    echo "跳过 rpm：未安装 rpmbuild（sudo apt install rpm）"
fi

echo "== 产物 =="
ls -lh dist/
