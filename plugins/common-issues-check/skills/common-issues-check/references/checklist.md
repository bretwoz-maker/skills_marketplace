# Common-issues checklist

Ten kinds of defect that came up again and again in whole-repo reviews of
about 25 small Python services: device monitors, cloud pollers and importers
that write to PostgreSQL and run under systemd. Each theme gives the
questions to ask, what a good answer looks like and the usual fix. Check the
themes that apply to the code in scope. When a theme doesn't apply (no
database, no setup script), skip it and say so in one line.

Severity guide: **blocker** = loses acknowledged data or leaks a secret;
**major** = wrong data stored, the service stops collecting, or a safety
rule can be broken; **minor** = degraded behaviour that heals itself, a bad
message or a missing test for stored values; **nit** = wording and style.

---

## 1. Data store outages lose data or stop collection

The most common theme. A database restart or a bad row must not lose
readings or stop the collector.

- Does a failed insert drop the row, or hold it and retry?
- Is the hold bounded (count or age)? On overflow, is the drop logged, and
  are the oldest rows dropped first?
- Are held rows retried **on a timer**, not only when the next event
  arrives (a quiet device would hold them forever)?
- Is a **permanent** error (bad data: constraint violation, value out of
  range) told apart from a **transient** one (connection lost)? One bad row
  must be dropped and logged on its own, never block every later row, and
  never be retried forever.
- Are rows removed from the hold **by identity** after a commit, so a batch
  that partly committed isn't replayed, and a row added during the write
  isn't removed?
- Does the service start, and keep collecting, while the database is down
  at boot? `Requires=postgresql.service` stops the collector whenever
  PostgreSQL restarts; prefer `Wants=` + `After=` when the code holds rows.
- Is the final flush at shutdown bounded (`asyncio.wait_for`), and does it
  run before any state file is written? Does a failing cleanup step (e.g.
  `scanner.stop()`) skip the flush?
- Is acknowledged data (an HTTP 200 sent to a device, a journal line) still
  stored after a crash? A journal needs fsync of the file and its directory,
  handling of a torn last line, and no appends to a file already unlinked.
- `INSERT … ON CONFLICT DO NOTHING` silently drops rows: is that wanted?

**Usual fix:** a small "held rows" writer: bounded deque, timer-driven
`flush()` under a lock, permanent errors retried row by row and dropped
with a log line, bounded final flush.

## 2. Device and cloud answers trusted too much

Every reply is untrusted input: from a device on the LAN, a cloud API or a
file the user imports.

- Does one malformed frame, JSON document or line end the stream, the poll
  or the process? Parse each message inside its own `try`, skip and count
  it, keep the connection.
- Is the **shape** checked before use (`isinstance` on dicts, lists, the
  types of required fields), not just that the JSON parsed?
- Are error replies (NAK, `{"error": …}`, HTTP 4xx/5xx with a body, an
  SNMP error status) treated as errors, not stored as data?
- Are NaN and ±Infinity rejected (`math.isfinite`)? Does a missing
  timestamp become 1970 or "now" silently?
- Is an unknown enum value (mode, status code, state) stored as a known
  one (e.g. unknown → "standby")? Store NULL or the raw value, and warn once.
- Is an incomplete answer (a paged list that stopped early, a short read,
  a partial frame) counted as a good poll?
- Size limits: is a response body read to EOF with a cap? (aiohttp's
  `resp.content.read(n)` can return fewer than n bytes: loop with
  `iter_chunked` until EOF or the cap.)
- Do the parsing tests use real captured bytes, not values computed by the
  same code under test (a CRC checked only against itself proves nothing)?

## 3. Secrets leak through side channels

The secret is rarely logged on purpose; it leaks through text the code
didn't write.

- Is remote error text (response bodies, exception messages from HTTP or
  auth libraries) logged or written to a file? It can echo the request,
  including the password or token. Log our own message plus a status code
  or a known error code from a fixed list.
- Is any URL, form, header or env dict that contains a secret logged,
  printed in `--help`, put in an exception, or placed on a command line
  (visible in `ps`)?
- Library loggers: does `-v`/`--debug` raise the **root** logger to DEBUG
  and so turn on a library's wire traces? Raise only our own logger, and pin
  noisy libraries to WARNING. Check the library's real logger name (aiomqtt
  logs to `mqtt`; pass the client its own logger if it accepts one).
- Token requests: `allow_redirects=False` on any POST that carries a client
  secret or password.
- Files: are env files, captures and key files created with mode 600 from
  the start (`os.open(…, 0o600)` or `install -m 600`), not `chmod`ed after?
  Run as root via sudo, are files left in the user's checkout owned by root?
- Is a secret copied into a second file (e.g. a setup script that copies a
  whole env file to fill in one value)? Is an old plaintext file left behind
  after a migration?
