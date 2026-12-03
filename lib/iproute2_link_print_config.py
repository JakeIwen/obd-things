"""Host settings that change the text ``ip -details link show`` prints for a CAN link.

``lib.netlink_interface_state`` answers in place of ``ip`` only when the text
``ip`` would print is fixed by the kernel's attributes. In iproute2 6.1.0 and
6.15.0 two host settings also shape that text for an in-domain CAN link, and
:meth:`LinkPrintConfig.problem` checks both on every call:

- The name of link group 0. ``print_linkinfo`` (``ip/ipaddress.c``) prints
  ``group <name>`` on the header line, from ``rtnl_group_n2a``
  (``lib/rt_names.c``). Its table starts with the built-in ``0 default`` and
  adds the entries of one group file. The ``canbus`` parser takes the last
  ``<...>`` on that line as the link flags, so a group named ``<fleet>`` makes
  ``ip`` read ``up=False`` where netlink reads True. The name follows the
  ``mode`` token and is followed by ``qlen N`` or the line's end; a netlink
  answer needs it to pass :func:`parser_inert_token`.
- A link-kind plugin. ``print_linktype`` prints the CAN options through
  ``get_link_kind("can")`` (``ip/iplink.c``), which ``dlopen``s
  ``${IP_LIB_DIR:-LIBDIR/ip}/link_can.so`` before the built-in
  ``can_print_opt``. A plugin prints whatever it likes, so its presence, or
  ``IP_LIB_DIR`` in the environment ``ip`` would inherit, sends the call to
  ``ip``. Upstream's ``LIBDIR`` is ``/usr/lib``; Debian's build passes
  ``dh_auto_configure``'s ``--libdir``, ``/usr/lib/<multiarch>``, which
  ``configure`` accepts. Both are checked.

The group file each version reads (no ``group.d`` directory in either):

- 6.1.0 ``rtnl_group_initialize``: ``CONFDIR "/group"``, ``/etc/iproute2/group``.
- 6.15.0: ``CONF_ETC_DIR "/group"`` (``/etc/iproute2/group``) and, only when
  that ``fopen`` fails with ENOENT, ``CONF_USR_DIR "/group"``
  (``/usr/share/iproute2/group``).

Both parse with ``fread_id_name``: ``fgets`` into 512 bytes, leading spaces and
tabs skipped, ``#`` and blank lines skipped, then ``0x%x %s`` or ``%d %s``; a
line matching neither ends the file. Each entry is pushed onto the head of its
hash bucket, so the last ``0`` line names group 0, and ``default`` names it
when there is none. Group 0 therefore always prints a name; only ``ip -N``
prints the number, and ``canbus`` does not pass it.

This module accepts a strict subset of that grammar (decimal or lowercase
``0x`` hex id, blanks, one name, optional blanks and ``#`` comment) and treats
any other line, a NUL, an overlong line, a file over
:data:`MAX_GROUP_FILE_BYTES`, anything but a regular file at the path (a
symlink included), and any ``lstat``, open or read error as "uncertain", which
sends the call to ``ip``. Where 6.1 and 6.15 would read different files (the
``/etc`` file absent), the name both would print must be safe.

The cached thing is the classification of one group file, keyed by its
identity from ``lstat`` (device, inode, mode, size, mtime_ns, ctime_ns); every
call re-``lstat``s and re-reads on any change. A file changed within the last
:data:`RECENT_NS` is never cached: a same-size rewrite inside one timestamp
tick would keep its identity.
"""

import os
import re
import stat
import sysconfig
import threading
import time
from dataclasses import dataclass

