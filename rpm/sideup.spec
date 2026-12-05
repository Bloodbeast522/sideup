Name:           sideup
Version:        %{ver}
Release:        1
Summary:        更新官方源之外的 deb/rpm 软件
License:        MIT
BuildArch:      noarch
Requires:       python3 >= 3.8
Requires:       curl
# 图形界面 sideup-gui 直接用 PyGObject；只在 Debian 侧写 Recommends 的话，
# Fedora 默认不装，一启动就是 ImportError。
Requires:       python3-gobject

%description
sideup 用一个引擎加若干应用定义，检查、下载、校验并安装那些不在
apt/flatpak 源里的 deb/rpm 包（如微信、WPS、Joplin）。提供命令行
sideup 与图形界面 sideup-gui。

%prep

%build

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}/usr/bin
mkdir -p %{buildroot}/usr/share/applications
mkdir -p %{buildroot}/usr/lib/systemd/user
mkdir -p %{buildroot}/usr/share/doc/sideup
mkdir -p %{buildroot}/usr/share/sideup

install -m755 %{src}/sideup.py       %{buildroot}/usr/bin/sideup
install -m755 %{src}/sideup-gui.py   %{buildroot}/usr/bin/sideup-gui
install -m755 %{src}/sideup-notify   %{buildroot}/usr/bin/sideup-notify
install -m755 %{src}/wrappers/wechat-update %{buildroot}/usr/bin/wechat-update
install -m755 %{src}/wrappers/wps-update    %{buildroot}/usr/bin/wps-update
install -m755 %{src}/wrappers/joplin-update %{buildroot}/usr/bin/joplin-update
install -m644 %{src}/share/sideup.desktop            %{buildroot}/usr/share/applications/
for s in 512x512 256x256 128x128 64x64 48x48; do
    mkdir -p %{buildroot}/usr/share/icons/hicolor/$s/apps
    install -m644 %{src}/share/icons/hicolor/$s/apps/sideup.png %{buildroot}/usr/share/icons/hicolor/$s/apps/
done
install -m644 %{src}/share/sideup-check.service      %{buildroot}/usr/lib/systemd/user/
install -m644 %{src}/share/sideup-check.timer        %{buildroot}/usr/lib/systemd/user/
install -m644 %{src}/share/sideup-autoupdate.service %{buildroot}/usr/lib/systemd/user/
install -m644 %{src}/share/sideup-autoupdate.timer   %{buildroot}/usr/lib/systemd/user/
install -m644 %{src}/README.md                       %{buildroot}/usr/share/doc/sideup/
install -m644 %{src}/share/apps.toml.example         %{buildroot}/usr/share/sideup/apps.toml
install -m644 %{src}/share/apps.toml.example.fedora  %{buildroot}/usr/share/sideup/apps.toml.fedora
mkdir -p %{buildroot}/usr/share/sideup/vendor
cp -r %{src}/vendor/tomli %{buildroot}/usr/share/sideup/vendor/

%post
for f in sideup sideup-gui sideup-notify wechat-update wps-update joplin-update; do
    [ -e "/usr/local/bin/$f" ] && rm -f "/usr/local/bin/$f"
done
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi

%files
/usr/bin/sideup
/usr/bin/sideup-gui
/usr/bin/sideup-notify
/usr/bin/wechat-update
/usr/bin/wps-update
/usr/bin/joplin-update
/usr/share/applications/sideup.desktop
/usr/share/icons/hicolor/*/apps/sideup.png
/usr/lib/systemd/user/sideup-check.service
/usr/lib/systemd/user/sideup-check.timer
/usr/lib/systemd/user/sideup-autoupdate.service
/usr/lib/systemd/user/sideup-autoupdate.timer
/usr/share/doc/sideup/README.md
/usr/share/sideup/apps.toml
/usr/share/sideup/apps.toml.fedora
/usr/share/sideup/vendor

%changelog
