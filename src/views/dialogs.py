import customtkinter as ctk
import tkinter as tk
from tkinter import ttk
from views.tree_style import (apply_tree_style, tk_color, tk_colors,
                              ctk_label as _lbl, PlaceholderEntry,
                              PlaceholderText)
import qrcode


from PIL import Image
import logging
import re
import io
import ipaddress
import socket
import threading

class ToolTip(ctk.CTkToplevel):
    """
    A shared tooltip window that manages its own show/hide delays.
    """
    def __init__(self, parent, show_delay_ms=500, hide_delay_ms=100):
        super().__init__(parent)
        self._parent = parent
        self.show_delay = show_delay_ms
        self.hide_delay = hide_delay_ms
        
        self.withdraw() # Start hidden
        self.overrideredirect(True) # No window decorations
        self.wm_attributes("-topmost", True) # Keep on top

        self._label = _lbl(self, text="", corner_radius=5,
                                  fg_color=tk_colors("bg_alt"),
                                  text_color=tk_colors("fg"),
                                  wraplength=250, # Max width
                                  justify="left")
        self._label.pack(ipadx=5, ipady=3)
        
        self._show_id = None
        self._hide_id = None
        self._event = None
        self._text = ""

    def schedule_show(self, event, text: str):
        """Schedules the tooltip to appear after the show delay."""
        if self._hide_id:
            self.after_cancel(self._hide_id)
            self._hide_id = None
        
        if self._show_id:
            self.after_cancel(self._show_id)
            self._show_id = None

        self._event = event
        self._text = text
        
        self._show_id = self.after(self.show_delay, self._show)

    def schedule_hide(self, event=None):
        """Schedules the tooltip to hide after the hide delay."""
        if self._show_id:
            self.after_cancel(self._show_id)
            self._show_id = None
            
        if not self._hide_id:
            self._hide_id = self.after(self.hide_delay, self._hide)

    def _show(self):
        """Internal method to display the tooltip."""
        if not self._text or not self._event:
            return
            
        try:
            if not self.winfo_exists(): return
        except Exception: return

        self._label.configure(text=self._text)
        
        x = self._event.x_root + 15 
        y = self._event.y_root + 10 

        self.update_idletasks()
        tip_height = self.winfo_reqheight()
        tip_width = self.winfo_reqwidth()

        screen_height = self.winfo_screenheight()
        if y + tip_height > screen_height:
            y = self._event.y_root - tip_height - 5 

        screen_width = self.winfo_screenwidth()
        if x + tip_width > screen_width:
             x = screen_width - tip_width - 5

        x = max(0, x); y = max(0, y)

        self.geometry(f"+{x}+{y}")
        self.deiconify()
        self.lift()
        self._show_id = None

    def _hide(self):
        """Internal method to hide the window."""
        self._show_id = None
        self._hide_id = None
        try:
            if self.winfo_exists():
                self.withdraw()
        except Exception:
            pass

