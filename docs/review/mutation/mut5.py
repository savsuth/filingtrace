import subprocess, shutil, sys, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
R=Path(sys.argv[1]); S=Path(sys.argv[2]); B=R/"backend"
C="src/weekly_intel/collect/campaign.py"; BC="src/weekly_intel/collect/boot_clock.py"; SS="src/weekly_intel/collect/sec_state.py"
RS="src/weekly_intel/spike_a/real_sec.py"; RU="src/weekly_intel/spike_a/runner.py"; AU="src/weekly_intel/spike_a/authorization.py"
CL="src/weekly_intel/spike_a/cli.py"; ST="src/weekly_intel/settings.py"; TC="src/weekly_intel/cli.py"; JO="src/weekly_intel/spike_a/journal.py"
D="../backend/Dockerfile"; CS="../deploy/compose.sec.yaml"; CY="../deploy/compose.yaml"
M=[
# clock
("pause measured on the wall only",C,"wait = max(wait, hold.until - now.seconds, hold.wall_until - wall)","wait = max(wait, hold.wall_until - wall)"),
("pause measured on the boot clock only",C,"wait = max(wait, hold.until - now.seconds, hold.wall_until - wall)","wait = max(wait, hold.until - now.seconds)"),
("another boot's pause trusted",C,"elif hold.boot is None or self.boots.get(hold.boot, -1.0) < hold.until:","elif hold.boot is None:"),
("restart not recorded",C,'''                self._append(
                    "pause_restarted", {"clock": _clock_json(clock), "pause_seconds": MAX_PAUSE}
                )
''',""),
("restart wait not returned",C,"return max(wait, MAX_PAUSE * (1 + RATE_MARGIN))","return wait"),
("restart hides later holds",C,"return any(seq > hold.seq and boot != hold.boot for seq, boot in self.restarts)","return any(boot != hold.boot for seq, boot in self.restarts)"),
("rate margin dropped",BC,"RATE_MARGIN = 0.001","RATE_MARGIN = 0.0"),
("boot clock behind not refused",C,"        if clock.seconds < state.boots.get(clock.boot, 0.0) - TIMING_TOLERANCE:\n            raise LedgerRefusalError(","        if False:\n            raise LedgerRefusalError("),
("replay accepts a clock going back",C,"if clock is not None and clock.seconds < self.boots.get(clock.boot, 0.0) - (","if False and clock.seconds < self.boots.get(clock.boot, 0.0) - ("),
("malformed boot id accepted",C,"if not isinstance(boot, str) or not 0 < len(boot) <= 128:","if False:"),
("malformed seconds accepted",C,"if isinstance(seconds, bool) or not isinstance(seconds, int | float):","if False:"),
("negative seconds accepted",C,"if not math.isfinite(seconds) or seconds < 0:","if False:"),
("restart without clock accepted",C,'if clock is None or data["pause_seconds"] != MAX_PAUSE:',"if False:"),
("unknown outcome ignored",C,"            if p.holder != holder\n","            if False\n"),
("unreadable boot clock trusted",C,'''        except BootClockError as exc:
            raise LedgerRefusalError("clock_untrusted", str(exc)) from None''','''        except BootClockError:
            return BootTime("trusted", 0.0)'''),
("answer lost without a clock",C,'''            except LedgerRefusalError:
                clock = None  # still record''','''            except ZeroDivisionError:
                clock = None  # still record'''),
("boot id not validated",BC,"if not _BOOT_ID.fullmatch(value):","if False:"),
("any platform has a clock",BC,'raise BootClockError(f"no trusted boot clock on {sys.platform}")',"return time.CLOCK_MONOTONIC"),
("no boot clock preflight",RU,'''            ledger.boot()
        except BootClockError as exc:''','''            pass
        except BootClockError as exc:'''),
("spacing ignores the wall between boots",C,"spacing = state.last_attempt_at + MIN_INTERVAL - now","spacing = 0.0"),
("spacing ignores the boot clock",C,"spacing = max(spacing, last.seconds + MIN_INTERVAL - clock.seconds)","spacing = spacing"),
# state dir
("relative state dir accepted",SS,"    owner = os.getuid() if uid is None else uid\n    if not directory.is_absolute():","    owner = os.getuid() if uid is None else uid\n    if False:"),
("relative new state dir accepted",SS,"""    \"\"\"Before creating ``directory``: refused if it is relative or would be synced.\"\"\"\n    if not directory.is_absolute():""","""    \"\"\"Before creating ``directory``: refused if it is relative or would be synced.\"\"\"\n    if False:"""),
("owner unchecked",SS,"if info.st_uid != owner:","if False:"),
("shared state dir accepted",SS,"if info.st_mode & 0o022:","if False:"),
("read-only state dir accepted",SS,"if not os.access(resolved, os.R_OK | os.W_OK | os.X_OK):","if False:"),
("synced folder accepted",SS,"if (resolved == candidate or candidate in resolved.parents) and (","if False and ("),
("any exception accepted",SS,"exception != str(resolved)","exception is None"),
("links not resolved",SS,"resolved = directory.resolve(strict=True)","resolved = directory.absolute(); directory.resolve(strict=True)"),
("ledger file link accepted",SS,"if not stat.S_ISREG(found.st_mode):","if False:"),
("shared ledger file accepted",SS,"if found.st_uid != owner or found.st_mode & 0o022:","if False:"),
("Documents not counted",SS,'folders += [home / "Documents", home / "Desktop"]',"folders += []"),
("default in Documents",SS,'return home / "Library" / "Application Support" / APP / "sec"','return home / "Documents" / APP / "sec"'),
("real backend skips the check",RS,"return check_state_dir(self._ledger_directory, exception=self._sync_exception)","return self._ledger_directory"),
("CLI skips the check",CL,"    directory = real.ledger_directory(Path())\n","    directory = real.configured_directory\n"),
("create before the sync check",CL,"        check_new_state_dir(real.configured_directory, exception=exception)\n",""),
("ledger dir not private",C,"FILE_MODE, DIRECTORY_MODE = 0o600, 0o700","FILE_MODE, DIRECTORY_MODE = 0o644, 0o755"),
("inaccessible lock crashes",C,'''    except OSError as exc:
        raise LedgerRefusalError("ledger_inaccessible", str(exc)) from None''','''    except ZeroDivisionError as exc:
        raise LedgerRefusalError("ledger_inaccessible", str(exc)) from None'''),
# docker
("image creates /data/sec",D,"mkdir -p /data/documents /data/edgar && chown app /data/documents /data/edgar","mkdir -p /data/documents /data/edgar /data/sec && chown app /data/documents /data/edgar /data/sec"),
("image without the state dir",D,"    WI_EDGAR_DATA_DIR=/data/edgar \\\n    WI_SEC_STATE_DIR=/data/sec","    WI_EDGAR_DATA_DIR=/data/edgar"),
("compose creates a missing ledger dir",CS,"        target: /data/sec\n        bind:\n          create_host_path: false","        target: /data/sec\n        bind:\n          create_host_path: true"),
("compose creates a missing run root",CS,"        target: /data/spike-a\n        bind:\n          create_host_path: false","        target: /data/spike-a\n        bind:\n          create_host_path: true"),
("compose mounts the run root read-only",CS,"        target: /data/spike-a\n","        target: /data/spike-a\n        read_only: true\n"),
("compose has a default run root",CS,"${WI_SPIKE_A_HOST_ROOT:?set WI_SPIKE_A_HOST_ROOT to the host root of real runs}","${WI_SPIKE_A_HOST_ROOT:-/tmp/wi-runs}"),
("compose mounts read-only",CS,"        target: /data/sec\n","        target: /data/sec\n        read_only: true\n"),
("compose has a default host dir",CS,"${WI_SEC_STATE_HOST_DIR:?set WI_SEC_STATE_HOST_DIR to the host SEC state directory}","${WI_SEC_STATE_HOST_DIR:-/tmp/wi-sec}"),
("base stack has its own ledger volume",CY,"    volumes:\n      - documents:/data/documents\n    depends_on:\n      db: {condition: service_healthy}\n\n  proxy:","    volumes:\n      - documents:/data/documents\n      - sec:/data/sec\n    depends_on:\n      db: {condition: service_healthy}\n\n  proxy:"),
# identity
("genesis not in the plan",AU,'        "ledger_genesis": ledger_genesis,\n','        "ledger_genesis": "0" * 64,\n'),
("genesis not compared",AU,'        "ledger_genesis": plan["ledger_genesis"],\n        "companies": plan["companies"],\n        "forms": plan["forms"],\n        "window": plan["window"],\n        "parent": plan["parent"],\n        "target": plan["target"],\n        "hosts": plan["hosts"],\n        "methods": plan["methods"],\n    }\n    given','        "companies": plan["companies"],\n        "forms": plan["forms"],\n        "window": plan["window"],\n        "parent": plan["parent"],\n        "target": plan["target"],\n        "hosts": plan["hosts"],\n        "methods": plan["methods"],\n    }\n    given'),
("no nonce",C,'                    "nonce": uuid.uuid4().hex,',''),
("create ignores leftovers",C,"if [name for name in left if name != LOCK]:","if (directory / LOG).exists():"),
("real plan bound to no genesis",RU,'ledger_genesis=ledger.state.genesis if sec.mode == "real" else None,','ledger_genesis=None,'),
("real ledger without the shared lock",RU,'if sec.mode != "mock" and exclusive is None:',"if False:"),
("shared lock not taken",C,"        with _exclusive(self.exclusive) as held:\n            descriptor = _lock(self.directory)","        with _exclusive(None) as held:\n            descriptor = _lock(self.directory)"),
("shared lock failure not refused",C,'''    except Exception as exc:  # the message may name''','''    except ZeroDivisionError as exc:  # the message may name'''),
("real backend has no shared lock",RS,"        return lambda: SecLock(engine, name=LEDGER_LOCK_NAME, wait_seconds=LOCK_WAIT)","        return None"),
("ledger lock is the sending lock",RS,'LEDGER_LOCK_NAME = "sec_ledger"','LEDGER_LOCK_NAME = "sec_budget"'),
("ledger lock scope unchecked",C,"if scope is not None and scope != state.lock_scope:","if False:"),
("ledger lock scope not recorded",C,'                    data["lock_scope"] = scope','                    pass'),
("real root not checked",RU,"        check_run_root(root)\n","        pass\n"),
("resume skips the root check",RU,"    _check_root(sec, run_dir.parent.parent)\n",""),
("CLI chooses a real root",CL,"given = args.root or os.environ.get(ROOT_ENV)","given = args.root or os.environ.get(ROOT_ENV) or str(Path(\"data/spike-a\").resolve())"),
("CLI accepts a relative real root",CL,"        if not Path(given).is_absolute():","        if False:"),
("held runs not locked across machines",RU,"    with sec.run_exclusive(run_dir.name) as held, run_lock(run_dir):\n        yield _owner(held)","    with run_lock(run_dir):\n        yield None"),
("new run not locked across machines",RU,"    with sec.run_exclusive(run_id) as held:  # before the directory exists","    if (held := None) is None:  # before the directory exists"),
("new supplement not locked across machines",RU,"    with sec.run_exclusive(run_id) as held:  # from before creation","    if (held := None) is None:  # from before creation"),
("clock agreement unchecked",C,"    if spread > MAX_CLOCK_OFFSET:","    if False:"),
("clock uncertainty ignored",C,'spread = abs(float(offset)) + float(getattr(held, "clock_uncertainty", 0.0))',"spread = abs(float(offset))"),
("no cross-machine spacing margin",C,"                spacing += CROSS_CLOCK_MARGIN","                pass"),
("authorization owner unchecked",AU,"if info.st_uid != os.getuid():","if False:"),
("authorization follows links",AU,"os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK","os.O_RDONLY | os.O_NONBLOCK"),
("authorization not a plain file accepted",AU,"if not stat.S_ISREG(info.st_mode):","if False:"),
("real report without the backend lock accepted",RU,'if mode != "mock" and (sec is None or sec.mode != mode):',"if False:"),
("real report held by flock only",RU,"    with _held(sec, run_dir) if sec is not None else run_lock(run_dir) as owner:","    with run_lock(run_dir) as owner:"),
("report command passes no backend",CL,"print(report_run(run_dir, sec=_real_backend() if real else None))","print(report_run(run_dir, sec=None))"),
# F-2: a real report is bound to the run's ledger and its database before recovery
("report skips the ledger check",RU,"            _check_run_ledger(run_dir, sec, host)\n","            pass\n"),
("report checks the ledger after recovery",RU,"""        if sec is not None and mode != "mock":
            _check_run_ledger(run_dir, sec, host)
        journal = Journal.recover(run_dir, host.now, owner)""","""        journal = Journal.recover(run_dir, host.now, owner)
        if sec is not None and mode != "mock":
            _check_run_ledger(run_dir, sec, host)"""),
("report ignores the ledger identity",RU,'if (state.ledger_id, state.genesis) != (plan.get("ledger_id"), plan.get("ledger_genesis")):',"if False:"),
# F-3: inspect never calls a run held elsewhere interrupted
("inspect trusts flock alone",RU,'''    if sec is None or sec.mode != mode:
        return "unknown"''','''    if True:
        return "interrupted"'''),
("busy run lock shown as interrupted",RU,'''    except RunLockedError:
        return "running"''','''    except RunLockedError:
        return "interrupted"'''),
("unavailable run lock shown as interrupted",RU,'''    except RunLockUnavailableError:
        return "unknown"''','''    except RunLockUnavailableError:
        return "interrupted"'''),
("inspect ignores the lock's database",RU,'    return scope == str(getattr(held, "scope", None) or "")',"    return True"),
("inspect ignores the ledger identity",RU,"""    if (ledger_id, genesis) != (plan.get("ledger_id"), plan.get("ledger_genesis")):
        return False""","""    if False:
        return False"""),
("unavailable run lock reported as busy",RS,"raise RunLockUnavailableError(","raise RunLockedError("),
("inspect command passes no backend",CL,"_show(inspect_run(run_dir, sec=backend(run_dir)))","_show(inspect_run(run_dir))"),
("unknown shown as resumable",CL,'view.state not in ("running", "unknown")','view.state != "running"'),
# F-1: the help tells the mock from real execution
("help says mock only",TC,'help="the Spike A runner: the offline mock by default; SEC only with --real",','help="the Spike A runner (offline mock only)",'),
# A-1: a session proves it still holds its run lock before every write
("journal never checks its owner",JO,"        self.check_owner()\n",""),
("recovery does not check its owner",JO,"            journal.check_owner()\n            set_aside(","            set_aside("),
("owner check swallowed",JO,"""        try:
            self._owner()
        except Exception as exc:""","""        try:
            self._owner()
        except ZeroDivisionError as exc:"""),
("held lock not passed to the journal",RU,"        yield _owner(held)\n","        yield None\n"),
("run lock never verified",RU,"""    if held is None:
        return None
    check = getattr(held, "assert_held", None)""","""    return None
    check = getattr(held, "assert_held", None)"""),
("outputs written without checking the owner",RU,"    journal.check_owner()  # before any output file is written\n",""),
# supplemental
("supplement may go back in time",RU,'if date.fromisoformat(other.header["as_of"]) > as_of:',"if False:"),
]
T=["tests/unit/test_sec_hardening.py","tests/unit/test_deploy_sec_state.py","tests/unit/test_sec_ledger.py","tests/unit/test_real_execution.py","tests/unit/test_spike_a_stages.py","tests/unit/test_settings.py","tests/unit/test_spike_a_cli.py"]
bad=0
for n,f,a,b in M:
    c=(B/f).read_text().count(a)
    if c!=1: print("BAD",n,c); bad+=1