# Driver-, kernel- and host-supplied names that ``ip`` prints: no whitespace
# and no ``<``/``>``, so none can split the text into other words or open or
# close a ``<...>`` group.
SAFE_TOKEN = re.compile(rb"[A-Za-z0-9_.:-]+")
# The literal words of the patterns ``lib.canbus.interface_state`` applies
# (through ``parse_interface_state``) to ``ip``'s text, all case-sensitive:
# ``mtu N`` (header line), ``bitrate N``, ``restart-ms N``, ``can <...>`` and ``can [<...>] state NAME``. The other
# words the parser compares (``UP``, ``LISTEN-ONLY``, ``ONE-SHOT``, ``FD``)
# count only inside a ``<...>`` group, which no SAFE_TOKEN can open or close.
# tests/test_netlink_link_tokens.py derives this set from the parser's source,
# so a new pattern word fails the suite until it is added here.
PARSER_KEYWORDS = (b"can", b"state", b"bitrate", b"restart-ms", b"mtu")
_PARSER_KEYWORD = re.compile(rb"\b(?:" + rb"|".join(re.escape(word) for word in PARSER_KEYWORDS) + rb")")
MAX_GROUP_FILE_BYTES = 64 * 1024
RECENT_NS = 2_000_000_000
# fgets reads at most 511 bytes; a longer line would be split into records.
_MAX_LINE_BYTES = 500
_INT_MAX = 2**31 - 1
# The accepted subset of one fread_id_name record (sscanf %s stops at C
# isspace, the same set as bytes ``\S`` excludes).
_GROUP_LINE = re.compile(rb"[ \t]*(?:0x([0-9a-fA-F]+)|([0-9]+))[ \t]+(\S+)[ \t]*(?:#.*)?")
_BUILTIN_GROUP_ZERO = b"default"

# Fixed fall-through labels (no host data in them).
GROUP_FILE_UNCERTAIN = "iproute2 group file not verifiable"
GROUP_NAME_UNSAFE = "group 0 name not a safe token"
LINK_PLUGIN = "iproute2 can link plugin or IP_LIB_DIR"


def parser_inert_token(text):
    """Whether ``ip`` can print ``text`` as a free-text name without changing what ``canbus`` reads.

    ``text`` is the bytes ``ip`` prints with ``%s``. Every such name in an
    in-domain link (qdisc, group 0's name, parent device, a CAN bit-timing
    constant's driver name) is printed between fixed words, never next to
    another name, and the fixed word just before it (``qdisc``, ``group``,
    ``parentdev``, ``parentbus``, or the indent of a CAN line whose previous
    line ends in a number or ``]``) never ends in a pattern's keyword. So a name can change a match only by holding
    whitespace or ``<``/``>`` (refused by :data:`SAFE_TOKEN`) or by starting
    a pattern itself, the way a qdisc named ``can`` followed by ``state UP``
    pre-empts ``can <LISTEN-ONLY> state ERROR-ACTIVE``. Every pattern starts
    at a word boundary with one of :data:`PARSER_KEYWORDS` (the header-line
    ``^N:`` anchor always matches the header line first, which always carries
    the flags and ``mtu``), so a name holding none of them at a word boundary
    cannot. This refuses more than needed (``canary``, ``x.mtu``), which only
    sends the call to ``ip``.
    """
    return SAFE_TOKEN.fullmatch(text) is not None and _PARSER_KEYWORD.search(text) is None


@dataclass(frozen=True)
class Iproute2Paths:
    """Where ``ip`` looks for the group file and link-kind plugins."""

    group_etc: str
    group_usr: str
    plugin_dirs: tuple


def _host_plugin_dirs():
    dirs = ["/usr/lib/ip"]
    multiarch = sysconfig.get_config_var("MULTIARCH")
    if multiarch:
        dirs.append(f"/usr/lib/{multiarch}/ip")
    return tuple(dirs)


HOST_PATHS = Iproute2Paths(
    group_etc="/etc/iproute2/group",
    group_usr="/usr/share/iproute2/group",
    plugin_dirs=_host_plugin_dirs(),
)


class _Uncertain(Exception):
    def __init__(self, label):
        super().__init__(label)
        self.label = label


@dataclass(frozen=True)
class _GroupFileVerdict:
    """What one group file gives group 0: a name, or the label of why it is uncertain.

    This immutable value is what the cache keeps. An exception is never stored:
    re-raising one instance would grow its traceback on every call.
    """

    name: bytes | None = None
    uncertain: str | None = None