class BaseDialog(ctk.CTkToplevel):
    """
    Base class for modal dialogs.
    Creates a toplevel window, grabs focus, and waits for a result.
    """
    def __init__(self, parent, title="Dialog"):
        super().__init__(parent)
        apply_tree_style()
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.title(title)
        
        self.result = None # Stores the dialog result
        self._parent = parent # Store parent for centering

        # Main content frame
        self.main_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.main_frame.pack(fill="both", expand=True, padx=15, pady=15)
        self.main_frame.grid_columnconfigure(0, weight=1)

        # CTkEntry placeholders don't paint until the widget's first
        # focus/redraw — force one once the window is actually mapped
        self.bind("<Map>", lambda _e: self.after_idle(self._repaint_placeholders), add="+")

    def _repaint_placeholders(self, widget=None):
        for child in (widget or self).winfo_children():
            if isinstance(child, ctk.CTkEntry):
                ph = child.cget("placeholder_text")
                if ph:
                    child.configure(placeholder_text=ph)  # triggers _draw()
            elif child.winfo_children():
                self._repaint_placeholders(child)

    def _center_window(self):
        """Centers the dialog over its parent window."""
        try:
            self.update_idletasks()
            parent_x = self._parent.winfo_x()
            parent_y = self._parent.winfo_y()
            parent_width = self._parent.winfo_width()
            parent_height = self._parent.winfo_height()
            
            dialog_width = self.winfo_width()
            dialog_height = self.winfo_height()
            
            x = parent_x + (parent_width // 2) - (dialog_width // 2)
            y = parent_y + (parent_height // 2) - (dialog_height // 2)
            
            self.geometry(f"+{x}+{y}")
        except Exception as e:
            logging.warning(f"Error centering dialog: {e}")

    def _on_ok(self, event=None):
        """Handles OK button click or Enter key press."""
        self.result = True # Mark as successful
        self.grab_release()
        self.destroy()

    def _on_cancel(self, event=None):
        """Handles Cancel button click or window close."""
        self.result = None # Mark as cancelled
        self.grab_release()
        self.destroy()

    def get_input(self):
        """Waits for the dialog to be destroyed and returns the result."""
        self.resizable(False, False)
        self._center_window() # Center *after* all widgets are created
        self.wait_window(self)
        return self.result

class UnlockDialog(BaseDialog):
    """Dialog for entering master password or setting it on first run."""
    def __init__(self, parent, first_run: bool = False, controller=None, title=None):
        # Ensure controller exists before proceeding
        if not controller:
            logging.critical("UnlockDialog requires a controller instance!")
            # Cannot proceed, maybe raise an error or handle differently
            super().__init__(parent, title="Error") # Init base to allow destroy
            _lbl(self, text="Internal Error: Controller missing.").pack(padx=20, pady=20)
            self.after(100, self.destroy)
            return

        self.controller = controller
        self.first_run = first_run
        title = title or ("Create Master Password" if first_run else "Unlock NerazimNet")
        super().__init__(parent, title=title) # Call BaseDialog init

        # --- Load images via controller ---
        self.show_icon = None
        self.hide_icon = None
        self.bg_image = None
        self.use_image_icons = False
        placeholder_img = None # Define placeholder ref
        try:
            if hasattr(self.controller, 'images') and self.controller.images:
                self.show_icon = self.controller.btn_images.get("eye-show")
                self.hide_icon = self.controller.btn_images.get("eye-hide")
                self.bg_image = self.controller.images.get("bg_gradient")

                # Define placeholder image for comparison
                placeholder_img = ctk.CTkImage(Image.new('RGB', (20,20), color='red'), size=(20,20))._light_image

                # Check if essential icons were loaded (not red squares)
                if self.show_icon and self.show_icon._light_image != placeholder_img and \
                   self.hide_icon and self.hide_icon._light_image != placeholder_img:
                    self.use_image_icons = True
                else:
                     raise ValueError("Eye icons loaded as placeholders.")
            else:
                raise ValueError("Controller images dictionary is missing or empty.")

        except Exception as e:
            logging.warning(f"UnlockDialog icons failed ({e}). Using text fallback.")
            self.show_icon = "👁️" # Text fallback
            self.hide_icon = "🔒" # Text fallback
            self.use_image_icons = False
            self.bg_image = None # Ensure no background if icons failed

        # --- UI Setup ---
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # Background Image (Optional)
        bg_frame_fg = "transparent" # Default background
        # Check if bg_image loaded correctly
        if self.bg_image and placeholder_img and self.bg_image._light_image != placeholder_img:
            self.bg_label = _lbl(self, text="", image=self.bg_image)
            self.bg_label.grid(row=0, column=0, sticky="nsew")
            # Determine fg_color based on appearance mode for better contrast on background
            bg_frame_fg = tk_color("bg")
        # else: use default transparent background

        # Centered Content Frame
        self.main_frame = ctk.CTkFrame(self, corner_radius=10, fg_color=bg_frame_fg)
        self.main_frame.grid(row=0, column=0, padx=30, pady=30, sticky="")

        self.geometry("400x300") # Fixed size
        self.resizable(False, False)

        # Create specific UI elements (unlock or setup)
        if self.first_run:
            self._create_password_setup_ui()
            self.after(100, lambda: self.entry1.focus_set() if self.winfo_exists() else None)
        else:
            self._create_unlock_ui()
            self.after(100, lambda: self.entry1.focus_set() if self.winfo_exists() else None)

    def _toggle_password_visibility(self, entry, button):
        if not entry or not button: return
        try:
            current_show = entry.cget("show")
            if current_show == "*":
                entry.configure(show="")
                button.configure(image=self.hide_icon if self.use_image_icons else None,
                                 text=self.hide_icon if not self.use_image_icons else "")
            else:
                entry.configure(show="*")
                button.configure(image=self.show_icon if self.use_image_icons else None,
                                 text=self.show_icon if not self.use_image_icons else "")
        except Exception as e:
             logging.warning(f"Error toggling password visibility: {e}")


    def _create_unlock_ui(self):
        _lbl(self.main_frame, text="NerazimNet", font=ctk.CTkFont(size=20, weight="bold")).pack(padx=30, pady=(30, 10))
        _lbl(self.main_frame, text="Enter Master Password:").pack(padx=30, pady=(10, 0))

        entry_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        entry_frame.pack(padx=30, pady=10)

        self.entry1 = ctk.CTkEntry(entry_frame, show="*", width=200)
        self.entry1.pack(side="left")
        self.entry1.bind("<Return>", self._on_ok)
        # Focus is set by app.py using after(150, ...)

        toggle_btn1 = ctk.CTkButton(entry_frame, image=self.show_icon if self.use_image_icons else None,
                                    text=self.show_icon if not self.use_image_icons else "",
                                    width=28, anchor="center", # Center icon/text
                                    command=lambda: self._toggle_password_visibility(self.entry1, toggle_btn1))
        toggle_btn1.pack(side="left", padx=(5, 0))

        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(padx=30, pady=(10, 20))

        ctk.CTkButton(button_frame, text="Unlock", command=self._on_ok, width=110).pack(side="left", padx=5)
        ctk.CTkButton(button_frame, text="Forgot Password?", command=self._on_forgot, width=110, fg_color="transparent", border_width=1, text_color=ctk.ThemeManager.theme["CTkLabel"]["text_color"]).pack(side="left", padx=5)

    def _create_password_setup_ui(self):
        _lbl(self.main_frame, text="Welcome to NerazimNet", font=ctk.CTkFont(size=20, weight="bold")).pack(padx=30, pady=(30, 10))
        _lbl(self.main_frame, text="Create a New Master Password:").pack(padx=30, pady=(10, 0))

        entry_frame1 = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        entry_frame1.pack(padx=30, pady=5)
        self.entry1 = ctk.CTkEntry(entry_frame1, show="*", width=200)
        self.entry1.pack(side="left")
        # Focus is set by app.py using after(150, ...)
        toggle_btn1 = ctk.CTkButton(entry_frame1, image=self.show_icon if self.use_image_icons else None, text=self.show_icon if not self.use_image_icons else "", width=28, anchor="center", command=lambda: self._toggle_password_visibility(self.entry1, toggle_btn1))
        toggle_btn1.pack(side="left", padx=(5, 0))

        _lbl(self.main_frame, text="Confirm Master Password:").pack(padx=30, pady=(10, 0))
        entry_frame2 = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        entry_frame2.pack(padx=30, pady=5)
        self.entry2 = ctk.CTkEntry(entry_frame2, show="*", width=200)
        self.entry2.pack(side="left")
        self.entry2.bind("<Return>", self._on_ok)
        toggle_btn2 = ctk.CTkButton(entry_frame2, image=self.show_icon if self.use_image_icons else None, text=self.show_icon if not self.use_image_icons else "", width=28, anchor="center", command=lambda: self._toggle_password_visibility(self.entry2, toggle_btn2))
        toggle_btn2.pack(side="left", padx=(5, 0))

        _lbl(self.main_frame, text="Allowed: A-Z a-z 0-9 Space !@#$%^&*()_+-=[]{}|;:,.<>?", font=ctk.CTkFont(size=10), wraplength=250).pack(padx=30, pady=5)
        ctk.CTkButton(self.main_frame, text="Create", command=self._on_ok, width=230).pack(padx=30, pady=20)

    def _on_ok(self, event=None):
        # Validate password input
        password = self.entry1.get() # Get password from first entry
        if self.first_run:
            password2 = self.entry2.get()
            # Regex includes space now
            allowed_chars = r"^[A-Za-z0-9 !@#$%^&*()_+\-=\[\]{}|;:,.<>?]*$"
            if password != password2:
                ErrorDialog(self, message="Passwords do not match.")
                return # Keep dialog open
            if not password: # Check if empty
                ErrorDialog(self, message="Password cannot be empty.")
                return
            if not re.fullmatch(allowed_chars, password):
                ErrorDialog(self, message="Password contains invalid characters.\nAllowed: A-Z a-z 0-9 Space !@#$%^&*()_+-=[]{}|;:,.<>?")
                return

        # If validation passes (or not first run), set result and close
        self.result = password
        super()._on_ok() # Calls BaseDialog._on_ok -> BaseDialog.destroy

    def _on_forgot(self):
        self.result = None # Ensure result is None if flow continues elsewhere
        if self.controller:
            logging.info("Forgot password button clicked.")
            # Destroy *this* dialog first to avoid multiple modals
            self.destroy()
            # Use 'after' to schedule the next step after this dialog is gone
            self.controller.after(50, self.controller.forgot_password)
        else:
             logging.warning("Forgot password clicked but no controller found.")
             self.destroy() # Just close


class LoadingDialog(BaseDialog):
    """Modal dialog showing an indeterminate progress bar."""
    def __init__(self, parent, title="Loading..."):
        super().__init__(parent, title=title)
        self.geometry("400x300")
        self.resizable(False, False)

        # Center content using grid
        self.grid_rowconfigure(0, weight=1) # Space above
        self.grid_rowconfigure(3, weight=1) # Space below
        self.grid_columnconfigure(0, weight=1)

        _lbl(self, text="Initializing NerazimNet...", font=ctk.CTkFont(size=16)).grid(row=0, column=0, padx=40, pady=(40, 10), sticky="s")

        self.progressbar = ctk.CTkProgressBar(self, mode="indeterminate")
        self.progressbar.grid(row=1, column=0, padx=40, pady=10, sticky="ew")
        self.progressbar.start() # Start animation

        _lbl(self, text="Please wait...", text_color=tk_color("fg_dim")).grid(row=2, column=0, padx=40, pady=(0, 40), sticky="n")

        self.protocol("WM_DELETE_WINDOW", lambda: None) # Prevent user from closing

        # BaseDialog already schedules centering

    def destroy(self):
        """Override destroy to stop the progress bar animation."""
        if hasattr(self, 'progressbar'):
            try:
                # Check if progressbar still exists before stopping
                if self.progressbar.winfo_exists():
                    self.progressbar.stop()
            except Exception as e:
                 logging.warning(f"Error stopping progress bar: {e}")
        super().destroy() # Call BaseDialog's safe destroy


class ProvisionDialog(BaseDialog):
    """Asks for credentials needed for server provisioning."""
    def __init__(self, parent, server_name: str, server_ip: str, title="Server Credentials"):
        super().__init__(parent, title=title)
        
        self.result = None # Stores dict on OK

        _lbl(self.main_frame, text=f"Enter credentials for: {server_name} ({server_ip})",
                       font=ctk.CTkFont(size=14, weight="bold")).pack(pady=(0, 10))
        _lbl(self.main_frame, text="These are used once for setup and are NOT saved.",
                       font=ctk.CTkFont(size=12), text_color="gray").pack(pady=(0, 15))

        grid_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        grid_frame.pack(fill="x")
        grid_frame.grid_columnconfigure(1, weight=1)

        _lbl(grid_frame, text="Admin User:").grid(row=0, column=0, padx=10, pady=5, sticky="w")
        self.user_entry = PlaceholderEntry(
            grid_frame, placeholder="e.g., 'root'")
        self.user_entry.grid(row=0, column=1, padx=10, pady=5, sticky="ew")

        _lbl(grid_frame, text="Admin Password:").grid(row=1, column=0, padx=10, pady=5, sticky="w")
        self.pass_entry = ttk.Entry(grid_frame, show="*")
        self.pass_entry.grid(row=1, column=1, padx=10, pady=5, sticky="ew")

        _lbl(grid_frame, text="Certbot Email:").grid(row=2, column=0, padx=10, pady=5, sticky="w")
        self.email_entry = PlaceholderEntry(
            grid_frame, placeholder="For Let's Encrypt SSL alerts")
        self.email_entry.grid(row=2, column=1, padx=10, pady=5, sticky="ew")

        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=20)
        
        self.ok_button = ttk.Button(button_frame, text="Start Provisioning",
                                    style="primary.TButton", command=self._on_ok)
        self.ok_button.pack(side="left", padx=10)

        self.cancel_button = ttk.Button(button_frame, text="Cancel", style="secondary.TButton",
                                        command=self._on_cancel)
        self.cancel_button.pack(side="left", padx=10)

        self.user_entry.focus_set()

    def _on_ok(self, event=None):
        user = self.user_entry.get().strip()
        password = self.pass_entry.get() # Don't strip password
        email = self.email_entry.get().strip()
        
        if not user:
             ErrorDialog(self, title="Input Error", message="Admin User cannot be empty.")
             return
        if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}\$?', user):
             ErrorDialog(self, title="Input Error",
                         message="Admin User must be a Linux username\n(lowercase letters, digits, '_' or '-').")
             return
        if not password:
             ErrorDialog(self, title="Input Error", message="Admin Password cannot be empty.")
             return
        if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email or ''):
             ErrorDialog(self, title="Input Error", message="Please enter a valid email for Certbot.")
             return
             
        self.result = {"user": user, "password": password, "email": email}
        self.grab_release()
        self.destroy()


