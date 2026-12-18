"""Run the shell installer offline, with all writes redirected to a private tree."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[2] / "deploy" / "install-traffic-worker.sh"
IP4 = "default via 192.0.2.1 dev ens3 proto static"
IP6 = "default via fe80::1 dev ens3 proto ra"

FIXTURES = r"""
test_root=$PWD
id() { echo 0; }
ip() {
    case "$*" in
        '-o route show default') printf '%s\n' "$IP4" ;;
        '-o -6 route show default') [ "$IP6" != ERROR ] && printf '%s\n' "$IP6" ;;
        *) return 2 ;;
    esac
}
getent() { [ "$*" = 'group vnstat' ]; }
fake_apt_get() { exit 90; }
sleep() { [ "$SAMPLE_FAIL" = yes ] || exit 91; }
check_worker() {
    if [ "$6" = --check ] && [ "$SAMPLE_FAIL" = yes ]; then
        echo "vnStat sample age=18000s" >&2
        return 3
    fi
    [ "$6" = --check-config ] || [ "$6" = --check ]
}
systemctl() {
    case "$1" in
        --version) echo 'systemd 252' ;;
        show) echo not-found ;;
        is-active) return 0 ;;
        *)
            printf '%s\n' "$*" >> "$test_root/actions"
            [ "$1" != start ] || [ "$FAIL_START" != yes ] ;;
    esac
}
# Use real SHA-256 also on macOS and Windows shells without GNU coreutils.
if ! command -v sha256sum >/dev/null; then
    printf '%s' "$test_root" > "$test_root/label"
    sha256sum() { "$TEST_PYTHON" -I -B "$test_root/checksum.py" "$@"; }
fi
if ! command -v install >/dev/null; then install() { cp "$3" "$4"; }; fi
if ! command -v chmod >/dev/null; then chmod() { :; }; fi
"""

CHECKSUM = r"""
import hashlib
from pathlib import Path
import sys
root = Path(__file__).parent
label = (root / 'label').read_text()
def digest(filename):
    return hashlib.sha256(Path(filename).read_bytes()).hexdigest()
if sys.argv[1] == '--check':
    assert sys.argv[1:4] == ['--check', '--status', '--strict']
    for line in Path(sys.argv[4]).read_text().splitlines():
        expected, name = line.split('  ', 1)
        if expected != digest(root / name.removeprefix(label + '/')):
            sys.exit(1)
else:
    for name in sys.argv[1:]:
        display = label + '/' + Path(name).relative_to(root).as_posix()
        sys.stdout.buffer.write((digest(name) + '  ' + display + '\n').encode())
