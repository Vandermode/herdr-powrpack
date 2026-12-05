"""Per-Codex TCP relay for a trusted loopback service on a shared Linux host."""
import asyncio
import contextlib
import os
from pathlib import Path
import select
import signal
import socket
import ssl
import subprocess
import sys
import tempfile

# The relay starts with isolated Python and imports only its installed sibling.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from switchr_profile import SwitchrError, verify_proxy_socket


class RelayProfile(dict):
    """A shareable Codex profile owns its helper until its native CLI exits."""
    relay = None

    def close(self):
        if self.relay is None:
            return
        child, folder = self.relay
        self.relay = None
        try:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        finally:
            # Also clean up if the helper was killed before its finally ran.
            (folder / "cert.pem").unlink(missing_ok=True)
            (folder / "roots.pem").unlink(missing_ok=True)
            with contextlib.suppress(FileNotFoundError):
                folder.rmdir()


def start_relay(service, port, env, *, probe=False):
    """Give Codex a session-specific TLS trust anchor and no listening descriptor."""
    folder = Path(tempfile.mkdtemp(prefix="switchr-codex-", dir=f"/run/user/{os.getuid()}"))
    cert = folder / "cert.pem"
    bundle = folder / "roots.pem"
    try:
        with contextlib.ExitStack() as stack:
            key = stack.enter_context(tempfile.TemporaryFile(dir=folder)).fileno()
            keyfile = f"/proc/self/fd/{key}"
            subprocess.run(["/usr/bin/openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                            "ec_paramgen_curve:P-256", "-nodes", "-days", "365", "-subj", "/CN=Switchr",
                            "-addext", "basicConstraints=critical,CA:FALSE", "-addext", "extendedKeyUsage=serverAuth",
                            "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", keyfile, "-out", str(cert)],
                           check=True, timeout=5, pass_fds=(key,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            existing = env.get("CODEX_CA_CERTIFICATE") or env.get("SSL_CERT_FILE")
            bundle.write_bytes((Path(existing).read_bytes() + b"\n" if existing else b"") + cert.read_bytes())
            listener = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            local_port = listener.getsockname()[1]
            receive, ready = socket.socketpair()
            stack.enter_context(receive)
            with ready:
                fds = (listener.fileno(), key, ready.fileno())
                child = subprocess.Popen(["/usr/bin/python3", "-I", __file__, service, str(port),
                                          str(folder), str(int(probe)), str(os.getpid()), *map(str, fds)],
                                         pass_fds=fds, start_new_session=True, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not select.select([receive], [], [], 8)[0] or receive.recv(1) != b"1":
                child.kill()
                child.wait()
                raise SwitchrError("Could not start the session's authenticated Codex relay")
            if probe:
                child.wait(timeout=5)
                return
        env["CODEX_CA_CERTIFICATE"] = str(bundle)
        if isinstance(env, RelayProfile):
            env.relay = child, folder
        return f"https://127.0.0.1:{local_port}/v1"
    except (OSError, ValueError, subprocess.SubprocessError, SwitchrError) as error:
        cert.unlink(missing_ok=True)
        bundle.unlink(missing_ok=True)
        with contextlib.suppress(FileNotFoundError):
            folder.rmdir()
        raise SwitchrError("Could not establish a private TLS relay for the Codex proxy") from error


def same_user_client(peer_port, relay_port):
    local = f"0100007F:{peer_port:04X}"
    remote = f"0100007F:{relay_port:04X}"
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1:4] == [local, remote, "01"]:
            return int(fields[7]) == os.getuid()
    return False


async def copy_stream(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()
    else:
        writer.close()


async def serve(service, port, folder, probe, owner, listener_fd, key, ready):
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    pidfd = os.pidfd_open(owner)
    if os.getppid() != owner:
        return
    def stop():
        loop.remove_reader(pidfd)
        stopped.set()
    loop.add_reader(pidfd, stop)
    loop.add_signal_handler(signal.SIGTERM, stopped.set)
    active = set()
    accepted = asyncio.Event()

    async def forward(reader, writer):
        task = asyncio.current_task()
        active.add(task)
        upstream = None
        try:
            if not same_user_client(writer.get_extra_info("peername")[1], writer.get_extra_info("sockname")[1]):
                return
            method = await asyncio.wait_for(reader.readuntil(b" "), 5)
            if method not in (b"GET ", b"POST ", b"PUT ", b"PATCH ", b"HEAD ", b"DELETE ", b"OPTIONS "):
                return
            remote, upstream = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 3)
            peer_port = upstream.get_extra_info("sockname")[1]
            # TCP_DEFER_ACCEPT needs application data before the service gets
            # its FD. Send only the known HTTP verb, then authenticate the peer
            # before sending the URL, headers, WebSocket upgrade or body.
            upstream.write(method)
            await upstream.drain()
            for attempt in range(4):
                try:
                    await asyncio.to_thread(verify_proxy_socket, service, port, peer_port)
                    break
                except SwitchrError:
                    if attempt == 3:
                        return
                    await asyncio.sleep(0.025)
            accepted.set()
            await asyncio.gather(copy_stream(reader, upstream), copy_stream(remote, writer))
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            pass
        finally:
            active.discard(task)
            for stream in (upstream, writer):
                if stream is not None:
                    stream.close()

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(folder / "cert.pem", f"/proc/self/fd/{key}")
    os.close(key)
    server = await asyncio.start_server(forward, sock=socket.socket(fileno=listener_fd), ssl=tls, ssl_handshake_timeout=3)
    try:
        with socket.socket(fileno=ready) as channel:
            if probe:
                # Exercise TLS and the upstream's accept path without headers
                # or credentials. A bare method alone is not a complete request.
                ctx = ssl.create_default_context(cafile=str(folder / "roots.pem"))
                address = server.sockets[0].getsockname()
                _, test = await asyncio.open_connection(*address, ssl=ctx)
                try:
                    test.write(b"HEAD ")
                    await test.drain()
                    await asyncio.wait_for(accepted.wait(), 4)
                finally:
                    test.close()
            channel.sendall(b"1")
        if not probe:
            await stopped.wait()
    finally:
        server.close()
        for task in list(active):
            task.cancel()
        (folder / "cert.pem").unlink(missing_ok=True)
        (folder / "roots.pem").unlink(missing_ok=True)
        folder.rmdir()


if __name__ == "__main__":
    asyncio.run(serve(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]), *map(int, sys.argv[4:])))