class LogViewerDialog(BaseDialog):
    """A non-modal dialog to display log content."""
    def __init__(self, parent, log_content: str, title="View Logs"):
        # Override BaseDialog __init__ for non-modal behavior
        super(BaseDialog, self).__init__(parent) # Call CTkToplevel init
        
        self.transient(parent)
        # self.grab_set() # --- DO NOT GRAB ---
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.title(title)
        
        self.result = None
        self._parent = parent

        self.main_frame = ctk.CTkFrame(self, fg_color=tk_color("bg")) # Use self, not self.main_frame
        self.main_frame.pack(fill="both", expand=True)
        self.main_frame.grid_columnconfigure(0, weight=1)
        self.main_frame.grid_rowconfigure(0, weight=1)

        self.textbox = ctk.CTkTextbox(self.main_frame, wrap="none", font=ctk.CTkFont(family="Courier New", size=14))
        self.textbox.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")
        self.textbox.insert("1.0", log_content or "No log content available.")
        self.textbox.configure(state="disabled")
        
        # Auto-scroll to end
        self.textbox.see("end")

        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.grid(row=1, column=0, pady=(0, 10))

        # Add a refresh button? (Maybe later)
        
        self.ok_button = ttk.Button(button_frame, text="Close", style="primary.TButton",
                                    command=self._on_cancel)
        self.ok_button.pack()
        
        # --- Center and show (since get_input isn't called) ---
        self.resizable(True, True)
        self.geometry("700x500") # Start with a good size for logs
        self._center_window()
        self.ok_button.focus_set()

    def get_input(self):
        """Override to just show the window, not wait."""
        # This dialog is non-modal, so get_input shouldn't be called.
        # If it is, just log it.
        logging.warning("LogViewerDialog.get_input() called, but it's non-modal.")
        return None
    
class ProvisioningLogDialog(LogViewerDialog):
    """A log viewer that can be updated and shows a complete/failed status."""
    def __init__(self, parent, server_name: str, action: str = "Provisioning"):
        super().__init__(parent, log_content=f"Starting {action.lower()}...\n\n", title=f"{action}: {server_name}")

        self.action = action
        self.progressbar = ctk.CTkProgressBar(self.main_frame, mode="indeterminate")
        self.progressbar.grid(row=2, column=0, padx=10, pady=5, sticky="ew")
        self.progressbar.start()

        self.ok_button.configure(state="disabled") # Can't close until done
        self.all_logs = [f"Starting {action.lower()}...\n"]

    def update_log(self, log_lines: list):
        """Appends new lines to the log."""
        if not self.textbox or not self.textbox.winfo_exists(): return
        
        self.textbox.configure(state="normal")
        for line in log_lines:
            self.all_logs.append(line)
            self.textbox.insert("end", line + "\n")
        self.textbox.configure(state="disabled")
        self.textbox.see("end")

    def complete(self, success: bool):
        """Marks the provisioning as complete."""
        if not self.textbox or not self.textbox.winfo_exists(): return
        
        self.progressbar.stop()
        self.progressbar.grid_remove()
        
        self.textbox.configure(state="normal")
        action_upper = self.action.upper()
        if success:
            self.textbox.insert("end", f"\n--- {action_upper} COMPLETE (SUCCESS) ---\n")
            self.title(f"{self.action} Succeeded: {self.title().split(': ')[1]}")
        else:
            self.textbox.insert("end", f"\n--- {action_upper} FAILED ---\n")
            self.title(f"{self.action} FAILED: {self.title().split(': ')[1]}")
        
        self.textbox.configure(state="disabled")
        self.textbox.see("end")
        self.ok_button.configure(state="normal") # Enable close button