if bad: sys.exit(1)
def one(i):
    n,f,a,b=M[i]; d=S/"work-mut5"/str(i); shutil.rmtree(d,ignore_errors=True); d.mkdir(parents=True)
    for x in ("src","tests"): shutil.copytree(B/x,d/"backend"/x,ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(B/"pyproject.toml",d/"backend"); shutil.copy(B/"Dockerfile",d/"backend"); [shutil.copytree(R/x,d/x) for x in ("config","deploy","docs")]
    p=d/"backend"/f; s=p.read_text(); p.write_text(s.replace(a,b))
    try: r=subprocess.run([B/".venv/bin/python","-m","pytest","-q","-x","-p","no:cacheprovider","-p","no:randomly","-m","not db",*T],cwd=d/"backend",capture_output=True,text=True,timeout=300,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"}); rc=r.returncode; out=r.stdout
    except subprocess.TimeoutExpired: rc=124; out="TIMEOUT"
    last=[l for l in out.splitlines() if l.startswith(("FAILED","ERROR"))][:1] or out.splitlines()[-1:]
    shutil.rmtree(d,ignore_errors=True)
    return f"{'killed  ' if rc==1 else 'SURVIVED' if rc==0 else ('TIMEOUT ' if rc==124 else 'ERR'+str(rc))} {n}: {last[0].replace('tests/unit/','')[:105] if last else ''}"
M.append(("CONTROL (no mutation)",M[0][1],"",""))
control=one(len(M)-1); M.pop()
print(control)
if not control.startswith("SURVIVED"): print("INVALID HARNESS: the unmodified copy fails"); sys.exit(2)
only=[int(x) for x in sys.argv[3:]] or range(len(M))
with ThreadPoolExecutor(4) as ex: rows=list(ex.map(one,only))
print("\n".join(rows))
k=sum(r.startswith("killed") for r in rows); s_=sum(r.startswith("SURVIVED") for r in rows); t=sum(r.startswith("TIMEOUT") for r in rows)
print(f"attempted {len(rows)}, caught {k}, survived {s_}, timed out {t}, invalid {len(rows)-k-s_-t}")
