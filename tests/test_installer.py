import os
import pathlib
import plistlib
import shutil
import sys
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'packaging' / 'install'

class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / 'root'
        self.home = pathlib.Path(self.tmp.name) / 'home'
        self.root.mkdir(); self.home.mkdir()
        self.env = dict(os.environ, TIMESYNC_ROOT=str(self.root), INSTALL_USER=os.environ.get('USER', 'tester'), INSTALL_HOME=str(self.home), TIMESYNC_NO_DIALOG='1', TIMESYNC_DEFAULTS='/usr/bin/true')
        self.bin = pathlib.Path(self.tmp.name) / 'bin'
        self.bin.mkdir()
        self.mock_system('13.0', '1')
        self.env['PATH'] = str(self.bin) + os.pathsep + self.env['PATH']

    def mock_system(self, version, arm64):
        for name, value in (('sw_vers', version), ('sysctl', arm64)):
            script = self.bin / name
            script.write_text(f'#!/bin/sh\necho {value}\n')
            script.chmod(0o755)

    def path(self, rel):
        p = self.root / rel; p.parent.mkdir(parents=True, exist_ok=True); return p
    def run_script(self, name, *args, ok=True, env=None):
        p = subprocess.run(['/bin/bash', str(SCRIPTS/name), *args], env=env or self.env, text=True, capture_output=True)
        self.assertEqual(p.returncode == 0, ok, p.stderr); return p
    def test_syntax(self):
        for name in ('build_pkg.sh', 'preinstall', 'postinstall', 'uninstall.sh'):
            subprocess.run(['/bin/bash', '-n', str(SCRIPTS / name)], check=True)
        self.assertTrue(os.access(SCRIPTS / 'build_pkg.sh', os.X_OK))
    def test_preinstall_first_and_overwrite(self):
        paths = ['Library/Application Support/TimeSync', 'Library/Application Support/Adobe/CEP/extensions/TimeSync', 'Library/Application Support/Blackmagic Design/DaVinci Resolve/Workflow Integration Plugins/com.timesync.resolve']
        fake = pathlib.Path(self.tmp.name) / 'pgrep'
        fake.write_text('#!/bin/sh\nexit 1\n')
        fake.chmod(0o755)
        env = dict(self.env, TIMESYNC_PGREP=str(fake))
        self.run_script('preinstall', env=env)
        for relative in paths:
            self.path(relative + '/stale').touch()
        self.run_script('preinstall', env=env)
        self.assertTrue(all(not (self.root/x).exists() for x in paths))
    def test_unsupported_system_preserves_existing_installation(self):
        target = self.path('Library/Application Support/TimeSync/old')
        target.touch()
        for version, arm64 in (('12.7', '1'), ('13.0', '0'), ('', '1')):
            with self.subTest(version=version, arm64=arm64):
                self.mock_system(version, arm64)
                failure = self.run_script('preinstall', ok=False)
                self.assertIn('Apple 芯片且运行 macOS 13', failure.stderr)
                self.assertTrue(target.is_file())

    def test_running_apps_each_block_and_preserve(self):
        for match in ['/Contents/MacOS/Adobe Premiere Pro', '/DaVinci Resolve.app/Contents/MacOS/Resolve', '/TimeSync[.]app/Contents/MacOS/TimeSync', 'TimeSync']:
            fake = pathlib.Path(self.tmp.name) / ('pgrep' + str(len(match)))
            mode = '-x' if match == 'TimeSync' else '-f'
            fake.write_text(f'#!/bin/sh\n[ "$1" = "{mode}" ] || exit 1\n'
                            f'case "$2" in *"{match}"*) exit 0;; esac\nexit 1\n')
            fake.chmod(0o755)
            target=self.root/'Library/Application Support/TimeSync'; target.mkdir(parents=True); (target/'old').touch()
            result = self.run_script('preinstall', ok=False, env=dict(self.env, TIMESYNC_PGREP=str(fake)))
            if 'MacOS/TimeSync' in match or match == 'TimeSync':
                self.assertIn('检测到 TimeSync 正在运行', result.stderr)
            self.assertTrue((target/'old').exists())
            shutil.rmtree(target)
    def test_upgrade_legacy_exact_id_only(self):
        old=self.home/'Library/Application Support/Adobe/CEP/extensions/TimeSync/CSXS/manifest.xml'; old.parent.mkdir(parents=True); old.write_text('<x ExtensionBundleId="local.timesync.pr"/>')
        binary=self.path('Library/Application Support/TimeSync/engine/timesync'); binary.write_text('#!/bin/sh\nexit 0\n'); binary.chmod(0o755)
        self.run_script('postinstall')
        self.assertFalse(old.parent.parent.exists()); self.assertTrue(list((self.home/'.Trash').iterdir()))
        old.parent.mkdir(parents=True); old.write_text('<x ExtensionBundleId="other.id"/>')
        self.run_script('postinstall'); self.assertTrue(old.exists())
    def test_no_resolve_and_warmup_failure(self):
        integration=self.path('Library/Application Support/Blackmagic Design/DaVinci Resolve/Workflow Integration Plugins/com.timesync.resolve/old'); integration.touch()
        binary=self.path('Library/Application Support/TimeSync/engine/timesync'); binary.write_text('#!/bin/sh\nexit 4\n'); binary.chmod(0o755)
        self.run_script('postinstall', ok=False); self.assertTrue(integration.exists())
        old=self.home/'Library/Application Support/Adobe/CEP/extensions/TimeSync/CSXS/manifest.xml'; old.parent.mkdir(parents=True); old.write_text('<x ExtensionBundleId=\"local.timesync.pr\"/>')
        self.run_script('postinstall', ok=False); self.assertTrue(old.exists())
    def test_plugin_is_removed_when_resolve_is_not_installed(self):
        manifest=self.path('Library/Application Support/Blackmagic Design/DaVinci Resolve/Workflow Integration Plugins/com.timesync.resolve/manifest.xml'); manifest.touch()
        binary=self.path('Library/Application Support/TimeSync/engine/timesync'); binary.write_text('#!/bin/sh\nexit 0\n'); binary.chmod(0o755)
        self.run_script('postinstall'); self.assertFalse(manifest.parent.exists())
    def test_uninstall_retains_then_removes_cache(self):
        (self.home/'Library/Caches/TimeSync').mkdir(parents=True)
        for rel in ['Library/Application Support/TimeSync','Library/Application Support/Adobe/CEP/extensions/TimeSync','Library/Application Support/Blackmagic Design/DaVinci Resolve/Workflow Integration Plugins/com.timesync.resolve']: self.path(rel).touch()
        self.run_script('uninstall.sh'); self.assertTrue((self.home/'Library/Caches/TimeSync').exists())
        self.run_script('uninstall.sh','--cache'); self.assertFalse((self.home/'Library/Caches/TimeSync').exists())
    @unittest.skipUnless(sys.platform == 'darwin', 'PlistBuddy is macOS only')
    def test_uninstall_checks_app_identifier(self):
        info = self.path('Applications/TimeSync.app/Contents/Info.plist')
        info.write_bytes(plistlib.dumps({'CFBundleIdentifier': 'other.app'}))
        self.run_script('uninstall.sh')
        self.assertTrue(info.exists())
        info.write_text('invalid plist')
        self.run_script('uninstall.sh')
        self.assertTrue(info.exists())
        info.write_bytes(plistlib.dumps({'CFBundleIdentifier': 'local.timesync.app'}))
        self.run_script('uninstall.sh')
        self.assertFalse(info.parent.parent.exists())

    def test_app_component_replaces_old_bundle_in_place(self):
        with (SCRIPTS / 'components.plist').open('rb') as stream:
            components = plistlib.load(stream)
        self.assertEqual(len(components), 1)
        component = components[0]
        self.assertEqual(component['RootRelativeBundlePath'], 'Applications/TimeSync.app')
        self.assertEqual(component['BundleOverwriteAction'], 'upgrade')
        self.assertTrue(component['BundleHasStrictIdentifier'])
        self.assertFalse(component['BundleIsRelocatable'])
        self.assertFalse(component['BundleIsVersionChecked'])
