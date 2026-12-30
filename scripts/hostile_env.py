# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Run the suite in an environment that is deliberately less generous than this one.

WHY THIS EXISTS. Three CI failures in a row were environment differences, not
logic errors, and the local suite could not have caught any of them because it
only ever runs in ONE environment: this workstation, UTF-8 output, Linux, every
optional dependency installed and every model already downloaded.

  - A key-placement branch that only Windows takes.
  - Output a cp1252 console cannot encode. Our stdout is UTF-8, so the crash was
    unreachable here.
  - A voice test that silently needed a model file this machine had cached and a
    fresh runner did not, reporting "engine unavailable" where the test expected
    "too short".

Each cost a round trip through CI, and the Windows entry takes about 90 minutes
to answer (measured 2026-11-12: the test step alone 89 minutes, against 21 on
ubuntu and 25 on macOS). This script makes the cheap two thirds of that variance reproducible
locally, in the time the suite already takes:

  NARROW OUTPUT   PYTHONIOENCODING=cp1252, so any print of a character outside
                  that code page fails here rather than on the Windows runner.
  NO EXTRAS       the optional, heavy, sometimes-network-fetching packages are
                  hidden from the import system, so a test that quietly depends
                  on one fails here rather than on the runner that lacks it.
                  Two are missing only on Python 3.10: browser_use, and cdp_use,
                  which it brings along. cdp_use was not hidden, and fifteen
                  render_check tests that import it stayed green here and failed
                  on the 3.10 runner. VAF_SIMULATED_PY310_PACKAGES=1 tells a test
                  they are hidden on purpose (tests/platform_gaps.py).
                  Playwright is one of them, so its browsers do not matter in
                  this run and the browser tests skip by design.
  SCRATCH HOME    HOME points at a throwaway directory. Not a CI concern - a
                  safety one. The suite has twice written into the real user
                  store, once destroying a recovery key. tests/conftest.py
                  moves only a home it recognises as the account's own (POSIX,
                  outside GitHub Actions), so a scratch home stays the outer
                  layer.
  WINDOWS HOME    "~" (and so Path.home()) resolves from USERPROFILE and
                  ignores HOME, as ntpath.expanduser does. A test that points
                  only HOME at a scratch directory still sees the real profile
                  on Windows; it failed on the Windows runner alone (the file
                  routes' ownership tests, 403 from the roots check) because
                  here HOME was the home. Set USERPROFILE too, or patch
                  Path.home, which every OS honours.
  LINKED HOME     the scratch home is reached through a symlink, so a resolved
                  path and the spelling HOME gives differ. On macOS that is the
                  normal case for a scratch home (/var is a link to /private/var)
                  and it failed only there: is_safe_path compared an unresolved
                  path with the resolved data dir and refused every skill file.
                  A home moved to another disk and linked back is the same case
                  on any OS. Where the host cannot create a link the real
                  directory is used and the axis says so.
  NO DOCKER       DOCKER_HOST points at a socket that does not exist, so every
                  docker call fails the way it does on a runner without VAF's
                  containers (macOS has no docker at all). This workstation has
                  the database container, and a test that reached it stayed
                  green here while it failed on every runner: the restore tests'
                  safety backup read the real volumes (five tests, the backup
                  round).
  FORCED COLOUR   GITHUB_ACTIONS=true, as on every runner. Typer then takes any
                  output for a terminal and writes colour codes around the words of
                  a help page, so a test that looked for " list " in it passed on
                  every local run and failed on every runner.
  OLD MAIL PARSER email.utils as Python 3.10.11 and 3.11.9 ship it, the last
                  Windows and macOS installers of those series and what
                  setup-python runs there: getaddresses and parseaddr without
                  the `strict` keyword and with the lenient pre-CVE-2023-27043
                  parse. The nightly matrix failed on exactly those versions for
                  thirteen nights (a display name read as the sender) and then
                  again on a test fixture that passed `strict=False`; every
                  local run had a patched stdlib and stayed green.
  OLD TARFILE     tarfile as Python 3.10.11 ships it, the last macOS and Windows
                  installer of 3.10, and as Debian 12 ships 3.11.2: no
                  data_filter, tar_filter or fully_trusted_filter, and
                  TarFile.extractall and extract with 3.10.11's signature, so a
                  `filter` keyword raises TypeError and a call without one
                  unpacks every member as it is (the "fully_trusted" filter,
                  which is also what keeps 3.12 and 3.13 from warning), applied
                  when tarfile is first imported. VAF
                  refuses to unpack a tar archive without the filter, and the
                  install tests built tar.gz archives on every host: the
                  nightly macos-3.10 job failed 40 of them, every local run had
                  the filter and stayed green. Measured when this was added:
                  the two pin files under this axis failed exactly those 40 (an
                  empty diff against the job's list), 42 after two more install
                  tests landed; marked with tests/platform_gaps.py's
                  NEEDS_TAR_DATA_FILTER they skip, and the two refusal tests
                  still pass. Named boundary: only tarfile is aged, and
                  shutil.unpack_archive of a tar archive breaks under this axis
                  (TypeError), where 3.10.11's unpacks: 3.12's shutil always
                  hands extractall a filter keyword. VAF does not call it, so a
                  test that does is red here only.
  OLD UNPARSE     ast.unparse as Python 3.10 writes it: a tuple in parentheses
                  wherever it stands ("(a, b) = f()", "for (k, v) in p"), where
                  later versions leave them out for a target; "x[(*a, b)]"; and
                  "lambda : x". Three tests compared its text with a literal in
                  the newer form and failed on the 3.10 runner alone. Applied when
                  ast is first imported. Measured against a real 3.10.22 when this
                  was added, over the 328060 simple statements and comprehensions
                  of this repository: 14207 texts differ on 3.13, 3 under this
                  axis, all three a CJK character newer Unicode tables print and
                  3.10 escapes. Named boundary: Python 3.14 moved the unparser
                  out of ast; there the axis does nothing and says so.
  OLD RESOLVE     Path.resolve keeps the os.path.realpath it found at import, as
                  Python 3.10's pathlib does, where later versions look it up at
                  every call. A test that replaced os.path.realpath then had both
                  spellings of one folder at once, and six cases of
                  test_workspace_folder_carried.py failed on the 3.10 runner
                  alone. Replace Path.resolve as well. Applied when pathlib is
                  first imported. Named boundary: the binding only, not 3.10's
                  RuntimeError for a loop of links.
  FOREIGN OS      platform.system() reports Darwin and platform.machine() arm64,
                  on a Linux host only; a real macOS or Windows host has nothing
                  to add here. Code that detects its host reads these two, and a
                  test that drives it without pinning them asserts this
                  workstation's answer: two support_class tests stayed green here
                  and failed on the macOS runner, where support() answered
                  "apple" before it looked at the GPU (the Windows runner answers
                  "windows"). Measured when this was added: the full suite under
                  this fake failed exactly those two tests, 13821 passed. Darwin
                  and not Windows, because a faked Windows is incoherent on Linux:
                  code that believes it takes Windows-only branches, seven engine
                  tests reach for subprocess.CREATE_NO_WINDOW and five more get
                  nothing from gpu_detection's Windows probes, artefacts rather
                  than findings. Named boundary: only these two functions are
                  faked, not sys.platform or os.name; vaf/ reads
                  platform.system() at 66 sites in 22 files
                  and calls neither platform.uname() nor platform.platform(). A
                  test that is red under this axis but green on a real Mac is an
                  artefact of the half-faked host; none exists today, and one
                  that does gets an environment flag set here, the way
                  VAF_SIMULATED_WINDOWS_HOME serves the windows-home axis.
  CRLF CHECKOUT   Path.read_bytes hands every tracked text file back with CRLF,
                  as a Windows checkout with core.autocrlf holds it: text git
                  stores with LF and no eol attribute of its own, the list read
                  from `git ls-files --eol` (1851 files when this was added).
                  read_text needs nothing, its universal newlines read CRLF as
                  LF on every OS. A test that reads source as bytes and matches
                  it line by line passed here and failed on every Windows leg:
                  test_gpu_child_env's MULTILINE `$` sat before the \\r of
                  `hide()\\r\\n`. tests/test_windows_path_hygiene.py section 2
                  knows one spelling of that class statically; this catches any
                  spelling. Measured when this was added: the 133 test modules
                  that call read_bytes ran under it with exactly those two
                  failures (3331 passed once fixed). Named boundary: only
                  Path.read_bytes is converted, not open(path, "rb"), which the
                  tests use on tracked files only to feed ast.parse or a
                  substring check without a newline, both indifferent to CRLF.
                  Nor what a node subprocess reads from disk itself: section 11
                  of tests/test_windows_path_hygiene.py holds that class.
  SLOW REFUSAL    a refused TCP connect to a local address is charged what a
                  Windows runner waits for it: about two seconds of SYN retries
                  (or the caller's connect timeout when that is shorter), where
                  Linux refuses in microseconds. It COUNTS and does not sleep:
                  every refusal appends one line to a log, and after the run a
                  test whose total exceeds the budget (60 s) fails the run and
                  is named. Sleeping would reproduce the wait itself, at its
                  price: with the account store's outage memory reverted, the
                  tray and app-link files alone made 10036 refused connects,
                  19914 s (5.5 hours) of waiting, one test 7296 s. Counted,
                  that run took 115 s here and failed with 53 tests named,
                  that one first; on the fixed code the same files took 65 to
                  86 s with the axis and without it (three runs each). The
                  instance is order dependent: the account directory resolver
                  is registered when vaf.main is imported,
                  so the app-link files run alone made no database connect at
                  all, and after a file that imports vaf.main every send asked
                  the absent store twice. Counted are blocking socket connect
                  and connect_ex and asyncio's selector sock_connect (asyncpg
                  and asyncio's own clients dial through it), each once; a
                  UDP, Unix-socket or remote refusal is not charged, nor is a
                  connect that succeeds. Local means a numeric loopback or
                  wildcard address in any spelling the C library parses ("0",
                  "127.1", ::ffff:127.0.0.1, a %scope, bytes, and "" for the
                  wildcard) or a name the hosts file or the host name puts on
                  this machine, decided without a lookup; the hosts file is
                  read only for a name, and only its first megabyte.
                  The ports VAF's own services use (443, 3000, 5002, 5003,
                  5005, 5432, 6379, 8001, 8005, 8080, 8443, 9222) are refused
                  without a dial: the runner has none of them, so the count
                  must not depend on what this machine runs, and the suite
                  must never post a test's event into a live app. A plain
                  run refuses the same ports through tests/conftest.py, which
                  steps aside in this run so that every refusal here is still
                  charged. A refusal
                  in a thread that outlived its test is charged "after" the
                  test that finished last; a child process inherits the log
                  and the running test's name.
  UNLISTENED PORT a connect to a local port that a TCP socket holds bound
                  without listen() times out (ETIMEDOUT), as on macOS, where
                  Linux refuses it at once. A test that took such a port for
                  a closed one (bind, keep the socket, never listen) passed
                  here and failed on the macOS job with "[Errno 60] Operation
                  timed out" (three hostile_env tests). A closed port is one
                  nothing holds: bind, read the port, close. Asked on a
                  refusal only, so it costs nothing on the path that connects:
                  a bind probe without SO_REUSEADDR (a holder that set it
                  still conflicts) answers EADDRINUSE, and /proc/net/tcp and
                  tcp6 list nothing with that port on the asked address (or on
                  the wildcard, which conflicts with every address), where a
                  TIME_WAIT or a connection on it would be listed and an
                  only-bound socket never is. A port listed there stays a
                  refusal. The address counts: a TIME_WAIT another test left on
                  127.0.0.1 once hid the holder of the same port on 127.0.0.2.
                  Installed with the slow refusal axis on Linux only; macOS has
                  the real behaviour.
  LARGE ALLOCS    glibc's mmap threshold is pinned at 32 KiB, on Linux only
                  (GLIBC_TUNABLES=glibc.malloc.mmap_threshold=32768, appended
                  after a value already set). Every larger block is then mapped
                  and unmapped afresh and its page faults count as the
                  process's CPU time, where glibc normally raises the threshold
                  on its own, up to 32 MiB, after the first large free. Large
                  temporary strings then cost per byte about what they cost on
                  the macOS runner. A timing gate that compared one shape's
                  doubling with a plain word's, measured seconds apart, passed
                  here and failed on the macOS job: shlex builds a long token
                  one character at a time, and there the plain word's last
                  doubling cost 6.4 times, here 3.0. Measured when this was
                  added (a plain word of 15 K to 120 K characters through the
                  command check, CPU time, three runs each): doublings 2.34,
                  2.53, 3.0 unpinned; 2.36, 2.56, 5.5 at 64 KiB; 2.33, 2.96,
                  12.7 at 32 KiB; 2.55, 3.48, 6.40 on the macOS runner. At
                  32 KiB that gate failed here (dot-dot targets, 3.8 and 4.4 s
                  at 120 K in two runs) and the paired one that replaced it
                  passed in three; at 64 KiB the old gate passed, which is why
                  the threshold is 32 KiB. On the ubuntu runner the paired
                  gate's span on total times then failed under this axis
                  (ansi-c in a default word, span 1.49: the shape reads its
                  long token through shlex three times, the plain word twice),
                  so the span now reads the CPU time outside shlex.split.
                  Then the ceiling on the total r tripped at one size (glued
                  printf, 5.71 at 60 K, back to 1.01 at 120 K), and the share
                  test's 10 s wall bound on one check at the length cap took
                  11.77 s. Both were shlex, not VAF: under this axis its cost
                  per character depends on the heap's free room at that
                  moment (one 60 K pass costs 0.054, 0.158 or 0.307 s, and
                  repeats within 2 % in one heap state), while the CPU time
                  outside shlex.split stayed linear and the same with and
                  without the axis. Those gates now time only the CPU outside
                  shlex.split and count shlex's calls and characters
                  (tests/command_cost.py).
                  Five other timing-heavy test files:
                  1489 passed with and without it, 74 s against 75 s.
                  The whole run took 1623 s with it (21623 passed, 238
                  skipped, in a worktree), against 1693 s in a full local CI
                  run without it (21775 passed, 80 skipped).
                  Named boundaries: 32 KiB is harsher than the one macOS
                  sample at the top size (12.7 against 6.4), so a test that is
                  red under this axis but green on a real Mac is an artefact
                  of the axis. Two gates went red under it on the ubuntu
                  runner, both by timing shlex (above); what the macOS job
                  made of them is not part of that evidence, and neither gate
                  times shlex any more. glibc maps a block only when its heap
                  has no free room for it, so the axis bites only on a
                  heap without much free space: a process that compiled its
                  imports from source (a tree without .pyc files and
                  PYTHONDONTWRITEBYTECODE set) left so much that shlex took
                  0.18 s on a 120 K word with the axis, against 0.81 s with
                  the .pyc files present. A C library other than glibc (musl)
                  ignores the variable, and there the axis adds nothing.
  VENV LAUNCHER   pytest and every Python child run through a launcher, on Linux
                  only, as in a Windows virtual environment, where python.exe is a
                  redirector: it starts the base interpreter as its CHILD with the
                  same arguments, keeps the standard handles open and waits. One
                  Popen of sys.executable is then two processes, both showing that
                  argv, and a pipe's end of output arrives only once both are gone.
                  The CI's test jobs run in such a venv (scripts/ci_venv.py), and two
                  tests failed there alone: an MCP server that closed its output was
                  never seen to (the launcher held the pipe, the deadline answered),
                  and a scan of our descendants found the compose stand-in twice
                  (assert 2 == 1). A small C program, compiled with cc once per run
                  into the run's temp dir, is that launcher: named `python`, because
                  code that recognises an interpreter matches the basename; fork, and
                  in the child PR_SET_PDEATHSIG (Windows' job object ends the child
                  with its launcher; a killed stand-in without it left a child holding
                  a lock) and exec of the real interpreter; in the parent SIGTERM,
                  SIGINT and SIGHUP sent to it passed on, then the child's exit code,
                  or its signal re-raised, as its own. It hands its own path to its
                  child alone, in VAF_HOSTILE_VENV_LAUNCHER, and the sitecustomize sets
                  sys.executable to it and removes the variable, as a Windows
                  interpreter reads and clears __PYVENV_LAUNCHER__ (bpo-35873).
                  Exported to the whole run instead, it reached an interpreter of a
                  second venv, and the six real-restart cases re-executed into the
                  wrong one. VAF_HOSTILE_REAL_PYTHON names the real interpreter for a
                  Linux-only test that inspects its own child process (one today:
                  test_a_retitled_comm_is_reported). Measured when this was added,
                  the three affected files with the old tests: the MCP test failed
                  every run; the descendant count raced (it failed 10 of 10 runs
                  alone, 1 of 3 in its file, 2 of 2 beside the MCP file), since the
                  forwarded SIGTERM can end the child before the scan reaches it, and
                  so it is asserted by effect now. The whole suite under both new
                  axes, with those fixes: 7 failed, 21641 passed, 238 skipped in
                  1614 s, the comm test and the six restart cases named above, both
                  since fixed; then the 60 test files that start sys.executable or
                  name _base_executable: 2381 passed, 29 skipped in 316 s. Named
                  boundaries: macOS has no PR_SET_PDEATHSIG, so the axis is Linux
                  only; a child started with an environment that drops PYTHONPATH,
                  or with -S or -I, reports the real interpreter and keeps the
                  variable, which Windows clears in C; the launcher sits in a temp
                  dir, not beside the venv's other scripts as python.exe does in
                  Scripts, so code that looks for a tool next to sys.executable finds
                  nothing here; a signal sent to the whole process group reaches the
                  child twice. Without a C compiler, or when the built launcher cannot
                  run (a temp dir on a noexec mount; it is tried once with `-c pass`
                  before the run), the axis is not installed, says so, and pytest runs
                  on the real interpreter. A child whose PR_SET_PDEATHSIG is refused
                  (a syscall filter) stops with a message instead of running unbound.
  LONG ENV VALUE  setting an environment variable whose name=value exceeds 32767
                  UTF-16 code units raises ValueError("the environment variable is
                  longer than 32767 characters"), as CPython's win32_putenv does on
                  Windows (_MAX_ENV, measured with PyUnicode_AsWideCharString's
                  length, so a character outside the BMP counts twice), on every host
                  that is not Windows. os.environ[...] = ... reaches the check through
                  os's module global putenv. pytest writes each test's id into
                  PYTEST_CURRENT_TEST, and the Windows runner errored at setup and
                  teardown of a test whose parameters were 65 K-character lines.
                  Measured when this was added: 2 of the suite's 21872 ids were over
                  the limit, both that test's (393297 and 65627 characters); the next
                  largest has 5098. The axis also stopped this script's own refusal
                  plugin, which writes the id of the last finished test into the
                  environment (INTERNALERROR); it keeps the id's start now. With the
                  ids named, the whole run under the axis had no test refused. Named
                  boundary: an env= dict handed to subprocess is not checked, since it
                  never goes through putenv. The class has an earlier net since a third
                  test hit it: tests/param_ids.py turns a long parameter value into a
                  short label and stops collection at an id over 2000 characters, on
                  every host and in every pytest run; this axis stays the check that
                  measures the limit itself.
  LONG COMMAND    a program started with a command line of more than 32766 UTF-16 code
                  units is refused with FileNotFoundError, as Windows does it
                  (CreateProcess counts the NUL at the end, WinError 206), on every
                  host that is not Windows. Two tests handed a whole shell script to
                  `bash -c`: Linux takes 128 KB in one argument, and only the Windows
                  runner failed. Measured the way Popen builds the line there
                  (list2cmdline), so quotes and backslashes count as they are escaped.
                  Named boundary: subprocess.Popen only, and what goes through it
                  (run, asyncio's processes), not os.exec* or os.posix_spawn; the
                  `cmd.exe /c` Windows puts before a shell=True line is not counted.
  LONG LINK TEXT  a symlink whose text is longer than 1023 bytes is refused with
                  ENAMETOOLONG, as macOS does it (PATH_MAX is 1024 there, with the NUL),
                  on every host that is neither macOS nor Windows. A test built its links
                  with 3900 characters each: Linux takes 4095, and only the macOS runner
                  failed. Named boundary: os.symlink only, which pathlib and tarfile go
                  through; a program that makes links itself is not measured, and neither
                  is a path of more than 1023 bytes handed to another call.
  C PATH TESTS    os.path.exists, isfile, isdir, islink and lexists do not go through
                  os.stat and os.lstat, as on Windows, where ntpath takes the first four
                  from C since Python 3.12 and lexists since 3.13. A test that replaces
                  os.stat or os.lstat, to record who looks at a path or to give another
                  answer, does not reach these five there. One recorded looks that way and
                  checked itself with os.path.lexists: green here, red on Windows 3.13 in all
                  four cases, and on 3.12 it could not have seen an os.path.exists. The five
                  answer from the os.stat and os.lstat this file found; replace them by name
                  as well. On every host that is not Windows. Measured when this was added:
                  the four cases of that test failed under it, and once they were fixed the
                  whole suite had no failure of this kind. Named boundary: only these five;
                  os.path.realpath, samefile, getsize and pathlib still ask os.
  LATE WORKER     a thread that showed something in the terminal app through Textual's
                  App.call_from_thread gets back to work 0.1 s late, as on a busy runner. Two
                  updates of one event reach the screen in two such calls, and a test that
                  waited for the first and then asserted the second passed here, where the
                  thread is back within a millisecond, and failed on the Windows runner: the
                  note about a switched model stood there while the top bar still named the old
                  one. Measured when this was added, over the 18 test files that run the app:
                  the three cases of that test failed under it, and four in
                  test_tui_app_smoke.py that settled on `not bridge.busy`, which is also true
                  before the turn begins; all are fixed, and 996 tests took 325 s with the axis
                  and 289 s without. Named boundary: that one call only, not a widget that a
                  message or a timer updates later, nor a worker that uses asyncio.
  CASELESS TEMP   TMPDIR and pytest's basetemp lie in a folder that ignores case, as
                  macOS's APFS and Windows' NTFS do by default: a tmpfs of 8 GB (the
                  kernel's default would be half the RAM; the run prints its use at the
                  end, raise the size when it reports "No space left on device") mounted
                  with casefold (Linux 6.13 or later) in a user namespace of its own, the
                  folder marked case-insensitive (chattr +F), and pytest run in a nested
                  namespace that maps this account's ids back, so files keep their owner.
                  Lookups ignore case and realpath keeps the spelling typed, as on APFS.
                  The macOS and Windows runners failed on a test that made
                  `ATTACHMENTS` next to the fixture's `attachments` (FileExistsError,
                  WinError 183); under this axis it failed the same way. Before the run
                  the axis checks that its folder really answers to another spelling and
                  stops with a message when it does not, since a run on a case-sensitive
                  folder would claim what it did not test; for the same reason a
                  --basetemp of the caller's is refused while the axis is on, on the
                  command line or in an @argfile; argfiles are expanded once (nested to
                  any depth, a cycle refused, decoded as argparse of Python 3.12 and
                  later decodes them and refused where it cannot decode them: Windows'
                  error handler is surrogatepass, not surrogateescape) and pytest gets
                  that expansion, so a pipe is not read twice. pytest runs in the
                  background of the axis's shell, which reports the folder's use after it,
                  in a process group of its own (job control): an INT to the shell reaches
                  that group as INT, so pytest tears down and its children go too, a TERM
                  or HUP as TERM, and the shell exits with pytest's own code. The shell is
                  bash, named explicitly: dash, Ubuntu's sh, turns job control off without
                  a terminal, and pytest would start with INT ignored; without bash the
                  axis says it is not available. Measured
                  when this was added,
                  over the touched files (11 files, the workbook, attachment, folder-pin
                  and lock tests): 1 failed, 824 passed, 8 skipped; that one and the one
                  of a first run (5 files: 1 failed, 413 passed) were no case defects but
                  test oracles the axis's paths exposed, both fixed: a containment test
                  asserted that no path it saw contained "host", and the temporary folder
                  now lies under "vaf-hostile-"; a helper asked psutil for a process
                  between its existence check and its read. Named boundaries: real root
                  is not mapped inside, so a file owned by root reads as the overflow id,
                  `workbook_worker.neutral_temp` passes /tmp over, and four tests that
                  need a neutral folder skip there (three recalculation tests and the
                  real-LibreOffice host read; that one failed with refused_copy before it
                  asked for the folder, measured in a third run: 1 failed, 336 passed,
                  2 skipped over five workbook and attachment files); without
                  unprivileged user namespaces, tmpfs casefold or unshare --map-user the
                  axis says it is not available and the run goes on without it.

WHAT IT CANNOT DO. Real Windows file semantics - ACLs, MoveFileEx sharing
violations, the read-only-flag-only chmod - need a real Windows machine. Those
are covered by seams and simulated branches in tests/test_at_rest_cross_platform.py
instead, and the honest boundary is written down there rather than pretended
away here. The sharing rules themselves (no rename, replace or delete of a file
another handle holds open, and a rename that opens by name and moves by handle)
are modelled per folder by tests/windows_file_semantics.py, which the WhatsApp
claim and switch fuzzes run under.
Windows-only SERIALIZATION defects (str(PurePath) renders with the
host's separator, invisible on Linux where it equals as_posix) are covered by a
static guard, tests/test_windows_path_hygiene.py, which fails on any OS. Nor can
it put the CHECKOUT INSIDE THE HOME, where the Linux and macOS runners have it
(/home/runner/work/...): the source tree is located by its resolved path, so
only a second checkout inside the scratch home would reproduce that, and the
suite needs files no fresh checkout has. A test that compares the real home with
the source tree passed here and failed there (the home's parent also overlapped
the source tree, and that refusal answered first); such a test gives itself a home
of its own (HOME and USERPROFILE under tmp_path), as test_refuses_a_folder_above_home
does. Measured when this was written: no other test compares the two.

The SLOW REFUSAL axis has named boundaries. It charges the wait but does not
take it, so a test that only fails BECAUSE of the wait (a timer that runs out
while a handshake retries) stays green here: the voice front door once asked
the absent account store twelve times per handshake, 24 s on Windows, and five
call-queue tests whose contention was held for 5 or 10 s failed only there.
The verdict sees that cause (many refusals in one test), and
test_the_front_door_asks_no_database pins that instance. An asyncio refusal is
charged the full two seconds even when the caller waits less. A deadline set
with asyncio.timeout() leaves nothing the counter can read, and before 3.12
asyncio.wait_for runs the connect in a task of its own; measured on 3.12 and
3.13, only wait_for's own frame shows its timeout and the task holds no
deadline. So a red run says that this may be the case. Nothing else of
Windows' socket layer is modelled: a connect to the wildcard address
(0.0.0.0, ::), which Linux routes to loopback, is charged like one, where
Windows refuses it at once; the proactor event loop and the order in which
"localhost" resolves are not reproduced. On a Windows host the axis installs
nothing, since the real wait is paid there. Invisible to the counter, neither
counted nor refused: a C extension that dials on its own (libpq through
psycopg2, not installed today); a client on uvloop, which uvicorn[standard]
installs and which dials through libuv, not the selector loop (no test dials
a client through it today, and uvicorn servers in tests may run on it, so it
is not hidden here); connect() called on the C base class _socket.socket
directly; and a literal address of one of this machine's own network
interfaces, through which a live app bound to all interfaces stays reachable.
A name the hosts file maps to loopback past its first megabyte is judged
remote, so it is dialed and not refused: on a listed service port it would
reach a live app.
The budget is per test; the whole-suite total is reported, not judged, since
it grows with every test. So a change that spreads its cost thinly passes: an
autouse fixture that forgot the account store's outage memory around every
test made each later directory lookup dial the closed database port again
(5432: 266 refused connects became 1894, the total 2095 s became 4543.5 s) and
no test came near the budget. Compare the total with the last one by hand.
The current figure is the "Slow refusal" summary that stage 7 of
scripts/ci_check.sh prints on every run ("N refused local connects, S s on a
Windows runner", then by port). Measured on its first run, before the local
API's senders paused after a refused connect (15288 tests): 1953 refused local
connects, 2095 s a Windows runner would wait (about 35 of the job's 90
minutes), by port 8001: 1364, 5432: 266, 8080: 231, 9222: 80, 8005: 3,
6379: 2. One key was over the budget: 288 heartbeats, posted after the last
test by terminal-app heartbeat threads that outlived their tests (the thread
now ends with its bridge, and the local API's senders pause after a refused
connect, vaf/core/outage.py).
Nor does it change the OPENSSL BUILD:
python.org's 3.13 for Windows and macOS bundles OpenSSL 3.5.9, which loads a
certificate with a malformed subject alternative name that 3.5.3 refuses
(measured with both); a test about such a pair runs both verdicts through
ssl_utils' load seam (test_own_certificate).

The standing rule: every Windows CI red that the local gates could not have caught
adds its class to one of these three places in the SAME fix - a hostile axis
here, a simulated branch there, or a static guard.

Usage:  venv/bin/python scripts/hostile_env.py [pytest args...]
"""
from __future__ import annotations

import ast
import ipaddress
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Installed on a developer machine, absent or broken on a fresh runner. Hiding
# them turns "works here" into "works anywhere" for the tests that touch them.
OPTIONAL_PACKAGES = (
    "sherpa_onnx",       # speaker id: also downloads a model on first use
    "faster_whisper",    # speech to text
    "playwright",        # browser automation
    "transformers",      # speech extra: the Smart Turn judge's feature extractor (fail-open)
    "pytesseract",
    # requirements marker python_version >= "3.11": absent on the 3.10 CI
    # runner, present on every dev machine - the exact gap that shipped an
    # unguarded import (test_browser_agent_vision_lane, the controller test).
    "browser_use",
    "cdp_use",           # installed by browser_use only, so absent with it
)

# The one answer to "is this TCP address on this machine?", decided without a lookup.
# Two users: the generated sitecustomize below (formatted into it) and tests/conftest.py,
# which refuses the same service ports in every plain run through local_address().
# Names it expects from its host: _os, _socket and _ipaddress.
_LOCAL_ADDRESS_SOURCE = r'''
def _local_ip(ip):
    # The wildcard counts: Linux routes a connect to it to loopback.
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified

# The loopback names of a hosts file sit in its first lines; a blocklist-style
# file runs to megabytes, and reading all of it cost 2.3 s per interpreter start.
_HOSTS_READ_LIMIT = 1 << 20
_local_names = []

def _names_here():
    """The names the hosts file or the host name put on this machine, read once,
    on the first name that is not a literal address, without any lookup."""
    if _local_names:
        return _local_names[0]
    names = set([_socket.gethostname().lower().rstrip("."), "localhost"])
    try:
        with open(_os.environ.get("VAF_HOSTILE_HOSTS_FILE") or "/etc/hosts",
                  encoding="utf-8", errors="replace") as hosts:
            text = hosts.read(_HOSTS_READ_LIMIT + 1)
    except OSError:
        text = ""
    if len(text) > _HOSTS_READ_LIMIT:
        # The limit fell inside a record: "127.0.0.1 api" cut from api.internal
        # would put a name here that the file never defines.
        text = text[:_HOSTS_READ_LIMIT]
        text = text[:text.rfind("\n") + 1]
    for row in text.splitlines():
        fields = row.split("#", 1)[0].split()
        try:
            if fields and _local_ip(_ipaddress.ip_address(fields[0])):
                names.update(name.lower().rstrip(".") for name in fields[1:])
        except ValueError:
            continue
    _local_names.append(names)
    return names

def _local(address):
    """A TCP address on this machine, decided without a lookup: a numeric address
    (any spelling the C library accepts, "0", "127.1", a %scope and bytes included,
    and "" for the wildcard) that is loopback or the wildcard, or a name the hosts
    file or the host name puts here."""
    if not isinstance(address, tuple) or len(address) < 2:
        return False
    host = address[0]
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    host = str(host)
    if host == "":
        return True
    try:
        return _local_ip(_ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return _local_ip(_ipaddress.ip_address(_socket.inet_aton(host)))
    except (OSError, ValueError):
        pass
    name = host.lower().rstrip(".")
    return name.endswith(".localhost") or name in _names_here()
'''


_BLOCKER = '''
import sys


class _HideOptional:
    """Make a chosen set of imports fail the way a fresh runner fails them."""

    HIDDEN = {names}

    def find_module(self, name, path=None):
        return self if name.split(".")[0] in self.HIDDEN else None

    def load_module(self, name):
        raise ImportError(f"{{name}} is not installed in this environment")

    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in self.HIDDEN:
            raise ImportError(f"{{name}} is not installed in this environment")
        return None


sys.meta_path.insert(0, _HideOptional())


import os as _os
import posixpath as _posixpath

_posix_expanduser = _posixpath.expanduser


def _windows_expanduser(path):
    """'~' from USERPROFILE, never from HOME - ntpath.expanduser's rule on Windows."""
    p = _os.fspath(path)
    if not isinstance(p, str) or not p.startswith("~"):
        return _posix_expanduser(path)
    end = p.find("/", 1)
    end = len(p) if end == -1 else end
    if end != 1:                        # ~user: not this axis's question
        return _posix_expanduser(path)
    profile = _os.environ.get("USERPROFILE")
    return (profile + p[1:]) if profile else p


_posixpath.expanduser = _windows_expanduser


if _os.name != "nt":
    import genericpath as _genericpath
    import stat as _stat

    def _c_path_test(name, look, answer):
        """os.path's question `name`, asked through the os.stat or os.lstat of now: one a test
        puts in their place later is not asked, as ntpath's C functions do not ask it."""
        def test(path):
            try:
                found = look(path)
            except (OSError, ValueError):
                return False
            return answer(found.st_mode)
        test.__name__ = test.__qualname__ = name
        for module in (_genericpath, _posixpath):
            setattr(module, name, test)

    _c_path_test("exists", _os.stat, lambda mode: True)
    _c_path_test("lexists", _os.lstat, lambda mode: True)
    _c_path_test("isfile", _os.stat, _stat.S_ISREG)
    _c_path_test("isdir", _os.stat, _stat.S_ISDIR)
    _c_path_test("islink", _os.lstat, _stat.S_ISLNK)


import email.utils as _email_utils

_patched_getaddresses = _email_utils.getaddresses
_patched_parseaddr = _email_utils.parseaddr


def _old_getaddresses(fieldvalues):
    """The unpatched signature and parse: no strict keyword, the legacy result."""
    return _patched_getaddresses(fieldvalues, strict=False)


def _old_parseaddr(addr):
    return _patched_parseaddr(addr, strict=False)


if getattr(_email_utils, "supports_strict_parsing", False):
    _email_utils.getaddresses = _old_getaddresses
    _email_utils.parseaddr = _old_parseaddr
    del _email_utils.supports_strict_parsing


import importlib.machinery as _machinery


def _age_tarfile(tarfile):
    """tarfile as 3.10.11 ships it: no filter functions, and extractall and extract with
    that version's signature, a filter keyword a TypeError, every member unpacked as it is."""
    if not hasattr(tarfile, "data_filter"):
        return
    filtered_extractall = tarfile.TarFile.extractall
    filtered_extract = tarfile.TarFile.extract

    def extractall(self, path=".", members=None, *, numeric_owner=False):
        return filtered_extractall(self, path, members, numeric_owner=numeric_owner,
                                   filter="fully_trusted")

    def extract(self, member, path="", set_attrs=True, *, numeric_owner=False):
        return filtered_extract(self, member, path, set_attrs, numeric_owner=numeric_owner,
                                filter="fully_trusted")

    # The TypeError names the method as 3.10.11's does: "TarFile.extractall() got an
    # unexpected keyword argument 'filter'".
    extractall.__qualname__ = "TarFile.extractall"
    extract.__qualname__ = "TarFile.extract"
    tarfile.TarFile.extractall = extractall
    tarfile.TarFile.extract = extract
    for name in ("data_filter", "tar_filter", "fully_trusted_filter"):
        delattr(tarfile, name)


def _age_ast(ast):
    """ast.unparse as 3.10 writes it: a tuple in parentheses wherever it stands, except as a
    subscript without a starred element, and a blank after `lambda` without arguments."""
    unparser = getattr(ast, "_Unparser", None)
    if unparser is None:
        return
    newer_subscript = unparser.visit_Subscript

    def visit_Tuple(self, node):
        with self.delimit("(", ")"):
            self.items_view(self.traverse, node.elts)

    def visit_Subscript(self, node):
        inside = node.slice
        if not (isinstance(inside, ast.Tuple)
                and any(isinstance(elt, ast.Starred) for elt in inside.elts)):
            return newer_subscript(self, node)
        self.set_precedence(ast._Precedence.ATOM, node.value)
        self.traverse(node.value)
        with self.delimit("[", "]"):
            self.traverse(inside)

    def visit_Lambda(self, node):
        with self.require_parens(ast._Precedence.TEST, node):
            self.write("lambda ")
            self.traverse(node.args)
            self.write(": ")
            self.set_precedence(ast._Precedence.TEST, node.body)
            self.traverse(node.body)

    unparser.visit_Lambda = visit_Lambda
    unparser.visit_Tuple = visit_Tuple
    unparser.visit_Subscript = visit_Subscript


def _age_pathlib(pathlib):
    """Path.resolve as 3.10 binds it: to the realpath that was there at import."""
    realpath = _os.path.realpath

    def resolve(self, strict=False):
        return type(self)(realpath(self, strict=strict))

    pathlib.Path.resolve = resolve


def _cap_command_line(subprocess):
    """CreateProcess takes 32767 characters with the NUL that ends them, and Popen reports a
    longer line as WinError 206, a FileNotFoundError."""
    start = subprocess.Popen._execute_child

    def _execute_child(self, args, *rest, **named):
        if not isinstance(args, (str, bytes)):
            args = [args] if isinstance(args, _os.PathLike) else list(args)
        line = _os.fsdecode(args if isinstance(args, (str, bytes))
                            else subprocess.list2cmdline(args))
        if len(line.encode("utf-16-le", "surrogatepass")) // 2 > 32766:
            raise FileNotFoundError(2, "The filename or extension is too long")
        return start(self, args, *rest, **named)

    subprocess.Popen._execute_child = _execute_child


import time as _time

_wait = _time.sleep         # a test may replace time.sleep


def _delay_the_worker(textual_app):
    """The thread that called App.call_from_thread resumes late: what it showed stands on the
    screen, and what it shows next does not yet."""
    show = textual_app.App.call_from_thread

    def call_from_thread(self, callback, *args, **kwargs):
        try:
            return show(self, callback, *args, **kwargs)
        finally:
            _wait(0.1)

    textual_app.App.call_from_thread = call_from_thread


_AGED = dict(tarfile=_age_tarfile, ast=_age_ast, pathlib=_age_pathlib)
_AGED["textual.app"] = _delay_the_worker
if _os.name != "nt":
    _AGED["subprocess"] = _cap_command_line


class _OldStdlib:
    """Ages a module when it is first imported, not here: a Python that never unpacks pays
    nothing for it (tarfile pulls in shutil, bz2 and lzma), and a test's child that set
    os.name to "nt" before running this snippet never reaches shutil's `import nt`."""

    def find_spec(self, name, path=None, target=None):
        age = _AGED.get(name)
        if age is None:
            return None
        spec = _machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        load = spec.loader.exec_module

        def exec_module(module):
            load(module)
            age(module)
        spec.loader.exec_module = exec_module
        return spec


for _name, _age in _AGED.items():
    if _name in sys.modules:
        _age(sys.modules[_name])
sys.meta_path.insert(0, _OldStdlib())


import platform as _platform

if sys.platform.startswith("linux"):
    _platform.system = lambda: "Darwin"
    _platform.machine = lambda: "arm64"


# Set by the venv launcher for its own child only, and removed once read, as a Windows
# interpreter reads and clears __PYVENV_LAUNCHER__: it reports the launcher, so a Python child
# spawned from here goes through it again, while an interpreter of another venv, or one
# started without the launcher, reports itself.
_launcher_path = _os.environ.pop("VAF_HOSTILE_VENV_LAUNCHER", None)
if _launcher_path:
    sys.executable = _launcher_path


if _os.name != "nt":
    _host_putenv = _os.putenv

    def _windows_putenv(name, value):
        """Refuse what Windows' putenv refuses: name=value longer than 32767 UTF-16 units.
        os.environ[...] = ... reaches this through os's module global, looked up per call."""
        text = _os.fsdecode(name) + "=" + _os.fsdecode(value)
        if len(text.encode("utf-16-le", "surrogatepass")) // 2 > 32767:
            raise ValueError("the environment variable is longer than 32767 characters")
        return _host_putenv(name, value)

    _os.putenv = _windows_putenv


if _os.name != "nt" and sys.platform != "darwin":
    import errno as _link_errno

    _host_symlink = _os.symlink

    def _mac_symlink(src, dst, *args, **kwargs):
        """Refuse the link text macOS refuses: more than 1023 bytes."""
        if len(_os.fsencode(src)) > 1023:
            raise OSError(_link_errno.ENAMETOOLONG, "File name too long", src, None, dst)
        return _host_symlink(src, dst, *args, **kwargs)

    _os.symlink = _mac_symlink


import pathlib as _pathlib

if _os.symlink.__name__ == "_mac_symlink" and hasattr(_pathlib, "_NormalAccessor"):
    # Python 3.10 keeps the os.symlink it finds when pathlib is imported, which can be earlier.
    _pathlib._NormalAccessor.symlink = staticmethod(_os.symlink)

_crlf_list = _os.environ.get("VAF_HOSTILE_CRLF_FILES")
if _crlf_list:
    with open(_crlf_list, encoding="utf-8") as _f:
        _CRLF_FILES = frozenset(line for line in _f.read().split("\\n") if line)
    _CRLF_NAMES = frozenset(_os.path.basename(path) for path in _CRLF_FILES)
    _lf_read_bytes = _pathlib.Path.read_bytes

    def _crlf_read_bytes(self):
        """A tracked text file as a Windows checkout (core.autocrlf) holds it."""
        data = _lf_read_bytes(self)
        # normcase on both sides: the list holds normcase'd paths, and on Windows
        # that lowercases, so a raw README.md would never match readme.md.
        if (_os.path.normcase(self.name) in _CRLF_NAMES
                and _os.path.normcase(_os.path.realpath(self)) in _CRLF_FILES):
            data = data.replace(b"\\n", b"\\r\\n")
        return data

    _pathlib.Path.read_bytes = _crlf_read_bytes


_refusal_log = _os.environ.get("VAF_HOSTILE_REFUSAL_LOG")
if _refusal_log and _os.name != "nt":
    import asyncio.selector_events as _selector_events
    import errno as _errno
    import socket as _socket

    _WINDOWS_REFUSAL_S = {refusal_s!r}
    _REFUSE_PORTS = frozenset(
        int(port) for port in _os.environ.get("VAF_HOSTILE_REFUSE_PORTS", "").split(",")
        if port.strip().isdigit())
    _INET = (_socket.AF_INET, _socket.AF_INET6)

    def _tcp(sock):
        # UDP has no handshake to refuse, and a Unix socket no Windows retry.
        return sock.family in _INET and sock.type == _socket.SOCK_STREAM

    import ipaddress as _ipaddress
{local_address}
    def _forced(address):
        return _local(address) and address[1] in _REFUSE_PORTS

    def _charge(address, timeout):
        """One line per refusal: who paid, where to, what a Windows runner waits."""
        cost = _WINDOWS_REFUSAL_S if timeout is None else min(_WINDOWS_REFUSAL_S, timeout)
        who = _os.environ.get("PYTEST_CURRENT_TEST")
        if not who:
            last = _os.environ.get("VAF_HOSTILE_LAST_TEST")
            who = ("after " + last) if last else "outside any test"
        line = who.replace("\\t", " ") + "\\t" + str(address[0]) + ":" + str(address[1]) \\
            + "\\t" + repr(float(cost)) + "\\n"
        try:
            # Open, append, close: threads and child processes share this file.
            with open(_refusal_log, "a", encoding="utf-8") as log:
                log.write(line)
        except OSError:
            pass

    def _plain_ip(ip):
        return getattr(ip, "ipv4_mapped", None) or ip

    def _in_kernel_tables(host, port):
        """Whether a TCP socket in the kernel's tables (a listener, a connection, a TIME_WAIT)
        holds `port` on the numeric address `host`, or on the wildcard, or on any address when
        `host` is the wildcard. A socket that is only bound is in none of them (measured),
        which is what tells it apart."""
        asked, port = _plain_ip(_ipaddress.ip_address(host.split("%")[0])), "%04X" % port
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                with open(table, encoding="ascii", errors="replace") as rows:
                    for row in rows:
                        fields = row.split()
                        if len(fields) < 4 or fields[1].rpartition(":")[2] != port:
                            continue
                        # An address stands there as 32-bit words in this machine's byte order.
                        words = fields[1].rpartition(":")[0]
                        held = _plain_ip(_ipaddress.ip_address(b"".join(
                            int(words[at:at + 8], 16).to_bytes(4, sys.byteorder)
                            for at in range(0, len(words), 8))))
                        if held == asked or held.is_unspecified or asked.is_unspecified:
                            return True
            except OSError:
                continue
        return False

    def _held_unlistened(family, address):
        """A port on this machine that a TCP socket holds bound without listen(): Linux
        refuses a connect to it at once, macOS lets it time out (ETIMEDOUT). Asked only after
        a refusal, so nothing listens there. A bind of our own, without SO_REUSEADDR so that a
        holder that set it still conflicts, answers EADDRINUSE for a holder in this process or
        another; it answers the same for a TIME_WAIT or a connection on that address and port,
        and those are in the kernel's tables where an only-bound socket is not, so one listed
        there stays a refusal. A host without the tables (macOS itself) has the real behaviour."""
        if not _os.path.exists("/proc/net/tcp"):
            return False
        host = address[0]
        if isinstance(host, (bytes, bytearray)):
            host = bytes(host).decode("ascii", "replace")
        host = str(host)
        try:
            _ipaddress.ip_address(host.split("%")[0])
        except ValueError:
            try:
                # The short forms _local accepts ("127.2" is 127.0.0.2), as the C library reads them.
                host = _socket.inet_ntoa(_socket.inet_aton(host))
            except OSError:
                host = "127.0.0.1" if family == _socket.AF_INET else "::1"
            if family != _socket.AF_INET and "." in host:
                host = "::ffff:" + host
        try:
            port = int(address[1])
            probe = _plain_socket(family, _socket.SOCK_STREAM)
        except (OSError, TypeError, ValueError):
            return False
        try:
            probe.bind((host, port) + tuple(address[2:]))
        except OSError as exc:
            return exc.errno == _errno.EADDRINUSE and not _in_kernel_tables(host, port)
        finally:
            probe.close()
        return False

    def _unanswered(address):
        return TimeoutError(
            _errno.ETIMEDOUT, "timed out in the hostile environment, as macOS lets a connect "
            "to a bound port that does not listen time out: " + str(address[0]) + ":"
            + str(address[1]))

    def _refused(address):
        return ConnectionRefusedError(
            _errno.ECONNREFUSED, "refused by the hostile environment, never dialed: "
            + str(address[0]) + ":" + str(address[1]))

    _plain_socket = _socket.socket
    _plain_connect = _socket.socket.connect
    _plain_connect_ex = _socket.socket.connect_ex

    def _counted_connect(self, address):
        # A non-blocking socket is asyncio's: its refusal is charged once, in
        # sock_connect below, never a second time here.
        counted = _tcp(self) and self.gettimeout() != 0.0 and _local(address)
        if _tcp(self) and _forced(address):
            if counted:
                _charge(address, self.gettimeout())
            raise _refused(address)
        try:
            return _plain_connect(self, address)
        except ConnectionRefusedError:
            if _tcp(self) and _local(address) and _held_unlistened(self.family, address):
                raise _unanswered(address) from None
            if counted:
                _charge(address, self.gettimeout())
            raise

    def _counted_connect_ex(self, address):
        counted = _tcp(self) and self.gettimeout() != 0.0 and _local(address)
        if _tcp(self) and _forced(address):
            if counted:
                _charge(address, self.gettimeout())
            return _errno.ECONNREFUSED
        code = _plain_connect_ex(self, address)
        if code == _errno.ECONNREFUSED and _tcp(self) and _local(address) \\
                and _held_unlistened(self.family, address):
            return _errno.ETIMEDOUT
        if code == _errno.ECONNREFUSED and counted:
            _charge(address, self.gettimeout())
        return code

    # What tests/conftest.py reads to step aside: the ports these wrappers refuse, carried
    # by the wrappers themselves, so an inherited variable without this file loaded never
    # passes for it.
    _counted_connect._vaf_hostile_refuses = _REFUSE_PORTS
    _counted_connect_ex._vaf_hostile_refuses = _REFUSE_PORTS
    _socket.socket.connect = _counted_connect
    _socket.socket.connect_ex = _counted_connect_ex

    _plain_sock_connect = _selector_events.BaseSelectorEventLoop.sock_connect

    async def _counted_sock_connect(self, sock, address):
        # asyncpg and every asyncio client dial through here with their own
        # timeout around it (asyncpg: 60 s), so a refusal costs the full wait. A
        # service port needs no check of its own: the loop's non-blocking
        # sock.connect above refuses it before a SYN leaves.
        counted = _tcp(sock) and _local(address)
        try:
            return await _plain_sock_connect(self, sock, address)
        except ConnectionRefusedError:
            # A service port was refused above without a dial; something may listen there.
            if counted and not _forced(address) and _held_unlistened(sock.family, address):
                raise _unanswered(address) from None
            if counted:
                _charge(address, None)
            raise

    _selector_events.BaseSelectorEventLoop.sock_connect = _counted_sock_connect
'''

# What a refused connect to a closed local port costs on a Windows runner: Windows
# retries the SYN for about two seconds before it reports the refusal, where Linux
# and macOS refuse at once. The figure is the Windows CI measurement of the hang
# that the account store's outage memory fixed (vaf/auth/permissions.py).
_WINDOWS_REFUSAL_S = 2.0

# Per test (setup, call and teardown together). Measured on the fixed code: the
# most expensive test of two disjoint tenths of the suite paid 36 s, the worst
# of the first 72 files in suite order 12 s; with the outage memory reverted nine
# tests paid over 200 s and one 7296 s.
_REFUSAL_BUDGET_S = 60.0

# Ports where VAF's own services listen on a developer machine. A connect to them
# is refused without dialing: the CI runner has none of them, so the count must
# not depend on whether this machine runs them, and the suite must never deliver
# a test's request to a live app. tests/conftest.py refuses the same list in every plain
# run; tests/test_service_port_guard.py ties it to the product's own port defaults.
_VAF_SERVICE_PORTS = (
    443,    # the integrated HTTPS proxy (local_network_https_port's default)
    3000,   # the web interface's development server (next dev)
    5002,   # text to speech (service_stack.py)
    5003,   # speech to text (service_stack.py)
    5005,   # the document converter, Gotenberg (service_stack.py)
    5432,   # the memory and auth database (memory_db_url's default)
    6379,   # Redis (service_stack.py)
    8001,   # the API server (web_server.py)
    8002,   # the tray's singleton port (vaf/core/instance.py), which find_service() dials
    8005,   # the voice server, the API's plain internal port under TLS
    8080,   # the local llama server
    8443,   # the HTTPS door, the proxy's port when 443 needs admin rights
    9222,   # the browser's DevTools port (service_stack.py)
)


def sitecustomize_source(names) -> str:
    """The sitecustomize this script installs, hiding the packages in `names`. The one
    place the template is filled, so main() and the tests cannot drift apart."""
    return _BLOCKER.format(names=repr(set(names)), refusal_s=_WINDOWS_REFUSAL_S,
                           local_address=textwrap.indent(_LOCAL_ADDRESS_SOURCE, "    "))


def _build_local_address():
    namespace = {"_os": os, "_socket": socket, "_ipaddress": ipaddress}
    exec(compile(_LOCAL_ADDRESS_SOURCE, "hostile_env._LOCAL_ADDRESS_SOURCE", "exec"), namespace)
    return namespace["_local"]


# The same predicate as the generated sitecustomize, for an importer in this process
# (tests/conftest.py): True for a TCP address on this machine, decided without a lookup.
local_address = _build_local_address()

# Loaded with `-p` in the argv of the one pytest this script starts, not through
# PYTEST_ADDOPTS, so a pytest a test spawns does not load it.
_LAST_TEST_PLUGIN = '''
import os


def pytest_runtest_logfinish(nodeid, location):
    """A thread that dials after its test ended is charged as "after <nodeid>"."""
    try:
        os.environ["VAF_HOSTILE_LAST_TEST"] = nodeid
    except ValueError:
        # Windows refuses a variable over 32767 characters (so does the long env value
        # axis). The start of the id still names the test, and a digest of the whole id
        # keeps two ids that share that start apart in the refusal budget.
        import hashlib
        digest = hashlib.sha256(nodeid.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        os.environ["VAF_HOSTILE_LAST_TEST"] = nodeid[:4096] + " [sha256:" + digest + "]"
'''

_PHASES = (" (setup)", " (call)", " (teardown)")


def _refusal_verdict(lines, budget=_REFUSAL_BUDGET_S):
    """Sum the refusal log per test and judge each test against the budget.

    Returns (report_lines, offender_lines). A test's setup, call and teardown add
    up; "after <nodeid>" (a thread that outlived its test) is its own key and is
    judged too. Lines that do not parse (a write cut short) are skipped."""
    seconds, counts, ports, by_port = {}, {}, {}, {}
    total_n, total_s = 0, 0.0
    for raw in lines:
        parts = raw.rstrip("\n").rsplit("\t", 2)
        if len(parts) != 3:
            continue
        who, address, cost_text = parts
        try:
            cost = float(cost_text)
        except ValueError:
            continue
        for phase in _PHASES:
            if who.endswith(phase):
                who = who[:-len(phase)]
                break
        port = address.rsplit(":", 1)[-1]
        seconds[who] = seconds.get(who, 0.0) + cost
        counts[who] = counts.get(who, 0) + 1
        ports.setdefault(who, set()).add(port)
        by_port[port] = by_port.get(port, 0) + 1
        total_n += 1
        total_s += cost
    ranked = sorted(seconds, key=lambda key: (-seconds[key], key))

    def _line(key):
        return (f"{key} would wait {seconds[key]:.1f} s on a Windows runner "
                f"({counts[key]} refused connect{'' if counts[key] == 1 else 's'} to "
                f"{', '.join(sorted(ports[key], key=_port_key))})")

    report = [f"  {total_n} refused local connects, {total_s:.1f} s on a Windows runner"]
    if total_n:
        report.append("  by port: " + ", ".join(
            f"{port}: {by_port[port]}" for port in sorted(by_port, key=lambda p: (-by_port[p], p))))
        report.append("  most expensive:")
        report.extend(f"    {_line(key)}" for key in ranked[:10])
    offenders = [_line(key) for key in ranked if seconds[key] > budget]
    return report, offenders


def _port_key(port):
    return (0, int(port), "") if port.isdigit() else (1, 0, port)


# The venv-launcher axis: what python.exe of a Windows virtual environment does, as a native
# program, because a shell or Python shim can show neither the given argv in the process
# table nor the exit status of a signal. @REAL_PYTHON@ and @LAUNCHER@ become C string
# literals: the interpreter it runs and its own path, which it hands its child.
_LAUNCHER_SOURCE = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

/* Overridable at compile time only so that a test can make the registration fail. */
#ifndef VAF_PDEATHSIG
#define VAF_PDEATHSIG SIGKILL
#endif

static const char REAL[] = @REAL_PYTHON@;
static const char SELF[] = @LAUNCHER@;
static const int FORWARDED[] = {SIGTERM, SIGINT, SIGHUP};
#define N_FORWARDED (sizeof(FORWARDED) / sizeof(FORWARDED[0]))
static volatile sig_atomic_t child = 0;

static void forward(int sig, siginfo_t *info, void *context)
{
    (void)context;
    /* A terminal's Ctrl-C or hangup (si_code SI_KERNEL) reaches the whole foreground
       group, the child included; only a signal sent to this process is passed on. */
    if (child > 0 && info->si_code <= 0)
        kill((pid_t)child, sig);
}

int main(int argc, char **argv)
{
    struct sigaction handler, saved[N_FORWARDED];
    sigset_t block, unblocked;
    pid_t parent = getpid(), pid;
    int status;
    size_t i;

    (void)argc;
    /* Blocked across the fork, so a signal that arrives before the child exists is
       forwarded once it does, never sent to pid 0 (the whole group). */
    sigemptyset(&block);
    for (i = 0; i < N_FORWARDED; i++)
        sigaddset(&block, FORWARDED[i]);
    sigprocmask(SIG_BLOCK, &block, &unblocked);
    memset(&handler, 0, sizeof(handler));
    handler.sa_sigaction = forward;
    handler.sa_flags = SA_SIGINFO | SA_RESTART;
    sigemptyset(&handler.sa_mask);
    for (i = 0; i < N_FORWARDED; i++)
        sigaction(FORWARDED[i], &handler, &saved[i]);

    pid = fork();
    if (pid < 0) {
        perror("venv launcher: fork");
        return 127;
    }
    if (pid == 0) {
        for (i = 0; i < N_FORWARDED; i++)
            sigaction(FORWARDED[i], &saved[i], NULL);
        sigprocmask(SIG_SETMASK, &unblocked, NULL);
        /* Windows' job object ends the interpreter with its launcher; this is that. A
           refused registration (a syscall filter) would leave the interpreter unbound. */
        if (prctl(PR_SET_PDEATHSIG, VAF_PDEATHSIG) != 0) {
            perror("venv launcher: prctl(PR_SET_PDEATHSIG)");
            _exit(127);
        }
        if (getppid() != parent)
            _exit(127);
        /* __PYVENV_LAUNCHER__'s part: the interpreter reports this launcher. */
        setenv("VAF_HOSTILE_VENV_LAUNCHER", SELF, 1);
        argv[0] = (char *)REAL;
        execv(REAL, argv);
        perror("venv launcher: exec");
        _exit(127);
    }
    child = pid;
    sigprocmask(SIG_SETMASK, &unblocked, NULL);
    /* The standard handles stay open here until the child is gone: the point of it. */
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) {
            perror("venv launcher: wait");
            return 127;
        }
    }
    if (WIFEXITED(status))
        return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) {
        struct rlimit no_core = {0, 0};
        int sig = WTERMSIG(status);
        sigset_t only;
        setrlimit(RLIMIT_CORE, &no_core);
        signal(sig, SIG_DFL);
        sigemptyset(&only);
        sigaddset(&only, sig);
        sigprocmask(SIG_UNBLOCK, &only, NULL);
        raise(sig);
        return 128 + sig;
    }
    return 1;
}
'''


def _c_string(text) -> str:
    """`text` as a C string literal: its file-system bytes, every byte that is not plainly
    safe written as a three-digit octal escape (which never takes a following digit)."""
    safe = set(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-+")
    return '"' + "".join(chr(b) if b in safe else "\\%03o" % b
                         for b in os.fsencode(os.fspath(text))) + '"'


def _launcher_source(real, launcher) -> str:
    """The launcher's C source for interpreter `real`, to be built at path `launcher`."""
    return (_LAUNCHER_SOURCE.replace("@REAL_PYTHON@", _c_string(real))
            .replace("@LAUNCHER@", _c_string(launcher)))


def _venv_launcher(directory, real):
    """Build the venv launcher for interpreter `real` in `directory`: (path, None), or
    (None, the announcement's reason) where it cannot be built or cannot run. Named
    `python`, because code that recognises an interpreter matches the basename
    (vaf.core.instance)."""
    if sys.platform == "win32":
        return None, "real host, the venv's python.exe is the launcher"
    if not sys.platform.startswith("linux"):
        return None, "not available here (Linux only: it needs PR_SET_PDEATHSIG)"
    compiler = shutil.which("cc")
    if not compiler:
        return None, "not available here (no C compiler)"
    folder = Path(directory) / "venv-launcher"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "launcher.c"
    launcher = folder / "python"
    source.write_text(_launcher_source(real, launcher), encoding="utf-8")
    try:
        subprocess.run([compiler, "-O2", "-o", str(launcher), str(source)],
                       check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None, "not available here (the C compiler failed)"
    # Tried once before the run is announced: a temp dir on a noexec mount builds the
    # launcher and then refuses to start it, and pytest's own exit code says nothing
    # about whether the launcher or a test failed.
    try:
        subprocess.run([str(launcher), "-c", "pass"], check=True, capture_output=True,
                       timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None, "not available here (the launcher cannot run)"
    return launcher, None


# The caseless-temp axis, run as ``bash -c _CASELESS_SCRIPT bash <mount> <uid> <gid> <size>
# <argv...>``
# inside ``unshare -rm`` (root of a user namespace with its own mounts): a tmpfs that folds
# case (Linux 6.13 or later), a folder in it marked case-insensitive, a check that it really
# answers to another spelling, then the command in a nested user namespace that maps this
# account's ids back, so files keep their owner, and the folder's use once it ended. The
# command runs in the background so the use can be reported after it, with job control on
# (`set -m`): it leads a process group of its own and keeps SIGINT (a background job of a
# shell without job control starts with SIGINT ignored). An INT to the script reaches that
# group as INT, so pytest tears down after a KeyboardInterrupt and the children it started
# go too; a TERM or HUP reaches it as TERM. The script runs under bash, which keeps job
# control without a terminal; dash (Ubuntu's sh) turns `set -m` off there, so the command
# would start with SIGINT ignored. Without bash the axis is not available. Should the group
# still be missing, the command alone gets TERM. A wait the signal interrupted is waited
# again, so the command's own exit code comes out. Every value is an argument, never part
# of the script's text.
_CASELESS_SCRIPT = r"""
dir=$1; uid=$2; gid=$3; size=$4; shift 4
mount -t tmpfs -o "casefold=utf8-12.1.0,size=$size" tmpfs "$dir" || exit 97
mkdir "$dir/t" && chattr +F "$dir/t" || exit 97
mkdir "$dir/t/CASECHECK" || exit 97
if [ ! "$dir/t/casecheck" -ef "$dir/t/CASECHECK" ]; then
    echo "caseless temp: $dir/t does not fold case; the run is stopped" >&2
    exit 98
fi
rmdir "$dir/t/CASECHECK" || exit 97
set -m
unshare --map-user="$uid" --map-group="$gid" "$@" <&0 &
pid=$!
trap 'interrupted=1; kill -INT -- -"$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null' INT
trap 'interrupted=1; kill -TERM -- -"$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null' TERM HUP
code=
while :; do
    interrupted=0
    wait "$pid"
    status=$?
    if [ "$interrupted" = 1 ] && [ "$status" -gt 128 ]; then
        code=$status
        continue
    fi
    # 127 after an interrupted wait: the shell had collected the command meanwhile, and
    # the status the interrupted wait saw is its own.
    if [ "$status" != 127 ] || [ -z "$code" ]; then
        code=$status
    fi
    break
done
echo "caseless temp: $(df -k --output=used "$dir" | tail -n 1) KiB of $size in use after the run" >&2
exit $code
"""
# The tmpfs's bound: without one the kernel gives half the RAM, on a machine that has frozen
# under load. pytest keeps every test's tmp_path until the next run, so the run prints its
# use at the end; raise this when a run reports "No space left on device".
_CASELESS_SIZE = "8g"
# The script's exit code when the folder it mounted does not fold case.
_CASELESS_NOT_FOLDED = 98


class ArgfileCycle(ValueError):
    """An ``@file`` argument that names itself, directly or through other files."""


class ArgfileUndecodable(ValueError):
    """An ``@file`` argument whose file is not valid in the file-system encoding under its
    error handler: argparse of Python 3.12 and later raises the same `UnicodeDecodeError`
    there (it catches only `OSError`); on 3.10 and 3.11 pytest may read it or not, by its
    locale (`_read_argfile`). A `ValueError`, so the ``except OSError`` that passes an
    unopenable file through does not catch it."""

    def __init__(self, arg):
        super().__init__(arg)
        self.encoding = sys.getfilesystemencoding()
        self.errors = sys.getfilesystemencodeerrors()


def _read_argfile(path) -> list:
    """An argfile's lines, decoded as argparse of Python 3.12 and later decodes them: the
    file-system encoding with its error handler, so on POSIX (surrogateescape) undecodable
    bytes survive as surrogates, and on Windows (surrogatepass) they raise.

    Deliberate: the same reading on every Python. argparse 3.10 and 3.11 open the file with
    the locale encoding and strict errors, so there the two can differ in both directions:
    on a UTF-8 locale the script reads a file that pytest alone would refuse (an undecodable
    byte), and on Windows' cp1252 it refuses a file that pytest alone would read (cp1252
    maps 0xFC and 0xFF to letters). Nothing is lost by it: a file read here reaches pytest
    only as this expansion, so pytest never reads it itself and runs with exactly the lines
    the --basetemp check saw; an undecodable file is refused with a message. A file that
    cannot be opened is passed on unchanged and pytest reports it. Named race, accepted for
    a local dev script: a file that becomes readable between the two opens is read by pytest
    unchecked."""
    with open(path, encoding=sys.getfilesystemencoding(),
              errors=sys.getfilesystemencodeerrors()) as fh:
        return fh.read().splitlines()


def _expanded_args(args, cwd=None, _chain=()) -> list:
    """`args` as pytest reads them: an ``@file`` argument stands for the file's lines, one
    argument per line (argparse's ``fromfile_prefix_chars``, which pytest sets), read
    relative to `cwd` (the checkout, where pytest runs), nested files included to any
    depth. Each occurrence of an ``@file`` is read once (a file named twice is read twice,
    as argparse reads it), and main() hands pytest this expansion, never a read ``@file``
    again: a pipe or ``/dev/stdin`` cannot be read twice. A file that names itself
    raises `ArgfileCycle` (argparse would recurse until it fails); one that is not valid in
    the file-system encoding under its error handler raises `ArgfileUndecodable`, where
    argparse of Python 3.12 and later raises too (`_read_argfile`: the same reading on every
    Python); one that cannot be opened stays as it is, and pytest reports it."""
    out = []
    for arg in args:
        if not arg.startswith("@"):
            out.append(arg)
            continue
        path = Path(cwd or ROOT) / arg[1:]
        key = os.path.realpath(path)
        if key in _chain:
            raise ArgfileCycle(arg)
        try:
            lines = _read_argfile(path)
        except UnicodeDecodeError as e:
            raise ArgfileUndecodable(arg) from e
        except OSError:
            out.append(arg)
            continue
        out.extend(_expanded_args(lines, cwd, _chain + (key,)))
    return out


def _caseless_command(mount) -> list:
    """The argv prefix that runs a command with ``<mount>/t`` a case-insensitive folder; the
    script runs under bash, never ``sh`` (see `_CASELESS_SCRIPT`: job control)."""
    bash = shutil.which("bash") or "bash"
    return ["unshare", "-rm", bash, "-c", _CASELESS_SCRIPT, "bash", str(mount),
            str(os.getuid()), str(os.getgid()), _CASELESS_SIZE]


def _caseless_temp(directory):
    """The caseless-temp axis in `directory`: (argv prefix, the case-insensitive folder,
    None), or (None, None, the announcement's reason) where the host cannot make one. Tried
    once with ``true`` before the run, the self-check included: a folder that was mounted
    but does not fold case raises SystemExit, since a run that silently tested a
    case-sensitive folder would claim what it did not test."""
    if not sys.platform.startswith("linux"):
        return None, None, "real host, not simulated"
    if not shutil.which("unshare") or not shutil.which("chattr"):
        return None, None, "not available here (no unshare or chattr)"
    if not shutil.which("bash"):
        return None, None, ("not available here (no bash: the axis needs job control without "
                            "a terminal, which dash turns off)")
    mount = Path(directory) / "caseless"
    mount.mkdir(exist_ok=True)
    try:
        probe = subprocess.run(_caseless_command(mount) + ["true"], capture_output=True,
                               timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None, None, "not available here (unshare failed)"
    if probe.returncode == _CASELESS_NOT_FOLDED:
        raise SystemExit(probe.stderr.decode("utf-8", errors="replace").strip()
                         or "caseless temp: the folder does not fold case")
    if probe.returncode != 0:
        return None, None, ("not available here (needs unprivileged user namespaces, "
                            "tmpfs casefold from Linux 6.13, and unshare --map-user)")
    return _caseless_command(mount), mount / "t", None


_NO_DOCKER = ("npipe:////./pipe/vaf-hostile-no-docker" if os.name == "nt"
              else "unix:///nonexistent/vaf-hostile/docker.sock")

# The large-allocs axis: glibc maps every block above 32 KiB afresh instead of raising the
# threshold on its own, so large temporary strings cost per byte about what they cost on
# the macOS runner.
_LARGE_ALLOCS_TUNABLE = "glibc.malloc.mmap_threshold=32768"


def _large_allocs_tunables(current):
    """GLIBC_TUNABLES with the large-allocs axis appended after `current` (glibc separates
    tunables with ':'), so a value the caller set is kept."""
    return f"{current}:{_LARGE_ALLOCS_TUNABLE}" if current else _LARGE_ALLOCS_TUNABLE


def _crlf_checkout_files() -> list:
    """The tracked files a Windows checkout with core.autocrlf holds with CRLF: text git
    stores with LF, with no eol attribute of its own, and LF in this working tree. Each as
    the normalised real path the sitecustomize compares with. Empty without git."""
    try:
        out = subprocess.run(["git", "ls-files", "--eol", "-z"], cwd=str(ROOT),
                             capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    files = []
    for record in out.decode("utf-8", errors="replace").split("\0"):
        meta, _, rel = record.partition("\t")
        fields = meta.split()
        if len(fields) < 3 or fields[0] != "i/lf" or fields[1] != "w/lf":
            continue
        attrs = meta[meta.index("attr/"):] if "attr/" in meta else ""
        if "eol=" in attrs or "-text" in attrs:
            continue
        files.append(os.path.normcase(os.path.realpath(ROOT / rel)))
    return files


def main() -> int:
    args = sys.argv[1:] or ["tests/", "--ignore=tests/test_gpu_inference.py", "-q", "-rs"]
    try:
        args = _expanded_args(args)
    except ArgfileCycle as cycle:
        print(f"hostile_env: the argfile {cycle} names itself; pytest would never finish "
              "reading it")
        return 2
    except ArgfileUndecodable as odd:
        print(f"hostile_env: the argfile {odd} is not valid {odd.encoding}\n"
              f"  (error handler '{odd.errors}'), so the check cannot read it;\n"
              f"  save it as {odd.encoding}")
        return 2

    with tempfile.TemporaryDirectory(prefix="vaf-hostile-") as tmp:
        real_home = Path(tmp) / "home-real"
        (real_home / ".vaf").mkdir(parents=True)
        home = Path(tmp) / "home"
        try:
            home.symlink_to(real_home, target_is_directory=True)
            linked = True
        except OSError:
            home, linked = real_home, False
        site = Path(tmp) / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(sitecustomize_source(OPTIONAL_PACKAGES),
                                               encoding="utf-8")
        (site / "vaf_hostile_refusals.py").write_text(_LAST_TEST_PLUGIN, encoding="utf-8")
        refusal_log = Path(tmp) / "refusals.log"
        crlf_files = _crlf_checkout_files()
        crlf_list = Path(tmp) / "crlf-checkout.txt"
        crlf_list.write_text("\n".join(crlf_files), encoding="utf-8")

        env = dict(
            os.environ,
            HOME=str(home),
            USERPROFILE=str(home),
            # Tells the two tests that MEASURE this platform's home semantics that the
            # windows-home axis has replaced them on purpose.
            VAF_SIMULATED_WINDOWS_HOME="1",
            # playwright is hidden below, so the browser tests skip here whatever the caller asked.
            VAF_REQUIRE_CHROMIUM="0",
            # Tells the tests of a package that needs Python 3.11 that it is hidden on purpose,
            # so a missing one stays an error in every other run on 3.11 and later.
            VAF_SIMULATED_PY310_PACKAGES="1",
            PYTHONIOENCODING="cp1252",
            PYTHONPATH=os.pathsep.join([str(site), str(ROOT)]),
            DOCKER_HOST=_NO_DOCKER,
            GITHUB_ACTIONS="true",
            VAF_HOSTILE_CRLF_FILES=str(crlf_list),
            VAF_HOSTILE_REFUSAL_LOG=str(refusal_log),
            VAF_HOSTILE_REFUSE_PORTS=",".join(str(port) for port in _VAF_SERVICE_PORTS),
        )
        large_allocs = sys.platform.startswith("linux")
        if large_allocs:
            env["GLIBC_TUNABLES"] = _large_allocs_tunables(os.environ.get("GLIBC_TUNABLES"))
        launcher, launcher_off = _venv_launcher(tmp, sys.executable)
        python = sys.executable
        if launcher is not None:
            python = str(launcher)
            # For a Linux-only test that inspects its own child process (comm, pid): there
            # the launcher is an artefact, since such a test never runs on Windows.
            env["VAF_HOSTILE_REAL_PYTHON"] = sys.executable
        caseless, caseless_tmp, caseless_off = _caseless_temp(tmp)
        pytest_options = []
        if caseless is not None and any(arg == "--basetemp" or arg.startswith("--basetemp=")
                                        for arg in args):
            # A basetemp of the caller's would lie outside the folder that ignores case, and
            # the run would claim what it did not test.
            print("hostile_env: --basetemp is set by the caseless temp axis; leave it out")
            return 2
        if caseless is not None:
            env["TMPDIR"] = str(caseless_tmp)
            pytest_options = [f"--basetemp={caseless_tmp / 'pt'}"]

        print("Running the suite with:")
        print(f"  narrow output   PYTHONIOENCODING=cp1252")
        print(f"  no extras       {', '.join(OPTIONAL_PACKAGES)}")
        print(f"  scratch home    {home}")
        print(f"  windows home    '~' reads USERPROFILE, not HOME")
        print(f"  linked home     " + (f"{home} -> {real_home}" if linked
                                     else "not available here (no symlinks)"))
        print(f"  no docker       DOCKER_HOST={_NO_DOCKER}")
        print(f"  forced colour   GITHUB_ACTIONS=true")
        print(f"  old mail parser email.utils without strict parsing (3.10.11, 3.11.9)")
        print(f"  old tarfile     tarfile without the data filter (3.10.11, Debian 12's 3.11.2)")
        print(f"  old unparse     " + ("ast.unparse writes tuples as Python 3.10 does"
                                     if hasattr(ast, "_Unparser")
                                     else "not available here (Python 3.14's unparser)"))
        print(f"  old resolve     Path.resolve keeps the realpath found at import (3.10)")
        print(f"  foreign os      " + ("platform.system() reports Darwin (arm64)"
                                     if sys.platform.startswith("linux")
                                     else "real host, not faked"))
        print(f"  crlf checkout   " + (f"{len(crlf_files)} tracked text files read back with CRLF "
                                     "through Path.read_bytes" if crlf_files
                                     else "not available here (no git checkout)"))
        print(f"  slow refusal    " + (
            f"a refused local connect is charged {_WINDOWS_REFUSAL_S:g} s (or the caller's "
            f"shorter timeout), at most {_REFUSAL_BUDGET_S:g} s per test; ports "
            f"{', '.join(str(port) for port in _VAF_SERVICE_PORTS)} refused without a dial"
            if os.name != "nt" else "real host, Windows pays the real wait"))
        print(f"  unlistened port " + (
            "a connect to a bound port that does not listen times out, as on macOS"
            if sys.platform.startswith("linux") else "real host, not simulated"))
        print(f"  large allocs    " + (
            "glibc mmap threshold pinned at 32 KiB (glibc only): large temporary strings cost "
            "what they cost on the macOS runner" if large_allocs else "real host, not simulated"))
        print(f"  venv launcher   " + (
            f"Python runs as two processes through {launcher}, which holds the standard "
            "handles, as a Windows venv's python.exe" if launcher is not None else launcher_off))
        print(f"  long env value  " + (
            "a variable whose name=value exceeds 32767 UTF-16 units is refused, as on Windows"
            if os.name != "nt" else "real host, Windows has the real limit"))
        print(f"  long command    " + (
            "a program started with more than 32766 UTF-16 units of command line is refused, as "
            "on Windows" if os.name != "nt" else "real host, Windows has the real limit"))
        print(f"  long link text  " + (
            "a symlink with more than 1023 bytes of text is refused, as on macOS"
            if os.name != "nt" and sys.platform != "darwin" else "real host, not simulated"))
        print(f"  c path tests    " + (
            "os.path.exists, isfile, isdir, islink and lexists do not ask a replaced os.stat or "
            "os.lstat, as on Windows" if os.name != "nt" else "real host, Windows has them in C"))
        print("  late worker     a thread that updated the terminal app goes on 0.1 s later")
        print(f"  caseless temp   " + (
            f"TMPDIR and pytest's basetemp in {caseless_tmp}, a folder that ignores case "
            f"(tmpfs casefold of {_CASELESS_SIZE} in a user namespace), as on macOS's APFS"
            if caseless is not None else caseless_off))
        print()
        command = [python, "-m", "pytest", *pytest_options, "-p", "vaf_hostile_refusals",
                   *args]
        code = subprocess.run((caseless or []) + command, cwd=str(ROOT), env=env).returncode
        if caseless is not None and code == _CASELESS_NOT_FOLDED:
            print("FAILED caseless temp: the folder did not fold case, no test ran")
        try:
            with open(refusal_log, encoding="utf-8", errors="replace") as log:
                lines = log.readlines()
        except FileNotFoundError:
            lines = []
        report, offenders = _refusal_verdict(lines)
        print()
        print(f"Slow refusal (Windows waits about {_WINDOWS_REFUSAL_S:g} s per refused local connect):")
        for line in report:
            print(line)
        for line in offenders:
            print(f"FAILED slow refusal: {line}")
        if offenders:
            print(f"{len(offenders)} test(s) over the budget of {_REFUSAL_BUDGET_S:g} s: a hot path "
                  "connects to a closed local port again and again (keep an outage memory, as "
                  "vaf/auth/permissions.py does for the account store)")
            print("A refusal through asyncio is charged the full "
                  f"{_WINDOWS_REFUSAL_S:g} s: a shorter deadline around it (asyncio.wait_for, "
                  "asyncio.timeout) is not visible to this count, so a test that sets one may "
                  "be charged more than a Windows runner would wait.")
        return code if code or not offenders else 1


if __name__ == "__main__":
    raise SystemExit(main())
