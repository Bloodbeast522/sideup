#!/usr/bin/env python3
"""sideup-gui — sideup 的图形界面（GTK3）。

逻辑全部交给 sideup CLI：列表/检查/更新/搜索/发现/添加。
界面只负责显示、触发、把结果画出来。
"""
import json
import os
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


def run_json(args, timeout=180):
    p = subprocess.run([SIDEUP, *args], capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(p.stdout)
    except Exception:
        return None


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
        super().__init__(application=app, title="sideup 更新器")
        self.set_default_size(860, 580)
        self.key_by_name = {}
        self.busy = False

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.props.title = "sideup 更新器"
        header.props.subtitle = "官方源之外的 deb / rpm"
        self.set_titlebar(header)

        self.btn_check = Gtk.Button(label="检查更新")
        self.btn_check.connect("clicked", self.on_check)
        header.pack_start(self.btn_check)

        self.btn_add = Gtk.Button(label="添加软件")
        self.btn_add.connect("clicked", self.on_add)
        header.pack_start(self.btn_add)

        self.btn_update = Gtk.Button(label="更新选中")
        self.btn_update.connect("clicked", self.on_update_selected)
        header.pack_end(self.btn_update)

        self.btn_all = Gtk.Button(label="全部更新")
        self.btn_all.connect("clicked", self.on_update_all)
        header.pack_end(self.btn_all)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(box)

        self.store = Gtk.ListStore(str, str, str, str)
        self.view = Gtk.TreeView(model=self.store)
        for i, title in enumerate(["名称", "本地版本", "最新版本", "状态"]):
            renderer = Gtk.CellRendererText()
            renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
            if i == 0:
                renderer.set_property("weight", Pango.Weight.BOLD)
            col = Gtk.TreeViewColumn(title, renderer, text=i)
            col.set_resizable(True)
            width = [150, 230, 150, 170][i]
            col.set_min_width(width)
            col.set_fixed_width(width)
            col.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            if i == 3:
                col.set_expand(True)
            self.view.append_column(col)
        self.view.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.view)
        box.pack_start(scroll, True, True, 0)
        box.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)

        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_size_request(-1, 150)
        self.log = Gtk.TextView()
        self.log.set_editable(False)
        self.log.set_cursor_visible(False)
        self.log.set_left_margin(8)
        self.log.set_top_margin(4)
        self.log.set_monospace(True)
        log_scroll.add(self.log)
        box.pack_start(log_scroll, False, True, 0)

        self.status = Gtk.Label(label="正在检查…", xalign=0)
        for side in ("start", "end", "top", "bottom"):
            getattr(self.status, f"set_margin_{side}")(8)
        box.pack_start(self.status, False, False, 0)

        # 打开就自动检查，不用点按钮
        GLib.idle_add(self.on_check)
        threading.Thread(target=self._scan_unmanaged, daemon=True).start()

    # ---------- 小工具 ----------
    def log_line(self, text):
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        buf.place_cursor(buf.get_end_iter())
        self.log.scroll_mark_onscreen(buf.get_insert())

    def set_busy(self, busy, text=None):
        self.busy = busy
        for b in (self.btn_check, self.btn_update, self.btn_all, self.btn_add):
            b.set_sensitive(not busy)
        try:
            self.get_window().set_cursor(WAIT_CURSOR if busy else None)
        except Exception:
            pass
        if text:
            self.status.set_text(text)

    def selected_names(self):
        model, paths = self.view.get_selection().get_selected_rows()
        return [model[model.get_iter(p)][0] for p in paths]

    # ---------- 检查 ----------
    def on_check(self, *_):
        if self.busy:
            return
        self.set_busy(True, "检查中…")
        threading.Thread(target=self._check_thread, daemon=True).start()

    def _check_thread(self):
        p = subprocess.run([SIDEUP, "check", "--json"], capture_output=True, text=True, timeout=180)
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
            self.set_busy(False, "检查失败，见下方日志")
            if err:
                self.log_line(err.strip())

    def _scan_unmanaged(self):
        data = run_json(["discover", "--json"], timeout=60) or []
        if data:
            GLib.idle_add(self.status.set_text,
                          f"发现 {len(data)} 个已安装但未纳入管理的软件，点“添加软件”查看")

    # ---------- 添加 ----------
    def on_add(self, *_):
        dlg = AddDialog(self)
        resp = dlg.run()
        url = dlg.selected_url() if resp == Gtk.ResponseType.OK else None
        dlg.destroy()
        if url:
            self.add_app(url)

    def add_app(self, url):
        if self.busy:
            return
        self.set_busy(True, "添加并安装中…")
        self.log_line(f"── 添加：{url} ──")
        threading.Thread(target=self._add_thread, args=(url,), daemon=True).start()

    def _add_thread(self, url):
        p = subprocess.Popen([SIDEUP, "add", url, "--install"], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in p.stdout:
            GLib.idle_add(self.log_line, line.rstrip("\n"))
        rc = p.wait()
        GLib.idle_add(self._after_add, rc)

    def _after_add(self, rc):
        self.set_busy(False, "添加完成" if rc == 0 else "添加失败，见日志")
        self.on_check()

    # ---------- 更新 ----------
    def on_update_selected(self, *_):
        names = self.selected_names()
        if not names:
            self.log_line("先在列表里选中要更新的应用")
            return
        self._update([self.key_by_name.get(n, n) for n in names])

    def on_update_all(self, *_):
        self._update([])

    def _update(self, keys):
        if self.busy:
            return
        self.set_busy(True, "更新中…")
        self.log_line("── 开始更新 ──")
        threading.Thread(target=self._update_thread, args=(keys,), daemon=True).start()

    def _update_thread(self, keys):
        args = ["update"] + keys + ["--yes"]
        p = subprocess.Popen([SIDEUP, *args], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in p.stdout:
            GLib.idle_add(self.log_line, line.rstrip("\n"))
        rc = p.wait()
        GLib.idle_add(self._after_update, rc)

    def _after_update(self, rc):
        self.set_busy(False, "更新完成" if rc == 0 else "结束，有项目失败（见日志）")
        self.on_check()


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
        shot = os.environ.get("SIDEUP_GUI_SHOT")
        if shot:
            dlg = None
            if os.environ.get("SIDEUP_GUI_SHOT_DIALOG"):
                dlg = AddDialog(win)
                dlg.show_all()
                q = os.environ.get("SIDEUP_GUI_SHOT_QUERY")
                if q:
                    dlg.entry.set_text(q)
                    dlg.on_search()

            def take():
                gw = (dlg.get_window() if dlg and dlg.get_window() else win.get_window())
                pb = Gdk.pixbuf_get_from_window(gw, 0, 0, gw.get_width(), gw.get_height())
                pb.savev(shot, "png", [], [])
                a.quit()
                return False

            GLib.timeout_add_seconds(12, take)

    app.connect("activate", activate)
    sys.exit(app.run(sys.argv))


if __name__ == "__main__":
    main()