- Is personal data (account e-mail, address, names) stored in raw payloads
  or echoed in an error about an unexpected input line?

## 4. Setup scripts and env files

- Does setup enable or start the service while the env file still holds
  placeholders? Enable it only after a check that every required value is
  set and not a placeholder (empty counts as missing).
- Are values written to env files quoted so that both `bash` (`source`) and
  systemd (`EnvironmentFile=`) read them the same way? A `$` in a password
  or database URL is expanded by bash; spaces, `#` and quotes differ between
  the two parsers.
- Is an env file rewritten atomically (temp file in the same directory,
  mode 600, fsync, `os.replace`), keeping the working credentials if the
  rewrite or a re-pairing step fails part-way?
- Is user input passed to a shell or `sed` without quoting (`--location
  "$1"` expanded twice)?
- Is setup idempotent: safe to re-run, never overwriting a configured file?
- Does setup check the interpreter version and the commands it needs, and
  fail with one clear line?

## 5. Freshness checks that aren't real

- Can a cached, stale or disconnected snapshot be written as a fresh row
  and so keep a "no data for N minutes" watchdog green?
- Is the same reading stored twice (after a reconnect, a restart, a
  periodic re-sample with no newer data, a backfill that overlaps rows
  stored under an older id)? What is the de-duplication key, and does it
  survive a restart (a sequence number that resets is not enough alone)?
- Do freshness checks use a monotonic clock? A device without a real-time
  clock has the wrong time until NTP syncs.

## 6. Connections, timing and rate limits

- Does every network call have a deadline: connect, TLS handshake, each
  read, the whole request? (`aiohttp.ClientTimeout`, `requests(…,
  timeout=)`, `asyncio.wait_for` around `open_connection`, SNMP per-try
  timeouts.)
- Does reconnect backoff reset after a healthy spell? Is there a minimum
  connection lifetime, so a short-lived URL or token can't cause a tight
  loop?
- Is a stalled stream noticed: idle websocket, BLE scan that stopped after
  a `bluetoothd` restart, a subscription that silently ended? Use a
  last-heard watchdog that restarts the stream.
- Are the provider's rate limits respected (requests per day, token
  refreshes per day, subscription counts)? Is `Retry-After` honoured? Are
  invalid credentials retried forever at full rate?
- Do sleeps and retries respect an overall deadline (a capture window, the
  shutdown budget)? Are cancelled tasks awaited?
- Date and time: are day boundaries computed in the right time zone across
  DST changes? Do tests that set `TZ` restore it?

## 7. Errors reported badly

- Do bad arguments or a bad config value give the usage line (exit 2), not
  a traceback?
- Does a one-shot or `--once` run exit non-zero when the reading failed?
- Do exit codes match systemd's `Restart=`? A config error that exits 2
  should not be restarted forever: add `RestartPreventExitStatus=2`.
- Are unexpected exceptions logged with a traceback (`log.exception`), and
  expected ones with one line (no traceback)?
- Are different failures reported as what they are (a database error
  reported as "read failed" sends the reader to the wrong place)?
- Is an outage logged once, with a recovery line, rather than on every
  poll?
- Is a "never raises" helper (e.g. a notifier) really guarded against every
  exception its library can raise?

## 8. Safety and read-only rules enforced only by convention

When a project has a rule like "read-only", "GET only", "only command X",
"never write setting Y":

- Is the rule enforced in code: a wrapper that exposes only the allowed
  calls, or a guard that raises on anything else?
- Is there a test that fails if a forbidden call is made (a fake device
  that raises on any write method), covering every object that can write,
  not only the top-level client?
- Are hardware outputs left safe on any exit: crash, `SIGKILL`, hang? (A
  PWM output keeps its last duty after the process dies; use
  `ExecStopPost=` and a systemd watchdog with `WatchdogSignal=SIGKILL`.)
- Do safety-critical local functions avoid depending on the network or a
  clock sync?

## 9. Missing tests on the code that builds stored rows

- Is there a test for every function that turns input into a stored row
  (the parser, the row builder, the unit conversion), using realistic
  input?
- Are the retry and outage paths tested with a fake database (insert fails,
  then succeeds)?
- Are tests named for what they test, not after a review or a ticket
  (`test_review_fixes.py` tells the next reader nothing)?
- Do tests avoid the network and real devices (fakes, stub servers on
  port 0, fake clocks instead of sleeps)?

## 10. Documentation that drifted from the code

- Do README, AGENTS.md, plans and docstrings match the code: commands,
  flags, defaults, file names, versions, dependencies, the schema?
- Are numbered things (schema sections, ports, ids) checked against the
  real source before being claimed?
- Does `--help` (often the module docstring) still describe the program?
- Are hard rules stated once, unambiguously, and not contradicted by an old
  TODO or historical note nearby?

<!-- Co-authored-by: Claude (Anthropic) <noreply@anthropic.com> -->