class ServerDialog(BaseDialog):
    """Dialog to add or edit a Server configuration."""
    def __init__(self, parent, controller, title="Add Server", initial_data=None):
        super().__init__(parent, title=title)
        
        self.controller = controller
        self.tooltip = controller.tooltip if hasattr(controller, 'tooltip') else None

        self.initial_data = initial_data or {}
        self.result = None # Will be a dict on OK
        
        # --- Form Frame ---
        form_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        form_frame.pack(fill="x", expand=True)
        form_frame.grid_columnconfigure(1, weight=1)
        
        row = 0
        _lbl(form_frame, text="Server Name:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.name_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., 'My VPS (Linode)'")
        self.name_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        
        row += 1
        _lbl(form_frame, text="IP Address / Host:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.ip_entry = PlaceholderEntry(
            form_frame,
            placeholder="e.g., '123.45.67.89' or 'server.example.com'")
        self.ip_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        row += 1
        _lbl(form_frame, text="Admin User:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.admin_user_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., 'deploy' or 'root'")
        self.admin_user_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        if self.tooltip:
             tooltip_text = "Sudo-capable user with your automation SSH key installed.\nSet automatically by provisioning; needed for route sync."
             self.admin_user_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.admin_user_entry.bind("<Leave>", self.tooltip.schedule_hide)

        row += 1
        _lbl(form_frame, text="Certbot Email:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.certbot_email_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., 'admin@example.com'")
        self.certbot_email_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        if self.tooltip:
             tooltip_text = "Email used for Let's Encrypt certificate registration during route sync."
             self.certbot_email_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.certbot_email_entry.bind("<Leave>", self.tooltip.schedule_hide)

        row += 1
        _lbl(form_frame, text="FRP Transport:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.transport_menu = ttk.Combobox(
            form_frame,
            values=["Auto (QUIC → TCP → WebSocket)", "QUIC", "TCP", "WebSocket"],
            state="readonly")
        self.transport_menu.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("How devices reach this server. Auto tries QUIC, then TCP, then\n"
                             "WebSocket when proxies can't connect — pick a fixed transport\n"
                             "to disable fallback.")
             self.transport_menu.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.transport_menu.bind("<Leave>", self.tooltip.schedule_hide)

        # --- *** UPDATED "MANUALLY CONFIGURED" CHECKBOX *** ---
        row += 1
        self.is_provisioned_var = ctk.BooleanVar() # Use a BooleanVar
        self.manual_config_checkbox = ttk.Checkbutton(
            form_frame,
            text="I have manually configured this server (Ready)",
            variable=self.is_provisioned_var,
        )
        self.manual_config_checkbox.grid(row=row, column=0, columnspan=2, padx=10, pady=10, sticky="w")
        # --- *** END CHANGE *** ---

        # --- Load initial data ---
        self.name_entry.insert(0, self.initial_data.get("name", ""))
        self.ip_entry.insert(0, self.initial_data.get("ip_address", ""))
        self.admin_user_entry.insert(0, self.initial_data.get("admin_user", ""))
        self.certbot_email_entry.insert(0, self.initial_data.get("certbot_email", ""))
        _transport_labels = {"auto": 0, "quic": 1, "tcp": 2, "websocket": 3}
        self.transport_menu.current(
            _transport_labels.get((self.initial_data.get("transport") or "auto").lower(), 0))
        
        # --- *** SET CHECKBOX STATE FROM LOADED DATA *** ---
        self.is_provisioned_var.set(self.initial_data.get("is_provisioned", False))

        # --- Button Frame ---
        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=20)
        
        self.ok_button = ttk.Button(button_frame, text="Save", style="primary.TButton",
                                    command=self._on_ok)
        self.ok_button.pack(side="left", padx=10)

        self.cancel_button = ttk.Button(button_frame, text="Cancel", style="secondary.TButton",
                                        command=self._on_cancel)
        self.cancel_button.pack(side="left", padx=10)

        self.name_entry.focus_set()
        self.bind("<Return>", self._on_ok)

    def _on_ok(self, event=None):
        name = self.name_entry.get().strip()
        ip_address = self.ip_entry.get().strip()

        if not name:
             ErrorDialog(self, title="Input Error", message="Server Name cannot be empty.")
             return
        if not ip_address:
             ErrorDialog(self, title="Input Error", message="IP Address / Host cannot be empty.")
             return
        if not self.admin_user_entry.get().strip():
             ErrorDialog(self, title="Input Error",
                         message="Admin User is required for provisioning and route sync.")
             return
        email = self.certbot_email_entry.get().strip()
        if email and not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
             ErrorDialog(self, title="Input Error", message="Certbot email looks invalid.")
             return
             
        # Merge new data with initial data (to preserve 'id')
        self.result = self.initial_data.copy()
        
        # --- *** EXPLICITLY REMOVE BOTH PASSWORD KEYS *** ---
        if "sudo_password" in self.result:
            logging.debug("Removing deprecated 'sudo_password' from server config.")
            self.result.pop("sudo_password", None)
            
        if "password" in self.result: # <-- ADDED THIS BLOCK
            logging.debug("Removing deprecated 'password' from server config.")
            self.result.pop("password", None)
        # --- *** END CHANGE *** ---

        _transport_values = ["auto", "quic", "tcp", "websocket"]
        self.result.update({
            "name": name,
            "ip_address": ip_address,
            "admin_user": self.admin_user_entry.get().strip(),
            "certbot_email": self.certbot_email_entry.get().strip(),
            "transport": _transport_values[max(self.transport_menu.current(), 0)],
            "obj_type": "server"
        })
        
        # Set 'is_provisioned' from checkbox
        self.result['is_provisioned'] = self.is_provisioned_var.get()
        
        self.grab_release()
        self.destroy()

