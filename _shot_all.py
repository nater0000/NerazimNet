"""Render each main view for a visual formatting audit."""
import sys, os, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))
import customtkinter as ctk
from _smoke_view import StubController
from datetime import datetime


class AuditController(StubController):
    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        return lambda *a, **k: None

    def get_my_device_name(self): return "workstation-01"
    def get_my_device_id(self): return "DEV-SELF"
    def get_clients(self):
        return [{'syncthing_id': 'AAA-BBB', 'name': 'laptop-02'},
                {'syncthing_id': 'CCC-DDD', 'name': 'htpc-03'}]
    def get_automation_credentials(self):
        return {'ssh_private_key_path': '~/.ssh/id_ed25519',
                'ssh_public_key_path': '~/.ssh/id_ed25519.pub',
                'cloudflare_api_token': ''}
    def get_setting(self, k, d=None): return d
    def get_ui_scale(self): return 125
    def set_ui_scale(self, p): pass
    def set_appearance_mode(self, m): pass
    def set_credential(self, k, v): pass
    def get_history_file_index(self):
        return [{'id': 'f1', 'name': 'servers.json'},
                {'id': 'f2', 'name': 'tunnels.json'}]
    def get_file_version_history(self, fid):
        return [{'timestamp': datetime(2026, 12, 9, 10, 30), 'action': 'Created'},
                {'timestamp': datetime(2026, 12, 10, 14, 12), 'action': 'Modified'}]
    def get_file_content_at_version(self, fid, ts):
        return '{\n  "name": "ionos-01",\n  "ip_address": "203.0.113.10"\n}'
    def get_all_objects_for_debug(self):
        return self.objects


def shoot(root, view, name):
    view.pack(fill="both", expand=True)
    if hasattr(view, 'on_enter'):
        view.on_enter()
    root.lift()
    root.attributes("-topmost", True)
    root.update()
    time.sleep(0.5)
    root.update()
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    from PIL import ImageGrab
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(f"_shot_{name}.png")
    print(f"saved _shot_{name}.png")
    view.pack_forget()


def main():
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.geometry("1080x640+80+60")
    ctrl = AuditController()

    from views.dashboard_view import DashboardView
    shoot(root, DashboardView(root, ctrl), "aud_dashboard")

    from views.servers_view import ServersView
    shoot(root, ServersView(root, ctrl), "aud_servers")

    from views.settings_view import SettingsView
    shoot(root, SettingsView(root, ctrl), "aud_settings")

    from views.history_view import HistoryView
    shoot(root, HistoryView(root, ctrl), "aud_history")

    from views.debug_view import DebugView
    shoot(root, DebugView(root, ctrl), "aud_debug")

    root.destroy()


if __name__ == "__main__":
    main()

def _noop(*a, **k): pass