class LinkPrintConfig:
    """Whether this host's ``ip`` prints a CAN link's text from kernel attributes alone.

    ``paths`` and ``environ`` (the environment ``ip`` would inherit, read live)
    are the test seams; ``wall_clock_ns`` decides when a file is too recent to
    cache. Safe to share between threads.
    """

    def __init__(self, paths=HOST_PATHS, *, environ=os.environ, wall_clock_ns=time.time_ns):
        self.paths = paths
        self.environ = environ
        self.wall_clock_ns = wall_clock_ns
        self._lock = threading.Lock()
        self._cache = {}

    def problem(self):
        """Return None when netlink may answer, else a fixed label naming why not."""
        try:
            self._check_link_plugin()
            self._check_group_zero()
        except _Uncertain as exc:
            return exc.label
        except Exception:
            # Unexpected faults are uncertainty too, never a netlink answer.
            return GROUP_FILE_UNCERTAIN
        return None

    def _check_link_plugin(self):
        if "IP_LIB_DIR" in self.environ:
            raise _Uncertain(LINK_PLUGIN)
        for directory in self.paths.plugin_dirs:
            try:
                os.lstat(os.path.join(directory, "link_can.so"))
            except FileNotFoundError:
                continue
            except OSError:
                raise _Uncertain(LINK_PLUGIN) from None
            raise _Uncertain(LINK_PLUGIN)

    def _check_group_zero(self):
        name = self._group_zero_name(self.paths.group_etc)
        if name is None:
            # 6.1 prints "default"; 6.15 reads the /usr file instead.
            name = self._group_zero_name(self.paths.group_usr) or _BUILTIN_GROUP_ZERO
        if not parser_inert_token(name):
            raise _Uncertain(GROUP_NAME_UNSAFE)

    def _group_zero_name(self, path):
        """The name this file gives group 0, or None when the file is absent."""
        key = _identity(path)
        if key is None:
            return None
        with self._lock:
            cached = self._cache.get(path)
        if cached is not None and cached[0] == key:
            verdict = cached[1]
        else:
            verdict = _parse_group_file(_read_exact(path, key))
            if self.wall_clock_ns() - max(key[4], key[5]) >= RECENT_NS:
                with self._lock:
                    # One entry per configured path, replaced on change.
                    self._cache[path] = (key, verdict)
        if verdict.uncertain is not None:
            raise _Uncertain(verdict.uncertain)  # fresh each call
        return verdict.name


def _identity(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Uncertain(GROUP_FILE_UNCERTAIN) from None
    return _key(info)


def _key(info):
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_GROUP_FILE_BYTES:
        raise _Uncertain(GROUP_FILE_UNCERTAIN)
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_exact(path, key):
    """The file's bytes, only if it is still the file ``key`` describes throughout the read."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise _Uncertain(GROUP_FILE_UNCERTAIN) from None
    try:
        if _key(os.fstat(fd)) != key:
            raise _Uncertain(GROUP_FILE_UNCERTAIN)
        chunks = []
        size = 0
        while size <= MAX_GROUP_FILE_BYTES:
            chunk = os.read(fd, MAX_GROUP_FILE_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if _key(os.fstat(fd)) != key or size != key[3]:
            raise _Uncertain(GROUP_FILE_UNCERTAIN)
    except OSError:
        raise _Uncertain(GROUP_FILE_UNCERTAIN) from None
    finally:
        os.close(fd)
    return b"".join(chunks)


def _parse_group_file(data):
    """Group 0's name under iproute2's parse, as a :class:`_GroupFileVerdict` to cache."""
    if b"\0" in data:
        return _UNCERTAIN_FILE
    name = _BUILTIN_GROUP_ZERO
    for line in data.split(b"\n"):
        if len(line) > _MAX_LINE_BYTES:
            return _UNCERTAIN_FILE
        text = line.lstrip(b" \t")
        if not text or text.startswith(b"#"):
            continue
        match = _GROUP_LINE.fullmatch(line)
        if match is None:
            return _UNCERTAIN_FILE
        hex_id, decimal_id, entry_name = match.groups()
        value = int(hex_id, 16) if hex_id is not None else int(decimal_id)
        if value > _INT_MAX:
            # sscanf would overflow or go negative; not modelled.
            return _UNCERTAIN_FILE
        if value == 0:
            name = entry_name
    return _GroupFileVerdict(name=name)


_UNCERTAIN_FILE = _GroupFileVerdict(uncertain=GROUP_FILE_UNCERTAIN)


HOST_LINK_PRINT_CONFIG = LinkPrintConfig()

__all__ = (
    "GROUP_FILE_UNCERTAIN",
    "GROUP_NAME_UNSAFE",
    "HOST_LINK_PRINT_CONFIG",
    "HOST_PATHS",
    "Iproute2Paths",
    "LINK_PLUGIN",
    "LinkPrintConfig",
    "MAX_GROUP_FILE_BYTES",
    "PARSER_KEYWORDS",
    "SAFE_TOKEN",
    "parser_inert_token",
)