class TunnelDialog(BaseDialog):
    """Dialog to add or edit a Tunnel configuration."""
    def __init__(self, parent, controller, title="Add Tunnel", initial_data=None):
        super().__init__(parent, title=title)
        
        self.controller = controller
        # --- FIX: Get shared tooltip instance ---
        self.tooltip = controller.tooltip if hasattr(controller, 'tooltip') else None

        self.initial_data = initial_data or {}
        self.result = None # Will be a dict on OK

        # --- Get data for dropdowns ---
        self.client_map, self.client_names = self.controller.get_clients_for_dropdown()
        self.servers_map = {s.get('name', 'N/A'): s.get('id', 'N/A') for s in self.controller.get_servers()}
        self.server_names = sorted(self.servers_map.keys())

        # --- Form Frame ---
        form_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        form_frame.pack(fill="x", expand=True)
        form_frame.grid_columnconfigure(1, weight=1)
        
        # --- NEW: Route Type Toggle ---
        row = 0
        _lbl(form_frame, text="Route Type:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        
        # Determine initial type
        initial_type = self.initial_data.get("route_type", "tunnel")
        self.route_type_var = ctk.StringVar(
            value={"local": "Local VPS Service", "wildcard": "Wildcard Ingress"}
                  .get(initial_type, "Tunnel to Device"))

        type_frame = ctk.CTkFrame(form_frame, fg_color="transparent")
        type_frame.grid(row=row, column=1, padx=10, pady=5, sticky="w")
        for label in ("Tunnel to Device", "Local VPS Service", "Wildcard Ingress"):
            ttk.Radiobutton(
                type_frame, text=label, value=label, variable=self.route_type_var,
                command=lambda: self._on_type_change(self.route_type_var.get())
            ).pack(side="left", padx=(0, 12))


        row += 1
        _lbl(form_frame, text="Hostname:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.hostname_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., 'app.example.com'")
        self.hostname_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = "The public-facing domain name (e.g., 'sms.mydomain.com')."
             self.hostname_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.hostname_entry.bind("<Leave>", self.tooltip.schedule_hide)

        row += 1
        _lbl(form_frame, text="Server:").grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.server_menu = ttk.Combobox(form_frame, values=self.server_names, state="readonly")
        self.server_menu.bind("<<ComboboxSelected>>",
                              lambda _e: self._on_server_select(self.server_menu.get()))
        if not self.server_names:
            self.server_menu.configure(values=["No servers configured"], state="disabled")
            self.server_menu.set("No servers configured")
        self.server_menu.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        # --- Dynamic Label for Port ---
        row += 1
        self.port_label = _lbl(form_frame, text="Remote Port:") # Will be updated by toggle
        self.port_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        
        self.remote_port_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., 8080 or 5000")
        self.remote_port_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        # --- Client Device (Hidden for Local) ---
        row += 1
        self.client_label = _lbl(form_frame, text="Client Device:")
        self.client_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        
        self.client_menu = ttk.Combobox(form_frame, values=self.client_names, state="readonly")
        self.client_menu.bind("<<ComboboxSelected>>",
                              lambda _e: self._on_client_select(self.client_menu.get()))
        if not self.client_names:
             self.client_menu.configure(values=["No devices available"], state="disabled")
             self.client_menu.set("No devices available")
        self.client_menu.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        # --- Local Destination (Hidden for Local) ---
        row += 1
        self.local_dest_label = _lbl(form_frame, text="Local Destination:")
        self.local_dest_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        
        self.local_dest_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., 'localhost:8080'")
        self.local_dest_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        # --- Extra Service Ports (e.g. LiveKit WebSocket) ---
        row += 1
        self.extra_ports_label = _lbl(form_frame, text="Extra Service Ports:")
        self.extra_ports_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")

        self.extra_ports_entry = PlaceholderText(
            form_frame, height=3, separator=",",
            placeholder="e.g., '7880:localhost:7880, raw:7881:localhost:7881'")
        self.extra_ports_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("Optional extra public:local port pairs.\n"
                             "Default (http/wss): e.g., '7880:localhost:7880'\n"
                             "Raw TCP (Nginx stream/L4): 'raw:7881:localhost:7881'\n"
                             "UDP port range (LiveKit/WebRTC): 'udp:50000-50020:localhost:50000-50020'")
             self.extra_ports_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.extra_ports_entry.bind("<Leave>", self.tooltip.schedule_hide)

        # --- Upload / Timeout limits (Nginx) ---
        row += 1
        self.max_upload_label = _lbl(form_frame, text="Max Upload Size:")
        self.max_upload_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.max_upload_menu = ttk.Combobox(
            form_frame, state="readonly",
            values=["Nginx Default (1 MB)", "10 MB", "100 MB", "1 GB", "Unlimited"])
        self.max_upload_menu.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("Optional nginx client_max_body_size override.\n"
                             "Empty/default = 1 MB — larger uploads get HTTP 413.")
             self.max_upload_menu.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.max_upload_menu.bind("<Leave>", self.tooltip.schedule_hide)

        row += 1
        self.proxy_timeout_label = _lbl(form_frame, text="Proxy Timeout (s):")
        self.proxy_timeout_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.proxy_timeout_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., '300' (empty = nginx default)")
        self.proxy_timeout_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("Seconds nginx waits for a response.\n"
                             "Raise for long-running requests (LLM streams, large exports).")
             self.proxy_timeout_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.proxy_timeout_entry.bind("<Leave>", self.tooltip.schedule_hide)

        # --- Access Protection ---
        row += 1
        self.auth_user_label = _lbl(form_frame, text="Auth User:")
        self.auth_user_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.auth_user_entry = PlaceholderEntry(
            form_frame, placeholder="Optional — enables password prompt")
        self.auth_user_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")

        row += 1
        self.auth_pass_label = _lbl(form_frame, text="Auth Password:")
        self.auth_pass_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")
        self.auth_pass_entry = PlaceholderEntry(
            form_frame, show="*", placeholder="Required if Auth User is set")
        self.auth_pass_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("Optional basic-auth gate: nginx prompts for these\n"
                             "credentials before proxying (htpasswd on the VPS).\n"
                             "Set both fields, or neither.")
             self.auth_user_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.auth_user_entry.bind("<Leave>", self.tooltip.schedule_hide)
             self.auth_pass_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.auth_pass_entry.bind("<Leave>", self.tooltip.schedule_hide)

        # --- Allowed IPs (server-side access list) ---
        row += 1
        self.allowed_ips_label = _lbl(form_frame, text="Allowed IPs:")
        self.allowed_ips_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")

        self.allowed_ips_entry = PlaceholderText(
            form_frame, height=2, separator=",",
            placeholder="e.g., '203.0.113.7, 10.0.0.0/8'")
        self.allowed_ips_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("Optional client IP allow list, comma-separated\n"
                             "(e.g., '203.0.113.7, 10.0.0.0/8'). Empty = allow all.\n"
                             "Enforced by Nginx on the VPS — your service never\n"
                             "sees denied requests.")
             self.allowed_ips_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.allowed_ips_entry.bind("<Leave>", self.tooltip.schedule_hide)

        # --- Rate Limit ---
        row += 1
        self.rate_limit_label = _lbl(form_frame, text="Rate Limit:")
        self.rate_limit_label.grid(row=row, column=0, padx=10, pady=5, sticky="w")

        self.rate_limit_entry = PlaceholderEntry(
            form_frame, placeholder="e.g., '10r/s' or '100r/m'")
        self.rate_limit_entry.grid(row=row, column=1, padx=10, pady=5, sticky="ew")
        if self.tooltip:
             tooltip_text = ("Optional per-client request cap, e.g. '10r/s' or '100r/m'\n"
                             "(a bare number means requests/second). Empty = unlimited.\n"
                             "Bursts up to 20 over the limit are let through.")
             self.rate_limit_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))
             self.rate_limit_entry.bind("<Leave>", self.tooltip.schedule_hide)

        # --- Auto Start ---
        row += 1
        self.auto_start_var = ctk.StringVar(value="on")
        self.auto_start_check = ttk.Checkbutton(form_frame, text="Auto-start on this device?",
                                                variable=self.auto_start_var, onvalue="on", offvalue="off")
        self.auto_start_check.grid(row=row, column=1, padx=10, pady=10, sticky="w")


        # --- Load initial data ---
        self.hostname_entry.insert(0, self.initial_data.get("hostname", ""))
        # Auto-suggest the next free port for tunnels only — for 'local'
        # routes this field is the app's own port on the VPS, not unique.
        default_port = "" if initial_type == "local" else self._default_remote_port(
            self.initial_data.get("server_id"))
        self._suggested_port = default_port or None
        self.remote_port_entry.insert(0, self.initial_data.get("remote_port") or default_port)
        self.local_dest_entry.insert(0, self.initial_data.get("local_destination", ""))
        self.extra_ports_entry.insert(0, self.initial_data.get("extra_ports", ""))
        self.proxy_timeout_entry.insert(0, str(self.initial_data.get("proxy_timeout") or ""))
        self.auth_user_entry.insert(0, self.initial_data.get("auth_user", ""))
        self.auth_pass_entry.insert(0, self.initial_data.get("auth_password", ""))
        self.allowed_ips_entry.insert(0, self.initial_data.get("allowed_ips", ""))
        self.rate_limit_entry.insert(0, self.initial_data.get("rate_limit", ""))
        self.max_upload_menu.set(
            {"10m": "10 MB", "100m": "100 MB", "1g": "1 GB", "0": "Unlimited"}
            .get(str(self.initial_data.get("max_upload_size") or ""), "Nginx Default (1 MB)"))
        
        # Set server dropdown
        initial_server_id = self.initial_data.get("server_id")
        for name, server_id in self.servers_map.items():
            if server_id == initial_server_id:
                self.server_menu.set(name); break
        
        # Set client dropdown
        initial_client_id = self.initial_data.get("client_device_id")
        for name, client_id in self.client_map.items():
            if client_id == initial_client_id:
                self.client_menu.set(name); break

        # CTkOptionMenu displayed values[0] automatically — a ttk.Combobox
        # stays empty unless set, which also trips 'A server must be
        # selected' on Save. Default both selects for new tunnels.
        if not self.server_menu.get() and self.server_names:
            self.server_menu.set(self.server_names[0])
            self._on_server_select(self.server_names[0])
        if not self.client_menu.get() and self.client_names:
            my_id = self.controller.get_my_device_id()
            default_client = next(
                (n for n, cid in self.client_map.items() if cid == my_id),
                self.client_names[0])
            self.client_menu.set(default_client)
            self._on_client_select(default_client)

        # Set auto-start (Handle 'auto_start_on_device_ids' logic)
        my_device_id = self.controller.get_my_device_id()
        auto_start_list = self.initial_data.get("auto_start_on_device_ids", [])
        if my_device_id in auto_start_list:
             self.auto_start_var.set("on")
        else:
             self.auto_start_var.set("off")
        
        # Trigger UI update based on initial type
        self._on_type_change(self.route_type_var.get())

        # --- Button Frame ---
        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=20)
        
        self.ok_button = ttk.Button(button_frame, text="Save", style="primary.TButton",
                                    command=self._on_ok)
        self.ok_button.pack(side="left", padx=10)

        self.cancel_button = ttk.Button(button_frame, text="Cancel", style="secondary.TButton",
                                        command=self._on_cancel)
        self.cancel_button.pack(side="left", padx=10)

        self.hostname_entry.focus_set()
        self.bind("<Return>", self._on_ok)

    def _default_remote_port(self, server_id: str = "") -> str:
        """Next free remote port: 10000 when no tunnels exist, else max(used)+1.

        Ports only need to be unique per VPS — scoped to `server_id` when
        given (empty = all tunnels). Counts each tunnel's remote_port plus
        the remote side of every extra_ports spec (range upper bounds
        included) so the suggestion can't collide with a bound port.
        """
        used = []
        for t in self.controller.get_tunnels():
            if server_id and t.get('server_id') != server_id:
                continue
            try:
                used.append(int(t.get('remote_port') or 0))
            except (TypeError, ValueError):
                pass
            for spec in (t.get('extra_ports') or '').split(','):
                m = re.fullmatch(
                    r'\s*(?:(?:raw|tcp|udp|http|wss):)?(\d+)(?:-(\d+))?:.*',
                    spec.strip())
                if m:
                    used.append(int(m.group(2) or m.group(1)))
        return str(max(used, default=9999) + 1)

    def _on_type_change(self, value):
        """Updates UI elements based on selected route type."""
        is_local = (value == "Local VPS Service")
        is_wildcard = (value == "Wildcard Ingress")

        if is_local:
            # Local Route Mode
            self.port_label.configure(text="App Port (VPS):")
            if self.tooltip:
                tooltip_text = "The port your service is listening on localhost (e.g., 5000)."
                self.remote_port_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))

            # Hide Tunnel-specific fields
            self.client_label.grid_remove()
            self.client_menu.grid_remove()
            self.local_dest_label.grid_remove()
            self.local_dest_entry.grid_remove()

            # Auto-start logic changes for local: always enabled for "this" device to apply config?
            # Or perhaps we treat "this device" as the controller for the local route.
            self.auto_start_check.configure(state="normal")

        else:
            # Tunnel / Wildcard Ingress Mode (both proxy to a local destination)
            self.port_label.configure(text="Remote Port:")
            if self.tooltip:
                 tooltip_text = "The port the *server* will listen on. Must be unique."
                 self.remote_port_entry.bind("<Enter>", lambda e, text=tooltip_text: self.tooltip.schedule_show(e, text))

            if is_wildcard:
                self.hostname_entry.configure(placeholder_text="e.g., '*.lab.example.com'")
                self.local_dest_entry.configure(placeholder_text="e.g., '127.0.0.1:80' (local Traefik/Nginx)")
            else:
                self.hostname_entry.configure(placeholder_text="e.g., 'app.example.com'")
                self.local_dest_entry.configure(placeholder_text="e.g., 'localhost:8080'")

            # Show Tunnel-specific fields
            self.client_label.grid()
            self.client_menu.grid()
            self.local_dest_label.grid()
            self.local_dest_entry.grid()

            # Re-apply client select logic
            self._on_client_select(self.client_menu.get())

    def _on_server_select(self, server_name: str):
        """Re-suggest the remote port for the newly picked server — ports
        are only unique per VPS. Never clobbers user-typed input."""
        if self.route_type_var.get() == "Local VPS Service":
            return
        current = self.remote_port_entry.get().strip()
        if current and current != (self._suggested_port or ""):
            return  # user (or an existing record) set a value — keep it
        suggestion = self._default_remote_port(self.servers_map.get(server_name))
        self._suggested_port = suggestion
        self.remote_port_entry.delete(0, "end")
        self.remote_port_entry.insert(0, suggestion)

    def _on_client_select(self, client_name: str):
        """Enables/Disables the auto-start checkbox based on client selection."""
        if self.route_type_var.get() == "Local VPS Service": return
        
        selected_client_id = self.client_map.get(client_name)
        my_device_id = self.controller.get_my_device_id()
        
        if selected_client_id == my_device_id:
             self.auto_start_check.configure(state="normal")
        else:
             self.auto_start_check.configure(state="disabled")
             self.auto_start_var.set("off")

    def _on_ok(self, event=None):
        # Enter inside a multiline Text field is a newline, not Submit —
        # the toplevel <Return> bind still sees it via bindtags.
        if event is not None and isinstance(event.widget, tk.Text):
            return
        hostname = self.hostname_entry.get().strip()
        remote_port = self.remote_port_entry.get().strip()
        server_name = self.server_menu.get()
        auto_start = self.auto_start_var.get() == "on"
        
        route_mode = {"Local VPS Service": "local",
                      "Wildcard Ingress": "wildcard"}.get(self.route_type_var.get(), "tunnel")

        # --- Validation ---
        if not hostname:
             ErrorDialog(self, title="Input Error", message="Hostname cannot be empty.")
             return
        if route_mode == "wildcard" and not hostname.startswith("*."):
             ErrorDialog(self, title="Input Error",
                         message="Wildcard Ingress requires a hostname like '*.lab.example.com'.")
             return
        if route_mode != "wildcard" and hostname.startswith("*."):
             ErrorDialog(self, title="Input Error",
                         message="A '*.hostname' requires the Wildcard Ingress route type.")
             return
        check_host = hostname[2:] if hostname.startswith("*.") else hostname
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]*", check_host):
             ErrorDialog(self, title="Input Error",
                         message="Hostname may only contain letters, digits, dots and dashes.")
             return
        if not server_name or server_name == "No servers configured":
             ErrorDialog(self, title="Input Error", message="A server must be selected.")
             return
        if not remote_port.isdigit() or not 1 <= int(remote_port) <= 65535:
             ErrorDialog(self, title="Input Error",
                         message="Port must be a number between 1 and 65535.")
             return
        for spec in (s.strip() for s in self.extra_ports_entry.get().split(",") if s.strip()):
            if not re.fullmatch(
                    r"(?:(?:raw|tcp|udp|http|wss):)?\d+(?:-\d+)?:[\w.\-]+:\d+(?:-\d+)?", spec):
                ErrorDialog(self, title="Input Error",
                            message=f"Invalid extra port spec: '{spec}'\n"
                                    "Format: [raw:|tcp:|udp:|http:|wss:]port:host:port")
                return

        proxy_timeout = self.proxy_timeout_entry.get().strip()
        if proxy_timeout and not (proxy_timeout.isdigit() and 1 <= int(proxy_timeout) <= 86400):
             ErrorDialog(self, title="Input Error",
                         message="Proxy Timeout must be a number of seconds (1-86400).")
             return

        auth_user = self.auth_user_entry.get().strip()
        auth_pass = self.auth_pass_entry.get()
        if bool(auth_user) != bool(auth_pass):
             ErrorDialog(self, title="Input Error",
                         message="Basic auth needs both an Auth User and an Auth Password (or neither).")
             return

        allowed_ips_raw = self.allowed_ips_entry.get().strip()
        for tok in (t.strip() for t in allowed_ips_raw.split(",") if t.strip()):
            try:
                ipaddress.ip_network(tok, strict=False)
            except ValueError:
                ErrorDialog(self, title="Input Error",
                            message=f"Invalid IP or CIDR in Allowed IPs: '{tok}'\n"
                                    "Examples: '203.0.113.7', '10.0.0.0/8'")
                return

        rate_limit_raw = self.rate_limit_entry.get().strip().lower()
        if rate_limit_raw:
            if rate_limit_raw.isdigit():
                rate_limit_raw = f"{rate_limit_raw}r/s"
            if not re.fullmatch(r"\d+r/[sm]", rate_limit_raw) or \
                    int(rate_limit_raw[:-3]) < 1:
                ErrorDialog(self, title="Input Error",
                            message=f"Invalid rate limit: '{rate_limit_raw}'\n"
                                    "Expected e.g. '10r/s', '100r/m', or a bare "
                                    "positive number for requests/second.")
                return

        server_id = self.servers_map.get(server_name)
        if not server_id:
             ErrorDialog(self, title="Internal Error", message="Could not map server name to an ID.")
             return

        # Prepare Result Dict
        self.result = self.initial_data.copy()
        
        if route_mode != "local":
            local_dest = self.local_dest_entry.get().strip()
            client_name = self.client_menu.get()
            
            if not client_name or client_name == "No devices available":
                 ErrorDialog(self, title="Input Error", message="A client device must be selected.")
                 return
            if not local_dest:
                 ErrorDialog(self, title="Input Error", message="Local Destination cannot be empty.")
                 return
            
            client_device_id = self.client_map.get(client_name)
            self.result.update({
                "local_destination": local_dest,
                "client_device_id": client_device_id,
            })
        else:
            # Local Mode: Clear tunnel-specific fields to avoid confusion
            self.result.update({
                "local_destination": "",
                "client_device_id": self.controller.get_my_device_id(), # Assign to self so we can control it
            })

        # --- Handle auto-start list ---
        my_device_id = self.controller.get_my_device_id()
        auto_start_list = self.initial_data.get("auto_start_on_device_ids", []).copy()
        
        if auto_start: 
            if my_device_id not in auto_start_list:
                 auto_start_list.append(my_device_id)
        else: 
            if my_device_id in auto_start_list:
                 auto_start_list.remove(my_device_id)

        self.result.update({
            "hostname": hostname,
            "server_id": server_id,
            "remote_port": remote_port, # In local mode, this is the App Port
            "auto_start_on_device_ids": auto_start_list,
            "obj_type": "tunnel",
            "extra_ports": self.extra_ports_entry.get().strip(), # public:local pairs (comma separated)
            "route_type": route_mode,
            "max_upload_size": {"10 MB": "10m", "100 MB": "100m", "1 GB": "1g",
                                 "Unlimited": "0"}.get(self.max_upload_menu.get(), ""),
            "proxy_timeout": proxy_timeout,
            "auth_user": auth_user,
            "auth_password": auth_pass,
            "allowed_ips": allowed_ips_raw,
            "rate_limit": rate_limit_raw,
        })

        self._check_dns_async(hostname, server_id)

        self.grab_release()
        self.destroy()

    def _check_dns_async(self, hostname: str, server_id: str):
        """Warns (post-save, non-blocking) when the hostname doesn't resolve
        to the server's address — the most common 'tunnel doesn't work' cause."""
        server = self.controller.get_object_by_id(server_id) or {}
        server_addr = (server.get('ip_address') or '').strip()
        if not server_addr or hostname.startswith('*.'):
            # '*.' never resolves directly — the check can't tell a healthy
            # wildcard record from a missing one.
            return
        controller = self.controller

        def worker():
            try:
                host_ips = {ai[4][0] for ai in socket.getaddrinfo(hostname, 443)}
            except OSError:
                host_ips = set()
            try:
                server_ips = {ai[4][0] for ai in socket.getaddrinfo(server_addr, 443)}
            except OSError:
                server_ips = {server_addr} if re.fullmatch(r"[\d.]+|[0-9a-fA-F:]+", server_addr) else set()
            if not host_ips:
                msg = (f"'{hostname}' does not resolve in DNS yet. The route won't work "
                       "until the record points to the server.")
            elif server_ips and not (host_ips & server_ips):
                msg = (f"'{hostname}' resolves to {', '.join(sorted(host_ips))}, "
                       f"but server '{server.get('name', server_addr)}' is at "
                       f"{', '.join(sorted(server_ips))}. Update the DNS record "
                       "for the route to work.")
            else:
                return
            try:
                controller.after(0, lambda: ErrorDialog(
                    controller, title="DNS Check",
                    message=f"{msg}\n\n(The tunnel was saved.)"))
            except RuntimeError:
                pass  # app shutting down

        threading.Thread(target=worker, daemon=True).start()

