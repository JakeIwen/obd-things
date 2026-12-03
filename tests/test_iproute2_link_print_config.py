"""The host's iproute2 print settings: group 0's name and a CAN link plugin.

Every case builds its own group files and plugin directories under a temporary
directory; nothing here reads the host's real iproute2 files.
"""

import dataclasses
import gc
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from lib import canbus
from lib import iproute2_link_print_config as print_config
from lib import netlink_interface_state as nl
from lib.iproute2_link_print_config import (
    GROUP_FILE_UNCERTAIN,
    GROUP_NAME_UNSAFE,
    HOST_PATHS,
    LINK_PLUGIN,
    MAX_GROUP_FILE_BYTES,
    Iproute2Paths,
    LinkPrintConfig,
)
from tests.netlink_link_fixtures import ADVERSARIAL_NAMES, FakeRouteSocket, FixedPrintConfig
from tests.test_netlink_pi_replies import LINKS, replayed

# The Pi's /etc/iproute2/group (Debian's packaged file).
PI_GROUP_FILE = "# device group names\n0\tdefault\n"
FLEET_GROUP_FILE = "# device group names\n0\t<fleet>\n"
# Late enough that every file here counts as settled and may be cached.
SETTLED_CLOCK = lambda: time.time_ns() + 3600 * 10**9  # noqa: E731


class HostFiles:
    """A private iproute2 layout: ``etc/group``, ``usr/group`` and two plugin directories."""

    def __init__(self, root):
        self.root = Path(root)
        self.etc = self.root / "etc" / "group"
        self.usr = self.root / "usr" / "group"
        self.plugin_dirs = (self.root / "lib" / "ip", self.root / "lib" / "aarch64-linux-gnu" / "ip")
        for directory in (self.etc.parent, self.usr.parent, *self.plugin_dirs):
            directory.mkdir(parents=True, exist_ok=True)
        self.paths = Iproute2Paths(str(self.etc), str(self.usr), tuple(str(d) for d in self.plugin_dirs))

    def config(self, *, environ=None, clock=SETTLED_CLOCK):
        return LinkPrintConfig(self.paths, environ={} if environ is None else environ, wall_clock_ns=clock)


class Case(unittest.TestCase):
    def setUp(self):
        self.files = HostFiles(self.enterContext(tempfile.TemporaryDirectory()))


def bump_mtime(path):
    info = os.stat(path)
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 10**9))


def ip_text(group_name):
    text = LINKS["can0"]["ip_details"]
    assert " group default " in text
    return text.replace(" group default ", f" group {group_name} ")


def ip_parse(text):
    with mock.patch.object(canbus.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=text)):
        return canbus.interface_state("can0")


