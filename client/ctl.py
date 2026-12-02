"""Talk to a running voice client: mute / unmute / toggle / ptt / status.

Bind it to a hotkey (e.g. in Hyprland) for the mute key and push-to-talk.
A hardware button later just runs the same command.

Run: uv run python -m client.ctl toggle
"""
import socket
import sys

from .voice_paths import SOCKET_PATH


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(str(SOCKET_PATH))
            s.sendall(cmd.encode())
            print(s.recv(256).decode().strip())
    except (FileNotFoundError, ConnectionRefusedError):
        sys.exit("voice client is not running")


if __name__ == "__main__":
    main()
