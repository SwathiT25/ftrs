"""Run all registered social-media scrapers sequentially with central orchestration logs.

The shared logger writes scraper_runs/scraper_run_targets/platform_log_entries and monthly
JSONL files. Platform-specific central bridges in each scraper record its own detailed run.
"""
from __future__ import annotations
import os, sys, subprocess
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("SOCIAL_MEDIA_ROOT", str(ROOT))
os.environ.setdefault("CENTRAL_LOG_RETENTION_DAYS", "180")

SCRAPERS = {
    "Baidu Tieba": "BaiduTieba/src/baidu_tieba_data.py",
    "Baidu Video": "BaiduVideo/src/baidu_video_data.py",
    "Baidu Image": "BaiduImage/run.py",
    "Facebook": "facebook/src/facebook_data.py",
    "Facebook profiles": "facebook/src/facebook_profile_data.py",
    "Instagram": "instagram/src/instagram.py",
    "Instagram profiles": "instagram/src/monitor_profiles.py",
    "LinkedIn": "linkedIn/linkedin_pipeline_v5.py",
    "Mastodon": "Mastodon_Social/src/mastodon.py",
    "Pinterest": "pinterest/pinterest_daily_scraper_v2.py",
    "Reddit": "reddit/reddit_data.py",
    "Snapchat": "snapchat/collectors/snap_search_scraper.py",
    "Telegram": "telegram/telegram_pipeline.py",
    "TikTok": "tiktok/src/main.py",
    "Truth Social": "truth_social/collector.py",
    "Twitter": "Official_Twitter/src/run_daily.py",
    "WhatsApp": "whatsapp/whatsapp_scraper.py",
    "YouTube keywords": "YOUTUBE1/scripts/keywordScraper_v4.py",
    "YouTube channel monitor": "YOUTUBE1/scripts/channel_monitor_v4.py",
    "Weibo": "Weibo/main.py",
    "ChirpWire": "ChirpWire/run_once.py",
    "RocketChat": "RocketChat/rocketchat_data.py",
}

# How each scraper must be launched (verified by real runs): some are packages with relative
# imports (-m, cwd = project folder), some read ./config.json from their own folder.
#   value = (script path or "-m module", working directory relative to ROOT)
LAUNCH = {
    "Snapchat": ("-m snapchat.collectors.snap_search_scraper", "."),
    "TikTok": ("-m src.main", "tiktok"),
    "Twitter": ("-m src.run_daily", "Official_Twitter"),
    "WhatsApp": ("whatsapp_scraper.py", "whatsapp"),
    "Weibo": ("main.py", "Weibo"),
}
# central platform key for each launcher entry (used to attribute launcher-level failures).
PLATFORM_KEY = {
    "Baidu Tieba": "baidu-tieba", "Baidu Video": "baidu-video", "Baidu Image": "baidu-image",
    "Facebook": "facebook", "Facebook profiles": "facebook", "Instagram": "instagram",
    "Instagram profiles": "instagram", "LinkedIn": "linkedin", "Mastodon": "mastodon",
    "Pinterest": "pinterest", "Reddit": "reddit", "Snapchat": "snapchat", "Telegram": "telegram",
    "TikTok": "tiktok", "Truth Social": "truthsocial", "Twitter": "twitter", "WhatsApp": "whatsapp",
    "YouTube keywords": "youtube", "YouTube channel monitor": "youtube", "Weibo": "weibo",
    "ChirpWire": "chirpwire", "RocketChat": "rocket-chat",
}


