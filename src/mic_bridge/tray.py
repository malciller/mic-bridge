"""GTK3/Ayatana taskbar tray UI for pairing phones and viewing devices."""

import time
from pathlib import Path

from . import client


def _load_gtk():
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3, Gdk, GdkPixbuf, GLib, Gtk
        return Gtk, Gdk, GdkPixbuf, GLib, AyatanaAppIndicator3
    except Exception as exc:
        raise RuntimeError(
            "tray needs python-gobject, gtk3 and libayatana-appindicator"
        ) from exc


def _pixbuf_from_png(GdkPixbuf, data):
    loader = GdkPixbuf.PixbufLoader()
    loader.write(data)
    loader.close()
    return loader.get_pixbuf()


def _format_last_seen(device):
    if device.get("online"):
        return "online"
    ts = device.get("last_seen") or 0
    try:
        return "last seen " + time.strftime("%H:%M", time.localtime(float(ts)))
    except (ValueError, OSError):
        return "offline"


def run_tray(config):
    Gtk, Gdk, GdkPixbuf, GLib, AppIndicator = _load_gtk()
    app = TrayApp(config, Gtk, Gdk, GdkPixbuf, GLib, AppIndicator)
    return app.run()


class TrayApp:
    def __init__(self, config, Gtk, Gdk, GdkPixbuf, GLib, AppIndicator):
        self.cfg = config
        self.Gtk = Gtk
        self.Gdk = Gdk
        self.GdkPixbuf = GdkPixbuf
        self.GLib = GLib
        self.AppIndicator = AppIndicator
        self.indicator = None
        self.menu = None
        self.pair_window = None
        self.devices_window = None

    def _apply_css(self):
        css = b"""
        window { background-color: #101116; color: #f2f3f5; }
        label { color: #f2f3f5; }
        .dim { color: rgba(255,255,255,0.58); font-size: 12px; }
        .card { background-color: #1b1e27; border-radius: 12px; padding: 12px; }
        .status { color: #ffc069; font-size: 13px; }
        button { border-radius: 999px; padding: 8px 14px; }
        """
        provider = self.Gtk.CssProvider()
        provider.load_from_data(css)
        screen = self.Gdk.Screen.get_default()
        if screen is not None:
            self.Gtk.StyleContext.add_provider_for_screen(
                screen, provider, self.Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _icon_path(self):
        return Path(__file__).with_name("static") / "icon-tray.png"

    def _build_menu(self):
        Gtk = self.Gtk
        menu = Gtk.Menu()
        item_pair = Gtk.MenuItem(label="Pair new phone…")
        item_pair.connect("activate", lambda *_: self.open_pair_window())
        menu.append(item_pair)
        item_devices = Gtk.MenuItem(label="Devices")
        item_devices.connect("activate", lambda *_: self.open_devices_window())
        menu.append(item_devices)
        menu.append(Gtk.SeparatorMenuItem())
        item_quit = Gtk.MenuItem(label="Quit")
        item_quit.connect("activate", lambda *_: Gtk.main_quit())
        menu.append(item_quit)
        menu.show_all()
        return menu

    def run(self):
        self._apply_css()
        self.indicator = self.AppIndicator.Indicator.new(
            "mic-bridge", "audio-input-microphone",
            self.AppIndicator.IndicatorCategory.COMMUNICATIONS,
        )
        self.indicator.set_status(self.AppIndicator.IndicatorStatus.ACTIVE)
        self.indicator.set_title("mic-bridge")
        icon = self._icon_path()
        if icon.exists():
            try:
                self.indicator.set_icon_full(str(icon), "mic-bridge")
            except Exception:
                pass
        self.menu = self._build_menu()
        self.indicator.set_menu(self.menu)
        self.Gtk.main()
        return 0

    def open_pair_window(self):
        if self.pair_window is not None:
            try:
                self.pair_window.window.present()
                return
            except Exception:
                self.pair_window = None
        self.pair_window = PairWindow(self)
        self.pair_window.window.show_all()

    def open_devices_window(self):
        if self.devices_window is not None:
            try:
                self.devices_window.window.present()
                self.devices_window.refresh()
                return
            except Exception:
                self.devices_window = None
        self.devices_window = DevicesWindow(self)
        self.devices_window.window.show_all()

    def devices_changed(self):
        if self.devices_window is not None:
            self.devices_window.refresh()


class PairWindow:
    def __init__(self, app):
        self.app = app
        Gtk = app.Gtk
        self.Gtk = Gtk
        self.GLib = app.GLib
        self.GdkPixbuf = app.GdkPixbuf
        self.window = Gtk.Window(title="mic-bridge — pair phone")
        self.window.set_default_size(360, 560)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.connect("delete-event", self._on_close)
        self.code = None
        self.expires_at = 0
        self.tick_id = None
        self.poll_count = 0
        self.active = False

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)
        self.window.add(box)

        title = Gtk.Label()
        title.set_markup("<span size='large' weight='bold'>Pair a phone</span>")
        box.pack_start(title, False, False, 0)

        hint = Gtk.Label(label="Scan the QR with the phone camera, or open the link and enter the code.")
        hint.set_line_wrap(True)
        hint.set_max_width_chars(38)
        hint.set_justify(Gtk.Justification.CENTER)
        hint.get_style_context().add_class("dim")
        box.pack_start(hint, False, False, 0)

        self.qr_image = Gtk.Image()
        self.qr_image.set_halign(Gtk.Align.CENTER)
        box.pack_start(self.qr_image, False, False, 4)

        self.code_label = Gtk.Label()
        self.code_label.set_selectable(True)
        self.code_label.set_halign(Gtk.Align.CENTER)
        box.pack_start(self.code_label, False, False, 0)

        self.url_label = Gtk.Label()
        self.url_label.set_selectable(True)
        self.url_label.set_line_wrap(True)
        self.url_label.set_max_width_chars(40)
        self.url_label.set_justify(Gtk.Justification.CENTER)
        self.url_label.get_style_context().add_class("dim")
        box.pack_start(self.url_label, False, False, 0)

        self.status_label = Gtk.Label()
        self.status_label.set_line_wrap(True)
        self.status_label.set_max_width_chars(40)
        self.status_label.set_justify(Gtk.Justification.CENTER)
        self.status_label.get_style_context().add_class("status")
        box.pack_start(self.status_label, False, False, 2)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.CENTER)
        new_btn = Gtk.Button(label="New code")
        new_btn.connect("clicked", lambda *_: self.refresh())
        close_btn = Gtk.Button(label="Close")
        close_btn.connect("clicked", lambda *_: self.window.close())
        buttons.pack_start(new_btn, False, False, 0)
        buttons.pack_start(close_btn, False, False, 0)
        box.pack_start(buttons, False, False, 4)
        self.refresh()

    def _stop_tick(self):
        if self.tick_id is not None:
            try:
                self.GLib.source_remove(self.tick_id)
            except Exception:
                pass
            self.tick_id = None

    def _cancel_code(self):
        if self.code and self.active:
            try:
                client.pair_cancel(self.app.cfg, self.code)
            except Exception:
                pass
        self.active = False

    def refresh(self):
        self._stop_tick()
        self._cancel_code()
        self.code = None
        self.poll_count = 0
        try:
            data = client.pair_new(self.app.cfg, ttl=120)
            self.code = data["code"]
            expires = int(data["expires_in"])
            self.expires_at = time.time() + expires
            qr_url, https_url, fallback_url = client.pair_urls(self.app.cfg, self.code)
            png = client.qr_png(qr_url)
            pixbuf = _pixbuf_from_png(self.GdkPixbuf, png)
            if pixbuf is not None:
                scaled = pixbuf.scale_simple(260, 260, self.GdkPixbuf.InterpType.BILINEAR)
                self.qr_image.set_from_pixbuf(scaled)
            self.code_label.set_markup(
                f"<span font_family='monospace' size='xx-large' weight='bold'>{self.code}</span>"
            )
            lines = []
            if qr_url != https_url:
                lines.append(qr_url)
                if fallback_url:
                    lines.append(fallback_url)
                lines.append(https_url)
            else:
                lines.append(https_url)
            self.url_label.set_text("\n".join(lines))
            self.status_label.set_text(f"Waiting for phone — code expires in {expires}s")
            self.active = True
            self.tick_id = self.GLib.timeout_add(500, self._tick)
        except Exception as exc:
            self.qr_image.clear()
            self.code_label.set_text("")
            self.url_label.set_text("")
            self.status_label.set_text(f"Could not create pairing code: {exc}")

    def _tick(self):
        remaining = int(self.expires_at - time.time())
        if remaining <= 0:
            self.status_label.set_text("Code expired — tap New code")
            self.active = False
            self.tick_id = None
            return False
        self.poll_count += 1
        if self.poll_count % 2 == 0 and self.code:
            try:
                result = client.pair_status(self.app.cfg, self.code)
            except Exception:
                result = None
            if result:
                status = result.get("status")
                if status == "used":
                    device = result.get("device") or {}
                    name = device.get("name") or "phone"
                    self.status_label.set_text(f"Paired with {name}")
                    self.active = False
                    self.tick_id = None
                    self.app.devices_changed()
                    return False
                if status in ("expired", "unknown"):
                    self.status_label.set_text("Code expired — tap New code")
                    self.active = False
                    self.tick_id = None
                    return False
        self.status_label.set_text(f"Waiting for phone — code expires in {remaining}s")
        return True

    def _on_close(self, *_):
        self._stop_tick()
        self._cancel_code()
        self.code = None
        self.app.pair_window = None
        return False


