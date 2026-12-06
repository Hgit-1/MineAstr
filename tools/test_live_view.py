import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import live_view


class LiveViewTest(unittest.TestCase):
    def test_discovery_switches_displays_and_ignores_other_checkouts(self):
        with TemporaryDirectory() as directory:
            proc = Path(directory)
            root = Path('/checkout with spaces')

            def client(pid, checkout, display, authority=None):
                process = proc / str(pid)
                process.mkdir()
                args = ['java', f'-Dfml.modFolders=mineastr%%{checkout}/build/classes/java/main',
                        'net.neoforged.devlaunch.Main']
                (process / 'cmdline').write_bytes(b'\0'.join(map(os.fsencode, args)) + b'\0')
                env = [f'DISPLAY={display}']
                if authority:
                    env.append(f'XAUTHORITY={authority}')
                (process / 'environ').write_bytes(b'\0'.join(map(os.fsencode, env)) + b'\0')
                return process

            old = client(11, root, ':100', '/old/auth')
            client(99, '/different checkout', ':99')
            # The broker record is the primary path now; this test covers the
            # fallback that reads a hand-started client's own environment.
            with patch.object(live_view, 'broker_displays', return_value=[]), \
                    patch.dict(os.environ, {'XAUTHORITY': '/unrelated/auth'}):
                [(pid, env)] = live_view.client_displays(root, proc)
                self.assertEqual((pid, env['DISPLAY'], env['XAUTHORITY']), (11, ':100', '/old/auth'))
                (old / 'environ').unlink()  # Process exited during discovery.
                client(12, root, ':105')
                [(pid, env)] = live_view.client_displays(root, proc)
                self.assertEqual((pid, env['DISPLAY']), (12, ':105'))
                self.assertNotIn('XAUTHORITY', env)

    def test_capture_uses_the_window_owned_by_the_current_client(self):
        env = {'DISPLAY': ':105'}
        tree = (b'    0x200008 "Minecraft A": ("Minecraft" "Minecraft") 100x100+0+0\n'
                b'    0x400008 "Minecraft B": ("Minecraft" "Minecraft") 120x90+1+1\n')
        jpg = b'\xff\xd8frame\xff\xd9'
        with (patch.object(live_view, 'client_displays', return_value=[(12, env)]),
              patch.object(live_view, 'run_command', side_effect=[
                  tree, b'_NET_WM_PID(CARDINAL) = 11\n', b'_NET_WM_PID(CARDINAL) = 12\n', jpg,
              ]) as commands):
            self.assertEqual(live_view.capture(), jpg)
            args, capture_env = commands.call_args.args
            self.assertEqual(args[args.index('-window_id') + 1], str(0x400008))
            self.assertEqual(capture_env['DISPLAY'], ':105')

    def test_no_client_does_not_capture_the_desktop(self):
        with (patch.object(live_view, 'client_displays', return_value=[]),
              patch.object(live_view, 'run_command') as command):
            self.assertEqual(live_view.capture(), b'')
            command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