class WrapperDifferentialTests(Case):
    """The captured Pi can0 link, read through the wrapper with each group file."""

    def read(self, group_file, ip_output, config=None):
        self.files.etc.write_text(group_file)
        completed = mock.Mock(returncode=0, stdout=ip_output)
        with mock.patch.object(canbus.subprocess, "run", return_value=completed) as run:
            state = nl.interface_state_netlink_or_ip(
                "can0", socket_factory=lambda: replayed("can0"), print_config=config or self.files.config()
            )
        return state, run.call_count

    def test_a_bracketed_group_zero_name_is_answered_by_ip(self):
        fleet_text = ip_text("<fleet>")
        expected = ip_parse(fleet_text)
        # Why ip must answer: its parser reads "<fleet>" as the link flags.
        self.assertIs(expected.up, False)
        self.assertIs(nl.netlink_interface_state("can0", socket_factory=lambda: replayed("can0")).up, True)
        state, ip_runs = self.read(FLEET_GROUP_FILE, fleet_text)
        self.assertEqual(state, expected)
        self.assertEqual(ip_runs, 1)

    def test_the_pi_group_file_answers_from_netlink(self):
        state, ip_runs = self.read(PI_GROUP_FILE, LINKS["can0"]["ip_details"])
        self.assertEqual(ip_runs, 0)
        self.assertEqual(state, ip_parse(LINKS["can0"]["ip_details"]))
        self.assertIs(state.up, True)

    def test_group_zero_names_built_from_parser_words_read_as_ip(self):
        # "group <name> qlen 10" on the header line; the wrapper must equal
        # ip's parse of that text, from netlink or by falling through.
        for value in ADVERSARIAL_NAMES:
            name = value.decode()
            with self.subTest(name=name):
                text = ip_text(name)
                state, ip_runs = self.read(f"0 {name}\n", text)
                self.assertEqual(state, ip_parse(text))
                self.assertIn(ip_runs, (0, 1))

    def test_the_group_file_changing_between_calls_in_one_process(self):
        config = self.files.config()
        self.files.etc.write_text(PI_GROUP_FILE)
        self.assertEqual(self.read(PI_GROUP_FILE, ip_text("default"), config)[1], 0)
        # Replaced by rename (a new inode, same size), then rewritten in place.
        staged = self.files.etc.with_name("group.new")
        staged.write_text(FLEET_GROUP_FILE)
        os.replace(staged, self.files.etc)
        self.assertEqual(os.path.getsize(self.files.etc), len(PI_GROUP_FILE))
        state, ip_runs = self.read_current(config, ip_text("<fleet>"))
        self.assertEqual((state.up, ip_runs), (False, 1))
        with open(self.files.etc, "r+") as handle:
            handle.write(PI_GROUP_FILE)
        # A same-size rewrite inside one timestamp tick keeps the identity; such
        # a file is never cached (RECENT_NS, CacheTests). This settled-clock
        # rig moves the mtime so the rewrite is visible.
        bump_mtime(self.files.etc)
        state, ip_runs = self.read_current(config, ip_text("default"))
        self.assertEqual((state.up, ip_runs), (True, 0))

    def read_current(self, config, ip_output):
        completed = mock.Mock(returncode=0, stdout=ip_output)
        with mock.patch.object(canbus.subprocess, "run", return_value=completed) as run:
            state = nl.interface_state_netlink_or_ip(
                "can0", socket_factory=lambda: replayed("can0"), print_config=config
            )
        return state, run.call_count

    def test_the_pure_read_names_the_reason(self):
        self.files.etc.write_text(FLEET_GROUP_FILE)
        read = nl.read_netlink_link("can0", socket_factory=lambda: replayed("can0"), print_config=self.files.config())
        self.assertEqual(read.fallback_reason, GROUP_NAME_UNSAFE)

    def test_the_default_config_is_the_host_check(self):
        refusing = FixedPrintConfig("host check")
        with mock.patch.object(nl, "HOST_LINK_PRINT_CONFIG", refusing):
            read = nl.read_netlink_link("can0", socket_factory=lambda: replayed("can0"))
        self.assertEqual((read.fallback_reason, refusing.calls), ("host check", 1))
        self.assertEqual(HOST_PATHS.group_etc, "/etc/iproute2/group")
        self.assertEqual(HOST_PATHS.group_usr, "/usr/share/iproute2/group")
        self.assertIn("/usr/lib/ip", HOST_PATHS.plugin_dirs)


