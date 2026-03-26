import socket
import threading
import time

from scripts.nitro.host_log_sink import ThreadingLogSinkServer


def test_host_log_sink_mirrors_lines_to_file_and_stdout(tmp_path, capsys):
    output_path = tmp_path / "enclave-runtime.log"
    server = ThreadingLogSinkServer(
        ("127.0.0.1", 0),
        output_path=output_path,
        stdout_prefix="[ENCLAVE]",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with socket.create_connection(server.server_address, timeout=2) as sock:
            sock.sendall(b"first log line\n")
            sock.sendall(b"[RUNTIME] {\"event\":\"pii.preview.summary\"}\n")
        deadline = time.time() + 2
        while time.time() < deadline:
            if output_path.exists() and "pii.preview.summary" in output_path.read_text(encoding="utf-8"):
                break
            time.sleep(0.05)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    captured = capsys.readouterr().out
    written = output_path.read_text(encoding="utf-8")
    assert "first log line" in written
    assert "pii.preview.summary" in written
    assert "[ENCLAVE] first log line" in captured
    assert "[ENCLAVE] [RUNTIME] {\"event\":\"pii.preview.summary\"}" in captured