class InviteDialog(BaseDialog):
    """Displays a Syncthing invite QR code and text."""
    def __init__(self, parent, invite_string: str, title="Invite Device"):
        super().__init__(parent, title=title)
        
        self.invite_string = invite_string
        
        _lbl(self.main_frame, text="Scan this QR code or copy the string to sync another device:").pack(pady=(0, 10))
        
        # --- Generate QR Code ---
        try:
            qr = qrcode.QRCode(version=1, box_size=10, border=4)
            qr.add_data(self.invite_string)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            
            # Convert PIL image to CTkImage
            img_byte_arr = io.BytesIO()
            img.save(img_byte_arr, format='PNG')
            qr_image = ctk.CTkImage(Image.open(img_byte_arr), size=(250, 250))
            
            qr_label = _lbl(self.main_frame, image=qr_image, text="")
            qr_label.pack(pady=10)
            
        except Exception as e:
            logging.error(f"Failed to generate QR code: {e}")
            _lbl(self.main_frame, text="Failed to generate QR code.").pack(pady=10)
        
        # --- Invite String Entry ---
        entry_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        entry_frame.pack(fill="x", padx=10, pady=10)
        entry_frame.grid_columnconfigure(0, weight=1)
        
        self.invite_entry = PlaceholderText(
            entry_frame, height=3, separator=None, read_only=True)
        self.invite_entry.insert(0, self.invite_string)
        self.invite_entry.grid(row=0, column=0, sticky="ew")

        copy_button = ttk.Button(entry_frame, text="Copy", style="secondary.TButton",
                                 command=self._copy_invite)
        copy_button.grid(row=0, column=1, padx=(5, 0))
        self.copy_button = copy_button # Save ref

        # --- Close Button ---
        ok_button = ttk.Button(self.main_frame, text="Close", style="primary.TButton",
                               command=self._on_ok)
        ok_button.pack(pady=10)
        ok_button.focus_set()

    def _copy_invite(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.invite_string)
            self.copy_button.configure(text="Copied!")
            self.after(2000, lambda: self.copy_button.configure(text="Copy"))
        except Exception as e:
            logging.error(f"Failed to copy invite string to clipboard: {e}")
            self.copy_button.configure(text="Failed")