"""


@unittest.skipUnless(shutil.which("sh"), "requires a POSIX shell")
class TrafficInstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for relative in ("deploy", "scripts", "run/systemd/system", "opt/yunshao-agent",
                         "etc/systemd/system", "sys/class/net/ens3/device"):
            (self.root / relative).mkdir(parents=True)
        self.worker_dir = self.root / "opt/yunshao-traffic"
        self.service = self.root / "etc/systemd/system/yunshao-traffic.service"
        self.timer = self.service.with_suffix(".timer")
        self.manifest = self.worker_dir / "manifest.sha256"
        self.actions = self.root / "actions"
        self.config = self.root / "opt/yunshao-agent/config.json"
        self.db = self.root / "vnstat.db"
        self.config.write_bytes(b"unchanged agent")
        self.db.write_bytes(b"unchanged vnstat")
        (self.root / "scripts/traffic_worker.py").write_bytes(b"# fixture\n")
        (self.root / "checksum.py").write_bytes(CHECKSUM.encode())
        script = INSTALLER.read_text(encoding="utf-8")
        script = script.replace("apt-get ", "fake_apt_get ")
        for prefix in ("/run/", "/sys/", "/opt/", "/etc/"):
            self.assertIn(prefix, script)
            script = script.replace(prefix, "$test_root" + prefix)
        script = script.replace('/usr/bin/python3 -I -B "$source"', 'check_worker -I -B "$source"')
        script = script.replace("-x /usr/bin/vnstat", '-f "$test_root/vnstat.db"')
        if os.name == "nt":
            script = script.replace("mkdir -m 0755", "mkdir")
        script = script.replace("export PATH\n", "export PATH\n" + FIXTURES)
        (self.root / "deploy/install.sh").write_bytes(script.encode())

    def execute(self, arg="auto", *, ipv4=IP4, ipv6=IP6, fail_start=False, error=None, sample_fail=False):
        result = subprocess.run(
            ["sh", "deploy/install.sh", arg], cwd=self.root, timeout=20,
            env=dict(os.environ, IP4=ipv4, IP6=ipv6, FAIL_START="yes" if fail_start else "no",
                     TEST_PYTHON=Path(sys.executable).as_posix(), SAMPLE_FAIL="yes" if sample_fail else "no"),
            encoding="utf-8", errors="replace", capture_output=True)
        self.assertEqual(self.config.read_bytes(), b"unchanged agent")
        self.assertEqual(self.db.read_bytes(), b"unchanged vnstat")
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(error, result.stderr)
        return result

    def test_unique_dual_stack_nic_install_reinstall_and_remove(self):
        result = self.execute()
        self.assertIn("interface: ens3", result.stderr)
        self.assertIn("--interface ens3 ", self.service.read_text())
        self.assertIn("OnUnitActiveSec=5min", self.timer.read_text())
        self.assertEqual(len(self.manifest.read_bytes().splitlines()), 3)
        self.execute(ipv4="")
        self.assertEqual(self.actions.read_text().splitlines(), [
            "daemon-reload", "start yunshao-traffic.service", "enable --now yunshao-traffic.timer",
            "start yunshao-traffic.service", "enable --now yunshao-traffic.timer"])
        self.execute("--remove")
        for path in (self.worker_dir, self.timer, self.service):
            self.assertFalse(path.exists())

    def test_modified_files_or_incomplete_manifest_block_reinstall_and_removal(self):
        self.execute()
        actions = self.actions.read_bytes()
        for path in (self.service, self.timer, self.worker_dir / "traffic_worker.py", self.manifest):
            with self.subTest(file=path.name):
                original = path.read_bytes()
                changed = (original.splitlines(keepends=True)[0] if path == self.manifest
                           else original + b"# locally modified\n")
                path.write_bytes(changed)
                self.execute(error="already exists")
                self.execute("--remove", error="changed since installation")
                self.assertEqual(path.read_bytes(), changed)
                self.assertEqual(self.actions.read_bytes(), actions)
                path.write_bytes(original)

    def test_ambiguous_or_unavailable_routes_stop_before_install(self):
        other = IP6.replace("ens3", "ens4")
        for v4, v6, reason in [
                ("", "", "No default-route"),
                (IP4, other, "Multiple default-route"),
                (IP4 + "\n" + IP4.replace("ens3", "ens4"), "", "Multiple default-route"),
                ("", IP6 + "\n" + other, "Multiple default-route"),
                ("", other, "no device mapping"),
                (IP4, "ERROR", "Cannot inspect IPv6")]:
            with self.subTest(ipv4=v4, ipv6=v6):
                self.execute(ipv4=v4, ipv6=v6, error=reason)
                for path in (self.worker_dir, self.service, self.timer, self.actions):
                    self.assertFalse(path.exists())

    def test_virtual_interface_requires_explicit_selection(self):
        (self.root / "sys/class/net/ens3/device").rmdir()
        self.execute(error="no device mapping")
        self.execute("ens3")
        self.assertIn("--interface ens3 ", self.service.read_text())

    def test_stale_sample_prints_reason_and_stops_before_any_unit_install(self):
        result = self.execute(sample_fail=True, error="No usable vnStat sample")
        self.assertEqual(result.stderr.count("age=18000s"), 2)
        for path in (self.worker_dir, self.timer, self.service, self.actions):
            self.assertFalse(path.exists())

    def test_first_upload_failure_rolls_back_without_enabling_timer(self):
        self.execute(fail_start=True, error="")
        actions = self.actions.read_text().splitlines()
        self.assertIn("start yunshao-traffic.service", actions)
        self.assertNotIn("enable --now yunshao-traffic.timer", actions)
        self.assertIn("disable --now yunshao-traffic.timer", actions)
        for path in (self.worker_dir, self.timer, self.service):
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