# The scraper_name each scraper uses for its own runs. A launcher-level failure is recorded under
# the SAME name so it shows on the pipeline's own row/log instead of creating an extra pipeline.
SCRAPER_NAME = {
    "Baidu Tieba": "baidu_tieba_keyword_scraper", "Baidu Video": "baidu_video_keyword_scraper",
    "Baidu Image": "baidu_image_acjson_scraper", "Facebook": "facebook_keyword_scraper",
    "Facebook profiles": "facebook_profile_scraper", "Instagram": "instagram_hashtag_scraper",
    "Instagram profiles": "instagram_profile_scraper", "LinkedIn": "linkedin_keyword_monitor",
    "Mastodon": "mastodon_hashtag_collector", "Pinterest": "pinterest_keyword_scraper",
    "Reddit": "reddit_keyword_scraper", "Snapchat": "snapchat_keyword_monitor",
    "Telegram": "telegram_channel_monitor", "TikTok": "tiktok_keyword_scraper",
    "Truth Social": "truth_social", "Twitter": "x_monitor_daily", "WhatsApp": "whatsapp_channel_monitor",
    "YouTube keywords": "keyword_monitor", "YouTube channel monitor": "channel_monitor",
    "Weibo": "weibo", "ChirpWire": "chirpwire", "RocketChat": "rocketchat_channel_scraper",
}


def record_launcher_failure(Logger, orchestrator, name: str, since, tail: list, reason: str) -> None:
    """A scraper that dies before its own logging starts (ImportError, bad config, killed ...) leaves
    nothing in the DB. Record the failure and the captured output tail under the scraper's platform.
    Skipped when the scraper already recorded a run of its own."""
    plat = PLATFORM_KEY.get(name)
    if not plat or Logger is None:
        return
    try:
        ok, row = orchestrator._db("SELECT count(*) FROM scraper_runs WHERE platform=%s AND started_at >= %s",
                                   (plat, since), fetch=True)
        if ok and row and row[0] > 0:
            return
        run = Logger(plat, SCRAPER_NAME.get(name, name), target_type="SCRIPT")
        run.log("ERROR", f"{name} failed before it could log: {reason}\n" + "\n".join(tail[-40:]),
                logger_name="launcher")
        run.finish_run(status="FAILED", error=reason)
    except Exception:
        pass


SKIP_DIRS = {".git", ".venv", ".venv310", "venv", "node_modules", "__pycache__", "backup", "backups", "archive", "archives", "tests", "test"}
# Env a scraper needs that main.py's per-platform launcher used to inject. Without these, a
# direct launch would e.g. point Reddit at the unified bigint-id reddit_posts table.
PER_SCRAPER_ENV = {
    "Reddit": {"REDDIT_TABLE": "reddit_ensembledata_seen"},
}
PYTHONPATH_ROOT_SCRAPERS = {"YouTube keywords", "YouTube channel monitor"}
TEMP_LIMIT_VARS = (
    "SCRAPER_TEST_LIMIT", "KEYWORDS_PER_RUN", "PINTEREST_KEYWORDS_PER_RUN",
    "KEYWORDS_PER_BATCH", "KEYWORDS_PER_CALL", "KEYWORD_ROTATION_LIMIT",
)


def load_central_logger():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        from central_logging.scraper_run_logger import ScraperRunLogger
        return ScraperRunLogger
    except Exception as exc:
        print(f"[CENTRAL-LOGGING-ERROR] Cannot load shared logger: {exc}", flush=True)
        return None


def requirements_files():
    found=[]
    for p in ROOT.rglob("requirements.txt"):
        try:
            rel=p.relative_to(ROOT)
        except ValueError:
            continue
        if any(part.lower() in SKIP_DIRS for part in rel.parts):
            continue
        found.append(p)
    return sorted(found)


def install_dependencies() -> list[tuple[Path,int]]:
    files=requirements_files()
    if not files:
        print("[DEPENDENCIES] No requirements.txt files found; skipping install.", flush=True)
        return []
    failures=[]
    print(f"[DEPENDENCIES] Installing {len(files)} requirements files using {sys.executable}", flush=True)
    for req in files:
        print(f"[DEPENDENCIES] {req.relative_to(ROOT)}", flush=True)
        proc=subprocess.run([sys.executable,"-m","pip","install","-r",str(req)],cwd=str(ROOT),env=os.environ.copy())
        if proc.returncode:
            failures.append((req,proc.returncode))
            print(f"[DEPENDENCIES-FAILED] {req.relative_to(ROOT)} exit={proc.returncode}",flush=True)
    return failures


