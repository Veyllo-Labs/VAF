# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""No internal identifiers in committed content - enforced, not just written down.

This is a PUBLIC repository. The house rule (see the repo's working conventions) forbids
committed content from referencing real chat/session identifiers, real usernames or home
paths, real scope ids, or the owner's email. Incident descriptions stay neutral ("live
incident"), and fixtures use synthetic placeholders.

The rule existed in prose and was violated anyway, twice: a repo-wide sweep removed 68
occurrences once, and on 2026-07-21 a real session identifier still landed in a pushed test
docstring. Prose does not stop a hurried commit; this guard does.

Design constraints of a PUBLIC guard for PRIVATE literals:

- The session-id pattern (a colour word plus four or more digits) is generic and safe to
  publish, so it is checked here directly, minus the deliberately synthetic fixtures.
- The owner-specific literals (username, home path, scope id, email) must NOT appear in this
  file, or the guard would itself violate the rule. They live in an OPTIONAL, gitignored
  denylist file that exists only on the owner's machine: one literal per line, read at test
  time. On CI the file is absent and that layer is skipped; locally every pytest run checks
  the full set. Local git hooks (also never committed) cover commit messages, which no
  pytest can see.
- HOME PATHS are checked by SHAPE, not by name, and that layer runs everywhere. A denylist
  can only catch the names somebody thought of: the sweep that added this layer was looking
  for one first name and found `/Users/<real-macos-login>` in `launch_vaf.scpt`, a different
  identifier entirely, which no name-based check would ever have reported. A shape check
  catches the whole class, protects a fork of this repo as much as this one, and needs no
  secret to work.
- ADDRESSES of this machine's own networks are derived at test time from its interfaces
  (`vaf.network.binding.local_interfaces()`), never written down: every private or
  shared-space IPv4 address that function reports, plus the network of every VPN interface.
  An example address copied from a working setup into a fixture names the private network
  it came from, and the needle list cannot be published without doing the same. Examples
  belong in the documentation ranges of RFC 5737 (192.0.2.0/24, 198.51.100.0/24,
  203.0.113.0/24). Named gaps: IPv6 is not checked, because the product never prints an
  IPv6 interface address (`local_interfaces` and `access_addresses` are IPv4 only, and
  `public_addresses` leaves IPv6 out on purpose), so no access URL or pairing code a
  fixture could be copied from carries one; an address split across lines or across
  implicitly joined string literals is not found; an octet written with a leading zero is
  not an address to `ipaddress` and is not found either.
"""
import ipaddress
import re
import urllib.parse
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]

# The pattern that has actually bitten this repo, twice. Colour-word session ids are how VAF
# names chat sessions, so any such token in committed content is a leaked internal id unless
# it is one of the known synthetic fixtures below.
_SESSION_ID_RE = re.compile(r"(?:cyan|yellow|blue|green|red|purple|orange)[0-9]{4,}")

# Deliberately synthetic fixtures, allowed everywhere. Adding a NEW synthetic id to committed
# content requires adding it here - that forced, visible step is the point of the allowlist.
_SYNTHETIC_IDS = {"green123456", "red654321", "yellow012345"}

# Owner-specific literals, one per line, gitignored, owner's machine only. Never commit it.
_LOCAL_DENYLIST = _REPO / ".hygiene-deny.local"

# A home directory in committed content names a person. The shape is generic and safe to
# publish, so unlike the literals above this layer also runs on CI and in anyone's fork.
_HOME_PATH_RE = re.compile(r"(?:[Cc]:[\\/]+Users[\\/]+|/Users/|/home/)([A-Za-z0-9._-]{2,32})")

# Accounts that are placeholders, service accounts or documentation examples rather than a
# person. Everything else in a home path is treated as a real login. Keep this list boring:
# a new entry is a claim that the name identifies nobody, and that claim is easy to get wrong
# (the login this layer first caught was initials plus a surname, which reads like a service
# account until you say it out loud - it cannot be listed here for the reason above).
_PLACEHOLDER_USERS = {
    "user", "users", "username", "youruser", "user1", "web_user", "test", "testuser",
    "alice", "bob", "example", "me", "admin", "administrator", "public", "root",
    "runner", "browser", "sandbox", "nobody9x", "windows10fan", "node", "app", "vaf",
    "...", "<user>", "$user", "${user}",
}

# Files that carry the author's real name ON PURPOSE - a credit line is authorship, not a
# leaked identifier, and the owner decides whether to publish their own name. Listed rather
# than pattern-matched so that adding one is a visible decision. This set may only shrink.
_AUTHOR_CREDIT_FILES = {
    "vaf/cli/cmd/settings.py",   # "Created by ..." in the CLI's about screen
    "vaf/sources/news.json",     # maintainer field of the shipped news feed
}

# Tracked files we do not scan: binaries and vendored third-party code (upstream authorship
# notes legitimately contain their authors' real emails).
_SKIP_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".svg", ".woff", ".woff2",
    ".ttf", ".pdf", ".gguf", ".onnx", ".bin", ".lock", ".zip", ".mp3", ".wav",
}
_SKIP_PREFIXES = ("vaf/vendor/",)


def _tracked_text_files():
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=_REPO, capture_output=True, check=True
    ).stdout.decode("utf-8", errors="ignore")
    for rel in out.split("\0"):
        if not rel or rel.startswith(_SKIP_PREFIXES):
            continue
        if Path(rel).suffix.lower() in _SKIP_SUFFIXES:
            continue
        p = _REPO / rel
        if p.is_file():
            yield rel, p


def _session_id_hits(text: str):
    return [m for m in _SESSION_ID_RE.findall(text) if m not in _SYNTHETIC_IDS]


def _home_path_hits(text: str):
    return sorted({m for m in _HOME_PATH_RE.findall(text)
                   if m.lower() not in _PLACEHOLDER_USERS})


def test_no_real_session_ids_in_tracked_content():
    offenders = {}
    for rel, p in _tracked_text_files():
        text = p.read_bytes().decode("utf-8", errors="ignore")
        hits = _session_id_hits(text)
        if hits:
            offenders[rel] = sorted(set(hits))
    assert not offenders, (
        "Real session identifiers in committed content (public repo). Describe incidents "
        "neutrally ('live incident') or use a synthetic placeholder and add it to "
        "_SYNTHETIC_IDS:\n"
        + "\n".join(f"  {k}: {v}" for k, v in sorted(offenders.items()))
    )


def test_no_real_home_paths_in_tracked_content():
    """A home directory names a person, and this layer runs everywhere - no secret needed.

    It exists because the name-based layer cannot be complete. The sweep that added it was
    hunting one first name; this shape check reported `/Users/<a real macOS login>` in the
    macOS launcher, an identifier nobody had thought to look for. It was also a product bug:
    the launcher only worked on one machine.
    """
    offenders = {}
    for rel, p in _tracked_text_files():
        text = p.read_bytes().decode("utf-8", errors="ignore")
        hits = _home_path_hits(text)
        if hits:
            offenders[rel] = hits
    assert not offenders, (
        "Real home paths in committed content (public repo). Use $HOME / a placeholder, or "
        "add the account to _PLACEHOLDER_USERS if it truly identifies nobody:\n"
        + "\n".join(f"  {k}: {v}" for k, v in sorted(offenders.items()))
    )


# Where actions/checkout puts this repository on the GitHub runners (measured in the job
# logs): Linux, macOS, Windows.
_CI_CHECKOUTS = ("/home/runner/work/VAF/VAF", "/Users/runner/work/VAF/VAF", "D:\\a\\VAF\\VAF")


def test_no_checkout_path_in_tracked_content():
    """This repo's own absolute location must never appear in committed content.

    Not a privacy rule like the layers above - a correctness one, and it runs on
    every machine because the needle is derived from THIS checkout: whatever
    absolute path the repo happens to live at, no tracked file may name it. A
    checkout path in code works on exactly one computer.

    It exists because a test passed `cwd="<this repo's absolute path>"` to
    subprocess.run. Green on the author's laptop, broken in every clone - and
    it stayed invisible for a day because CI was down during the outage that
    would otherwise have caught it in minutes. The home-path layer above misses
    this shape entirely when the checkout lives outside a home directory.

    The CI runners' checkout paths are needles too, on every host: written into a
    tracked file they matched only ON the runner, so a docstring that named the Linux
    runner's checkout passed every local run and took six CI jobs red.
    """
    needles = {str(_REPO), *_CI_CHECKOUTS}
    offenders = []
    for rel, p in _tracked_text_files():
        if rel == "tests/test_public_repo_hygiene.py":
            continue                      # this file names the needles by construction
        text = p.read_bytes().decode("utf-8", errors="ignore")
        found = sorted(n for n in needles if n in text)
        if found:
            offenders.append(f"{rel} ({', '.join(found)})")
    assert not offenders, (
        f"The repository's own absolute path ({_REPO}) or a CI runner's appears in committed content - "
        "that code runs on one machine only. Derive it instead "
        "(Path(__file__).resolve().parents[N]) or use tmp_path:\n"
        + "\n".join(f"  {o}" for o in sorted(offenders))
    )


def test_the_home_path_detector_actually_detects():
    """Both directions, because a shape check that never refuses anything reads exactly like
    a clean repository."""
    # Assembled at runtime, like the session-id example above and for the same reason: a
    # contiguous real-shaped home path written here would be flagged by this very guard.
    login = "jd" + "oe"
    for shape in (rf"C:\Users\{login}\Documents", f"/Users/{login}/VAF", f"/home/{login}/.vaf"):
        assert _home_path_hits(shape) == [login], shape
    for benign in (r"C:\Users\user\Documents", "/home/runner/work", "/Users/alice/x",
                   "/home/user/.vaf", "/Users/.../Documents"):
        assert _home_path_hits(benign) == [], benign


def test_the_author_credit_allowlist_stays_a_decision():
    """The two files that may carry the author's real name are named, not matched. If the set
    grows silently the literal layer below stops meaning anything."""
    assert len(_AUTHOR_CREDIT_FILES) <= 2, (
        "a new file was allowed to carry the owner's real name - that is a publishing "
        "decision and belongs in a commit message, not in a quietly grown set"
    )
    for rel in _AUTHOR_CREDIT_FILES:
        assert (_REPO / rel).is_file(), f"{rel} is allowlisted but gone - drop the entry"


def test_no_owner_literals_in_tracked_content():
    """Full-literal layer, owner's machine only. CI skips it (the denylist is gitignored and
    absent there); the generic pattern above still runs everywhere."""
    if not _LOCAL_DENYLIST.exists():
        return  # CI or a fresh checkout: nothing to check at this layer
    literals = [
        ln.strip() for ln in
        _LOCAL_DENYLIST.read_bytes().decode("utf-8", errors="ignore").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    offenders = {}
    for rel, p in _tracked_text_files():
        if rel in _AUTHOR_CREDIT_FILES:
            continue        # the owner's own credit line, published on purpose
        text = p.read_bytes().decode("utf-8", errors="ignore")
        hits = [lit for lit in literals if lit in text]
        if hits:
            offenders[rel] = hits
    assert not offenders, (
        "Owner-specific literals in committed content (public repo):\n"
        + "\n".join(f"  {k}: {v}" for k, v in sorted(offenders.items()))
    )


def test_the_detector_actually_detects():
    """Pin the detector itself: a real-shaped id is flagged, a synthetic one is not, and the
    incident shape (an id inside a docstring sentence) is caught.

    The true-positive example is CONCATENATED at runtime so the contiguous token never
    appears in this file - otherwise the pre-commit hook (and this very guard) would flag
    the guard's own test data. The hook catching exactly that during this test's first
    commit is what proved both layers work.
    """
    real_shaped = "purple" + "123456"
    assert _session_id_hits(f"see session {real_shaped} for details") == [real_shaped]
    assert _session_id_hits("fixture uses green123456 throughout") == []
    assert _session_id_hits("no ids here, just orange juice and red54 wine") == []


def test_the_denylist_itself_is_ignored():
    """The local denylist must never be committable - it IS the secret."""
    gitignore = (_REPO / ".gitignore").read_bytes().decode("utf-8", errors="ignore")
    assert ".hygiene-deny.local" in gitignore, (
        ".hygiene-deny.local must be gitignored; it holds the literals this guard must "
        "keep OUT of the repo"
    )


# ── no address of a network this machine is on ───────────────────────────────────────
#
# A dotted quad that is not part of a longer dotted run: the lookbehind keeps
# "1.198.51.100.7" (a package version) from matching from its second field on, and it is
# "[\d.]" rather than "\w" so the URL-encoded form after "%2F" in a QR payload is still
# found. The lookahead refuses a following digit or ".digit" but not a sentence's full stop.
_IPV4_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?!\.?\d)")


def _machine_needles(interfaces):
    """The needles for `_machine_address_hits`, from `LocalInterface` rows.

    Returns `(networks, hosts)`, each a dict mapping a needle to the kind of the interface it
    came from ("vpn" or "lan"). The kind, not the interface name, because a name can carry a
    login (a WireGuard interface is named after its tunnel file) and the failure message
    prints these values. Every interface's own IPv4 address is a host needle. A VPN interface adds its network as
    well, widened to the enclosing /24 when narrower: a VPN client is handed a /32 and its
    peers sit in the surrounding range, so without the widening the gateway address beside it
    is not found. Two networks are deliberately NOT needles. A LAN network: consumer routers
    share a handful of default subnets, and the repo uses those as its generic LAN examples.
    The shared address space (100.64.0.0/10), which mesh VPNs report as their network: the
    synthetic mesh examples in the tests live there.
    """
    from vaf.network.binding import CGNAT_RANGE
    networks, hosts = {}, {}
    for iface in interfaces:
        try:
            ip = ipaddress.ip_address(iface.ip)
        except ValueError:
            continue
        if ip.version != 4:
            continue
        hosts[ip] = iface.kind
        if iface.kind != "vpn":
            continue
        try:
            net = ipaddress.ip_network(iface.network, strict=False)
        except ValueError:
            continue
        if net.version != 4 or net.overlaps(CGNAT_RANGE):
            continue
        if net.prefixlen > 24:
            net = net.supernet(new_prefix=24)
        networks[net] = iface.kind
    return networks, hosts


def _machine_address_hits(text, networks, hosts):
    """The IPv4 literals in `text` that are a host needle or lie in a network needle.

    The text is scanned as written and once more percent-decoded: an escape that ends in a
    digit ("%20" before an address) hides the address from the lookbehind, and "%2E" hides
    its dots. A literal found in both views is reported once.
    """
    found = set()
    for view in (text, urllib.parse.unquote(text)):
        for literal in _IPV4_RE.findall(view):
            try:
                addr = ipaddress.IPv4Address(literal)
            except ValueError:
                continue                  # "198.51.100.256" and leading zeros are no address
            if addr in hosts or any(addr in net for net in networks):
                found.add(literal)
    return sorted(found)


def _machine_address_report(offenders, networks, hosts):
    """The failure text: each hit with the KIND of needle it matched, never the interface
    name, which can carry a login."""
    def source(literal):
        addr = ipaddress.IPv4Address(literal)
        if addr in hosts:
            return f"{hosts[addr].upper()} host address"
        return "VPN network"

    return "\n".join(f"  {rel}: " + ", ".join(f"{h} ({source(h)})" for h in hits)
                     for rel, hits in sorted(offenders.items()))


def test_no_address_of_this_machines_networks_in_tracked_content():
    """No tracked file names an address of a network this machine is on.

    Runs only where the gitignored denylist exists, the established signal for the machine
    the private literals come from. Deliberate gate, measured: a contributor whose VPN uses
    the OpenVPN sample subnet would be red on about sixty synthetic test peers that use it as
    their example, and a CI runner has no VPN at all, so the layer means something only where
    such an address can originate. The detector test below pins the logic everywhere. With
    the VPN down, or psutil unable to list interfaces, the layer has no needles and passes.
    """
    if not _LOCAL_DENYLIST.exists():
        return  # CI or a fresh checkout: nothing to check at this layer
    from vaf.network.binding import local_interfaces
    networks, hosts = _machine_needles(local_interfaces())
    if not networks and not hosts:
        return
    offenders = {}
    for rel, p in _tracked_text_files():
        text = p.read_bytes().decode("utf-8", errors="ignore")
        hits = _machine_address_hits(text, networks, hosts)
        if hits:
            offenders[rel] = hits
    assert not offenders, (
        "An address of a network this machine is on appears in committed content (public "
        "repo). Use a documentation address from RFC 5737 instead (192.0.2.0/24, "
        "198.51.100.0/24, 203.0.113.0/24); a fixture produced by a script is regenerated "
        "from it, not edited:\n"
        + _machine_address_report(offenders, networks, hosts)
    )


def test_the_machine_address_detector_actually_detects():
    """Both directions, on synthetic interfaces from the documentation ranges, so an empty
    result on the real machine means clean rather than blind."""
    from vaf.network.binding import CGNAT_RANGE, LocalInterface

    def hits(text, *interfaces):
        return _machine_address_hits(text, *_machine_needles(interfaces))

    vpn = LocalInterface("wg0", "198.51.100.7", "198.51.100.7/32", "vpn")
    # A VPN client's /32 is widened to its /24, so the gateway beside it is found.
    assert hits("wss://198.51.100.1:8443/api/app-link", vpn) == ["198.51.100.1"]
    # The URL-encoded form inside a QR payload, and an address ending a sentence.
    assert hits("d=wss%3A%2F%2F198.51.100.1%3A8443%2Fapi", vpn) == ["198.51.100.1"]
    assert hits("the tunnel peer is 198.51.100.1.", vpn) == ["198.51.100.1"]
    assert hits("a different network: 198.51.101.1", vpn) == []
    # An escape ending in a digit right before the address, and escaped dots.
    assert hits("n=Firma%20198.51.100.1", vpn) == ["198.51.100.1"]
    assert hits("d=wss%3A%2F%2F198%2E51%2E100%2E1%3A8443", vpn) == ["198.51.100.1"]

    lan = LocalInterface("eth0", "203.0.113.5", "203.0.113.0/24", "lan")
    # A LAN contributes its own address, never its network.
    assert hits("host 203.0.113.5 and neighbour 203.0.113.9", lan) == ["203.0.113.5"]

    mesh = LocalInterface("tailscale0", "100.100.1.2", str(CGNAT_RANGE), "vpn")
    # A mesh VPN contributes its own address, never the shared address space around it.
    assert hits("node 100.100.1.2, example 100.101.102.103", mesh) == ["100.100.1.2"]

    # A longer dotted run is a version, and a field above 255 is no address.
    assert hits("nvidia-curand==1.198.51.100.7", vpn) == []
    assert hits("198.51.100.256 and 198.51.100.7.1", vpn) == []


def test_the_machine_address_report_names_no_interface():
    """The failure text says which kind of needle matched, never which interface: a
    WireGuard interface is named after its tunnel file, and that name can be a login."""
    from vaf.network.binding import LocalInterface

    interfaces = (LocalInterface("wg-alice9x", "198.51.100.7", "198.51.100.7/32", "vpn"),
                  LocalInterface("lan-bob7y", "203.0.113.5", "203.0.113.0/24", "lan"))
    networks, hosts = _machine_needles(interfaces)
    offenders = {"docs/x.md": _machine_address_hits(
        "wss://198.51.100.1, 198.51.100.7 and 203.0.113.5", networks, hosts)}
    report = _machine_address_report(offenders, networks, hosts)
    for iface in interfaces:
        assert iface.name not in report, report
    assert "198.51.100.1 (VPN network)" in report, report
    assert "198.51.100.7 (VPN host address)" in report, report
    assert "203.0.113.5 (LAN host address)" in report, report


# ── decisions are justified by reasons, never attributed to process ──────────────────
#
# INCIDENT 2026-08-01: a comment shipped reading "NAMED EXCEPTION (owner decision, ...)".
# A stranger reading public code cannot do anything with WHO decided - that is what git
# history is for - and process attribution reads as noise where a REASON should stand. A
# sweep found twenty-nine such sites across four rounds, so this is a class, not a slip.
# The rule: write "Deliberate: <reason>", and let the reason carry the weight.
#
# The phrases are ATTRIBUTION shapes only. Domain uses of "owner" stay untouched - the
# machine owner, the voice call's owner, chmod owner-only, GitHub's owner parameter - which
# is why this is a phrase list and not a word ban. Assembled from parts so this guard does
# not flag its own source.
_ATTRIBUTION_PHRASES = tuple(
    a + b for a, b in (
        ("owner ", "decision"), ("owner-", "decided"), ("owner ", "mandate"),
        ("owner-", "mandated"), ("owner ", "request"), ("owner ", "mandated"),
        ("owner product ", "decision"), ("owner's design ", "rule"),
        ("Owner-", "Entscheidung"), ("Owner-", "Auflage"),
        ("owner ", "ruled out"),
    )
)


def _attribution_hits(text: str):
    low = text.lower()
    return sorted({p for p in _ATTRIBUTION_PHRASES if p.lower() in low})


def test_no_process_attribution_in_tracked_content():
    offenders = {}
    for rel, p in _tracked_text_files():
        if rel == "tests/test_public_repo_hygiene.py":
            continue
        try:
            text = p.read_bytes().decode("utf-8", errors="ignore")
        except Exception:
            continue
        hits = _attribution_hits(text)
        if hits:
            offenders[rel] = hits
    assert not offenders, (
        "process attribution in committed content - state the technical reason instead "
        f"('Deliberate: <reason>'); git history already records who and when: {offenders}"
    )


def test_the_attribution_detector_actually_detects():
    """The detector's own floor, so an empty result means clean rather than blind."""
    assert _attribution_hits("kept broad (owner " + "decision, 2026-08-01)")
    assert _attribution_hits("Per Owner-" + "Auflage bleibt das so")
    assert _attribution_hits("a jail here is the crippling the owner " + "ruled out")
    assert not _attribution_hits("the machine owner's key collapses to the ownerless form")
    assert not _attribution_hits("chmod: restrict permissions (owner only)")


