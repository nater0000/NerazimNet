"""Screenshot helper: real App._create_sidebar + _update_nav_highlight
mounted on a live CTk root next to a real DashboardView, so the active
nav-tab highlight can be verified visually."""
import sys, os, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))
import customtkinter as ctk
from _smoke_view import StubController


def main():
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.geometry("1240x640+80+60")
    ctrl = StubController()

    # Host attributes the real sidebar code touches.
    from app import App
    root.images = ctrl.images
    root.tooltip = None
    root.nav_buttons = []
    root.sidebar_width_expanded = 160
    root.sidebar_width_collapsed = 60
    root.sidebar_is_collapsed = False
    root._toggle_sidebar = lambda: None
    root.show_frame = lambda v: App._update_nav_highlight(root, v)

    sidebar = App._create_sidebar(root, root.sidebar_width_expanded)
    sidebar.pack(side="left", fill="y")

    from views.dashboard_view import DashboardView
    view = DashboardView(root, ctrl)
    view.pack(side="left", fill="both", expand=True)
    view.on_enter()

    App._update_nav_highlight(root, "DashboardView")

    root.lift()
    root.attributes("-topmost", True)
    root.update()
    time.sleep(0.6)
    root.update()
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    from PIL import ImageGrab
    img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
    img.save("_shot_sidebar.png")
    print("saved _shot_sidebar.png", img.size)
    root.destroy()


if __name__ == "__main__":
    main()
