import hashlib
import ipaddress
import logging
import os
import re
import secrets
import shlex
import socket
import time
import sys
from fabric import Connection, Config
from invoke.exceptions import UnexpectedExit
from paramiko.ssh_exception import AuthenticationException
from io import BytesIO
from jinja2 import Environment, FileSystemLoader

from utils.htpasswd import htpasswd_line

class ServerProvisioner:
    """
    Handles one-time VPS provisioning (FRP server daemon + Nginx) and ongoing
    Nginx/Certbot route synchronization over administrative SSH.

    Administrative SSH is authenticated either with the automation SSH key
    (deployed to the admin user during provisioning) or with a one-off
    admin password supplied by the user.
    """

    FRP_BIND_PORT = 7000
    MANIFEST_PATH = "/etc/nginx/nerazimnet-managed.list"
    # Root-owned certbot wrapper — route-sync sudo must never get raw
    # `certbot *` because --pre-hook/--post-hook/--deploy-hook run as root.
    CERTBOT_WRAPPER_PATH = "/usr/local/bin/nerazimnet-certbot"
    MAX_STREAM_PORTS = 512  # cap on expanded port ranges (one server block each)

    # Fields interpolated into remote shell/sudoers must be charset-restricted:
    # these values can arrive via synced config, not just direct user input.
    _USERNAME_RE = re.compile(r'[a-z_][a-z0-9_-]{0,31}\$?')
    _HOSTNAME_RE = re.compile(
        r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?'
        r'(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*')
    _EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    _RATE_LIMIT_RE = re.compile(r'\d+r/[sm]')

    @staticmethod
    def _rate_zone_name(hostname: str) -> str:
        """Unique nginx limit_req_zone name for a hostname — zone names can't
        contain dots, and a hash suffix prevents sanitization collisions."""
        safe = re.sub(r'[^A-Za-z0-9]', '_', hostname)
        suffix = hashlib.sha256(hostname.encode()).hexdigest()[:6]
        return f"nrz_{safe}_{suffix}"

    @staticmethod
    def _parse_allowed_ips(raw: str) -> tuple[list[str], list[str]]:
        """Splits a comma-separated allow list into (valid CIDRs, rejected)."""
        valid, rejected = [], []
        for tok in (raw or '').split(','):
            tok = tok.strip()
            if not tok:
                continue
            try:
                ipaddress.ip_network(tok, strict=False)
                valid.append(tok)
            except ValueError:
                rejected.append(tok)
        return valid, rejected

    @staticmethod
    def _parse_rate_limit(raw: str) -> str:
        """Normalizes a rate limit to nginx syntax ('10r/s', '100r/m'); a
        bare integer means requests per second. Empty = unlimited."""
        raw = (raw or '').strip().lower()
        if not raw:
            return ''
        if raw.isdigit():
            return f"{raw}r/s" if int(raw) > 0 else None
        # '0r/s' would make nginx -t fail — require a positive rate.
        if ServerProvisioner._RATE_LIMIT_RE.fullmatch(raw) and int(raw[:-3]) > 0:
            return raw
        return None

    def __init__(self, host, admin_user, admin_password="", admin_key_path=None,
                 admin_key_passphrase=None, automation_public_key=None, frp_token=None,
                 frp_version="v0.71.0", certbot_email=""):
        """
        Initializes the provisioner.

        Args:
            host (str): The server's IP address or hostname.
            admin_user (str): The administrative (sudo-capable) user to connect as.
            admin_password (str): Optional admin password (one-off auth + sudo).
            admin_key_path (str): Optional path to the automation private key
                used for passwordless admin SSH (preferred for route syncs).
            admin_key_passphrase (str): Optional passphrase when the private
                key file is encrypted (it is for app-generated keys).
            automation_public_key (str): Public key content to install for the
                admin user during provisioning.
            frp_token (str): Shared auth token written to frps.toml.
            frp_version (str): FRP release tag to install (e.g. 'v0.71.0').
            certbot_email (str): Email address for Let's Encrypt registration.
        """
        self.host = host
        self.admin_user = admin_user
        self.admin_password = admin_password
        self.admin_key_path = admin_key_path
        self.admin_key_passphrase = admin_key_passphrase
        self.automation_public_key = automation_public_key
        self.frp_token = frp_token
        self.frp_version = frp_version
        self.certbot_email = certbot_email
        self.log_output = []
        # Nginx site configs found on the VPS that this app didn't write —
        # populated by sync_server_routes for the dashboard's
        # "Discovered" section.
        self.discovered_routes = []

        # --- DETERMINE TEMPLATE DIRECTORY PATH ---
        if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
            # Running packaged: templates are in resources/server-setup inside _MEIPASS
            base_path = sys._MEIPASS
            self.template_dir = os.path.join(base_path, 'resources', 'server-setup')
            logging.info(f"Running packaged. Template path: {self.template_dir}")
        else:
            # Running as script: determine path relative to this file
            self.script_dir = os.path.dirname(os.path.abspath(__file__)) # .../src/controllers
            project_root = os.path.dirname(os.path.dirname(self.script_dir)) # Go up two levels to project root
            self.template_dir = os.path.join(project_root, 'resources', 'server-setup')
            logging.info(f"Running script. Template path: {self.template_dir}")

        # Verify template directory exists - Raise error if not found
        if not os.path.isdir(self.template_dir):
             logging.error(f"Template directory NOT FOUND at: {self.template_dir}")
             raise FileNotFoundError(f"Template directory not found at {self.template_dir}. Ensure 'resources/server-setup' exists and is bundled.")

        try:
            # Load templates from the determined directory
            self.jinja_env = Environment(loader=FileSystemLoader(self.template_dir), autoescape=False)
            logging.debug("Jinja2 environment initialized successfully.")
        except Exception as e:
            logging.error(f"Failed to initialize Jinja2 environment: {e}", exc_info=True)
            raise RuntimeError(f"Failed to set up Jinja2 templating: {e}") from e
        # --- END PATH DETERMINATION ---


    def _log(self, message):
        """Helper to log messages."""
        logging.info(f"[Provisioner:{self.host}] {message}")
        self.log_output.append(message)

    def _connect(self) -> Connection:
        """Builds a Fabric connection using key auth (preferred) or password auth."""
        connect_kwargs = {}
        config = None
        if self.admin_key_path:
            connect_kwargs["key_filename"] = self.admin_key_path
            if self.admin_key_passphrase:
                connect_kwargs["passphrase"] = self.admin_key_passphrase
            # Key-authed sessions rely on the NOPASSWD sudoers rules for route sync,
            # but fall back to the admin password if one was supplied this session.
            if self.admin_password:
                config = Config(overrides={'sudo': {'password': self.admin_password}})
        elif self.admin_password:
            connect_kwargs["password"] = self.admin_password
            config = Config(overrides={'sudo': {'password': self.admin_password}})
        conn = Connection(host=self.host, user=self.admin_user,
                          connect_kwargs=connect_kwargs, config=config)
        # Fabric's default SSHClient uses AutoAddPolicy but never loads or
        # saves known_hosts — every connection would blindly trust any host
        # key, so a MITM could intercept provisioning (sudo password, SSH
        # keys) undetected. Load the user's known_hosts and let AutoAdd
        # persist first-seen keys (TOFU, like ssh's accept-new): a changed
        # key then raises BadHostKeyException instead of silently passing.
        try:
            client = conn.client
            client.load_system_host_keys()
            client._host_keys_filename = os.path.expanduser(
                os.path.join('~', '.ssh', 'known_hosts'))
        except Exception as e:
            self._log(f"⚠️ SSH known_hosts setup failed ({e}); "
                      "host key verification is OFF for this session.")
        return conn

    def _validate_principal(self) -> bool:
        """admin_user is embedded into remote shells and the sudoers file —
        restrict it to a plausible Linux username before use."""
        if not self._USERNAME_RE.fullmatch(self.admin_user or ''):
            self._log(f"❌ Invalid admin user '{self.admin_user}' "
                      "(must be a Linux username: [a-z_][a-z0-9_-]*).")
            return False
        return True

    def _upload_config(self, c: Connection, content: str, remote_path: str, mode: str = "644") -> None:
        """Uploads file content to a root-owned path via a /tmp staging file."""
        # Random suffix: a predictable name lets another local user pre-create
        # the staging file and race our put->sudo cp window.
        stage_path = (f"/tmp/nerazimnet-{os.path.basename(remote_path)}"
                      f".{secrets.token_hex(4)}")
        with BytesIO(content.encode('utf-8')) as file_obj:
            c.put(file_obj, remote=stage_path)
        c.sudo(f'cp {stage_path} {remote_path}', hide=True)
        c.sudo(f'chmod {mode} {remote_path}', hide=True)
        c.run(f'rm -f {stage_path}', warn=True, hide=True)

    # =========================================================================
    # One-time VPS provisioning
    # =========================================================================

    def provision_vps(self) -> tuple[bool, list[str]]:
        """
        Main entry point to perform full VPS provisioning.
        Connects as the admin user (password auth on first run).
        """
        self._log(f"Starting full VPS provisioning for {self.host} as '{self.admin_user}'...")
        if not self._validate_principal():
            return False, self.log_output
        if not self.frp_token:
            self._log("❌ No FRP auth token available. Configure credentials in Settings first.")
            return False, self.log_output
        try:
            with self._connect() as c:
                self._open_with_retry(c)
                self._log("Admin connection successful.")

                # Run setup steps sequentially, checking return values
                if not self._install_packages(c): return False, self.log_output
                if not self._deploy_admin_key(c): return False, self.log_output
                if not self._grant_sudo_permissions(c): return False, self.log_output
                if not self._deploy_certbot_wrapper(c): return False, self.log_output
                if not self._create_webroot(c): return False, self.log_output
                if not self._install_frps(c): return False, self.log_output
                if not self._write_frps_config(c): return False, self.log_output
                if not self._create_frps_service(c): return False, self.log_output
                if not self._tune_udp_buffers(c): return False, self.log_output
                if not self._configure_firewall(c): return False, self.log_output
                if not self._ensure_nginx_running(c): return False, self.log_output
                if not self._ensure_nginx_stream_support(c): return False, self.log_output
                if not self._verify_frps_endpoint(c): return False, self.log_output

                self._log("\n✅ Full VPS provisioning completed successfully!")
                return True, self.log_output
        except Exception as e:
            self._log(f"\n❌ A critical error occurred during provisioning: {e}")
            logging.error(f"Provisioning failed for {self.host}", exc_info=True)
            return False, self.log_output

    def _install_packages(self, c: Connection) -> bool:
        """Updates apt cache and installs required packages."""
        self._log("Updating package cache and installing required packages...")
        packages = [
            "nginx-extras", "certbot", "python3-certbot-nginx",
            "fail2ban", "ufw", "lsof", "curl", "tar"
        ]

        apt_command = "DEBIAN_FRONTEND=noninteractive apt-get -y "

        try:
            # Run update and install in one command
            c.sudo(f"{apt_command} update && {apt_command} install {' '.join(packages)}", hide=True)
            self._log("Packages installed successfully.")
            return True
        except UnexpectedExit as e:
            self._log(f"❌ Failed to install packages: {e}")
            return False

    def _deploy_admin_key(self, c: Connection) -> bool:
        """
        Installs the automation public key into the admin user's authorized_keys
        so route syncs can run later over passwordless admin SSH.
        """
        if not self.automation_public_key:
            self._log("⚠️ No automation public key provided; skipping admin key deployment.")
            self._log("   Route sync will require the admin password each time.")
            return True

        self._log(f"Installing automation key for admin user '{self.admin_user}'...")
        key_line = self.automation_public_key.strip()
        # The key is written inside single quotes in remote shell commands —
        # reject anything that could break out of them.
        if "'" in key_line or '\n' in key_line or '\r' in key_line:
            self._log("❌ Automation public key contains invalid characters.")
            return False
        try:
            home_dir = c.run('echo "$HOME"', hide=True).stdout.strip()
            ssh_dir = f"{home_dir}/.ssh"
            authorized_keys = f"{ssh_dir}/authorized_keys"

            c.run(f'mkdir -p {ssh_dir} && chmod 700 {ssh_dir}', hide=True)
            # Append the key only if it is not already present
            check = c.run(f"grep -qF '{key_line}' {authorized_keys} 2>/dev/null", warn=True, hide=True)
            if check.ok:
                self._log("Automation key already present.")
            else:
                c.run(f"echo '{key_line}' >> {authorized_keys}", hide=True)
                c.run(f'chmod 600 {authorized_keys}', hide=True)
                self._log("Automation key installed.")

            self._log("✅ Admin key configuration completed.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to deploy admin key: {e}")
            logging.error("Exception during admin key deployment", exc_info=True)
            return False

    def _grant_sudo_permissions(self, c: Connection) -> bool:
        """
        Grants the admin user NOPASSWD sudo for the specific commands needed by
        route synchronization (Nginx config writes, Certbot via wrapper, UFW,
        reloads). The automation key is intentionally NOT root-equivalent:
        no certbot hooks, no kill, and file writes are confined to the
        Nginx route files NerazimNet actually manages.
        """
        self._log(f"Granting route-sync sudo permissions to '{self.admin_user}'...")
        sudoers_file_path = "/etc/sudoers.d/nerazimnet-routes"
        allowed_commands = [
            "/usr/sbin/nginx -t",
            "/usr/sbin/nginx -s reload",
            "/usr/bin/systemctl reload nginx",
            "/bin/systemctl reload nginx",
            f"{self.CERTBOT_WRAPPER_PATH} *",
            "/usr/sbin/ufw allow */tcp",
            "/usr/sbin/ufw allow */udp",
            "/usr/bin/cp /tmp/nerazimnet-* /etc/nginx/sites-available/*",
            "/usr/bin/cp /tmp/nerazimnet-* /etc/nginx/streams-available/*",
            "/usr/bin/cp /tmp/nerazimnet-* /etc/nginx/nerazimnet-managed.list",
            "/usr/bin/cp /tmp/nerazimnet-* /etc/nginx/htpasswd-*",
            "/usr/bin/ln -sfn /etc/nginx/sites-available/* /etc/nginx/sites-enabled/",
            "/usr/bin/ln -sfn /etc/nginx/streams-available/* /etc/nginx/streams-enabled/",
            "/usr/bin/rm -f /etc/nginx/sites-available/*",
            "/usr/bin/rm -f /etc/nginx/sites-enabled/*",
            "/usr/bin/rm -f /etc/nginx/streams-available/*",
            "/usr/bin/rm -f /etc/nginx/streams-enabled/*",
            "/usr/bin/chmod 644 /etc/nginx/sites-available/*",
            "/usr/bin/chmod 644 /etc/nginx/streams-available/*",
            "/usr/bin/chmod 644 /etc/nginx/nerazimnet-managed.list",
            "/usr/bin/chmod 644 /etc/nginx/htpasswd-*",
            "/usr/bin/rm -f /etc/nginx/htpasswd-*",
            "/usr/bin/mkdir -p /etc/nginx/streams-available /etc/nginx/streams-enabled",
            "/bin/mkdir -p /etc/nginx/streams-available /etc/nginx/streams-enabled",
        ]
        sudo_line = f"{self.admin_user} ALL=(ALL) NOPASSWD: {', '.join(allowed_commands)}"

        try:
            check_cmd = f"test -f {sudoers_file_path} && grep -q -F '{sudo_line}' {sudoers_file_path}"
            result = c.run(check_cmd, warn=True, hide=True)

            if result.ok:
                self._log("Sudo permissions already configured correctly.")
                return True

            self._log("Configuring sudo permissions...")
            self._upload_config(c, sudo_line + "\n", sudoers_file_path, mode="440")
            self._log("Sudo permissions granted.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to grant sudo permissions: {e}")
            return False

    def _deploy_certbot_wrapper(self, c: Connection) -> bool:
        """
        Installs the root-owned certbot wrapper (idempotent on content hash).
        Called during provisioning (password sudo) and best-effort during
        route sync — a NOPASSWD-only session cannot write /usr/local/bin,
        which is intentional: the automation key then can't replace a
        root-executed script.
        """
        try:
            content = self.jinja_env.get_template('nerazimnet-certbot.sh.j2').render()
            marker = hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]
            check = c.run(f"grep -qF '{marker}' {self.CERTBOT_WRAPPER_PATH} 2>/dev/null",
                          warn=True, hide=True)
            if check.ok:
                return True
            self._log("Installing certbot wrapper (nerazimnet-certbot)...")
            content += f"\n# sha256:{marker}\n"
            self._upload_config(c, content, self.CERTBOT_WRAPPER_PATH, mode="755")
            self._log("Certbot wrapper installed.")
            return True
        except Exception as e:
            self._log(f"⚠️ Could not install certbot wrapper: {e} "
                      "(route sync will fall back to direct certbot)")
            return False

    def _create_webroot(self, c: Connection) -> bool:
        """Creates the webroot directory for Certbot challenges."""
        self._log("Creating webroot directory for Certbot...")
        webroot_path = "/var/www/html"
        try:
            c.sudo(f'mkdir -p {webroot_path}', hide=True)
            c.sudo(f'chmod 755 {webroot_path}', hide=True)
            self._log("Webroot directory created.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to create webroot directory: {e}")
            return False

    def _install_frps(self, c: Connection) -> bool:
        """Downloads the Linux frps binary and installs it to /usr/local/bin/frps."""
        self._log(f"Installing FRP server binary ({self.frp_version})...")

        # Skip if the installed version already matches
        try:
            ver_result = c.run('/usr/local/bin/frps --version', warn=True, hide=True)
            if ver_result.ok and self.frp_version.lstrip('v') in ver_result.stdout:
                self._log("frps already installed at the requested version.")
                return True
        except Exception:
            pass

        plain_version = self.frp_version.lstrip('v')
        tag = self.frp_version if self.frp_version.startswith('v') else f"v{self.frp_version}"

        # FRP publishes per-arch archives; many budget VPS tiers are ARM64
        arch_result = c.run('uname -m', hide=True)
        machine = arch_result.stdout.strip()
        frp_arch = {'x86_64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64',
                    'armv7l': 'arm', 'armv6l': 'arm', 'i386': '386', 'i686': '386'}.get(machine)
        if not frp_arch:
            self._log(f"❌ Unsupported server architecture: {machine}")
            return False
        archive_name = f"frp_{plain_version}_linux_{frp_arch}"
        url = f"https://github.com/fatedier/frp/releases/download/{tag}/{archive_name}.tar.gz"
        self._log(f"Detected {machine} -> {archive_name}")

        try:
            c.run(f'curl -fsSL -o /tmp/frp.tar.gz "{url}"', hide=True)
            c.run(f'tar -xzf /tmp/frp.tar.gz -C /tmp {archive_name}/frps', hide=True)
            c.sudo('cp /tmp/' + archive_name + '/frps /usr/local/bin/frps', hide=True)
            c.sudo('chmod 755 /usr/local/bin/frps', hide=True)
            c.run('rm -rf /tmp/frp.tar.gz /tmp/' + archive_name, warn=True, hide=True)
            self._log("frps binary installed to /usr/local/bin/frps.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to install frps: {e}")
            logging.error("frps install failed", exc_info=True)
            return False

    def _write_frps_config(self, c: Connection) -> bool:
        """Writes /etc/frp/frps.toml with QUIC enabled and the shared auth token."""
        self._log("Writing /etc/frp/frps.toml ...")
        try:
            template = self.jinja_env.get_template('frps.toml.j2')
            content = template.render(
                bind_port=self.FRP_BIND_PORT,
                quic_bind_port=self.FRP_BIND_PORT,
                frp_token=self.frp_token,
            )
            c.sudo('mkdir -p /etc/frp', hide=True)
            self._upload_config(c, content, '/etc/frp/frps.toml', mode='600')
            self._log("frps.toml written.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to write frps.toml: {e}")
            return False

    def _create_frps_service(self, c: Connection) -> bool:
        """Creates and starts the systemd unit for frps."""
        self._log("Creating frps systemd service...")
        try:
            template = self.jinja_env.get_template('frps.service.j2')
            content = template.render()
            self._upload_config(c, content, '/etc/systemd/system/frps.service')
            c.sudo('systemctl daemon-reload', hide=True)
            c.sudo('systemctl enable frps', hide=True)
            c.sudo('systemctl restart frps', hide=True)

            status = c.sudo('systemctl is-active frps', warn=True, hide=True)
            if status.ok and 'active' in status.stdout:
                self._log("frps service is active.")
                return True
            self._log("❌ frps service did not report 'active' after start.")
            c.run('journalctl -u frps -n 20 --no-pager', warn=True)
            return False
        except Exception as e:
            self._log(f"❌ Failed to create frps service: {e}")
            return False

    def _tune_udp_buffers(self, c: Connection) -> bool:
        """Raises kernel UDP buffer limits for the QUIC transport — frp's
        QUIC path (like quic-go) is throughput-limited by the default
        net.core.rmem_max/wmem_max."""
        self._log("Tuning kernel UDP buffers for QUIC transport...")
        content = ("# NerazimNet: QUIC transports need larger UDP buffers than\n"
                   "# the kernel defaults to reach line rate.\n"
                   "net.core.rmem_max=7500000\n"
                   "net.core.wmem_max=7500000\n")
        try:
            self._upload_config(c, content, '/etc/sysctl.d/90-nerazimnet-quic.conf')
            # Non-fatal: containers (OpenVZ/LXC) often can't set net.core.* —
            # QUIC still works, just slower.
            result = c.sudo('sysctl -p /etc/sysctl.d/90-nerazimnet-quic.conf',
                            warn=True, hide=True)
            if result.ok:
                self._log("UDP buffer limits applied (7.5MB rmem/wmem).")
            else:
                self._log("⚠️ Could not apply UDP buffer limits (read-only "
                          "/proc/sys — likely a container). QUIC will still work.")
            return True
        except Exception as e:
            self._log(f"⚠️ UDP buffer tuning skipped: {e}")
            return True

    def _configure_firewall(self, c: Connection) -> bool:
        """Configures UFW for admin SSH, Nginx, and FRP (TCP fallback + QUIC/UDP)."""
        self._log("Configuring firewall (UFW)...")
        try:
            # Check if ufw is active first
            status_result = c.sudo('ufw status', hide=True, warn=True)
            is_active = 'Status: active' in status_result.stdout

            # Allow necessary services/ports
            c.sudo('ufw allow OpenSSH', hide=True) # Admin SSH still required
            c.sudo('ufw allow "Nginx Full"', hide=True) # Handles 80 and 443
            c.sudo(f'ufw allow {self.FRP_BIND_PORT}/tcp', hide=True) # FRP fallback transport
            c.sudo(f'ufw allow {self.FRP_BIND_PORT}/udp', hide=True) # FRP QUIC transport
            self._log("Firewall rules for SSH, Nginx, and FRP (7000 tcp/udp) added/updated.")

            if not is_active:
                self._log("Enabling firewall...")
                c.sudo('ufw --force enable', hide=True) # Use --force for non-interactive
                self._log("Firewall enabled.")
            else:
                 self._log("Firewall is already active.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to configure firewall: {e}")
            return False

    def _ensure_nginx_running(self, c: Connection) -> bool:
        """Ensures the Nginx service is started and enabled on boot."""
        self._log("Ensuring Nginx service is running and enabled...")
        try:
            # Use systemctl if available. We restart (not just start) so a freshly
            # installed nginx-extras binary with stream support is loaded.
            if c.run('command -v systemctl', hide=True, warn=True).ok:
                self._log("Restarting Nginx service with systemctl...")
                c.sudo('systemctl enable nginx', hide=True)
                c.sudo('systemctl restart nginx', hide=True)
            # Fallback for older systems (less likely but possible)
            elif c.run('command -v update-rc.d', hide=True, warn=True).ok:
                 self._log("Restarting Nginx service with service...")
                 c.sudo('update-rc.d nginx defaults', hide=True)
                 c.sudo('service nginx restart', hide=True)
            else:
                 self._log("❌ Could not determine service manager (systemctl or service). Cannot manage Nginx service.")
                 return False

            self._log("Nginx service restarted and enabled.")

            # Verify the running Nginx binary supports the stream module
            try:
                nginx_flags = c.sudo('/usr/sbin/nginx -V', hide=True, warn=True)
                if nginx_flags.ok:
                    flags = nginx_flags.stderr.strip().split()
                    with_stream = any(f.startswith('--with-stream') for f in flags)
                    self._log(f"Nginx stream module support detected: {with_stream}")
                    if not with_stream:
                        self._log("⚠️ Nginx does not appear to have --with-stream. Raw TCP/UDP forwarding will not work.")
                    else:
                        self._log(f"Stream flag(s): {[f for f in flags if f.startswith('--with-stream')]}")
                else:
                    self._log("⚠️ Could not verify Nginx compile flags.")
            except Exception as e:
                self._log(f"⚠️ Could not verify Nginx compile flags: {e}")

            return True
        except Exception as e:
            self._log(f"❌ Failed to start/enable Nginx service: {e}")
            return False

    def _ensure_nginx_stream_support(self, c: Connection) -> bool:
        """Creates stream config directories and ensures nginx.conf includes them."""
        self._log("Ensuring Nginx stream (raw TCP/UDP) support...")
        try:
            # Create stream config directories
            c.sudo('mkdir -p /etc/nginx/streams-available /etc/nginx/streams-enabled', hide=True)
            c.sudo('chown root:root /etc/nginx/streams-available /etc/nginx/streams-enabled', hide=True)
            c.sudo('chmod 755 /etc/nginx/streams-available /etc/nginx/streams-enabled', hide=True)
            self._log("Nginx stream config directories created.")

            # Ensure nginx.conf has a top-level stream include
            nginx_conf = "/etc/nginx/nginx.conf"
            stream_line = "stream { include /etc/nginx/streams-enabled/*; }"
            check_result = c.run(f'grep -qF "{stream_line}" {nginx_conf}', warn=True, hide=True)
            if not check_result.ok:
                self._log("Adding stream include to nginx.conf...")
                c.sudo(f'sh -c \'printf "\\n{stream_line}\\n" >> {nginx_conf}\'', hide=True)
                self._log("Stream include added to nginx.conf.")
            else:
                self._log("Stream include already present in nginx.conf.")

            # Reload Nginx so the stream include is actually active
            self._log("Reloading Nginx to activate stream support...")
            reload_result = c.sudo('/usr/sbin/nginx -t && systemctl reload nginx', hide=True, warn=True)
            if reload_result.ok:
                self._log("Nginx reloaded with stream support.")
            else:
                self._log("❌ Nginx config test or reload failed; stream support may not be active.")
                return False

            return True
        except Exception as e:
            self._log(f"❌ Failed to ensure Nginx stream support: {e}")
            logging.error("Nginx stream support setup failed", exc_info=True)
            return False

    def _verify_frps_endpoint(self, c: Connection) -> bool:
        """Post-install check: frps must listen on 7000/tcp+udp AND be
        reachable from the public internet. OS firewalls (UFW) are opened
        during provisioning, but many VPS providers (IONOS, Oracle, AWS
        security groups) have an external firewall we cannot touch — the
        only way to know is to actually connect."""
        try:
            tcp = c.run("ss -tln | grep ':7000' || true", warn=True, hide=True)
            udp = c.run("ss -uln | grep ':7000' || true", warn=True, hide=True)
            if ':7000' not in (tcp.stdout or ''):
                self._log("❌ frps is not listening on TCP 7000 — check 'journalctl -u frps'.")
                return False
            if ':7000' not in (udp.stdout or ''):
                self._log("⚠️ frps is not listening on UDP 7000 — QUIC transport won't work (TCP fallback may still).")
            else:
                self._log("frps is listening on 7000/tcp + 7000/udp.")

            try:
                with socket.create_connection((self.host, self.FRP_BIND_PORT), timeout=5):
                    self._log("Verified: port 7000 is reachable from the internet.")
            except OSError:
                self._log("\n" + "!" * 60)
                self._log(f"⚠️  frps IS RUNNING but port 7000 is NOT reachable from outside.")
                self._log("    UFW is configured — this means your VPS PROVIDER's firewall")
                self._log("    is dropping the packets (e.g. IONOS Cloud Panel firewall,")
                self._log("    AWS security groups, Oracle security lists).")
                self._log("    >> Open inbound TCP 7000 AND UDP 7000 in your provider's panel <<")
                self._log("    Tunnels cannot connect until this is fixed.")
                self._log("!" * 60 + "\n")
            return True
        except Exception as e:
            self._log(f"⚠️ Could not verify frps endpoint: {e}")
            return True  # verification failure itself isn't fatal

    # =========================================================================
    # Route synchronization (runs when tunnel configs are saved)
    # =========================================================================

    def sync_server_routes(self, tunnels: list[dict]) -> tuple[bool, list[str]]:
        """
        Generates Nginx server blocks, obtains certificates via certbot --nginx,
        and reloads Nginx for every tunnel hosted on this server.

        Called over administrative SSH when a user saves a tunnel. Uses the
        automation SSH key when available, otherwise the admin password.

        Args:
            tunnels: All tunnel config dicts whose server_id matches this server.
        """
        self._log(f"Synchronizing Nginx routes on {self.host} ({len(tunnels)} tunnel(s))...")
        if not self._validate_principal():
            return False, self.log_output
        try:
            with self._connect() as c:
                self._open_with_retry(c)
                self._log("Admin connection established for route sync.")

                # Best effort: NOPASSWD-only sessions can't write /usr/local/bin
                # (by design); _ensure_certificate falls back to direct certbot.
                self._deploy_certbot_wrapper(c)

                server_ip = self._resolve_server_ip(c)
                if not server_ip:
                    self._log("⚠️ Could not resolve public server IP; extra-port listeners will bind all interfaces.")

                # Emit [::] listeners only when the kernel supports them —
                # listen [::] fails outright when IPv6 is disabled.
                ipv6 = c.run('test -f /proc/net/if_inet6', warn=True, hide=True).ok
                self._log(f"IPv6 listeners: {'enabled' if ipv6 else 'skipped (kernel IPv6 disabled)'}")

                managed_names = set()
                for tunnel in tunnels:
                    if not self._sync_single_route(c, tunnel, server_ip, ipv6=ipv6):
                        return False, self.log_output
                    managed_names.add(self._conf_name(tunnel['hostname']))

                if not self._cleanup_stale_configs(c, managed_names):
                    return False, self.log_output

                managed_hostnames = {t['hostname'] for t in tunnels}
                self.discovered_routes = self._discover_foreign_routes(
                    c, managed_names, managed_hostnames)
                if self.discovered_routes:
                    self._log(f"Discovered {len(self.discovered_routes)} Nginx "
                              "route(s) not managed by NerazimNet — see the "
                              "server's 'Discovered' section on the dashboard.")
                    for d in self.discovered_routes:
                        if d['conflict']:
                            self._log(f"⚠️ ROUTE CONFLICT: '{d['file']}' also claims "
                                      f"server_name '{', '.join(d['conflict'])}' — "
                                      "another system is competing for this "
                                      "hostname's traffic.")

                # Final validation + reload
                self._log("Testing final Nginx configuration...")
                test_result = c.sudo('/usr/sbin/nginx -t', warn=True, hide=True)
                if not test_result.ok:
                    self._log(f"❌ Nginx config test failed: {test_result.stderr.strip()}")
                    return False, self.log_output
                c.sudo('systemctl reload nginx', hide=True)
                self._log("Nginx reloaded with synchronized routes.")

                self._log("✅ Route synchronization completed successfully!")
                return True, self.log_output
        except Exception as e:
            self._log(f"\n❌ A critical error occurred during route sync: {e}")
            logging.error(f"Route sync failed for {self.host}", exc_info=True)
            return False, self.log_output

    @staticmethod
    def _open_with_retry(c: Connection, attempts: int = 3, delay_s: float = 3.0):
        """Opens the transport eagerly with brief retries. Fabric opens
        lazily on first run(), so a VPS momentarily refusing the SSH
        banner (load, MaxStartups churn) otherwise surfaces mid-flow —
        and each step's lazy open retries into the same dead window."""
        for i in range(attempts):
            try:
                c.open()
                return
            except Exception as e:
                # Bad credentials can't heal with time — don't retry those.
                if isinstance(e, AuthenticationException) or i == attempts - 1:
                    raise
                time.sleep(delay_s)

    def _resolve_server_ip(self, c: Connection) -> str:
        """Resolves the server's primary public IPv4 for binding extra-port listeners."""
        try:
            result = c.run(
                "ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.*src \\([0-9.][0-9.]*\\).*/\\1/p' | head -1",
                warn=True, hide=True
            )
            ip = result.stdout.strip()
            if re.fullmatch(r'[0-9.]+', ip or ''):
                return ip
            # Fallback: first non-private global address
            result = c.run(
                "hostname -I 2>/dev/null | tr ' ' '\\n' | "
                "grep -vE '^(127\\.|10\\.|172\\.(1[6-9]|2[0-9]|3[01])\\.|192\\.168\\.)' | head -1",
                warn=True, hide=True
            )
            ip = result.stdout.strip()
            return ip if re.fullmatch(r'[0-9.]+', ip or '') else ""
        except Exception:
            return ""

    def _parse_extra_ports(self, extra_ports_str: str) -> tuple[list[int], list[dict]]:
        """
        Parses the extra_ports spec string ('[scheme:]remote:local, ...').

        Remote ports may be single ('7881') or a range ('50000-50020');
        ranges are only valid for raw/tcp/udp schemes.

        Returns (http_ports, stream_ports):
          - http_ports: remote ports fronted by an HTTPS Nginx server block
          - stream_ports: [{'port': int|str, 'udp': bool, 'range': bool}]
            fronted by Nginx stream ('port' is 'lo-hi' when 'range' is set)
        """
        http_ports, stream_ports = [], []
        for spec in (extra_ports_str or '').split(','):
            spec = spec.strip()
            if not spec:
                continue
            match = re.fullmatch(r'(?:(raw|tcp|udp|http|wss):)?(\d+(?:-\d+)?):(.+)',
                                 spec, re.IGNORECASE)
            if not match:
                self._log(f"⚠️ Skipping invalid extra port spec '{spec}' (expected [scheme:]remote:local).")
                continue
            scheme = (match.group(1) or 'http').lower()
            remote = match.group(2)
            is_range = '-' in remote
            if is_range and scheme not in ('raw', 'tcp', 'udp'):
                self._log(f"⚠️ Skipping extra port spec '{spec}': port ranges require a raw/tcp/udp scheme.")
                continue
            if scheme == 'udp':
                stream_ports.append({'port': remote if is_range else int(remote),
                                     'udp': True, 'range': is_range})
            elif scheme in ('raw', 'tcp'):
                stream_ports.append({'port': remote if is_range else int(remote),
                                     'udp': False, 'range': is_range})
            else:
                http_ports.append(int(remote))
        return http_ports, stream_ports

    @staticmethod
    def _conf_name(hostname: str) -> str:
        """Filesystem-safe config name — a literal '*' in a remote path would
        glob-expand inside sudo'd shell commands."""
        return hostname.replace('*.', 'wildcard.')

    def _find_wildcard_cert(self, c: Connection, hostname: str) -> str | None:
        """Returns the certbot lineage name whose cert covers '*.example.com',
        or None. Wildcard certs need DNS-01 — certbot --nginx can't get them,
        so we only consume a cert that already exists on the VPS."""
        # Preferred path: the root-owned wrapper (NOPASSWD sudo can list
        # certbot lineages through it). Hostname is regex-validated upstream;
        # single-quote anyway — a literal '*' would glob-expand otherwise.
        result = c.sudo(
            f"{self.CERTBOT_WRAPPER_PATH} cert-name '{hostname}'",
            warn=True, hide=True)
        if result.ok and (result.stdout or '').strip():
            return result.stdout.strip().splitlines()[0].strip()

        # Fallback for sessions with unrestricted sudo (password auth during
        # provisioning, or manually-managed servers without the wrapper).
        result = c.sudo('certbot certificates 2>/dev/null', warn=True, hide=True)
        if not result.ok:
            return None
        cert_name = None
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith('Certificate Name:'):
                cert_name = line.split(':', 1)[1].strip()
            elif line.startswith('Domains:') and cert_name:
                if hostname in line.split(':', 1)[1].split():
                    return cert_name
        return None

    def _sync_access_files(self, c: Connection, tunnel: dict, conf_name: str) -> str | None:
        """Uploads an htpasswd file when basic auth is configured.
        Returns the remote auth_file path for the template, or None."""
        auth_user = (tunnel.get('auth_user') or '').strip()
        auth_pass = tunnel.get('auth_password') or ''
        if not auth_user and not auth_pass:
            return None
        if not auth_user or not auth_pass:
            self._log("⚠️ Basic auth needs both a username and a password — skipping.")
            return None
        if not re.fullmatch(r'[a-zA-Z0-9_.-]+', auth_user):
            self._log(f"⚠️ Invalid auth username '{auth_user}' — skipping basic auth.")
            return None
        auth_file = f'/etc/nginx/htpasswd-{conf_name}'
        try:
            self._upload_config(c, htpasswd_line(auth_user, auth_pass) + '\n', auth_file)
            self._log(f"Basic auth enabled for user '{auth_user}'.")
            return auth_file
        except Exception as e:
            self._log(f"❌ Failed to write htpasswd file: {e}")
            return None

    def _certbot_has_cert(self, c: Connection, hostname: str) -> bool:
        """True if certbot already holds a cert for the hostname. Prefers the
        root-owned wrapper; falls back to direct certbot on servers provisioned
        before the wrapper existed."""
        cert_dir = f"/etc/letsencrypt/live/{hostname}"
        result = c.sudo(f'{self.CERTBOT_WRAPPER_PATH} has-cert {hostname}',
                        warn=True, hide=True)
        if result.ok:
            return True
        result = c.sudo(
            f'certbot certificates 2>/dev/null | grep -qF "{cert_dir}/fullchain.pem"',
            warn=True, hide=True)
        return result.ok

    def _ensure_certificate(self, c: Connection, hostname: str) -> bool:
        """Obtains a Let's Encrypt certificate via certbot --nginx if missing."""
        if self._certbot_has_cert(c, hostname):
            self._log(f"Certificate for {hostname} already exists.")
            return True

        if not self._EMAIL_RE.fullmatch(self.certbot_email or ''):
            self._log(f"❌ Cannot obtain certificate for {hostname}: "
                      f"invalid certbot email '{self.certbot_email}'.")
            return False

        self._log(f"No certificate for {hostname}. Bootstrapping HTTP block for validation...")
        try:
            template = self.jinja_env.get_template('nginx_bootstrap.conf.j2')
            content = template.render(hostname=hostname)
            site_path = f"/etc/nginx/sites-available/{hostname}"
            self._upload_config(c, content, site_path)
            c.sudo(f'ln -sfn {site_path} /etc/nginx/sites-enabled/', hide=True)

            test_result = c.sudo('/usr/sbin/nginx -t', warn=True, hide=True)
            if not test_result.ok:
                self._log(f"❌ Bootstrap Nginx config failed validation: {test_result.stderr.strip()}")
                return False
            c.sudo('systemctl reload nginx', hide=True)
            time.sleep(1)

            self._log(f"Running certbot --nginx for {hostname}...")
            certbot_result = c.sudo(
                f'{self.CERTBOT_WRAPPER_PATH} obtain {hostname} {self.certbot_email}',
                warn=True, hide=True
            )
            if not certbot_result.ok:
                # Legacy/-configured server without the wrapper — fall back
                # to direct certbot (inputs are regex-validated above).
                self._log("⚠️ Certbot wrapper unavailable; trying direct certbot call...")
                certbot_result = c.sudo(
                    f'certbot --nginx -d {hostname} --non-interactive --agree-tos '
                    f'-m {self.certbot_email} --keep-until-expiring',
                    warn=True, hide=True
                )
            if not certbot_result.ok:
                self._log(f"❌ Certbot failed for {hostname}: {certbot_result.stderr.strip()}")
                return False

            if not self._certbot_has_cert(c, hostname):
                self._log(f"❌ Certbot reported success but no certificate found for {hostname}.")
                return False

            self._log(f"Certificate for {hostname} obtained.")
            return True
        except Exception as e:
            self._log(f"❌ Failed to obtain certificate for {hostname}: {e}")
            return False

    def _sync_single_route(self, c: Connection, tunnel: dict, server_ip: str,
                           ipv6: bool = False) -> bool:
        """Writes the Nginx site + stream configs and firewall rules for one tunnel."""
        hostname = (tunnel.get('hostname') or '').strip()
        remote_port = str(tunnel.get('remote_port', '')).strip()
        is_wildcard = hostname.startswith('*.')

        if is_wildcard:
            valid = re.fullmatch(r'\*\.[a-zA-Z0-9.-]+', hostname or '')
        else:
            valid = self._HOSTNAME_RE.fullmatch(hostname or '')
        if not valid:
            self._log(f"❌ Skipping tunnel with invalid hostname '{hostname}'.")
            return False
        if not remote_port.isdigit() or not (0 < int(remote_port) <= 65535):
            self._log(f"❌ Skipping {hostname}: invalid remote port '{remote_port}'.")
            return False

        conf_name = self._conf_name(hostname)
        self._log(f"--- Syncing route for {hostname} (app port {remote_port}) ---")

        http_ports, stream_specs = self._parse_extra_ports(tunnel.get('extra_ports', ''))
        # Nginx `listen` has no range syntax — expand lo-hi into per-port
        # entries so each gets its own stream server block.
        stream_ports = []
        for spec in stream_specs:
            if spec['range']:
                lo, hi = (int(x) for x in spec['port'].split('-'))
                if hi - lo + 1 > self.MAX_STREAM_PORTS:
                    self._log(f"⚠️ Skipping stream range {spec['port']}: "
                              f"exceeds {self.MAX_STREAM_PORTS} ports.")
                    continue
                for port in range(lo, hi + 1):
                    stream_ports.append({'port': port, 'udp': spec['udp']})
            else:
                stream_ports.append({'port': spec['port'], 'udp': spec['udp']})

        allowed_ips, rejected_ips = self._parse_allowed_ips(tunnel.get('allowed_ips', ''))
        for bad in rejected_ips:
            self._log(f"⚠️ Skipping invalid allow-list entry '{bad}' for {hostname}.")

        rate_limit = self._parse_rate_limit(tunnel.get('rate_limit', ''))
        if rate_limit is None:
            self._log(f"⚠️ Invalid rate limit '{tunnel.get('rate_limit')}' for {hostname}; "
                      "expected e.g. '10r/s' or '100r/m'. Ignoring.")
            rate_limit = ''
        rate_zone = self._rate_zone_name(hostname) if rate_limit else ''
        # Zone files go in sites-available/sites-enabled, not conf.d: that
        # include already sits in http context (where limit_req_zone is
        # legal), so the zone piggybacks on the include every route needs —
        # and the existing site-file sudoers rules cover it.
        zone_path = f"/etc/nginx/sites-available/{rate_zone}" if rate_zone else ''
        zone_ok = False
        if rate_zone:
            try:
                self._upload_config(
                    c, f"limit_req_zone $binary_remote_addr zone={rate_zone} "
                       f"rate={rate_limit};\n", zone_path)
                c.sudo(f'ln -sfn {zone_path} /etc/nginx/sites-enabled/', hide=True)
                zone_ok = True
                self._log(f"Rate limit zone written for {hostname} ({rate_limit}).")
            except Exception as e:
                self._log(f"⚠️ Could not write rate-limit zone ({e}); "
                          "syncing without it.")

        # Stage 1: ensure certificate exists before referencing it in the
        # final config. Wildcards can't use HTTP-01: reuse an existing
        # wildcard cert if one covers the hostname, else fall back to a
        # plain-HTTP site.
        ssl_enabled = True
        cert_name = hostname
        if is_wildcard:
            cert_name = self._find_wildcard_cert(c, hostname)
            if cert_name:
                self._log(f"Using existing wildcard certificate '{cert_name}'.")
            else:
                ssl_enabled = False
                self._log(f"⚠️ No certificate covers '{hostname}' — wildcard certs "
                          "require DNS-01 validation, which certbot --nginx cannot do. "
                          "Serving this route over plain HTTP until a wildcard cert "
                          "is installed on the VPS (e.g. certbot certonly --manual "
                          f"--preferred-challenges dns -d '{hostname}').")
        elif not self._ensure_certificate(c, hostname):
            return False

        # Stage 1b: edge access controls — htpasswd file when basic auth is set
        auth_file = self._sync_access_files(c, tunnel, conf_name)

        max_body = (tunnel.get('max_upload_size') or '').strip().lower()
        if max_body and not re.fullmatch(r'\d+[kmg]|0', max_body):
            self._log(f"⚠️ Invalid max upload size '{max_body}' — using Nginx default.")
            max_body = ''

        proxy_timeout = str(tunnel.get('proxy_timeout') or '').strip()
        if proxy_timeout and not (proxy_timeout.isdigit() and 1 <= int(proxy_timeout) <= 86400):
            self._log(f"⚠️ Invalid proxy timeout '{proxy_timeout}' — using Nginx default.")
            proxy_timeout = ''

        # Stage 2: write the final site config
        try:
            template = self.jinja_env.get_template('nginx_site.conf.j2')
            content = template.render(
                hostname=hostname,
                remote_port=int(remote_port),
                http_extra_ports=http_ports,
                server_ip=server_ip,
                allowed_ips=allowed_ips,
                rate_zone=rate_zone if zone_ok else '',
                ipv6=ipv6,
                ssl_enabled=ssl_enabled,
                cert_name=cert_name,
                max_body_size=max_body,
                proxy_timeout=proxy_timeout,
                auth_file=auth_file,
            )
            site_path = f"/etc/nginx/sites-available/{conf_name}"
            self._upload_config(c, content, site_path)
            c.sudo(f'ln -sfn {site_path} /etc/nginx/sites-enabled/', hide=True)
            self._log(f"Site config written for {hostname}.")
        except Exception as e:
            self._log(f"❌ Failed to write site config for {hostname}: {e}")
            return False

        # Remove a stale zone file only after the site no longer references it
        if not zone_ok:
            stale_zone = self._rate_zone_name(hostname)
            c.sudo(f'rm -f /etc/nginx/sites-enabled/{stale_zone}', warn=True, hide=True)
            c.sudo(f'rm -f /etc/nginx/sites-available/{stale_zone}', warn=True, hide=True)

        # Stage 3: write raw stream (TCP/UDP) config if any extra stream ports exist
        stream_path = f"/etc/nginx/streams-available/{conf_name}"
        try:
            if stream_ports:
                c.sudo('mkdir -p /etc/nginx/streams-available /etc/nginx/streams-enabled', hide=True)
                template = self.jinja_env.get_template('nginx_stream.conf.j2')
                content = template.render(stream_ports=stream_ports, server_ip=server_ip,
                                          allowed_ips=allowed_ips, ipv6=ipv6)
                self._upload_config(c, content, stream_path)
                c.sudo(f'ln -sfn {stream_path} /etc/nginx/streams-enabled/', hide=True)
                self._log(f"Stream config written for {hostname} ({len(stream_ports)} port(s)).")
            else:
                # Remove a stale stream config if the tunnel no longer defines stream ports
                c.sudo(f'rm -f /etc/nginx/streams-available/{conf_name}', warn=True, hide=True)
                c.sudo(f'rm -f /etc/nginx/streams-enabled/{conf_name}', warn=True, hide=True)
        except Exception as e:
            self._log(f"❌ Failed to write stream config for {hostname}: {e}")
            return False

        # Stage 4: open firewall for extra service ports
        for port in http_ports:
            c.sudo(f'ufw allow {port}/tcp', warn=True, hide=True)
        for spec in stream_ports:
            proto = 'udp' if spec['udp'] else 'tcp'
            ufw_port = str(spec['port']).replace('-', ':')  # ufw ranges use 'lo:hi'
            c.sudo(f"ufw allow {ufw_port}/{proto}", warn=True, hide=True)
        if http_ports or stream_ports:
            self._log("Firewall rules updated for extra service ports.")

        return True

    def _cleanup_stale_configs(self, c: Connection, current_hostnames: set) -> bool:
        """Removes Nginx configs for hostnames that are no longer managed."""
        try:
            result = c.run(f'cat {self.MANIFEST_PATH} 2>/dev/null || true', warn=True, hide=True)
            previous = {line.strip() for line in result.stdout.splitlines() if line.strip()}
            stale = previous - current_hostnames
            for hostname in stale:
                # Manifest entries are interpolated into sudo rm commands —
                # skip anything that isn't a plausible hostname (e.g. a
                # legacy entry written before validation existed).
                if not self._HOSTNAME_RE.fullmatch(hostname):
                    self._log(f"⚠️ Skipping malformed manifest entry: {hostname!r}")
                    continue
                self._log(f"Removing stale Nginx configs for {hostname}...")
                c.sudo(f'rm -f /etc/nginx/sites-available/{hostname}', warn=True, hide=True)
                c.sudo(f'rm -f /etc/nginx/sites-enabled/{hostname}', warn=True, hide=True)
                c.sudo(f'rm -f /etc/nginx/streams-available/{hostname}', warn=True, hide=True)
                c.sudo(f'rm -f /etc/nginx/streams-enabled/{hostname}', warn=True, hide=True)
                zone = self._rate_zone_name(hostname)
                c.sudo(f'rm -f /etc/nginx/sites-available/{zone}', warn=True, hide=True)
                c.sudo(f'rm -f /etc/nginx/sites-enabled/{zone}', warn=True, hide=True)
                c.sudo(f'rm -f /etc/nginx/htpasswd-{hostname}', warn=True, hide=True)

            manifest = "".join(f"{h}\n" for h in sorted(current_hostnames))
            self._upload_config(c, manifest, self.MANIFEST_PATH)
            if stale:
                self._log(f"Removed {len(stale)} stale route(s).")
            return True
        except Exception as e:
            self._log(f"❌ Failed to clean up stale configs: {e}")
            return False

    def _discover_foreign_routes(self, c: Connection, managed_names: set,
                                 managed_hostnames: set) -> list[dict]:
        """Inventory Nginx sites we did NOT write — other route managers
        (e.g. NydusNet) sharing this VPS. Read-only; flags entries whose
        server_name collides with one of our hostnames, since two blocks
        claiming the same name means last-writer-wins traffic hijacking."""
        discovered = []
        try:
            result = c.run("ls -1 /etc/nginx/sites-enabled/ 2>/dev/null || true",
                           warn=True, hide=True)
            filenames = [n.strip() for n in (result.stdout or '').splitlines()
                         if n.strip()]
            for fname in filenames:
                # Skip our own site confs and nrz_* rate-limit zone files.
                if fname in managed_names or fname.startswith('nrz_'):
                    continue
                cat = c.run("cat " + shlex.quote(
                            f"/etc/nginx/sites-enabled/{fname}") + " 2>/dev/null || true",
                            warn=True, hide=True)
                content = cat.stdout or ''
                names = []
                for m in re.finditer(r'server_name\s+([^;]+);', content):
                    names += m.group(1).split()
                if not names:
                    continue
                proxy = re.search(r'proxy_pass\s+(\S+?)\s*;', content)
                discovered.append({
                    'names': names,
                    'target': proxy.group(1) if proxy else '',
                    'file': fname,
                    'conflict': sorted(set(names) & managed_hostnames),
                })
        except Exception as e:
            self._log(f"⚠️ Foreign route scan skipped: {e}")
        return discovered
