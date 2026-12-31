"""SSH key management, connectivity tests, and remote command execution."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from .config import Store


class SSHManager:
    """Handles dashboard-managed Ed25519 SSH keys and non-interactive SSH execution."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def get_key_path(self) -> Path:
        cfg = self.store.get_config()
        raw = cfg.get("ssh", {}).get("key_path", "")
        if raw:
            return Path(raw).expanduser()
        return Path.home() / ".ssh" / "id_ed25519"

    def get_key_status(self) -> dict[str, Any]:
        key_path = self.get_key_path()
        pub_path = Path(str(key_path) + ".pub")
        exists = key_path.exists() and pub_path.exists()
        pub_text = ""
        if pub_path.exists():
            try:
                pub_text = pub_path.read_text(encoding="utf-8").strip()
            except Exception:
                pub_text = ""
        return {
            "key_path": str(key_path),
            "pub_path": str(pub_path),
            "exists": exists,
            "public_key": pub_text,
        }

    def generate_key(self, overwrite: bool = False) -> dict[str, Any]:
        key_path = self.get_key_path()
        pub_path = Path(str(key_path) + ".pub")
        if key_path.exists() and not overwrite:
            return self.get_key_status()
        key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(key_path.parent, 0o700)
        except OSError:
            pass
        if overwrite:
            for p in (key_path, pub_path):
                if p.exists():
                    p.unlink()
        proc = subprocess.run(
            [
                "ssh-keygen",
                "-t", "ed25519",
                "-N", "",
                "-C", "homelab-dashboard@tailnet",
                "-f", str(key_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "ssh-keygen failed")
        try:
            os.chmod(key_path, 0o600)
            os.chmod(pub_path, 0o644)
        except OSError:
            pass
        return self.get_key_status()

    def build_ssh_base(self, device: dict[str, Any]) -> list[str]:
        cfg = self.store.get_config()
        node_cfg = self.store.get_node_config(device["id"])
        user = str(node_cfg.get("ssh_user") or cfg.get("ssh", {}).get("default_user") or "kyle")
        port = int(node_cfg.get("ssh_port") or cfg.get("ssh", {}).get("default_port") or 22)
        host = device.get("dns_name") or device.get("ip")
        key_path = self.get_key_path()

        cmd = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=accept-new",
            "-p", str(port),
        ]
        if key_path.exists():
            cmd += ["-i", str(key_path)]
        cmd.append(f"{user}@{host}")
        return cmd

    def build_scp_base(self, device: dict[str, Any]) -> tuple[list[str], str]:
        cfg = self.store.get_config()
        node_cfg = self.store.get_node_config(device["id"])
        user = str(node_cfg.get("ssh_user") or cfg.get("ssh", {}).get("default_user") or "kyle")
        port = int(node_cfg.get("ssh_port") or cfg.get("ssh", {}).get("default_port") or 22)
        host = device.get("dns_name") or device.get("ip")
        key_path = self.get_key_path()

        cmd = [
            "scp",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=6",
            "-o", "StrictHostKeyChecking=accept-new",
            "-P", str(port),
        ]
        if key_path.exists():
            cmd += ["-i", str(key_path)]
        return cmd, f"{user}@{host}"

    def run_remote(self, device: dict[str, Any], remote_cmd: str, timeout: int = 20) -> subprocess.CompletedProcess[str]:
        if device.get("is_self"):
            return subprocess.run(
                ["bash", "-lc", remote_cmd],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        base = self.build_ssh_base(device)
        return subprocess.run(
            base + [remote_cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def test_connection(self, device: dict[str, Any]) -> dict[str, Any]:
        probe = (
            "echo USER=$(whoami); "
            "echo HOST=$(hostname); "
            "echo OS=$(grep -m1 PRETTY_NAME /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '\"'); "
            "echo KERNEL=$(uname -r); "
            "echo PODMAN=$(command -v podman >/dev/null && podman --version || echo missing); "
            "echo DOCKER=$(command -v docker >/dev/null && docker --version || echo missing); "
            "echo PKG=$(command -v apt-get >/dev/null && echo apt || (command -v dnf >/dev/null && echo dnf || echo unknown))"
        )
        try:
            proc = self.run_remote(device, probe, timeout=10)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "SSH connection timed out"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            return {"ok": False, "error": err or f"Exit code {proc.returncode}"}

        data: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                data[k.strip().lower()] = v.strip()

        if not device.get("is_self"):
            self.store.set_node_config(device["id"], {"ssh_enabled": True})

        return {
            "ok": True,
            "user": data.get("user", ""),
            "host": data.get("host", ""),
            "os": data.get("os", ""),
            "kernel": data.get("kernel", ""),
            "podman": data.get("podman", "missing"),
            "docker": data.get("docker", "missing"),
            "pkg_manager": data.get("pkg", "unknown"),
        }

    def onboarding_commands(self, device: dict[str, Any]) -> dict[str, str]:
        cfg = self.store.get_config()
        node_cfg = self.store.get_node_config(device["id"])
        user = str(node_cfg.get("ssh_user") or cfg.get("ssh", {}).get("default_user") or "kyle")
        port = int(node_cfg.get("ssh_port") or cfg.get("ssh", {}).get("default_port") or 22)
        host = device.get("dns_name") or device.get("ip")
        ks = self.get_key_status()
        key_path = ks["key_path"]
        pub_key = ks["public_key"] or "<generate-ssh-key-first>"

        port_flag = f"-p {port} " if port != 22 else ""
        copy_id = f"ssh-copy-id -i {shlex.quote(key_path + '.pub')} {port_flag}{user}@{host}"
        manual = (
            f"mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
            f"echo {shlex.quote(pub_key)} >> ~/.ssh/authorized_keys && "
            f"chmod 600 ~/.ssh/authorized_keys"
        )
        enable_podman = (
            "systemctl --user enable --now podman.socket 2>/dev/null || true; "
            "podman --version || sudo apt-get install -y podman"
        )
        return {
            "ssh_copy_id": copy_id,
            "manual_remote": manual,
            "enable_podman": enable_podman,
            "public_key": pub_key,
            "target": f"{user}@{host}",
            "port": str(port),
        }