class DevicesWindow:
    def __init__(self, app):
        self.app = app
        Gtk = app.Gtk
        self.Gtk = Gtk
        self.GLib = app.GLib
        self.window = Gtk.Window(title="mic-bridge — devices")
        self.window.set_default_size(400, 360)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.connect("delete-event", self._on_close)
        self.refresh_id = None

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(16)
        outer.set_margin_bottom(16)
        outer.set_margin_start(16)
        outer.set_margin_end(16)
        self.window.add(outer)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label()
        title.set_markup("<span size='large' weight='bold'>Linked devices</span>")
        title.set_xalign(0)
        header.pack_start(title, True, True, 0)
        refresh_btn = Gtk.Button(label="Refresh")
        refresh_btn.connect("clicked", lambda *_: self.refresh())
        header.pack_end(refresh_btn, False, False, 0)
        outer.pack_start(header, False, False, 0)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.add(self.list_box)
        outer.pack_start(scrolled, True, True, 0)

        self.refresh()
        self.refresh_id = self.GLib.timeout_add_seconds(3, self._auto_refresh)

    def _clear(self):
        for child in self.list_box.get_children():
            self.list_box.remove(child)

    def refresh(self):
        if not hasattr(self, "list_box"):
            return False
        try:
            devices = client.devices(self.app.cfg)
        except Exception as exc:
            self._clear()
            err = self.Gtk.Label(label=f"Could not load devices: {exc}")
            err.set_line_wrap(True)
            err.get_style_context().add_class("dim")
            self.list_box.pack_start(err, False, False, 0)
            self.list_box.show_all()
            return False
        self._clear()
        if not devices:
            empty = self.app.Gtk.Label(label="No devices linked yet.")
            empty.get_style_context().add_class("dim")
            self.list_box.pack_start(empty, False, False, 0)
            self.list_box.show_all()
            return True
        for device in devices:
            card = self.app.Gtk.Box(orientation=self.app.Gtk.Orientation.VERTICAL, spacing=3)
            card.get_style_context().add_class("card")
            name = device.get("name") or "Device"
            kind = device.get("kind") or ""
            heading = f"{name}" + (f"  ·  {kind}" if kind else "")
            head = self.app.Gtk.Label()
            escaped = self.app.GLib.markup_escape_text(heading)
            head.set_markup(f"<b>{escaped}</b>")
            head.set_xalign(0)
            card.pack_start(head, False, False, 0)
            method = device.get("method") or "unknown"
            ip = device.get("ip") or ""
            details = f"{_format_last_seen(device)}  ·  {method}"
            if ip:
                details += f"  ·  {ip}"
            detail_label = self.app.Gtk.Label(label=details)
            detail_label.set_xalign(0)
            detail_label.set_line_wrap(True)
            detail_label.get_style_context().add_class("dim")
            card.pack_start(detail_label, False, False, 0)
            actions = self.app.Gtk.Box(orientation=self.app.Gtk.Orientation.HORIZONTAL, spacing=6)
            forget_btn = self.app.Gtk.Button(label="Forget")
            forget_btn.connect(
                "clicked", lambda *_, did=device.get("id"), dname=name: self.forget(did, dname)
            )
            actions.pack_end(forget_btn, False, False, 0)
            card.pack_start(actions, False, False, 2)
            self.list_box.pack_start(card, False, False, 0)
        self.list_box.show_all()
        return True

    def forget(self, device_id, name):
        Gtk = self.app.Gtk
        dialog = Gtk.MessageDialog(
            transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
            text=f"Forget {name}?",
        )
        dialog.format_secondary_text(
            "This removes the device profile and revokes its session. Pair it again later."
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Forget", Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.OK or not device_id:
            self.refresh()
            return
        try:
            client.forget_device(self.app.cfg, device_id)
        except Exception as exc:
            err = Gtk.MessageDialog(
                transient_for=self.window, modal=True,
                message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                text=f"Could not forget device: {exc}",
            )
            err.run()
            err.destroy()
        self.refresh()

    def _auto_refresh(self):
        try:
            if self.window.get_visible():
                self.refresh()
            return True
        except Exception:
            self.refresh_id = None
            return False

    def _on_close(self, *_):
        if self.refresh_id is not None:
            try:
                self.GLib.source_remove(self.refresh_id)
            except Exception:
                pass
            self.refresh_id = None
        self.app.devices_window = None
        return False
