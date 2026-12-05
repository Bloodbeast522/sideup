#!/usr/bin/env python3
"""sideup-gui — sideup 的图形界面（GTK3）。

三页：
  我的应用   sideup 管的非仓库 deb/rpm：检查 / 更新 / 卸载（取消管理）
  系统软件   官方源 rpm 与 flathub：搜索 / 安装 / 卸载 / 刷新元数据
  已安装     已装 rpm 与 flatpak：过滤 / 卸载 / 一键更新全部

包管理全部交给 sideup pkgs：本机是哪个发行版就用哪个原生包管理器
（dnf5 / apt / pacman，装了 paru/yay 还会连 AUR），再加 flatpak，
界面只负责显示和触发——不自研依赖解析，也不走 PackageKit，
所以打开和搜索都是亚秒级。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

SIDEUP = shutil.which("sideup") or "/usr/bin/sideup"
WAIT_CURSOR = None

# 让用户在图形界面里点几下就把桌面拆了的包：不给卸，让去命令行
PROTECTED = {
    "glibc", "systemd", "dnf", "dnf5", "rpm", "sudo", "bash", "sh", "coreutils",
    "apt", "dpkg", "pacman", "filesystem", "linux", "linux-firmware", "grub",
    "plasma-desktop", "plasma-workspace", "plasma-workspace-wayland", "kwin",
    "kwin-wayland", "sddm", "sddm-wayland-plasma", "flatpak", "polkit",
    "python3", "grub2-common", "shim-x64", "kernel", "kernel-core", "kernel-modules",
    "NetworkManager", "systemd-udev", "util-linux", "openssh-server",
}


def run(cmd, timeout=120):
    """跑命令，吞掉异常，返回 CompletedProcess（失败时 returncode=-1）。"""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return subprocess.CompletedProcess(cmd, -1, "", str(e))


def sudo_ok():
    return run(["sudo", "-n", "true"], timeout=10).returncode == 0


def priv(cmd):
    """提权前缀：免密 sudo → sudo -n；否则 pkexec 弹图形授权；都没有就原样跑。"""
    cmd = list(cmd)
    if os.geteuid() == 0:
        return cmd
    if sudo_ok():
        return ["sudo", "-n"] + cmd
    if shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return ["pkexec"] + cmd
    return cmd


def run_json(args, timeout=180):
    p = run([SIDEUP, *args], timeout=timeout)
    try:
        return json.loads(p.stdout)
    except Exception:
        return None


# ---------- 后端全部交给 sideup pkgs（本机是哪个发行版它自己认） ----------
def pkg_search(kw, src="all"):
    return run_json(["pkgs", "search", kw, "--json", "--source", src], timeout=180) or []


def pkg_installed():
    return run_json(["pkgs", "installed", "--json"], timeout=180) or []


def protected(name):
    """系统关键包：界面里不给卸，免得点两下把桌面拆了。"""
    return name in PROTECTED or name.startswith(("kernel", "plasma-", "kf6-", "qt6-qt"))


class AddDialog(Gtk.Dialog):
    """搜索 / 粘贴地址 → 选中 → 添加并安装。打开时先列出已装未管的软件。"""

    def __init__(self, parent):
        super().__init__(title="添加软件", transient_for=parent, flags=0)
        self.set_default_size(780, 460)
        self.add_button("关闭", Gtk.ResponseType.CLOSE)
        self.add_button("添加并安装", Gtk.ResponseType.OK)

        box = self.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(8)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("搜软件名，或粘贴下载页 / GitHub 仓库 / .deb 直链")
        self.entry.connect("activate", self.on_search)
        btn = Gtk.Button(label="搜索")
        btn.connect("clicked", self.on_search)
        row.pack_start(self.entry, True, True, 0)
        row.pack_start(btn, False, False, 0)
        box.pack_start(row, False, False, 0)

        self.hint = Gtk.Label(label="正在扫描已安装的软件…", xalign=0)
        box.pack_start(self.hint, False, False, 0)

        self.store = Gtk.ListStore(str, str, str)
        self.view = Gtk.TreeView(model=self.store)
        for i, title in enumerate(["名称", "来源", "地址"]):
            r = Gtk.CellRendererText()
            r.set_property("ellipsize", Pango.EllipsizeMode.END)
            col = Gtk.TreeViewColumn(title, r, text=i)
            col.set_resizable(True)
            col.set_min_width([170, 90, 400][i])
            col.set_fixed_width([170, 90, 400][i])
            col.set_expand(i == 2)
            self.view.append_column(col)
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.view)
        box.pack_start(scroll, True, True, 0)

        self.show_all()
        threading.Thread(target=self._load_discovered, daemon=True).start()

    def selected_url(self):
        model, it = self.view.get_selection().get_selected()
        return model[it][2] if it else None

    def _fill(self, rows, hint):
        self.store.clear()
        for r in rows:
            self.store.append([r.get("name") or r.get("package") or "?",
                               r.get("source") or "已安装", r.get("url", "")])
        self.hint.set_text(f"{hint}：{len(rows)} 条" if rows else
                           "没有结果。可以直接粘贴下载页地址或 GitHub 仓库地址。")

    def _load_discovered(self):
        data = run_json(["discover", "--json"], timeout=60) or []
        GLib.idle_add(self._fill, data, "已安装、未纳入管理")

    def on_search(self, *_):
        kw = self.entry.get_text().strip()
        if not kw:
            return
        if kw.startswith(("http://", "https://")):
            GLib.idle_add(self._fill, [{"name": "直接添加", "source": "url", "url": kw}], "已识别地址")
            return
        self.hint.set_text("搜索中…")

        def work():
            data = run_json(["search", kw, "--json"], timeout=90) or []
            GLib.idle_add(self._fill, data, f"搜索结果（{kw}）")

        threading.Thread(target=work, daemon=True).start()


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="sideup 软件中心")
        self.set_default_size(1020, 680)
        self.key_by_name = {}
        self.busy = False
        self.btns = []

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.props.title = "sideup 软件中心"
        header.props.subtitle = "非仓库包 · 原生源（dnf/apt/pacman）· Flatpak"
        self.set_titlebar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(outer)

        self.notebook = Gtk.Notebook()
        self.notebook.append_page(self._build_sideup_tab(), Gtk.Label(label="我的应用"))
        self.notebook.append_page(self._build_store_tab(), Gtk.Label(label="系统软件"))
        self.notebook.append_page(self._build_installed_tab(), Gtk.Label(label="已安装"))
        outer.pack_start(self.notebook, True, True, 0)

        outer.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)

        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_size_request(-1, 130)
        self.log = Gtk.TextView()
        self.log.set_editable(False)
        self.log.set_cursor_visible(False)
        self.log.set_left_margin(8)
        self.log.set_top_margin(4)
        self.log.set_monospace(True)
        log_scroll.add(self.log)
        outer.pack_start(log_scroll, False, True, 0)

        self.status = Gtk.Label(label="正在检查…", xalign=0)
        for side in ("start", "end", "top", "bottom"):
            getattr(self.status, f"set_margin_{side}")(8)
        outer.pack_start(self.status, False, False, 0)

        self.show_all()
        GLib.idle_add(self.on_check)
        threading.Thread(target=self._scan_unmanaged, daemon=True).start()

    # ---------- 页面 ----------
    def _toolbar(self, box):
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for side in ("start", "end", "top", "bottom"):
            getattr(bar, f"set_margin_{side}")(6)
        box.pack_start(bar, False, False, 0)
        return bar

    def _button(self, bar, label, cb):
        b = Gtk.Button(label=label)
        b.connect("clicked", cb)
        bar.pack_start(b, False, False, 0)
        self.btns.append(b)
        return b

    def _tree(self, titles, widths, multi=False):
        store = Gtk.ListStore(*([str] * len(titles)))
        view = Gtk.TreeView(model=store)
        for i, title in enumerate(titles):
            r = Gtk.CellRendererText()
            r.set_property("ellipsize", Pango.EllipsizeMode.END)
            if i == 0:
                r.set_property("weight", Pango.Weight.BOLD)
            col = Gtk.TreeViewColumn(title, r, text=i)
            col.set_resizable(True)
            col.set_min_width(widths[i])
            col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            col.set_fixed_width(widths[i])
            if i == len(titles) - 1:
                col.set_expand(True)
            view.append_column(col)
        view.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE if multi else Gtk.SelectionMode.SINGLE)
        return store, view

    def _build_sideup_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        bar = self._toolbar(box)
        self._button(bar, "检查更新", self.on_check)
        self._button(bar, "添加软件", self.on_add)
        self._button(bar, "更新选中", self.on_update_selected)
        self._button(bar, "全部更新", self.on_update_all)
        self._button(bar, "卸载选中", self.on_uninstall_managed)

        self.store, self.view = self._tree(["名称", "本地版本", "最新版本", "状态"], [150, 230, 150, 300], multi=True)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.view)
        box.pack_start(scroll, True, True, 0)
        return box

    def _build_store_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        bar = self._toolbar(box)

        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("搜 Fedora 官方源与 Flathub（如 gimp、obs、onlyoffice）")
        self.search_entry.connect("activate", self.on_store_search)
        bar.pack_start(self.search_entry, True, True, 0)

        self.source_combo = Gtk.ComboBoxText()
        for label in ("全部", "原生", "flatpak"):
            self.source_combo.append_text(label)
        self.source_combo.set_active(0)
        bar.pack_start(self.source_combo, False, False, 0)

        self._button(bar, "搜索", self.on_store_search)
        self._button(bar, "刷新列表", self.on_refresh)
        self._button(bar, "安装选中", self.on_store_install)
        self._button(bar, "卸载选中", self.on_store_uninstall)

        self.store_store, self.store_view = self._tree(
            ["名称", "版本", "来源", "状态", "简介"], [230, 110, 90, 90, 420])
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.store_view)
        box.pack_start(scroll, True, True, 0)

        self.store_hint = Gtk.Label(label="搜点什么，或点“刷新列表”更新元数据", xalign=0)
        self.store_hint.set_margin_start(8)
        self.store_hint.set_margin_bottom(4)
        box.pack_start(self.store_hint, False, False, 0)
        return box

    def _build_installed_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        bar = self._toolbar(box)

        self.filter_entry = Gtk.Entry()
        self.filter_entry.set_placeholder_text("按名字过滤已装软件")
        self.filter_entry.connect("changed", self._apply_installed_filter)
        bar.pack_start(self.filter_entry, True, True, 0)

        self._button(bar, "刷新列表", self.load_installed)
        self._button(bar, "卸载选中", self.on_installed_uninstall)
        self._button(bar, "一键更新全部", self.on_system_update)

        self.installed_store, self.installed_view = self._tree(
            ["名称", "版本", "来源", "简介"], [240, 170, 90, 440])
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.installed_view)
        box.pack_start(scroll, True, True, 0)

        self.installed_hint = Gtk.Label(label="点“刷新列表”读取已装软件", xalign=0)
        self.installed_hint.set_margin_start(8)
        self.installed_hint.set_margin_bottom(4)
        box.pack_start(self.installed_hint, False, False, 0)
        return box

    # ---------- 小工具 ----------
    def log_line(self, text):
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        buf.place_cursor(buf.get_end_iter())
        self.log.scroll_mark_onscreen(buf.get_insert())

    def set_busy(self, busy, text=None, lock_ui=True):
        """lock_ui=False 用于“检查更新”这种只读动作：不冻结其它页的按钮。"""
        self.busy = busy
        for b in self.btns:
            b.set_sensitive(not busy if lock_ui else True)
        try:
            self.get_window().set_cursor(WAIT_CURSOR if busy else None)
        except Exception:
            pass
        if text:
            self.status.set_text(text)

    def selected_rows(self, view):
        model, paths = view.get_selection().get_selected_rows()
        return [list(model[model.get_iter(p)]) for p in paths]

    def _job(self, cmd, title, on_done=None):
        """把一条命令的输出流进日志；结束回调跑在主线程。"""
        if self.busy:
            return
        self.set_busy(True, title)
        self.log_line(f"$ {' '.join(cmd)}")
        threading.Thread(target=self._job_thread, args=(cmd, title, on_done), daemon=True).start()

    def _job_thread(self, cmd, title, on_done):
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, bufsize=1)
            for line in (p.stdout or []):
                GLib.idle_add(self.log_line, line.rstrip("\n"))
            rc = p.wait()
        except Exception as e:
            GLib.idle_add(self.log_line, f"启动失败：{e}")
            rc = -1
        GLib.idle_add(self._job_done, rc, title, on_done)

    def _job_done(self, rc, title, on_done):
        self.log_line(f"── {title}：{'完成' if rc == 0 else f'失败（返回码 {rc}）'} ──")
        self.set_busy(False, f"{title}：{'完成' if rc == 0 else '失败，见下方日志'}")
        if on_done:
            on_done()
        return False

    # ---------- 我的应用（sideup 管理） ----------
    def _scan_unmanaged(self):
        data = run_json(["discover", "--json"], timeout=60) or []
        if data:
            GLib.idle_add(self.status.set_text,
                          f"发现 {len(data)} 个已安装但未纳入管理的软件，点“添加软件”查看")

    def on_check(self, *_):
        if self.busy:
            return
        self.set_busy(True, "检查中…", lock_ui=False)
        threading.Thread(target=self._check_thread, daemon=True).start()

    def _check_thread(self):
        p = run([SIDEUP, "check", "--json"], timeout=240)
        try:
            data = json.loads(p.stdout)
        except Exception:
            data = None
        GLib.idle_add(self._fill, data, p.stderr)

    def _fill(self, data, err):
        self.store.clear()
        self.key_by_name.clear()
        if data:
            for r in data:
                self.store.append([r["name"], r["current"] or "未安装", r["latest"], r["status"]])
                self.key_by_name[r["name"]] = r.get("key", r["name"])
            n = sum(1 for r in data if str(r["status"]).startswith("有更新"))
            self.set_busy(False, f"共 {len(data)} 个应用，{n} 个可更新" if n
                          else f"共 {len(data)} 个应用，全部已是最新")
        else:
            msg = (err or "").strip().splitlines()
            self.set_busy(False, msg[0] if msg else "检查失败，见下方日志", lock_ui=False)
            if err:
                self.log_line(err.strip())

    def on_add(self, *_):
        dlg = AddDialog(self)
        resp = dlg.run()
        url = dlg.selected_url() if resp == Gtk.ResponseType.OK else None
        dlg.destroy()
        if url:
            self._job([SIDEUP, "add", url, "--install"], f"添加 {url}", self.on_check)

    def on_update_selected(self, *_):
        names = [r[0] for r in self.selected_rows(self.view)]
        if not names:
            self.log_line("先在列表里选中要更新的应用")
            return
        keys = [self.key_by_name.get(n, n) for n in names]
        self._job([SIDEUP, "update", *keys, "--yes"], "更新选中", self.on_check)

    def on_update_all(self, *_):
        self._job([SIDEUP, "update", "--yes"], "全部更新", self.on_check)

    def on_uninstall_managed(self, *_):
        rows = self.selected_rows(self.view)
        if not rows:
            self.log_line("先选中要卸载的应用")
            return
        keys = [self.key_by_name.get(r[0], r[0]) for r in rows]
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE,
                                text=f"卸载 {len(keys)} 个应用？")
        dlg.format_secondary_text(
            "“只取消管理”= 从 sideup 的列表里删掉，软件还装着。\n"
            "“取消管理并卸载软件包”= 连软件一起删掉。")
        dlg.add_button("取消", Gtk.ResponseType.CANCEL)
        dlg.add_button("只取消管理", 1)
        dlg.add_button("取消管理并卸载", 2)
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.CANCEL:
            return
        purge = ["--purge"] if resp == 2 else []
        if purge:
            dlg2 = Gtk.MessageDialog(transient_for=self, modal=True,
                                     message_type=Gtk.MessageType.WARNING,
                                     buttons=Gtk.ButtonsType.OK_CANCEL,
                                     text="确认删除软件包？")
            dlg2.format_secondary_text("会用本机原生包管理器真正卸载，选中的软件及其依赖可能一起被移除。")
            ok = dlg2.run() == Gtk.ResponseType.OK
            dlg2.destroy()
            if not ok:
                return
        for k in keys:
            self._job([SIDEUP, "remove", k, "--yes", *purge], f"移除 {k}", self.on_check)

    # ---------- 系统软件（官方源 + flatpak） ----------
    def on_store_search(self, *_):
        kw = self.search_entry.get_text().strip()
        if not kw:
            return
        src = self.source_combo.get_active_text() or "全部"
        self.store_hint.set_text(f"搜索“{kw}”…")
        threading.Thread(target=self._search_thread, args=(kw, src), daemon=True).start()

    def _search_thread(self, kw, src):
        code = {"全部": "all", "原生": "native", "flatpak": "flatpak"}.get(src, "all")
        rows = pkg_search(kw, code)
        have = {r["id"] for r in pkg_installed()}
        for r in rows:
            r["installed"] = r["id"] in have
        GLib.idle_add(self._fill_store_search, rows, kw)

    def _fill_store_search(self, rows, kw):
        self.store_store.clear()
        for r in rows:
            self.store_store.append([r["name"], r["version"], r["source"],
                                     "已安装" if r["installed"] else "", r["summary"]])
        self.store_hint.set_text(f"“{kw}”：{len(rows)} 条结果"
                                 if rows else f"“{kw}” 没有结果，换个关键词试试")

    def on_store_install(self, *_):
        rows = self.selected_rows(self.store_view)
        if not rows:
            self.store_hint.set_text("先在结果里选中一条")
            return
        name, ver, src, inst, summary = rows[0]
        if inst:
            self.store_hint.set_text(f"{name} 已经装着了")
            return
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.OK_CANCEL, text=f"安装 {name} {ver}？")
        dlg.format_secondary_text(f"来源：{src}\n{summary}")
        ok = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        if not ok:
            return
        self._job([SIDEUP, "pkgs", "install", name], f"安装 {name}", self.on_store_search)

    def on_store_uninstall(self, *_):
        rows = self.selected_rows(self.store_view)
        if not rows:
            self.store_hint.set_text("先在结果里选中一条")
            return
        name, ver, src, inst, summary = rows[0]
        if not inst:
            self.store_hint.set_text(f"{name} 没有安装")
            return
        if src == "native" and protected(name):
            self.store_hint.set_text(f"{name} 是系统关键包，界面里不给卸，请用命令行操作")
            return
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                buttons=Gtk.ButtonsType.OK_CANCEL, text=f"卸载 {name}？")
        dlg.format_secondary_text("会真正删除软件包，依赖它的东西可能一起消失。")
        ok = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        if not ok:
            return
        self._job([SIDEUP, "pkgs", "remove", name], f"卸载 {name}", self.on_store_search)

    def on_refresh(self, *_):
        """刷新 rpm 与 flatpak 的元数据（列表里有没有新软件靠这一步）。"""
        if self.busy:
            return
        self.set_busy(True, "刷新元数据…")
        threading.Thread(target=self._refresh_thread, daemon=True).start()

    def _refresh_thread(self):
        GLib.idle_add(self.log_line, "$ sideup pkgs refresh")
        p = run([SIDEUP, "pkgs", "refresh"], timeout=1800)
        for line in ((p.stdout or "") + (p.stderr or "")).splitlines():
            GLib.idle_add(self.log_line, line)
        GLib.idle_add(self.log_line,
                      f"── 元数据刷新：{'完成' if p.returncode == 0 else f'有失败（{p.returncode}）'} ──")
        GLib.idle_add(self.set_busy, False, "元数据已刷新")
        GLib.idle_add(self.load_installed)

    # ---------- 已安装 ----------
    def load_installed(self, *_):
        if self.busy:
            return
        self.set_busy(True, "读取已装软件…")
        threading.Thread(target=self._installed_thread, daemon=True).start()

    def _installed_thread(self):
        rows = [[r["name"], r["version"], r["source"], r["summary"]] for r in pkg_installed()]
        GLib.idle_add(self._fill_installed, rows)

    def _fill_installed(self, rows):
        self._installed_rows = rows
        self._apply_installed_filter()
        self.set_busy(False, f"已装 {len(rows)} 项（原生 + flatpak）")

    def _apply_installed_filter(self, *_):
        kw = self.filter_entry.get_text().strip().lower()
        rows = getattr(self, "_installed_rows", [])
        self.installed_store.clear()
        n = 0
        for r in rows:
            if kw and kw not in r[0].lower() and kw not in r[3].lower():
                continue
            self.installed_store.append(r)
            n += 1
        self.installed_hint.set_text(f"显示 {n} / {len(rows)} 项")

    def on_installed_uninstall(self, *_):
        rows = self.selected_rows(self.installed_view)
        if not rows:
            self.installed_hint.set_text("先选中一项")
            return
        name, ver, src, summary = rows[0]
        if src == "native" and protected(name):
            self.installed_hint.set_text(f"{name} 是系统关键包，界面里不给卸，请用命令行操作")
            return
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                buttons=Gtk.ButtonsType.OK_CANCEL, text=f"卸载 {name}？")
        dlg.format_secondary_text(f"来源：{src}\n{summary}\n\n会真正删除，依赖它的东西可能一起消失。")
        ok = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        if not ok:
            return
        self._job([SIDEUP, "pkgs", "remove", name], f"卸载 {name}", self.load_installed)

    def on_system_update(self, *_):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.OK_CANCEL, text="更新整台机器？")
        dlg.format_secondary_text("会依次更新本机原生包管理器（dnf5/apt/pacman）与 flatpak。"
                                  "可能要几分钟，期间别关机。")
        ok = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        if not ok:
            return
        self._job([SIDEUP, "pkgs", "update"], "更新全部", self.load_installed)


def main():
    global WAIT_CURSOR
    display = Gdk.Display.get_default()
    if display:
        try:
            WAIT_CURSOR = Gdk.Cursor.new_from_name(display, "wait")
        except Exception:
            WAIT_CURSOR = None

    app = Gtk.Application(application_id="org.sideup.gui")

    def activate(a):
        win = Window(a)
        win.show_all()
        # 调试/截图钩子：先把页面切到指定 tab、预填搜索，再决定要不要自己截图
        tab = os.environ.get("SIDEUP_GUI_SHOT_TAB")
        if tab:
            win.notebook.set_current_page(int(tab))
        q = os.environ.get("SIDEUP_GUI_SHOT_QUERY")
        if q:
            win.search_entry.set_text(q)
            win.on_store_search()
        if os.environ.get("SIDEUP_GUI_SHOT_INSTALLED"):
            win.load_installed()

        shot = os.environ.get("SIDEUP_GUI_SHOT")
        if shot:
            def take():
                try:
                    gw = win.get_window()
                    pb = Gdk.pixbuf_get_from_window(gw, 0, 0, gw.get_width(), gw.get_height())
                    if pb:
                        pb.savev(shot, "png", [], [])
                except Exception:
                    pass
                a.quit()
                return False

            GLib.timeout_add_seconds(int(os.environ.get("SIDEUP_GUI_SHOT_DELAY", "14")), take)

    app.connect("activate", activate)
    sys.exit(app.run(sys.argv))


if __name__ == "__main__":
    main()
