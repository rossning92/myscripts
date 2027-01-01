"""Shared setup and process isolation for interactive agent CLIs."""

import fnmatch
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from contextlib import nullcontext

from utils.agent_status import SOCKET_ENV, SOCKET_NAME, AgentStatusRelay
from utils.host_command_broker import CLIENT_PATH, MOUNT_PATH, SOCKET_PATH, HostCommandBroker
from utils.term import set_terminal_title

SYSTEM_PATHS = (
    "/usr", "/bin", "/lib", "/lib64",
    "/sbin/ldconfig",  # Triton calls this exact path to locate libcuda.
    "/etc/alternatives", "/etc/ld.so.cache", "/etc/localtime",
    "/etc/os-release", "/etc/passwd", "/etc/group",
    "/etc/hosts", "/etc/nsswitch.conf", "/etc/resolv.conf",
    "/etc/ssl/certs", "/etc/ssl/openssl.cnf", "/etc/pki/tls/certs",
)


def read_only_paths():
    home = Path.home()
    root = Path(__file__).resolve().parents[2]
    paths = [
        *map(Path, SYSTEM_PATHS),
        home / ".npm-global",
        home / ".local" / "bin",
        home / ".cache" / "keepass-agent" / "socket",
    ]
    if Path.cwd() != root:
        # Hooks and run_script need the launcher outside its own checkout.
        paths.extend(root / name for name in ("bin", "libs", "scripts", ".venv"))
    return [path for path in paths if path.exists()]


def sandbox_instructions(agent_home=None):
    writable = [str(Path.cwd())]
    if agent_home is not None:
        writable.append(str(Path(agent_home).resolve()))
    read_only = ", ".join(map(str, read_only_paths()))
    return (
        f"You run inside Bubblewrap. You can read and write {', '.join(writable)}. "
        "The sandbox provides temporary space in /tmp and /run. "
        f"Read-only host paths include {read_only}. "
        "For a command that needs host access, use "
        f'{CLIENT_PATH} --reason "why host access is needed" '
        '-- command arg... . The host opens an approval pane in the originating tmux window. '
        "Never approve your own request or interact with the approval pane. "
        "Each request needs approval; denial means do not retry without new user direction. "
        "Use --timeout SECONDS before -- for commands longer than 300 seconds (max 3600). "
        "Shell syntax requires an explicit bash -c argument. Host commands have no interactive stdin."
    )


def external_sandbox_enabled():
    try:
        process_root = os.readlink("/proc/self/root")
    except OSError:
        process_root = ""
    return sys.platform == "linux" and not fnmatch.fnmatch(
        process_root, "*/com.termux/files/usr/var/lib/proot-distro/containers/*/rootfs"
    )


def take_context(args):
    if args[:1] != ["--context"]:
        return "", args
    if len(args) < 2:
        raise ValueError("--context requires a value")
    return args[1], args[2:]


def prepare_cli(name, package, *, project_dir_env):
    # Agents in an existing sandbox inherit the caller's working directory.
    if not Path(SOCKET_PATH).is_socket():
        os.chdir(Path(__file__).resolve().parents[2])
        if os.environ.get(project_dir_env):
            os.chdir(os.environ[project_dir_env])
    npm_prefix = Path.home() / ".npm-global"
    npm_bin = npm_prefix if sys.platform == "win32" else npm_prefix / "bin"
    os.environ["PATH"] = str(npm_bin) + os.pathsep + os.environ.get("PATH", "")
    os.environ["NPM_CONFIG_CACHE"] = str(Path(tempfile.gettempdir()) / "npm-cache")
    executable = shutil.which(name)
    if not executable:
        subprocess.check_call(
            [shutil.which("npm") or "npm", "install", "-g", "--prefix", str(npm_prefix), package]
        )
        executable = shutil.which(name)
        if not executable:
            raise RuntimeError(f"{name} was not found after npm installation")
    return executable


def sandbox_command(command, *, agent_home, gpu_env, broker=None):
    """Confine the whole agent process, including its tools and hooks."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("Install bubblewrap before running an agent on Linux")
    workspace = Path.cwd().resolve()
    home = Path.home().resolve()
    if home.is_relative_to(workspace) or str(workspace) in {
        "/", "/home", "/root", "/tmp", "/run", "/var", "/proc", "/dev",
        "/sys", "/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64",
    } or any(workspace.is_relative_to(path) for path in ("/proc", "/dev", "/sys", "/run")):
        raise RuntimeError("Choose a project directory, not home or a system directory")
    if agent_home is not None:
        agent_home = Path(agent_home).resolve()
        if home.is_relative_to(agent_home):
            raise RuntimeError("Choose a dedicated agent directory")
        agent_home.mkdir(parents=True, exist_ok=True)
    # Bubblewrap starts with an empty root. Only mount the paths needed by the agent.
    sandbox = [
        bwrap, "--unshare-all", "--share-net", "--die-with-parent",
        "--new-session", "--cap-drop", "ALL",
        "--proc", "/proc", "--dev", "/dev", "--dir", "/tmp", "--dir", "/run",
    ]
    for path in read_only_paths():
        sandbox.extend(["--ro-bind", str(path), str(path)])
    # The npm bundled by Debian uses system modules even with a different Node binary.
    if Path("/usr/share/nodejs").is_dir():
        node_paths = [os.environ.get("NODE_PATH"), "/usr/share/nodejs"]
        sandbox.extend(["--setenv", "NODE_PATH", os.pathsep.join(filter(None, node_paths))])
    # Keep GPU devices hidden unless the wrapper opts in.
    if os.environ.get(gpu_env) == "1":
        # CUDA checks for loaded driver modules before opening the GPU.
        for path in sorted(Path("/sys/module").glob("nvidia*/initstate")):
            sandbox.extend(["--ro-bind", str(path), str(path)])
        for path in (Path("/dev/dri"), *sorted(Path("/dev").glob("nvidia*"))):
            if path.exists() and (path.is_dir() or path.is_char_device()):
                sandbox.extend(["--dev-bind", str(path), str(path)])

    sandbox.extend(["--bind", str(workspace), str(workspace)])
    if agent_home is not None:
        sandbox.extend(["--bind", str(agent_home), str(agent_home)])
    if broker is not None:
        sandbox.extend(["--ro-bind", str(broker.endpoint), MOUNT_PATH])
        if (broker.endpoint / SOCKET_NAME).exists():
            sandbox.extend(["--setenv", SOCKET_ENV, f"{MOUNT_PATH}/{SOCKET_NAME}"])
    sandbox.extend(["--setenv", "TMPDIR", "/tmp", "--chdir", str(workspace), "--"])
    return sandbox + command


def run_cli(command, *, title, agent_home, gpu_env, use_external_sandbox):
    if title:
        set_terminal_title(title)
    if sys.platform == "win32":
        return subprocess.call(command)
    if not use_external_sandbox:
        os.execv(command[0], command)

    if Path(SOCKET_PATH).is_socket():
        # Reuse the sandbox, but keep status updates in this window.
        os.environ.pop(SOCKET_ENV, None)
        if not sys.stdout.isatty():
            return subprocess.call(command)
        # Let the relay clean up when the broker closes the window.
        signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / SOCKET_NAME
            with AgentStatusRelay(path):
                return subprocess.call(command, env={**os.environ, SOCKET_ENV: str(path)})

    with HostCommandBroker() as broker:
        relay = AgentStatusRelay(broker.endpoint / SOCKET_NAME) if sys.stdout.isatty() else nullcontext()
        with relay:
            return subprocess.call(sandbox_command(
                command, agent_home=agent_home, gpu_env=gpu_env, broker=broker,
            ))