# ---------------------------------------------------------------------------
# Swept files stay dash-free. The dash ban is repo-wide by convention, but most
# of the tree predates the rule and cannot be pinned wholesale; this is the
# ratchet's clean end: a file joins the list in the same change that sweeps it.
# The seed entry is the one file where the characters do active damage - the
# system prompt teaches the model its typography, so a dash there propagates
# into every reply. U+FFFD rides in the same net because the sweep found two of
# them corrupting a German example sentence the model received verbatim.
# ---------------------------------------------------------------------------

_DASH_FREE_FILES = ("vaf/core/system_prompt.py", "requirements.txt", "requirements-headless.txt",
                    "web/components/connections/TelegramSetupWizard.tsx",
                    "web/components/connections/DiscordSetupWizard.tsx",
                    "web/components/connections/CloudSetupWizard.tsx",
                    "web/components/connections/CloudDashboard.tsx",
                    "web/components/settings/SkillsEditor.tsx",
                    "web/components/settings/WorkflowCreator.tsx",
                    "web/components/settings/UserVisibilityPicker.tsx",
                    "web/components/settings/CustomToolEditor.tsx")
_BANNED_TYPOGRAPHY = {"—": "em dash", "–": "en dash",
                      "―": "horizontal bar", "�": "replacement character"}


def test_a_swept_file_stays_dash_free():
    offenders = []
    for rel in _DASH_FREE_FILES:
        text = (_REPO / rel).read_bytes().decode("utf-8")
        for char, name in _BANNED_TYPOGRAPHY.items():
            count = text.count(char)
            if count:
                offenders.append(f"{rel}: {count}x {name} (U+{ord(char):04X})")
    assert not offenders, (
        "banned typography crept back into a swept file; write ' - ' (or a comma):\n"
        + "\n".join(offenders)
    )


def test_the_typography_detector_actually_detects():
    """The detector's own floor, so an empty result means clean rather than blind."""
    assert "—" in _BANNED_TYPOGRAPHY and "�" in _BANNED_TYPOGRAPHY
    probe = "a–b — c�"
    assert sum(probe.count(c) for c in _BANNED_TYPOGRAPHY) == 3