class GroupFileParseTests(Case):
    def problem_for(self, content):
        self.files.etc.write_bytes(content if isinstance(content, bytes) else content.encode())
        return self.files.config().problem()

    def test_names_iproute2_would_print_for_group_zero(self):
        cases = {
            "pi file": (PI_GROUP_FILE, None),
            "no group zero line": ("# none\n5 lab\n", None),
            "empty file": ("", None),
            "last zero line wins": ("0 <fleet>\n0 default\n", None),
            "last zero line wins, unsafe": ("0 default\n0 <fleet>\n", GROUP_NAME_UNSAFE),
            "hex zero": ("0x0 <x>\n", GROUP_NAME_UNSAFE),
            "leading zeros": ("00\tfleet:1\n", None),
            "256 is not group zero": ("256 <x>\n0x100 <y>\n", None),
            "trailing comment": ("0 default # the built-in name\n", None),
            "indented, no final newline": ("  \t0\tvan-1", None),
            "name with a hash": ("0 a#b\n", GROUP_NAME_UNSAFE),
            "name with a space-free bracket": ("0 x>\n", GROUP_NAME_UNSAFE),
        }
        for label, (content, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(self.problem_for(content), expected)

    def test_malformed_files_are_uncertain(self):
        cases = {
            "uppercase hex prefix": "0X1 x\n",
            "hex prefix without digits": "0x default\n",
            "id run into name": "0default\n",
            "signed id": "+0 x\n",
            "negative id": "-1 x\n",
            "id past int": "2147483648 x\n",
            "hex id past int": "0x80000000 x\n",
            "second word": "0 default extra\n",
            "carriage return": "0 default\r\n",
            "blank line with a carriage return": "\r\n0 default\n",
            "missing name": "7\n",
            "nul byte": b"0 default\0\n",
            "line fgets would split": "# x\n0 " + "d" * 600 + "\n",
        }
        for label, content in cases.items():
            with self.subTest(label):
                self.assertEqual(self.problem_for(content), GROUP_FILE_UNCERTAIN)
        # Non-ASCII bytes are harmless in a comment and unsafe in group 0's name.
        self.assertIsNone(self.problem_for(b"# \xff\n0 default\n"))
        self.assertEqual(self.problem_for(b"0 \xff\n"), GROUP_NAME_UNSAFE)

    def test_oversize_file_is_uncertain(self):
        self.assertEqual(self.problem_for("# x\n" * (MAX_GROUP_FILE_BYTES // 4 + 1)), GROUP_FILE_UNCERTAIN)

    def test_unreadable_file_is_uncertain(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root reads a mode-000 file")
        self.files.etc.write_text(PI_GROUP_FILE)
        self.files.etc.chmod(0)
        self.addCleanup(self.files.etc.chmod, 0o600)
        self.assertEqual(self.files.config().problem(), GROUP_FILE_UNCERTAIN)

    def test_anything_but_a_regular_file_is_uncertain(self):
        target = self.files.root / "real-group"
        target.write_text(PI_GROUP_FILE)
        self.files.etc.symlink_to(target)
        self.assertEqual(self.files.config().problem(), GROUP_FILE_UNCERTAIN)
        self.files.etc.unlink()
        self.files.etc.mkdir()
        self.assertEqual(self.files.config().problem(), GROUP_FILE_UNCERTAIN)
        self.files.etc.rmdir()
        os.mkfifo(self.files.etc)
        self.assertEqual(self.files.config().problem(), GROUP_FILE_UNCERTAIN)

    def test_a_parent_that_is_not_a_directory_is_uncertain(self):
        shutil.rmtree(self.files.etc.parent)
        self.files.etc.parent.write_text("not a directory")
        self.assertEqual(self.files.config().problem(), GROUP_FILE_UNCERTAIN)


class FileOrderTests(Case):
    """6.1 reads only /etc; 6.15 reads /usr only when the /etc file is absent."""

    def test_usr_file_counts_only_without_the_etc_file(self):
        cases = {
            "neither": (None, None, None),
            "etc only": (PI_GROUP_FILE, None, None),
            "usr only, safe": (None, PI_GROUP_FILE, None),
            "usr only, unsafe": (None, FLEET_GROUP_FILE, GROUP_NAME_UNSAFE),
            "usr only, malformed": (None, "0 a b\n", GROUP_FILE_UNCERTAIN),
            "etc shadows an unsafe usr": (PI_GROUP_FILE, FLEET_GROUP_FILE, None),
            "etc unsafe": (FLEET_GROUP_FILE, PI_GROUP_FILE, GROUP_NAME_UNSAFE),
        }
        for label, (etc, usr, expected) in cases.items():
            with self.subTest(label):
                for path, content in ((self.files.etc, etc), (self.files.usr, usr)):
                    path.unlink(missing_ok=True)
                    if content is not None:
                        path.write_text(content)
                self.assertEqual(self.files.config().problem(), expected)


class LinkPluginTests(Case):
    def test_a_can_plugin_in_either_directory_sends_the_call_to_ip(self):
        for directory in self.files.plugin_dirs:
            with self.subTest(str(directory)):
                plugin = directory / "link_can.so"
                plugin.write_bytes(b"")
                self.assertEqual(self.files.config().problem(), LINK_PLUGIN)
                plugin.unlink()
                self.assertIsNone(self.files.config().problem())

    def test_ip_lib_dir_in_the_environment_sends_the_call_to_ip(self):
        for value in ("/opt/ip", ""):
            with self.subTest(value=value):
                self.assertEqual(self.files.config(environ={"IP_LIB_DIR": value}).problem(), LINK_PLUGIN)
        environ = {}
        config = self.files.config(environ=environ)
        self.assertIsNone(config.problem())
        environ["IP_LIB_DIR"] = "/opt/ip"  # read live, as ip would inherit it
        self.assertEqual(config.problem(), LINK_PLUGIN)


class CacheTests(Case):
    def opens_over(self, config, calls):
        real_open = os.open
        with mock.patch("lib.iproute2_link_print_config.os.open", side_effect=real_open) as opened:
            results = [config.problem() for _ in range(calls)]
        return results, opened.call_count

    def test_an_unchanged_settled_file_is_read_once(self):
        self.files.etc.write_text(PI_GROUP_FILE)
        self.assertEqual(self.opens_over(self.files.config(), 3), ([None] * 3, 1))

    def test_a_recently_changed_file_is_read_every_call(self):
        self.files.etc.write_text(PI_GROUP_FILE)
        self.assertEqual(self.opens_over(self.files.config(clock=time.time_ns), 3), ([None] * 3, 3))

    def test_an_unsafe_classification_is_cached_and_replaced_on_change(self):
        self.files.etc.write_text(FLEET_GROUP_FILE)
        config = self.files.config()
        self.assertEqual(self.opens_over(config, 2), ([GROUP_NAME_UNSAFE] * 2, 1))
        self.files.etc.write_text(PI_GROUP_FILE)
        bump_mtime(self.files.etc)
        self.assertEqual(self.opens_over(config, 2), ([None] * 2, 1))


def live_exceptions():
    """Exception instances from the two modules still reachable after collection."""
    gc.collect()
    kinds = (print_config._Uncertain, nl.LinkStateReadError)
    return [obj for obj in gc.get_objects() if isinstance(obj, kinds)]


class RetainedStateTests(Case):
    """Repeated fallbacks keep no growing state: one parse, one immutable verdict, no exceptions."""

    CALLS = 200

    def setUp(self):
        super().setUp()
        # Instances alive before the test belong to other code; holding them keeps their ids unique.
        self.preexisting = live_exceptions()
        self.addCleanup(self.preexisting.clear)

    def repeat(self, config):
        real_open = os.open
        with mock.patch("lib.iproute2_link_print_config.os.open", side_effect=real_open) as opened:
            labels = {config.problem() for _ in range(self.CALLS)}
        return labels, opened.call_count

    def assert_nothing_retained(self, config):
        before = {id(obj) for obj in self.preexisting}
        self.assertEqual([obj for obj in live_exceptions() if id(obj) not in before], [])
        for key, verdict in config._cache.values():
            self.assertIsInstance(key, tuple)
            self.assertIs(type(verdict), print_config._GroupFileVerdict)
            with self.assertRaises(dataclasses.FrozenInstanceError):
                verdict.uncertain = "changed"

    def test_a_settled_malformed_file_is_parsed_once_and_retains_nothing(self):
        self.files.etc.write_text("0 default extra\n")
        config = self.files.config()
        self.assertEqual(self.repeat(config), ({GROUP_FILE_UNCERTAIN}, 1))
        self.assertEqual(len(config._cache), 1)
        self.assert_nothing_retained(config)

    def test_a_settled_unsafe_name_is_parsed_once_and_retains_nothing(self):
        self.files.etc.write_text(FLEET_GROUP_FILE)
        config = self.files.config()
        self.assertEqual(self.repeat(config), ({GROUP_NAME_UNSAFE}, 1))
        self.assert_nothing_retained(config)

    def test_plugin_and_ip_lib_dir_fallbacks_retain_nothing(self):
        self.files.etc.write_text(PI_GROUP_FILE)
        (self.files.plugin_dirs[0] / "link_can.so").write_bytes(b"")
        config = self.files.config()
        self.assertEqual(self.repeat(config)[0], {LINK_PLUGIN})
        self.assert_nothing_retained(config)
        (self.files.plugin_dirs[0] / "link_can.so").unlink()
        config = self.files.config(environ={"IP_LIB_DIR": "/opt/ip"})
        self.assertEqual(self.repeat(config)[0], {LINK_PLUGIN})
        self.assertEqual(config._cache, {})
        self.assert_nothing_retained(config)

    def test_repeated_wrapper_fallbacks_retain_no_exception(self):
        self.files.etc.write_text("0 default extra\n")
        config = self.files.config()
        completed = mock.Mock(returncode=0, stdout=LINKS["can0"]["ip_details"])
        with mock.patch.object(canbus.subprocess, "run", return_value=completed) as run:
            for _ in range(self.CALLS):
                nl.interface_state_netlink_or_ip("can0", socket_factory=lambda: replayed("can0"), print_config=config)
                # A netlink fault (no reply) falls through the same way.
                nl.interface_state_netlink_or_ip("can0", socket_factory=FakeRouteSocket, print_config=config)
        self.assertEqual(run.call_count, 2 * self.CALLS)
        self.assert_nothing_retained(config)


if __name__ == "__main__":
    unittest.main()
