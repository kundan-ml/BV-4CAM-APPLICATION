import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.core.browser_lifecycle import BrowserTabs
from app.core.launcher_control import LauncherControl, control_request, stop_previous_instances


class TabsTests(unittest.IsolatedAsyncioTestCase):
    async def test_last_tab_stops_but_one_remaining_keeps_running(self):
        stop = Mock()
        tabs = BrowserTabs(stop, grace=.02)
        tabs.connected()
        tabs.connected()
        tabs.disconnected()
        await asyncio.sleep(.05)
        stop.assert_not_called()
        tabs.disconnected()
        await asyncio.sleep(.05)
        stop.assert_called_once_with()
        await tabs.close()

    async def test_refresh_and_reopening_cancel_shutdown(self):
        stop = Mock()
        tabs = BrowserTabs(stop, grace=.03)
        tabs.connected()
        tabs.disconnected()
        await asyncio.sleep(.01)
        tabs.connected()
        await asyncio.sleep(.06)
        stop.assert_not_called()
        tabs.disconnected()
        await tabs.close()
        await asyncio.sleep(.05)
        stop.assert_not_called()

    async def test_no_tabs_yet_does_not_stop_startup(self):
        stop = Mock()
        tabs = BrowserTabs(stop, grace=.01)
        await asyncio.sleep(.03)
        stop.assert_not_called()


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.registry = Path(self.temp.name)
        patcher = patch('app.core.launcher_control.registry_directory', return_value=self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_replacement_stops_only_matching_authenticated_instance(self):
        with LauncherControl([18000, 18001]) as previous, LauncherControl([19000]) as other:
            self.assertTrue(stop_previous_instances([18001]))
            self.assertTrue(previous.stopping.is_set())
            self.assertFalse(other.stopping.is_set())
        self.assertEqual(list(self.registry.glob('*.json')), [])

    def test_wrong_token_cannot_stop_a_server(self):
        with LauncherControl([18000]) as previous:
            record = dict(previous.record, token='wrong')
            with self.assertRaises(OSError):
                control_request(record, 'stop')
            self.assertFalse(previous.stopping.is_set())

    def test_stale_registry_does_not_terminate_unrelated_listener(self):
        with socket.socket() as unrelated:
            unrelated.bind(('127.0.0.1', 0))
            unrelated.listen()
            record = {'ports': [unrelated.getsockname()[1]], 'control_port': 0,
                      'token': 'stale', 'instance': 'stale', 'pid': 1}
            (self.registry / 'stale.json').write_text(json.dumps(record))
            self.assertFalse(stop_previous_instances(record['ports']))
            with socket.create_connection(unrelated.getsockname(), timeout=1):
                connection, _ = unrelated.accept()
                connection.close()


if __name__ == '__main__':
    unittest.main()
