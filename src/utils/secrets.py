"""Master-password resolution for the CLI.

Chain: NN_PASSWORD env var → OS keychain (keyring) → interactive getpass.
The keychain entry is managed by `nn auth login` / `nn auth logout`.
"""
import getpass
import logging
import os
import sys

ENV_PASSWORD = "NN_PASSWORD"
KEYRING_SERVICE = "nerazimnet"
KEYRING_ACCOUNT = "master"


def _keyring():
    """Returns the keyring module, or None if unavailable (headless Linux
    without Secret Service, missing dep, etc.)."""
    try:
        import keyring
        return keyring
    except Exception as e:
        logging.debug(f"keyring unavailable: {e}")
        return None


def get_from_keyring() -> str | None:
    kr = _keyring()
    if not kr:
        return None
    try:
        return kr.get_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
    except Exception as e:
        logging.debug(f"keyring lookup failed: {e}")
        return None


def set_in_keyring(password: str) -> tuple[bool, str]:
    kr = _keyring()
    if not kr:
        return False, "keyring backend unavailable (no OS keychain service?)"
    try:
        kr.set_password(KEYRING_SERVICE, KEYRING_ACCOUNT, password)
        return True, f"Password stored in OS keychain ({KEYRING_SERVICE}/{KEYRING_ACCOUNT})."
    except Exception as e:
        return False, f"Could not store password in keychain: {e}"


def delete_from_keyring() -> tuple[bool, str]:
    kr = _keyring()
    if not kr:
        return False, "keyring backend unavailable."
    try:
        kr.delete_password(KEYRING_SERVICE, KEYRING_ACCOUNT)
        return True, "Password removed from OS keychain."
    except Exception as e:
        # keyring.errors.PasswordDeleteError — nothing stored, which is
        # already the desired end state.
        return True, "No stored password found (already absent)."


def resolve_password(prompt: bool = True, prompt_text: str = "Master password: ") -> str | None:
    """Resolves the master password. Returns None when nothing is available
    (non-interactive shell, user aborted, no keychain entry, no env var)."""
    pw = os.environ.get(ENV_PASSWORD)
    if pw:
        return pw
    pw = get_from_keyring()
    if pw:
        return pw
    if not prompt or not sys.stdin.isatty():
        return None
    try:
        return getpass.getpass(prompt_text) or None
    except (EOFError, KeyboardInterrupt):
        return None
