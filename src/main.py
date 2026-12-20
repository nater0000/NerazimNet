import os
import sys
import logging

def _load_theme(ctk):
    """Loads the bundled Nerazim theme JSON, falling back to the default blue."""
    if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    theme_path = os.path.join(base_path, 'resources', 'themes', 'nerazim.json')
    if os.path.isfile(theme_path):
        ctk.set_default_color_theme(theme_path)
    else:
        logging.warning(f"Theme file not found at {theme_path}; using default theme.")
        ctk.set_default_color_theme("blue")

def main():
    """
    Main function to initialize and run the NerazimNet application.
    """
    from utils.logger import setup_logger
    setup_logger()
    if '--cli' in sys.argv:
        # Command-line passthrough: `NerazimNet.exe --cli <args>` runs the
        # same `nn` interface shipped via `pip install` / `python src/cli.py`.
        # The frozen exe is --windowed (no console), so attach to the
        # parent console or output would go nowhere.
        if sys.platform == 'win32' and getattr(sys, 'frozen', False):
            import ctypes
            try:
                if ctypes.windll.kernel32.AttachConsole(-1):  # parent proc
                    sys.stdout = open('CONOUT$', 'w', encoding='utf-8',
                                      errors='replace')
                    sys.stderr = open('CONOUT$', 'w', encoding='utf-8',
                                      errors='replace')
                    sys.stdin = open('CONIN$', 'r')
            except OSError:
                pass
        import cli
        sys.argv = ['nn'] + [a for a in sys.argv[1:] if a != '--cli']
        rc = cli.main()
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        sys.exit(rc)
    if '--daemon' in sys.argv:
        # Headless supervisor mode — launched by the OS service
        # (Scheduled Task / systemd user / LaunchAgent), owns frpc
        # processes so tunnels persist without the GUI. Keep it
        # dependency-light: importing customtkinter/App under pythonw
        # (no console) is slow and can hang before run() is reached.
        from controllers.daemon_runner import DaemonRunner
        DaemonRunner().run()
        return
    import customtkinter as ctk
    ctk.set_appearance_mode("System")
    _load_theme(ctk)
    from app import App
    app = App()
    try:
        app.mainloop()
    except KeyboardInterrupt:
        # Ctrl+C kills the Tk mainloop outright — run the normal quit path
        # so Syncthing (and friends) aren't left orphaned holding the exe.
        logging.info("Interrupted — shutting down cleanly.")
        app.on_closing(force_quit=True)

if __name__ == "__main__":
    main()