def main() -> int:
    # Host-only: the scrapers need a real browser/profile and a writable folder. Inside the Docker backend
    # container (code mounted read-only, no Chrome) every run fails (Pinterest 2026-12-03 12:30). Set
    # ALLOW_CONTAINER_RUN=1 only if you really built a container for scraping.
    if (os.path.exists("/.dockerenv") or not os.access(Path(__file__).resolve().parent, os.W_OK)) \
            and os.getenv("ALLOW_CONTAINER_RUN") != "1":
        sys.exit("Refusing to run the scrapers here: this looks like a Docker container or a read-only copy of "
                 "social_media. Run them on the host instead:\n"
                 "  cd /home/pazil/Social-Media-centralization/social_media && ./run_scrapers.sh")
    # Every scraper (targets) and the central logger need DB_HOST/PORT/NAME/USER/PASSWORD. Resolve them once here
    # (process env, social_media/.env, prefixed variables, or a platform .env) so children inherit them.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from db_env import ensure_db_env
    db_source = ensure_db_env()
    if not db_source:
        print("[FATAL] DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD are not set and could not be found in any .env; "
              "scrapers cannot load targets or log runs. Nothing was started.", flush=True)
        return 2
    print(f"[DB] connection settings taken from: {db_source}", flush=True)
    env=os.environ.copy()
    env["SOCIAL_MEDIA_ROOT"]=str(ROOT)
    env.setdefault("CENTRAL_LOG_RETENTION_DAYS","180")
    for name in TEMP_LIMIT_VARS:
        env.pop(name,None)
    os.environ.update({"SOCIAL_MEDIA_ROOT":str(ROOT),"CENTRAL_LOG_RETENTION_DAYS":env["CENTRAL_LOG_RETENTION_DAYS"]})
    for name in TEMP_LIMIT_VARS:
        os.environ.pop(name,None)

    valid=[]; missing=[]
    for name,relative in SCRAPERS.items():
        p=ROOT/relative
        if p.is_file(): valid.append((name,p))
        else: missing.append((name,relative))

    print("="*72,flush=True)
    print(f"CENTRAL SCRAPER RUNNER started at {datetime.now().isoformat(timespec='seconds')}",flush=True)
    print(f"Scraper root: {ROOT}",flush=True)
    print(f"Found {len(valid)}/{len(SCRAPERS)} registered scripts",flush=True)
    for name,rel in missing: print(f"[MISSING] {name}: {rel}",flush=True)

    # Test/ops switches: RUN_ONLY="Snapchat,TikTok" limits the run; SKIP_DEPENDENCY_INSTALL=1 skips pip.
    only={x.strip().lower() for x in os.environ.get("RUN_ONLY","").split(",") if x.strip()}
    if only:
        valid=[(n,p) for n,p in valid if n.lower() in only]
        missing=[(n,r) for n,r in missing if n.lower() in only]
    dep_failures=[] if os.environ.get("SKIP_DEPENDENCY_INSTALL")=="1" else install_dependencies()
    Logger=load_central_logger()
    if Logger is None:
        print("[FATAL] Shared logger unavailable; not running scrapers because centralized logging is required.",flush=True)
        return 2

    failed=0
    logger=Logger("central-orchestrator","run_all_scrapers",target_type="SCRIPT")
    logger.set_targets_loaded(len(valid)+len(missing))
    try:
        if dep_failures:
            msg="Dependency installation failed: "+"; ".join(str(p.relative_to(ROOT)) for p,_ in dep_failures)
            logger.error(msg, details={"failed_requirements":[str(p) for p,_ in dep_failures]})
            logger.finish_run(status="FAILED",error=msg,message="Dependencies failed; scrapers were not started")
            print("[FATAL] Requirements installation failed. No scraper was started.",flush=True)
            return 3

        for name,rel in missing:
            logger.target_started(f"{name} ({rel})")
            logger.target_finished(f"{name} ({rel})",status="FAILED",error="Registered script path does not exist")
            failed += 1

        for name,script in valid:
            target=f"{name} ({script.relative_to(ROOT).as_posix()})"
            print(f"\n[START] {target}",flush=True)
            logger.target_started(target)
            child_env=env.copy()
            child_env["SOCIAL_MEDIA_ROOT"]=str(ROOT)
            child_env.setdefault("CENTRAL_LOG_RETENTION_DAYS","180")
            if name in PYTHONPATH_ROOT_SCRAPERS:
                # YOUTUBE1/scripts/*.py import "YOUTUBE1.utils..." (main.py ran them with -m).
                # Not global: with ROOT on PYTHONPATH instagram/src/instagram.py would shadow the
                # "instagram" package (its own sys.path logic adds ROOT only when it is missing).
                child_env["PYTHONPATH"]=os.pathsep.join([str(ROOT)]+[x for x in child_env.get("PYTHONPATH","").split(os.pathsep) if x])
            for _k,_v in PER_SCRAPER_ENV.get(name,{}).items():
                child_env.setdefault(_k,_v)
            try:
                spec=LAUNCH.get(name)
                if spec:
                    target_cmd=spec[0].split() if spec[0].startswith("-m ") else [str(ROOT/spec[1]/spec[0])]
                    run_cwd=str(ROOT/spec[1])
                else:
                    target_cmd=[str(script)]; run_cwd=str(ROOT)
                tail_lines=[]; launched_at=datetime.now(__import__('datetime').timezone.utc)
                proc=subprocess.Popen([sys.executable,"-u",*target_cmd],cwd=run_cwd,env=child_env,
                    stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace",bufsize=1)
                assert proc.stdout is not None
                for line in proc.stdout:
                    line=line.rstrip("\r\n")
                    if line:
                        tail_lines.append(line)
                        print(f"[{name}] {line}",flush=True)
                        level="ERROR" if any(k in line.lower() for k in ("traceback", "exception:", "fatal", "error:")) else "INFO"
                        logger.log(level,line,details={"child_scraper":name,"script":str(script.relative_to(ROOT))})
                code=proc.wait()
                if code == 0:
                    logger.target_finished(target,status="SUCCESS")
                    print(f"[SUCCESS] {name}",flush=True)
                else:
                    failed+=1
                    record_launcher_failure(Logger,logger,name,launched_at,tail_lines,f"Process exit code {code}")
                    logger.target_finished(target,status="FAILED",error=f"Process exit code {code}")
                    logger.error(f"Scraper {name} exited with code {code}",details={"script":str(script.relative_to(ROOT)),"exit_code":code})
                    print(f"[FAILED] {name} exit={code}",flush=True)
            except Exception as exc:
                failed+=1
                logger.target_finished(target,status="FAILED",error=f"{type(exc).__name__}: {exc}")
                logger.error(f"Could not execute {name}: {exc}")
                print(f"[FAILED] {name}: {exc}",flush=True)

        status="SUCCESS" if failed==0 else ("FAILED" if failed>=len(valid)+len(missing) else "PARTIAL")
        logger.finish_run(status=status,message=f"Finished {len(valid)} runnable scrapers; failures={failed}; missing={len(missing)}")
        print(f"\nRUN COMPLETE: status={status}; failures={failed}; missing={len(missing)}",flush=True)
        return 0 if failed==0 else 1
    except BaseException as exc:
        logger.finish_run(status="FAILED",error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        logger.close()

if __name__ == "__main__":
    raise SystemExit(main())