class AcceptInviteDialog(BaseDialog):
    """Prompt for a Syncthing invite string from another device."""
    def __init__(self, parent, controller, title="Accept Device Invite"):
        super().__init__(parent, title=title)
        self.controller = controller

        _lbl(self.main_frame,
             text="Paste the invite string shown on the other device:",
             wraplength=380, justify="left").pack(pady=(0, 10), fill="x")
        self.invite_entry = PlaceholderText(
            self.main_frame, height=4, separator="",
            placeholder="Paste the invite string here")
        self.invite_entry.pack(pady=(0, 15), padx=5, fill="x")

        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=5)
        self.ok_button = ttk.Button(button_frame, text="Accept", style="primary.TButton",
                                    command=self._on_accept)
        self.ok_button.pack(side="left", padx=10)
        self.cancel_button = ttk.Button(button_frame, text="Cancel", style="secondary.TButton",
                                        command=self._on_cancel)
        self.cancel_button.pack(side="left", padx=10)

        self.invite_entry.focus_set()
        self.bind("<Return>", self._on_accept)

    def _on_accept(self, event=None):
        # Enter inside the multiline invite box is a newline, not Accept.
        if event is not None and isinstance(event.widget, tk.Text):
            return
        invite = self.invite_entry.get().strip()
        if not invite:
            ErrorDialog(self, title="Input Error", message="Invite string cannot be empty.")
            return
        if len(invite.split('|')) != 2 or not all(p.strip() for p in invite.split('|')):
            ErrorDialog(self, title="Input Error",
                        message="Invalid invite format.\nExpected 'device_id|folder_label'.")
            return
        self.result = invite
        self.grab_release()
        self.destroy()


class WorkingDialog(BaseDialog):
    """Modal spinner shown while a long operation runs — no buttons, and
    cancel is disabled so it can't be dismissed mid-operation. The grab
    also blocks config edits while e.g. re-encryption is in progress."""
    def __init__(self, parent, title="Working…", message="Please wait…"):
        super().__init__(parent, title=title)
        _lbl(self.main_frame, text=message, justify="left").pack(pady=(0, 10))
        bar = ctk.CTkProgressBar(self.main_frame, mode="indeterminate")
        bar.pack(fill="x", padx=10, pady=(0, 5))
        bar.start()
        self._center_window()

    def _on_cancel(self, event=None):
        pass  # cannot be dismissed — it closes when the operation finishes


