import io
import json
import socket
import unittest
from unittest.mock import Mock, patch

from telegram_listener import (
    TelegramMonitor,
    _consume_mobile_websocket_frames,
    _encode_mobile_websocket_frame,
    _normalize_mobile_worker_url,
)


class MobileWorkerConfigTests(unittest.TestCase):
    def test_normalizes_workers_dev_url(self):
        self.assertEqual(
            _normalize_mobile_worker_url("  https://bridge.account.workers.dev/  "),
            "https://bridge.account.workers.dev",
        )

    def test_rejects_non_workers_dev_origins(self):
        invalid_urls = (
            "http://bridge.account.workers.dev",
            "https://widget.example.com",
            "https://bridge.account.workers.dev/api/status",
            "https://bridge.account.workers.dev?token=secret",
            "https://user:pass@bridge.account.workers.dev",
        )
        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                _normalize_mobile_worker_url(url)

    def test_registers_temporary_tunnel_with_worker_publish_secret(self):
        class Response(io.BytesIO):
            status = 200

        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.mobile_worker_url = "https://bridge.account.workers.dev"
        monitor.mobile_worker_publish_token = "publisher-secret-" + ("x" * 40)
        monitor.mobile_tunnel_url = "https://random.trycloudflare.com"
        monitor.mobile_bridge_status = "publishing"

        with patch(
            "telegram_listener.urlopen",
            return_value=Response(b'{"ok":true}'),
        ) as open_url:
            monitor._publish_mobile_tunnel_url(monitor.mobile_tunnel_url)

        request = open_url.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://bridge.account.workers.dev/api/register",
        )
        self.assertEqual(
            request.get_header("Authorization"),
            f"Bearer {monitor.mobile_worker_publish_token}",
        )
        self.assertEqual(request.get_header("User-agent"), "OroTelegramV2/1.0")
        self.assertEqual(json.loads(request.data), {"url": monitor.mobile_tunnel_url})
        self.assertEqual(
            monitor.mobile_bridge_status,
            "Conexión automática lista · OroTradeWidget usa la dirección estable.",
        )

    def test_new_quick_tunnel_url_is_published_without_manual_copying(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.mobile_tunnel = None
        monitor.mobile_tunnel_url = ""
        monitor.mobile_worker_url = "https://bridge.account.workers.dev"
        monitor.mobile_worker_publish_token = "publisher-secret-" + ("x" * 40)
        monitor.mobile_url = monitor.mobile_worker_url
        monitor.mobile_bridge_status = ""
        process = SimpleProcess()
        monitor.mobile_tunnel = process

        with patch("telegram_listener.threading.Thread") as thread:
            monitor._read_mobile_tunnel_output(process)

        self.assertEqual(monitor.mobile_tunnel_url, "https://random.trycloudflare.com")
        self.assertEqual(monitor.mobile_url, monitor.mobile_worker_url)
        thread.assert_called_once_with(
            target=monitor._publish_mobile_tunnel_url,
            args=("https://random.trycloudflare.com",),
            daemon=True,
        )
        thread.return_value.start.assert_called_once()

    def test_worker_registration_error_is_reported_without_hiding_stable_url(self):
        class Response:
            status = 401

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"ok":false}'

        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor.mobile_worker_url = "https://bridge.account.workers.dev"
        monitor.mobile_worker_publish_token = "publisher-secret-" + ("x" * 40)
        monitor.mobile_tunnel_url = "https://random.trycloudflare.com"
        monitor.mobile_bridge_status = "publishing"

        with patch("telegram_listener.urlopen", return_value=Response()):
            monitor._publish_mobile_tunnel_url(monitor.mobile_tunnel_url)

        self.assertIn("HTTP 401", monitor.mobile_bridge_status)
        self.assertEqual(monitor.mobile_worker_url, "https://bridge.account.workers.dev")

    def test_mobile_websocket_upgrade_uses_rfc_accept_key(self):
        monitor = TelegramMonitor.__new__(TelegramMonitor)
        monitor._stream_mobile_status = Mock()
        handler = Mock()
        handler.headers = {
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Connection": "keep-alive, Upgrade",
            "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13",
        }

        monitor._serve_mobile_websocket(handler)

        handler.send_response.assert_called_once_with(101, "Switching Protocols")
        accept = next(
            call.args[1] for call in handler.send_header.call_args_list
            if call.args[0] == "Sec-WebSocket-Accept"
        )
        self.assertEqual(accept, "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
        monitor._stream_mobile_status.assert_called_once_with(handler.connection)

    def test_mobile_websocket_answers_masked_ping_with_pong(self):
        client, server = socket.socketpair()
        try:
            mask = b"\x01\x02\x03\x04"
            payload = b"ping"
            masked_payload = bytes(
                value ^ mask[index % 4]
                for index, value in enumerate(payload)
            )
            client.sendall(
                bytes((0x89, 0x80 | len(payload)))
                + mask
                + masked_payload
            )

            self.assertTrue(_consume_mobile_websocket_frames(server, bytearray()))
            self.assertEqual(
                client.recv(2 + len(payload)),
                _encode_mobile_websocket_frame(0xA, payload),
            )
        finally:
            client.close()
            server.close()


class SimpleProcess:
    stdout = ("https://random.trycloudflare.com",)

    @staticmethod
    def poll():
        return None


if __name__ == "__main__":
    unittest.main()