class ConfirmationDialog(BaseDialog):
    """A modal dialog to ask for Yes/No confirmation."""
    def __init__(self, parent, title="Confirm?", message="Are you sure?"):
        super().__init__(parent, title=title)
        
        _lbl(self.main_frame, text=message, wraplength=350, justify="left").pack(pady=(0, 20), fill="x")
        
        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=10)
        
        self.yes_button = ttk.Button(button_frame, text="Yes", style="primary.TButton",
                                     command=self._on_ok)
        self.yes_button.pack(side="left", padx=10)

        self.no_button = ttk.Button(button_frame, text="No", style="secondary.TButton",
                                    command=self._on_cancel)
        self.no_button.pack(side="left", padx=10)
        
        self.bind("<Return>", self._on_ok)
        self.bind("<Escape>", self._on_cancel)
        
        self.yes_button.focus_set()

class RecoveryKeyDialog(BaseDialog):
    """Displays the recovery key and a copy button."""
    def __init__(self, parent, recovery_key: str, title="Recovery Key"):
        super().__init__(parent, title=title)
        
        _lbl(self.main_frame, text="Save this key somewhere safe!\nIt's the only way to recover your account.",
                       wraplength=400, justify="center").pack(pady=(0, 10))
                       
        key_frame = ctk.CTkFrame(self.main_frame, fg_color=("gray90", "gray20"))
        key_frame.pack(fill="x", padx=10, pady=10)
        
        self.key_label = _lbl(key_frame, text=recovery_key, font=ctk.CTkFont(family="Courier New", size=16), wraplength=380, justify="center")
        self.key_label.pack(padx=15, pady=15)
        
        self.copy_button = ttk.Button(self.main_frame, text="Copy to Clipboard",
                                      style="secondary.TButton", command=self._copy_key)
        self.copy_button.pack(pady=10)

        self.ok_button = ttk.Button(self.main_frame, text="OK", style="primary.TButton",
                                    command=self._on_ok)
        self.ok_button.pack(pady=(0, 10))
        
        self.ok_button.focus_set()

    def _copy_key(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.key_label.cget("text"))
            self.copy_button.configure(text="Copied!")
            self.after(2000, lambda: self.copy_button.configure(text="Copy to Clipboard"))
        except Exception as e:
            logging.error(f"Failed to copy recovery key to clipboard: {e}")
            self.copy_button.configure(text="Copy Failed")

class ErrorDialog(BaseDialog):
    """A simple modal dialog to show an error message."""
    def __init__(self, parent, title="Error", message="An error occurred."):
        super().__init__(parent, title=title)
        
        _lbl(self.main_frame, text=message, wraplength=350, justify="left").pack(pady=(0, 20), fill="x")
        
        ok_button = ttk.Button(self.main_frame, text="OK", style="primary.TButton",
                               command=self._on_ok)
        ok_button.pack(pady=10)
        
        self.bind("<Return>", self._on_ok)
        self.bind("<Escape>", self._on_ok)
        
        ok_button.focus_set()
        
# Shared master-password policy (also enforced at first-run setup in app.py)
PASSWORD_PATTERN = r"^[A-Za-z0-9 !@#$%^&*()_+\-=\[\]{}|;:,.<>?]+$"
MIN_PASSWORD_LENGTH = 8


def _validate_new_password(pw: str, confirm: str) -> str | None:
    """Returns an error message, or None when the pair is acceptable."""
    if pw != confirm:
        return "Passwords do not match."
    if len(pw) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
    if not re.fullmatch(PASSWORD_PATTERN, pw):
        return "Password contains invalid characters."
    return None


class PasswordChangeDialog(BaseDialog):
    """Collects current + new master password."""
    def __init__(self, parent, title="Change Master Password"):
        super().__init__(parent, title=title)
        self.result = None

        grid_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        grid_frame.pack(fill="x")
        grid_frame.grid_columnconfigure(1, weight=1)

        _lbl(grid_frame, text="Current Password:").grid(row=0, column=0, padx=10, pady=5, sticky="w")
        self.old_entry = ttk.Entry(grid_frame, show="*")
        self.old_entry.grid(row=0, column=1, padx=10, pady=5, sticky="ew")

        _lbl(grid_frame, text="New Password:").grid(row=1, column=0, padx=10, pady=5, sticky="w")
        self.new_entry = ttk.Entry(grid_frame, show="*")
        self.new_entry.grid(row=1, column=1, padx=10, pady=5, sticky="ew")

        _lbl(grid_frame, text="Confirm New:").grid(row=2, column=0, padx=10, pady=5, sticky="w")
        self.confirm_entry = ttk.Entry(grid_frame, show="*")
        self.confirm_entry.grid(row=2, column=1, padx=10, pady=5, sticky="ew")

        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=20)
        ttk.Button(button_frame, text="Change Password", style="primary.TButton",
                   command=self._on_ok).pack(side="left", padx=10)
        ttk.Button(button_frame, text="Cancel", style="secondary.TButton",
                   command=self._on_cancel).pack(side="left", padx=10)
        self.old_entry.focus_set()

    def _on_ok(self, event=None):
        old = self.old_entry.get()
        new = self.new_entry.get()
        if not old:
            ErrorDialog(self, title="Input Error", message="Current password cannot be empty.")
            return
        err = _validate_new_password(new, self.confirm_entry.get())
        if err:
            ErrorDialog(self, title="Input Error", message=err)
            return
        self.result = {"old": old, "new": new}
        self.grab_release()
        self.destroy()


class RecoveryDialog(BaseDialog):
    """Collects the recovery key + a replacement master password."""
    def __init__(self, parent, title="Recover Password"):
        super().__init__(parent, title=title)
        self.result = None

        _lbl(self.main_frame,
                     text="Enter the recovery key you saved at setup,\nthen choose a new master password.",
                     font=ctk.CTkFont(size=12), text_color="gray").pack(pady=(0, 15))

        grid_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        grid_frame.pack(fill="x")
        grid_frame.grid_columnconfigure(1, weight=1)

        _lbl(grid_frame, text="Recovery Key:").grid(row=0, column=0, padx=10, pady=5, sticky="w")
        self.key_entry = PlaceholderText(
            grid_frame, height=2, separator="",
            placeholder="Recovery key from setup")
        self.key_entry.grid(row=0, column=1, padx=10, pady=5, sticky="ew")

        _lbl(grid_frame, text="New Password:").grid(row=1, column=0, padx=10, pady=5, sticky="w")
        self.new_entry = ttk.Entry(grid_frame, show="*")
        self.new_entry.grid(row=1, column=1, padx=10, pady=5, sticky="ew")

        _lbl(grid_frame, text="Confirm New:").grid(row=2, column=0, padx=10, pady=5, sticky="w")
        self.confirm_entry = ttk.Entry(grid_frame, show="*")
        self.confirm_entry.grid(row=2, column=1, padx=10, pady=5, sticky="ew")

        button_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
        button_frame.pack(pady=20)
        ttk.Button(button_frame, text="Recover", style="primary.TButton",
                   command=self._on_ok).pack(side="left", padx=10)
        ttk.Button(button_frame, text="Cancel", style="secondary.TButton",
                   command=self._on_cancel).pack(side="left", padx=10)
        self.key_entry.focus_set()

    def _on_ok(self, event=None):
        key = self.key_entry.get().strip()
        new = self.new_entry.get()
        if not key:
            ErrorDialog(self, title="Input Error", message="Recovery key cannot be empty.")
            return
        err = _validate_new_password(new, self.confirm_entry.get())
        if err:
            ErrorDialog(self, title="Input Error", message=err)
            return
        self.result = {"key": key, "new": new}
        self.grab_release()
        self.destroy()
